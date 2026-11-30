#!/usr/bin/env python3
"""hook_helpers' self-destruct timer: ordering, firing, and scope.

2026-11-29 (desktop host): three bash-store-write-guard.py hooks outlived their Bash
calls by 7.6-8.3h at ~80% of a core each. The harness's hook timeout ends the shell it
started, not the python under the .python-shim and the py launcher, so nothing ended
them. hook_helpers now arms a faulthandler timer at import in a hook process.

  1. ORDERING -- the budget is strictly over every hook timeout in settings.json, so
     the timer can only end a process the harness has already given up on.
  2. FIRING -- a hook stuck inside one regex match (the GIL held, in C code) still
     exits 1 and leaves a traceback that names where it was.
  3. SCOPE -- it does not arm under pytest, in a `-m` run (how the daemon runs,
     and the daemon imports hook_helpers to serve gates in-process), or when the main
     script does not sit beside hook_helpers; and a hook that finishes is untouched.
     bash-hook-corpus-replay.py, which loads a hook body, cancels it after the load.

Each probe runs a COPY of hook_helpers.py and _stdio.py (its one local import) beside
a probe script in a temp dir. The timer arms only for a main script beside
hook_helpers, and the copy keeps every write out of this checkout: with no
core/logs above the temp dir, the traceback goes to stderr, where the test reads it.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import textwrap

# This file lives at core/scripts/tests/, so the repo root is FOUR levels up.
REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
SCRIPTS = os.path.join(REPO_ROOT, "core", "scripts")
HELPERS = os.path.join(SCRIPTS, "hook_helpers.py")
SETTINGS = os.path.join(REPO_ROOT, ".claude", "settings.json")
sys.path.insert(0, SCRIPTS)
import hook_registry  # noqa: E402

# Generous: a probe python starts in 1-5s on a loaded Windows box.
PROBE_TIMEOUT_S = 90


def _default_budget():
    with open(HELPERS, encoding="utf-8") as fh:
        src = fh.read()
    m = re.search(r'os\.environ\.get\(\s*"HOOK_WATCHDOG_S"\s*,\s*"([0-9.]+)"\s*\)', src)
    assert m, "could not find the HOOK_WATCHDOG_S env lookup in hook_helpers.py"
    return float(m.group(1))


def _hook_timeouts():
    with open(SETTINGS, encoding="utf-8") as fh:
        settings = json.load(fh)
    found = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("timeout"), (int, float)):
                found.append(node["timeout"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    # Both views: the raw file holds a dispatcher slot's own timeout, and the effective
    # one holds the registry's hooks once the dispatcher pair is installed.
    walk(settings.get("hooks") or {})
    walk(hook_registry.effective_settings(settings).get("hooks") or {})
    return found


def test_budget_is_strictly_over_every_hook_timeout():
    grants = _hook_timeouts()
    assert grants, "no hook timeouts found in .claude/settings.json"
    budget = _default_budget()
    assert budget > max(grants), (
        "HOOK_WATCHDOG_S default %.0fs must exceed the largest hook timeout (%ss), or "
        "it can end a hook the harness is still waiting on" % (budget, max(grants)))


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    env.pop("HOOK_WATCHDOG_S", None)
    env.update(extra)
    return env


def _stage(tmp_path, body, subdir=None):
    for name in ("hook_helpers.py", "_stdio.py"):
        shutil.copy(os.path.join(SCRIPTS, name), str(tmp_path / name))
    where = tmp_path / subdir if subdir else tmp_path
    where.mkdir(exist_ok=True)
    probe = where / "probe_hook.py"
    probe.write_text(textwrap.dedent(body), encoding="utf-8")
    return probe


def _run(argv, cwd, env):
    return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)


STUCK_IN_C = """
    import hook_helpers
    import re
    re.match(r"(a+)+$", "a" * 64 + "!")  # exponential backtracking, all inside C
"""

SLEEPS = """
    import sys
    sys.path.insert(0, %r)
    import hook_helpers
    import time
    time.sleep(4)
"""


def test_a_hook_stuck_inside_one_regex_match_is_ended(tmp_path):
    probe = _stage(tmp_path, STUCK_IN_C)
    r = _run([sys.executable, str(probe)], tmp_path, _env(HOOK_WATCHDOG_S="2"))
    assert r.returncode == 1, r.stderr
    assert "Timeout" in r.stderr and "probe_hook.py" in r.stderr, r.stderr


def test_a_hook_that_finishes_is_untouched(tmp_path):
    probe = _stage(tmp_path, "import hook_helpers\nimport sys\nsys.exit(0)\n")
    r = _run([sys.executable, str(probe)], tmp_path, _env(HOOK_WATCHDOG_S="30"))
    assert r.returncode == 0, r.stderr
    assert "Timeout" not in r.stderr


def test_not_armed_under_pytest(tmp_path):
    probe = _stage(tmp_path, SLEEPS % str(tmp_path))
    env = _env(HOOK_WATCHDOG_S="1", PYTEST_CURRENT_TEST="probe::test (call)")
    r = _run([sys.executable, str(probe)], tmp_path, env)
    assert r.returncode == 0, r.stderr


def test_not_armed_in_a_dash_m_run(tmp_path):
    _stage(tmp_path, SLEEPS % str(tmp_path))
    r = _run([sys.executable, "-m", "probe_hook"], tmp_path, _env(HOOK_WATCHDOG_S="1"))
    assert r.returncode == 0, r.stderr


DRIVE_REPLAY = """
    import builtins, faulthandler, io, runpy, sys
    calls = []
    faulthandler.dump_traceback_later = lambda *a, **k: calls.append("arm")
    faulthandler.cancel_dump_traceback_later = lambda: calls.append("cancel")
    _open = builtins.open
    builtins.open = lambda f, *a, **k: (
        io.StringIO() if str(f).endswith("hook-watchdog.log") else _open(f, *a, **k))
    sys.argv = [%r]
    runpy.run_path(%r, run_name="replay_under_test")  # load only: main() not run
    print("calls=" + ",".join(calls))
"""


def test_the_corpus_replay_cancels_the_timer_its_hook_load_arms(tmp_path):
    replay = os.path.realpath(os.path.join(SCRIPTS, "bash-hook-corpus-replay.py"))
    driver = tmp_path / "drive.py"
    driver.write_text(textwrap.dedent(DRIVE_REPLAY % (replay, replay)), encoding="utf-8")
    r = _run([sys.executable, str(driver)], tmp_path, _env())
    assert r.returncode == 0, r.stderr
    # "arm" is the positive control: the load really did arm the timer here.
    assert r.stdout.strip().splitlines()[-1:] == ["calls=arm,cancel"], r.stdout + r.stderr


def test_not_armed_when_the_main_script_lives_elsewhere(tmp_path):
    probe = _stage(tmp_path, SLEEPS % str(tmp_path), subdir="elsewhere")
    r = _run([sys.executable, str(probe)], tmp_path, _env(HOOK_WATCHDOG_S="1"))
    assert r.returncode == 0, r.stderr
