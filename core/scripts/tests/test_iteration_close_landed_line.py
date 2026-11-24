"""Pins the worker's CLOSE LANDED line in iteration-close.sh do_verify ().

A worker Body that closed a recurring, routine, blocked or skipped unit got no next step
from do_verify, and a recurring close prints its record back as status=pending: the
store keeps a recurring goal pending and advances lastAchievedAt instead. Measured
2026-11-21..23 on nine worker Bodies: 3 of the 5 landed recurring closes were followed by
14 to 56 calls of re-closing and reading the close gates' source before the next select;
the 3 landed deep closes, which already printed a next step, had none.

HOW THESE TESTS RUN THE REAL CODE. The block is cut out of iteration-close.sh at test time
(between its two marker comments) and run by bash with its inputs in the environment, so a
test reads the script's own text, never a copy of it. The ordering test reads do_verify.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_post_status_stamps_are_non_fatal import CLOSE_SH, STATUS_WRITE, _do_verify_body  # noqa: E402

START = "# ── Phase-6 spark imperative for NON-recurring deep closes"
END = "# ── End Phase-6 spark imperative"
LANDED = "[iteration-close] CLOSE LANDED (worker Body):"
DEEP_NEXT = "[iteration-close] NEXT (worker Body):"
COMPLETE_BY = 'aspirations-complete-by.sh" --source "$SOURCE" "$GOAL_ID"'


def _block() -> str:
    src = CLOSE_SH.read_text(encoding="utf-8")
    start = src.index(START)
    return src[start:src.index(END, start)]


def _run(status: str, outcome: str, recurring: str = "false", drain: str = "",
         role: str = "worker", owner: str = "") -> list:
    """The [iteration-close] lines the block prints for one close."""
    harness = ('set -euo pipefail\n'
               'GOAL_ID="g-999-01"; GOAL_STATUS="$T_STATUS"; OUTCOME="$T_OUTCOME"\n'
               'IS_RECURRING="$T_REC"; DRAIN="$T_DRAIN"\n'
               + _block() + '\necho "BLOCK-END"\n')
    env = {k: v for k, v in os.environ.items() if k not in ("BODY_ROLE", "RECURRING_TALLY_OWNER")}
    env.update(T_STATUS=status, T_OUTCOME=outcome, T_REC=recurring, T_DRAIN=drain)
    if role:
        env["BODY_ROLE"] = role
    if owner:
        env["RECURRING_TALLY_OWNER"] = owner
    r = run_bash_text(harness, capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0 and r.stdout.rstrip().endswith("BLOCK-END"), (r.returncode, r.stdout, r.stderr)
    return [ln for ln in r.stdout.splitlines() if ln.startswith("[iteration-close]")]


@pytest.mark.parametrize("outcome", ["routine", "deep"])
def test_a_landed_recurring_worker_close_says_it_landed_and_why_it_reads_pending(outcome):
    (line,) = _run("completed", outcome, recurring="true")
    assert line.startswith(LANDED), line
    for promised in ("g-999-01", "pending", "not a failed close", "do not re-run it",
                     "Phase 4b (hand-off row) then Phase 5"):
        assert promised in line, promised


def test_a_landed_routine_one_off_worker_close_names_its_next_step():
    (line,) = _run("completed", "routine")
    assert line.startswith(LANDED) and "g-999-01 status=completed" in line, line
    assert "Phase 4b (hand-off row) then Phase 5" in line and "pending" not in line, line


@pytest.mark.parametrize("status,outcome", [("blocked", "deep"), ("skipped", "routine"), ("skipped", "deep")])
def test_a_blocked_or_skipped_worker_close_writes_no_hand_off_row(status, outcome):
    (line,) = _run(status, outcome)
    assert line.startswith(LANDED) and f"g-999-01 status={status}" in line, line
    assert "No hand-off row" in line and line.endswith("Continue to worker-loop Phase 5."), line


def test_a_landed_deep_one_off_worker_close_keeps_its_one_line():
    """The case that already had a next step: unchanged, and still exactly one line."""
    (line,) = _run("completed", "deep")
    assert line.startswith(DEEP_NEXT), line


@pytest.mark.parametrize("kw", [
    dict(role=""),                          # the reducer: its own imperatives, unchanged
    dict(drain="true"),                     # a drained close is another session's unit
    dict(owner="recurring-close"),          # recurring-close.sh prints its own worker terminal
], ids=["reducer", "drained", "inside-recurring-close"])
@pytest.mark.parametrize("status,outcome,recurring", [
    ("completed", "routine", "true"), ("completed", "routine", "false"), ("blocked", "deep", "false"),
], ids=["recurring", "routine", "blocked"])
def test_no_landed_line_off_the_worker_close_path(kw, status, outcome, recurring):
    lines = _run(status, outcome, recurring=recurring, **kw)
    assert not [ln for ln in lines if ln.startswith(LANDED)], lines


def test_the_landed_line_is_printed_only_after_the_close_was_written():
    """A line that said LANDED before the write could land would be a false verdict."""
    lines = _do_verify_body().splitlines()
    code = [i for i, ln in enumerate(lines) if not ln.strip().startswith("#")]
    landed = [i for i in code if "CLOSE LANDED (worker Body)" in lines[i]]
    status = [i for i in code if STATUS_WRITE in lines[i]]
    complete_by = [i for i in code if COMPLETE_BY in lines[i]]
    assert len(landed) == 3 and len(status) == 1 and len(complete_by) == 1, (landed, status, complete_by)
    assert min(landed) > max(status[0], complete_by[0])
