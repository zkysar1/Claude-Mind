"""Pin : the nine session-level hook scripts count their own firings in the launch ledger.

The launch ledger (hook_dispatch._count_launch) counts the hooks that run on a tool call. The hooks on the other six events never pass through
the dispatcher, so the census of what the hooks are worth (g-393-09) had no 30-day count for nine of its 20 rows. Each of the nine scripts now
runs core/scripts/_hook_launch_count.sh as its first executable line, which adds one byte to
core/logs/hook-launches/<day>/<Event>.1.<script>. A byte says the script STARTED and nothing about what it decided (guard-5298). The layers:

  * the helper on its own: the name it writes, builtins only after the first call of a day, silent and harmless on every ledger it cannot
    write, and silent under pytest (a test run is not a firing);
  * a firing that fails is still counted: a script that exits non-zero right after its first line, and one that dies under `set -e`;
  * every one of the nine REAL scripts, copied into a tmp checkout and run, leaves its byte, read back through hook_dispatch_log (the bash
    writer's name and the reader's pattern are tested as one), and a script without its line leaves none (the mutation proof);
  * the drift guards: the nine are exactly the hooks on the non-tool events of core/config/settings-hooks-required.json and of
    .claude/settings.json, the reader names exactly those events, the line comes before anything that can fail, and no other script counts.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(SCRIPTS))

import hook_dispatch_log as hdl  # noqa: E402
import hook_registry  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

HELPER = SCRIPTS / "_hook_launch_count.sh"
REQUIRED = json.loads((REPO / "core" / "config" / "settings-hooks-required.json").read_text(encoding="utf-8"))["events"]
COMMAND = re.compile(r"core/scripts/([A-Za-z0-9_.-]+\.sh)(?:\s+(\S+))?\s*$")
CALL = re.compile(r"hook_launch_count\s+(\w+)\s+([\w-]+)\s*;")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _hooks_of(events):
    """(event, script file, argument or None) of each hook command in {event: [{"command": ...}, ...]}."""
    return {(event, m.group(1), m.group(2)) for event, entries in events.items() for entry in entries
            for m in [COMMAND.search(entry["command"])]}


HOOKS = sorted(_hooks_of(REQUIRED), key=lambda h: (h[0], h[1]))
IDS = [h[1][:-3] for h in HOOKS]
# The two scripts that run for more than one kind of call and so count only the call that is a firing of the hook: the guard their line opens with.
# parked-body-gate.sh is also a dispatcher child (no argument); sessionstart-orchestrator.sh starts itself again as its detached tail.
GUARDS = {"parked-body-gate.sh": "[[ ${1-} == stamp ]]", "sessionstart-orchestrator.sh": "[[ ${1-} != --maintenance ]]"}
# The nine by file name: the count the census () calls nine. The settings file says which hooks exist; a tenth added there fails
# test_the_nine_are_the_hooks_on_the_non_tool_events until its counter line is added and its name is added here.
NINE = ("assistant-carrier-hook.sh", "parked-body-gate.sh", "precompact-checkpoint.sh", "precompact-serialize.sh", "sessionstart-orchestrator.sh",
        "stop-failure-hook.sh", "stop-hook.sh", "user-prompt-retrieval-inject.sh", "user-prompt-skill-record.sh")


def _env(root, **extra):
    """The one environment a test names: no MIND_*, CLAUDE*, PROJECT_ROOT or PYTEST_* of the box that runs the suite reaches a script."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "LANG", "OSTYPE", "MSYSTEM") if k in os.environ}
    env.update(HOME=str(root), TZ="UTC")
    env.update(extra)
    return env


def _sandbox(tmp_path, script=None, drop_line=False, name="box"):
    """A checkout that holds the helper and, when given, the REAL hook script (a script finds the ledger by where it sits)."""
    scripts = tmp_path / name / "core" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(HELPER, scripts / HELPER.name)
    if script:
        data = (SCRIPTS / script).read_bytes()
        if drop_line:
            data = b"".join(l for l in data.splitlines(keepends=True) if b"hook_launch_count" not in l)
        (scripts / script).write_bytes(data)
    return tmp_path / name


def _prologue(event, name):
    """The line the nine scripts carry, with its event and name replaced: one text, so a fake script tests the real line."""
    line = next(l for l in (SCRIPTS / "stop-hook.sh").read_text(encoding="utf-8").splitlines() if "hook_launch_count Stop stop-hook" in l)
    return line.replace("hook_launch_count Stop stop-hook", "hook_launch_count %s %s" % (event, name))


def _fake(root, event, name, body=""):
    (root / "core" / "scripts" / (name + ".sh")).write_bytes(("#!/usr/bin/env bash\n%s\n%s" % (_prologue(event, name), body)).encode("utf-8"))


