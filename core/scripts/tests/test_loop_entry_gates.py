"""Tests for loop-entry-gates.py: runners are injected, no session state is read or written."""
import importlib.util
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "loop-entry-gates.py"
spec = importlib.util.spec_from_file_location("loop_entry_gates", SCRIPT)
leg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leg)


def runner(state="RUNNING", rid=(0, ""), stop=1, pin=(1, ""), calls=None):
    calls = [] if calls is None else calls

    def run(script, *args):
        calls.append(script)
        if script == "session-state-get.sh":
            return subprocess.CompletedProcess([], 0, state + "\n", "")
        if script == "runner-identity-check.sh":
            return subprocess.CompletedProcess([], rid[0], "", rid[1])
        if script == "session-signal-exists.sh":
            assert args == ("stop-requested",)
            return subprocess.CompletedProcess([], stop, "", "")
        if script == "interrupt-task.sh":
            assert args == ("check",)
            return subprocess.CompletedProcess([], pin[0], pin[1], "")
        raise AssertionError(script)
    return run


def test_all_clear_runs_four_gates_in_order():
    calls = []
    rec, say = leg.gates(run=runner(calls=calls))
    assert rec["verdict"] == "continue" and say == []
    assert calls == ["session-state-get.sh", "runner-identity-check.sh",
                     "session-signal-exists.sh", "interrupt-task.sh"]


def test_not_running_stops_first_and_cites_recovery_notice(tmp_path):
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "recovery-notice").write_text("recovery-gate demoted at 03:10\n")
    calls = []
    rec, say = leg.gates(run=runner(state="IDLE", calls=calls), agent_dir=tmp_path)
    assert calls == ["session-state-get.sh"]
    assert rec == {"verdict": "not_running", "state": "IDLE",
                   "recovery_notice": "recovery-gate demoted at 03:10"}
    assert "agent-state=IDLE" in say[0] and "recovery-gate demoted" in say[0]
    rec, _ = leg.gates(run=runner(state="IDLE"), agent_dir=tmp_path / "none")
    assert "recovery_notice" not in rec


def test_not_runner_passes_diagnostic_and_stops():
    calls = []
    rec, say = leg.gates(run=runner(rid=(1, "runner is sid-abc; you are sid-def"), calls=calls))
    assert rec["verdict"] == "not_runner" and say == ["runner is sid-abc; you are sid-def"]
    assert "session-signal-exists.sh" not in calls


def test_stop_wins_over_pin():
    calls = []
    rec, _ = leg.gates(run=runner(stop=0, pin=(0, "PIN"), calls=calls))
    assert rec["verdict"] == "graceful_stop" and "interrupt-task.sh" not in calls


def test_pinned_prints_pin_text():
    rec, say = leg.gates(run=runner(pin=(0, "PINNED: answer the user")))
    assert rec["verdict"] == "pinned" and say == ["PINNED: answer the user"]


def test_ambiguous_runner_and_failed_pin_check_fail_open():
    rec, _ = leg.gates(run=runner(rid=(0, "ambiguous: runner sid unknown"), pin=(1, "read error")))
    assert rec["verdict"] == "continue" and "ambiguous" in rec["runner_note"]


def test_codes_and_args():
    assert leg.CODES == {"continue": 0, "not_running": 10, "not_runner": 11,
                         "graceful_stop": 12, "pinned": 13}
    assert leg.main(["--x"]) == 2
