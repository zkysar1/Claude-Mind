"""What a close says after a recurring goal's own close has landed.

A recurring goal reads pending again after its close. When the retrieval gate then refused
state-update, the recovery text read that pending as "verify has NOT marked it completed" and
sent the closer back to verify, which refuses a repeat; recurring-close.sh called that refusal
a failed phase and asked for it again. The real functions run here and the real
goal-store-resolve.py; only the store read is faked.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_completed_elsewhere import (  # noqa: E402
    COMPLETER, COMPLETER_ENV, G369, _g369, _scripts)
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_recurring_close_failure_imperative import RUN_PHASE_BLOCK  # noqa: E402

ITERATION_CLOSE = (Path(__file__).resolve().parents[1] / "iteration-close.sh").read_text(encoding="utf-8")
GATE = "The Phase 4.26 retrieval gate"
VERIFY_AGAIN = "--phase verify --goal"


def _recurring(**over):
    """A recurring goal's row just after this session closed it."""
    now = datetime.now().replace(microsecond=0)
    row = _g369(status="pending", recurring=True, interval_hours=2, outcome_class="deep",
                completed_by_sid=COMPLETER, lastAchievedAt=(now - timedelta(minutes=2)).isoformat())
    row.pop("completed_at")
    row.update(over)
    return row


def _not_closed(**over):
    """The same goal claimed for a new occurrence: its last close is an earlier one."""
    now = datetime.now().replace(microsecond=0)
    return _recurring(status="in-progress", claimed_by="alpha", claimed_by_sid=COMPLETER,
                      claimed_at=(now - timedelta(minutes=5)).isoformat(),
                      lastAchievedAt=(now - timedelta(hours=9)).isoformat(), **over)


def _plain(**over):
    row = _g369(status="pending", **over)
    for key in ("completed_at", "completed_by", "completed_by_sid"):
        row.pop(key)
    return row


def _own_close_function():
    return _extract("_own_close_landed") if "_own_close_landed() {" in ITERATION_CLOSE else ""


