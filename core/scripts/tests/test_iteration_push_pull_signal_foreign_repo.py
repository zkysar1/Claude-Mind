""" -- a carrier push from any repo but the scripts' own never runs the pull-signal producer.

pull-signal-set.sh measures the git state of ITS OWN repo (its _paths.sh sets PROJECT_ROOT to the
scripts' ../.. unconditionally) and writes the result into a shared world-store field through the
live daemon. _ip_push_worker_ref ran it after every carrier push whatever --repo was, so a test's
fixture push, on a box whose own repo was ahead of origin with framework commits, stamped the live
consumer goal: observed 2026-11-28, a pull signal "by testagent/<host>" from a full suite run. The
reducer lane closed the same channel with a repo-identity gate (g-115-8634, guard-5953); these tests
pin the worker lane's.

The scripts run from a copy inside a sandbox repo, with pull-signal-set.sh replaced by a fake that
records its calls (the copy idiom of test_assistant_carrier_publish.py), so neither arm can reach a
real store.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import _commit_file, _env, _git, _out, _pair, _tip  # noqa: E402

AGENT = "alpha"
SID = "5e4d3c2b1a0f9e8d7c6b5a4938271605"
REF = f"refs/workers/{AGENT}/{SID}"


def _sandbox(tmp_path, repo):
    """repo's own copy of core/scripts, whose pull-signal-set.sh is a fake that records each call."""
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for p in CORE_SCRIPTS.iterdir():
        if p.is_file() and p.suffix in (".sh", ".py") and p.name != "pull-signal-set.sh":
            shutil.copy2(p, scripts / p.name)
    calls = tmp_path / "pull-signal.calls"
    fake = scripts / "pull-signal-set.sh"
    fake.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> '" + calls.as_posix() + "'\n"
                    "echo 'STAMPED (fake)'\n", encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    return scripts / "iteration-push.sh", calls


def _publish(push_sh, repo):
    return subprocess.run(
        [BASH, str(push_sh), "--repo", str(repo), "--publish-worker", "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID],
        capture_output=True, text=True, timeout=120, env=_env())


def _carrier(origin):
    r = _git(origin, "rev-parse", "--verify", "-q", REF)
    return r.stdout.strip() if r.returncode == 0 else ""


def test_a_push_from_the_scripts_own_repo_runs_the_producer(tmp_path):
    """The positive control: without it, the test below could pass on a sandbox whose fake producer
    was never reachable at all."""
    origin, a, _b = _pair(tmp_path)
    push_sh, calls = _sandbox(tmp_path, a)
    _commit_file(a, "core/fix.txt", "x\n", "fix: a framework edit")

    r = _publish(push_sh, a)

    assert r.returncode == 0 and _carrier(origin) == _tip(a), _out(r)
    assert calls.exists() and "--if-carrier-content" in calls.read_text(encoding="utf-8"), _out(r)
    assert "pull: STAMPED (fake)" in r.stderr, _out(r)


def test_a_push_from_another_repo_never_runs_the_producer(tmp_path):
    origin, a, b = _pair(tmp_path)
    push_sh, calls = _sandbox(tmp_path, a)
    _commit_file(b, "core/fix.txt", "x\n", "fix: a framework edit in another tree")

    r = _publish(push_sh, b)

    assert r.returncode == 0 and _carrier(origin) == _tip(b), _out(r)
    assert not calls.exists(), f"the producer ran for another repo's push: {calls.read_text(encoding='utf-8')!r}"
    assert "pull: SKIP-foreign-repo" in r.stderr, _out(r)
