""" -- a command the shell cannot launch is not a measured unmet gate.

`bash world/scripts/<x>.py` used to hand a Python file to bash, which exited rc=2 with empty stdout
and read as "could not extract integer": a launch failure indistinguishable from a measured absence.
Now a `bash <file>.py` target runs under the framework interpreter, and rc 126/127 (the shell could not
START the command) carries launch_failed=True and a reason naming the rc and the first stderr line. A genuine
below-min reading is pinned beside them, so a measured unmet gate never reads as a launch failure.
"""
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import predicate as P  # noqa: E402


@pytest.fixture()
def world(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    monkeypatch.setattr(P, "WORLD_DIR", str(tmp_path))
    return tmp_path


def _write(world, name, body):
    (world / "scripts" / name).write_text(body)


def _metric(command, **kw):
    return P.evaluate({"type": "metric_threshold", "id": "m1", "command": command, "min": 1, **kw})


def test_a_py_target_runs_under_the_framework_interpreter_and_yields_its_integer(world):
    _write(world, "count.py", "import sys\nprint(7 if '--flag' in sys.argv else 0)\n")
    r = _metric("bash world/scripts/count.py --flag")
    assert (r.passed, r.observed_value, r.evaluable, r.reason) == (True, 7, True, "ok")


def test_a_py_target_that_measures_below_min_is_a_measured_unmet_reading(world):
    _write(world, "count.py", "print(0)\n")
    r = _metric("bash world/scripts/count.py")
    assert (r.passed, r.observed_value, r.evaluable, r.launch_failed) == (False, 0, True, False)
    assert "launch" not in r.reason


def test_the_rest_of_the_line_still_reaches_the_shell(world):
    _write(world, "count.py", "print(41)\n")
    r = _metric("bash world/scripts/count.py | tr 41 42")
    assert r.observed_value == 42


def test_rc_127_is_a_launch_failure_and_names_the_rc_and_stderr(world):
    r = _metric("bash world/scripts/missing.sh")
    assert r.passed is False and r.launch_failed is True and r.evaluable is True
    assert r.observed_value == 127
    assert r.reason.startswith("command could not launch: exited rc=127: ")
    assert "missing.sh" in r.reason


def test_rc_127_under_extract_exit_code_is_not_read_as_the_value_127(world):
    r = _metric("bash world/scripts/missing.sh", extract="exit_code", min=None, max=200)
    assert r.passed is False and r.launch_failed is True


def test_command_succeeds_rc_127_is_a_launch_failure_not_exit_127(world):
    r = P.evaluate({"type": "command_succeeds", "id": "c1", "command": "bash world/scripts/missing.sh"})
    assert r.passed is False and r.launch_failed is True
    assert r.reason.startswith("command could not launch: exited rc=127: ")


def test_command_succeeds_rc_1_stays_a_measured_failure(world):
    _write(world, "no.sh", "echo nope; exit 1\n")
    r = P.evaluate({"type": "command_succeeds", "id": "c2", "command": "bash world/scripts/no.sh"})
    assert (r.passed, r.evaluable, r.observed_value, r.launch_failed) == (False, True, 1, False)
    assert r.reason.startswith("exit 1")


def test_command_succeeds_py_target_runs(world):
    _write(world, "ok.py", "raise SystemExit(0)\n")
    r = P.evaluate({"type": "command_succeeds", "id": "c3", "command": "bash world/scripts/ok.py"})
    assert (r.passed, r.reason) == (True, "ok")


def test_an_unparseable_command_is_a_launch_failure_not_an_exit_2(world):
    # : an unterminated quote exited rc=2 and read as an ordinary measured
    # failure ("exit 2", evaluable=True) — a gate that could never open looked like a
    # world verdict. bash -n on the text now reports it as a parse failure: launch_failed
    # True, evaluable True (the flag, not the PERMANENT class), reason names the syntax error.
    r = P.evaluate({"type": "command_succeeds", "id": "c-unterm",
                    "command": 'bash world/scripts/probe.sh --after "2026-12-13T18:00:00'})
    assert r.passed is False and r.launch_failed is True and r.evaluable is True
    assert r.observed_value == 2
    assert r.reason.startswith("command cannot be parsed (bash -n): ")
    assert "unexpected EOF" in r.reason


def test_a_crash_with_no_integer_names_the_rc_and_stderr_but_stays_evaluable(world):
    _write(world, "crash.sh", "echo boom >&2\nexit 3\n")
    r = _metric("bash world/scripts/crash.sh")
    assert r.passed is False and r.evaluable is True and r.observed_value is None
    assert r.reason.startswith("command exited rc=3 and printed no integer via 'stdout_int': boom")


def test_a_clean_run_with_no_integer_keeps_the_old_reason(world):
    _write(world, "quiet.sh", "exit 0\n")
    r = _metric("bash world/scripts/quiet.sh")
    assert r.reason == "could not extract integer via 'stdout_int' from stdout"


def test_non_py_commands_are_not_rewritten():
    shaped = 'source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/x.sh"'
    assert P._resolve_run_command(shaped) == shaped
    assert P._resolve_run_command("bash core/scripts/x.sh --a") == "bash core/scripts/x.sh --a"
    assert P._resolve_run_command("bash core/scripts/predicate.py --a").endswith(" core/scripts/predicate.py --a")
    assert not P._resolve_run_command("bash core/scripts/predicate.py --a").startswith("bash ")
    # a .py target that does not exist stays with bash, which reports it as rc 127 (a launch failure)
    assert P._resolve_run_command("bash core/scripts/x.py --a") == "bash core/scripts/x.py --a"

def test_command_succeeds_missing_py_target_is_a_launch_failure(world):
    # Under the interpreter a missing script exited 2 ("can't open file"): an ordinary closed gate,
    # cached as a HOLD. bash reports it as rc 127, a launch failure (fresh-eyes review, 2026-12-06).
    r = P.evaluate({"type": "command_succeeds", "id": "c5", "command": "bash world/scripts/missing-gate.py --flag"})
    assert r.passed is False and r.launch_failed is True
    assert r.observed_value == 127
    assert "missing-gate.py" in r.reason


def test_a_missing_py_target_is_left_to_bash_and_a_present_one_is_not(world):
    _write(world, "here.py", "print(1)\n")
    assert P._resolve_run_command("bash world/scripts/missing-gate.py").startswith("bash ")
    assert not P._resolve_run_command("bash world/scripts/here.py").startswith("bash ")