def _recovery(tmp_path, row, phase, gate=""):
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{_scripts(tmp_path, [row]).as_posix()}"
GOAL_ID="{G369}"; GOAL_STATUS=""; SOURCE="world"; OUTCOME="deep"; MIND_SID="{COMPLETER_ENV}"
_CURRENT_PHASE="{phase}"; _GATE_REFUSED="{gate}"
_probe_goal_status() {{ printf '%s' "{row['status']}"; }}
_quality_flag_suffix() {{ printf '%s' " --findings-count 1"; }}
{_extract("_winpath")}
{_own_close_function()}
{_extract("_print_recovery_instructions")}
_print_recovery_instructions 1
"""
    p = run_bash_text(harness, capture_output=True, text=True, timeout=120)
    assert "RECOVERY" in p.stderr, p.stdout + p.stderr
    return p.stderr


def test_a_recurring_goal_just_closed_names_the_gate_and_never_verify(tmp_path):
    out = _recovery(tmp_path, _recurring(), "state-update", GATE)
    assert f"{G369} is closed" in out and "Do NOT run verify again" in out
    assert f"{GATE} refused state-update" in out
    assert f"utilization-feedback.sh --goal {G369} --helpful" in out and "--no-retrieval-applicable" in out
    assert f"--phase state-update --goal {G369} --source world --outcome deep --findings-count 1" in out
    assert VERIFY_AGAIN not in out and "verify has NOT" not in out


@pytest.mark.parametrize("phase", ["state-update", "learning-gate"])
def test_another_failure_after_the_close_retries_that_phase_only(tmp_path, phase):
    out = _recovery(tmp_path, _recurring(), phase)
    assert "stopped on the failure printed above" in out and f"--phase {phase} --goal {G369}" in out
    assert VERIFY_AGAIN not in out and "retrieval gate" not in out


@pytest.mark.parametrize("phase", ["state-update", "learning-gate"])
@pytest.mark.parametrize("row", [_not_closed, _plain], ids=["recurring-not-closed", "plain-pending"])
def test_a_goal_that_is_not_closed_is_still_sent_to_verify(tmp_path, phase, row):
    out = _recovery(tmp_path, row(), phase)
    assert "is still status=" in out and VERIFY_AGAIN in out
    assert "Do NOT run verify again" not in out


def test_the_gate_refusal_is_named_where_it_happens():
    site = ITERATION_CLOSE.index('phase-4-26-gate.sh" "${gate_args[@]}"; then')
    assert f'_GATE_REFUSED="{GATE}"' in ITERATION_CLOSE[site:site + 200]


RECURRING_CLOSE = (Path(__file__).resolve().parents[1] / "recurring-close.sh").read_text(encoding="utf-8")


def _between(first, last):
    start = RECURRING_CLOSE.index(first)
    return RECURRING_CLOSE[start:RECURRING_CLOSE.index(last, start) + len(last)]


def _run_verify_phase(tmp_path, row, rc):
    """The real text from the landed-close question to the end of verify, then the real
    guards of the spark and counter writers. Everything that writes is a stand-in."""
    scripts = _scripts(tmp_path, [row])
    (scripts / "iteration-close.sh").write_text(f"#!/usr/bin/env bash\nexit {rc}\n", encoding="utf-8")
    (scripts / "recurring-loop-state-mutate.sh").write_text(
        "#!/usr/bin/env bash\necho STREAKS-MOVED >&2\necho deep\n", encoding="utf-8")
    decide = (_between("_own_close_landed() {", 'tr -d '+"'[:space:]')"+'"')
              if "_own_close_landed() {" in RECURRING_CLOSE else "")
    p = run_bash_text(f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"; GOAL_ID="{G369}"; SOURCE="world"; MIND_SID="{COMPLETER_ENV}"
OUTCOME="routine"; ORIGINAL_OUTCOME="routine"
{decide}
{_between("write_phase6_sentinel() {", "local _exp")}
    echo SPARK-ARMED
}}
write_phase6_sentinel
{RUN_PHASE_BLOCK}
run_phase verify --phase verify --goal {G369}
{_between("finalize_counters() {", "COUNTERS_FINALIZED=1")}
    echo COUNTERS-MOVED
}}
COUNTERS_OWED=1
finalize_counters
echo "RC=$MAX_RC FAILED=[$FAILED_PHASES] RES=[$PHASE_RESULTS] CMD=[$FAILED_RETRY_CMDS]"
""", capture_output=True, text=True, timeout=120)
    return p.stdout + p.stderr


def test_a_repeat_of_a_landed_close_is_no_failure_and_moves_no_counter(tmp_path):
    out = _run_verify_phase(tmp_path, _recurring(), 3)
    assert "RC=0 FAILED=[] RES=[verify=already-closed ] CMD=[]" in out, out
    assert f"{G369}: already closed, nothing was written" in out
    assert not [w for w in ("STREAKS-MOVED", "SPARK-ARMED", "COUNTERS-MOVED") if w in out]


def test_a_first_close_moves_the_counters(tmp_path):
    out = _run_verify_phase(tmp_path, _not_closed(), 0)
    assert "RC=0 FAILED=[] RES=[verify=ok ] CMD=[]" in out, out
    assert all(w in out for w in ("STREAKS-MOVED", "SPARK-ARMED", "COUNTERS-MOVED"))
    assert "already closed" not in out


@pytest.mark.parametrize("row,rc", [(_not_closed, 3), (_recurring, 1)], ids=["rc3-not-closed", "rc1"])
def test_recurring_close_still_reports_every_other_verify_failure(tmp_path, row, rc):
    out = _run_verify_phase(tmp_path, row(), rc)
    assert f"RC={rc} FAILED=[verify ] RES=[verify=fail({rc}) ]" in out