def _run(root, script, *args, env=None):
    """(exit status, output) of one run: no stdin, output to a file and not a pipe (a background child must not hold the call open)."""
    out = root / "run.out"
    with open(out, "wb") as fh:
        # : as_posix, not str(). On Windows str() yields a backslash path, the helper's `${BASH_SOURCE[0]%/*}`
        # strip has no / to cut at, the source fails silently, and no byte lands (guard-581, rb-1063).
        done = subprocess.run([BASH, (root / "core" / "scripts" / script).as_posix(), *args], cwd=str(root), env=env or _env(root),
                              stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, timeout=60)
    return done.returncode, out.read_bytes().decode("utf-8", "replace")


def _ledger(root):
    """{file name: size, summed over the day folders} of <root>/core/logs/hook-launches: a count that a midnight cannot split."""
    base, out = root / "core" / "logs" / "hook-launches", {}
    if base.is_dir():
        for day in base.iterdir():
            assert DAY.fullmatch(day.name), day.name
            for f in day.iterdir():
                out[f.name] = out.get(f.name, 0) + f.stat().st_size
    return out


# --------------------------------------------------------------------------- the helper


def test_the_helper_adds_one_byte_per_call_to_the_file_named_for_the_event_and_the_script(tmp_path):
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "alpha-hook")
    _fake(root, "PreCompact", "beta-hook")
    for _ in range(3):
        _run(root, "alpha-hook.sh")
    _run(root, "beta-hook.sh")
    assert _ledger(root) == {"Stop.1.alpha-hook": 3, "PreCompact.1.beta-hook": 1}


def test_a_firing_that_fails_is_counted_and_the_scripts_own_exit_status_and_output_are_untouched(tmp_path):
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "failing-hook", "set -euo pipefail\nfalse\necho unreachable\n")
    _fake(root, "Stop", "exit-hook", "echo work\nexit 7\n")
    assert _run(root, "failing-hook.sh") == (1, "")
    assert _run(root, "exit-hook.sh") == (7, "work\n")
    assert _ledger(root) == {"Stop.1.failing-hook": 1, "Stop.1.exit-hook": 1}


def test_a_call_after_the_first_of_the_day_starts_no_process(tmp_path):
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "alpha-hook")
    _run(root, "alpha-hook.sh")  # the first call of the day makes the day folder: it runs one mkdir
    empty = tmp_path / "empty-path"
    empty.mkdir()
    assert _run(root, "alpha-hook.sh", env=_env(root, PATH=str(empty))) == (0, "")  # no command can be found, and the byte lands
    assert _ledger(root) == {"Stop.1.alpha-hook": 2}


def test_the_first_call_of_the_day_needs_mkdir_and_without_it_loses_the_byte_in_silence(tmp_path):
    # : the premise is that with an empty PATH the first call of the day finds no mkdir and loses its byte.
    # Git Bash rebuilds PATH at startup (guard-4445), so the empty PATH below is refilled and mkdir IS found there;
    # the premise is a POSIX one. On Windows the byte lands and the test would assert the wrong world.
    if os.name == "nt":
        pytest.skip("Git Bash rebuilds PATH at startup (guard-4445): with an empty PATH mkdir is still found, so the byte lands and the premise cannot hold; the Linux assertion below is the real guard (g-378-18741)")
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "alpha-hook")
    empty = tmp_path / "empty-path"
    empty.mkdir()
    assert _run(root, "alpha-hook.sh", env=_env(root, PATH=str(empty))) == (0, "")
    assert _ledger(root) == {}


@pytest.mark.parametrize("breakage", ["ledger-is-a-file", "logs-is-a-file", "helper-is-missing"])
def test_the_helper_is_silent_and_the_script_unaffected_whatever_the_ledger_is(tmp_path, breakage):
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "alpha-hook", "echo work\nexit 7\n")
    logs = root / "core" / "logs"
    if breakage == "ledger-is-a-file":
        logs.mkdir()
        (logs / "hook-launches").write_text("x", encoding="utf-8")
    elif breakage == "logs-is-a-file":
        logs.write_text("x", encoding="utf-8")
    else:
        (root / "core" / "scripts" / HELPER.name).unlink()
    assert _run(root, "alpha-hook.sh") == (7, "work\n")


def test_a_test_run_is_not_a_firing(tmp_path):
    root = _sandbox(tmp_path)
    _fake(root, "Stop", "alpha-hook")
    _run(root, "alpha-hook.sh", env=_env(root, PYTEST_CURRENT_TEST="test_x.py::test_y (call)"))
    assert _ledger(root) == {}
    _run(root, "alpha-hook.sh")  # the control: the same script without the variable counts
    assert _ledger(root) == {"Stop.1.alpha-hook": 1}


# --------------------------------------------------------------------------- the nine real scripts


@pytest.mark.parametrize("event,script,arg", HOOKS, ids=IDS)
def test_each_session_level_hook_script_counts_its_firing_and_the_reader_reads_the_name_back(tmp_path, event, script, arg):
    root = _sandbox(tmp_path, script, name=script[:-3])  # its own folder: a detached tail can still write in the last one's
    for _ in range(2):
        _run(root, script, *([arg] if arg else []))
    stem = script[:-3]
    assert _ledger(root) == {"%s.1.%s" % (event, stem): 2}
    read = hdl.read_launches(str(root))
    assert (read["files"], read["unparsed"]) == (0, 0)
    assert read["session_hooks"]["by_hook"]["%s/%s" % (event, stem)]["calls"] == 2


def test_a_bare_parked_body_gate_call_is_a_dispatcher_child_and_counts_nothing(tmp_path):
    root = _sandbox(tmp_path, "parked-body-gate.sh")
    _run(root, "parked-body-gate.sh")  # no argument: the PreToolUse child, counted by the dispatcher's ledger
    _run(root, "parked-body-gate.sh", "check")
    assert _ledger(root) == {}
    _run(root, "parked-body-gate.sh", "stamp")  # the UserPromptSubmit firing
    assert _ledger(root) == {"UserPromptSubmit.1.parked-body-gate": 1}


def test_the_orchestrators_detached_tail_is_the_same_file_started_again_and_counts_nothing(tmp_path):
    root = _sandbox(tmp_path, "sessionstart-orchestrator.sh")
    _run(root, "sessionstart-orchestrator.sh", "--maintenance")
    assert _ledger(root) == {}
    _run(root, "sessionstart-orchestrator.sh")  # the hook itself: counted once, and the tail it starts at its end is not a second firing
    assert _ledger(root) == {"SessionStart.1.sessionstart-orchestrator": 1}


def test_mutation_proof_a_script_without_its_line_leaves_the_ledger_empty(tmp_path):
    root = _sandbox(tmp_path, "stop-failure-hook.sh", drop_line=True)
    assert b"hook_launch_count" not in (root / "core" / "scripts" / "stop-failure-hook.sh").read_bytes()
    _run(root, "stop-failure-hook.sh")
    assert _ledger(root) == {}  # the test above, run on the whole script, finds its byte


# --------------------------------------------------------------------------- the drift guards


@pytest.mark.parametrize("event,script,arg", HOOKS, ids=IDS)
def test_the_count_is_the_first_executable_line_after_the_fire_sentinel_and_names_its_own_event_and_script(event, script, arg):
    lines = (SCRIPTS / script).read_text(encoding="utf-8").splitlines()
    at = [i for i, l in enumerate(lines) if "hook_launch_count " in l and not l.lstrip().startswith("#")]
    assert len(at) == 1, "%s must call hook_launch_count exactly once, on a line of its own" % script
    code_before = [l for l in lines[:at[0]] if l.strip() and not l.lstrip().startswith("#")]
    assert all(l.startswith("{ _HF_DIR=") for l in code_before), "%s: something that can fail comes before the count: %r" % (script, code_before)
    named = CALL.search(lines[at[0]])
    assert (named.group(1), named.group(2)) == (event, script[:-3])
    guard = GUARDS.get(script)
    assert lines[at[0]].startswith("{ %s && source " % guard if guard else "{ source "), "only the two scripts in GUARDS count a part of their calls"


def test_the_nine_are_the_hooks_on_the_non_tool_events():
    assert sorted(h[1] for h in HOOKS) == sorted(NINE)


def test_the_reader_names_exactly_the_events_of_the_hooks_the_release_needs():
    assert set(hdl.HOOK_EVENTS) == set(REQUIRED)


def test_the_hooks_on_the_non_tool_events_of_settings_json_are_the_ones_counted():
    settings = hook_registry.effective_settings(json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8")))
    on_settings = {event: [h for block in blocks for h in block.get("hooks", [])] for event, blocks in settings["hooks"].items()
                   if event not in ("PreToolUse", "PostToolUse")}
    assert _hooks_of(on_settings) == set(HOOKS)


def test_no_other_script_counts_itself():
    holders = sorted(p.name for p in SCRIPTS.glob("*.sh") if p.name != HELPER.name
                     and "hook_launch_count " in p.read_text(encoding="utf-8", errors="replace"))
    assert holders == sorted(h[1] for h in HOOKS)
