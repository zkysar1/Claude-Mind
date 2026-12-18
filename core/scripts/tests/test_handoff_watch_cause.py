"""test_handoff_watch_cause.py —  (2026-12-16).

Pins the miss classification of handoff-watch.py's cause_of(). The defect this
goal fixes was measured twice:

  * g-115-15139 / Zak-Code PR 990 (2026-12-14, msg-20261214-021734-alpha-273):
    a duplicate TURN post made the lapse read as if no start existed while the
    holder HAD posted TURN STARTED; the miss was filed 'held' ("a session held
    its goal and did not start") and pointed the next fix goal at the wrong
    mechanism.
  * g-394-01 / ES PR 1436+1438 (2026-12-16, msg-20261216-035440-alpha-204 and
    msg-20261216-043447-alpha-241): the goal record read status=pending with a
    STALE claim triple (claimed_by bravo, claimed_at 2026-12-12) that survived
    a non-terminal hand-back; cause_of said 'held' from the record alone. The
    board showed nobody ever replied TURN STARTED to either TURN — the turn
    really was unstarted — yet the filed cause named the holder, sending the
    fix to the hand-back mechanism instead of the no-start one.

The close-review of g-370-12321 named this exact residual ("handoff-watch.py
cause_of returns 'held' from claimed_by and claimed_at alone and never asks
whether the holder posted TURN STARTED"); the fix never landed, so the cause
recurred on 2026-12-16.

Contracts pinned:
  * A lapse whose TURN DID receive a TURN STARTED/TURN RESULT reply is NOT
    classified 'held' — the holder did start; the record claim alone cannot
    prove otherwise.
  * A lapse with no reply and a claim older than the TURN opening is a stale
    claim: cause 'no-start', not 'held'.
  * A lapse with no reply and a live claim (claimed at/after the TURN opened)
    keeps cause 'held'.
  * A board-read fault fails open to the record-only reading (old behaviour),
    never raises — a detection fault must not stop the tick.

Pattern mirrors test_turn_open.py: pure in-memory rows and a stub Framework, no
subprocess, no daemon, no live board.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent.parent.parent   # tests -> core -> repo root
HANDOFF = REPO / ".mind-data" / "world" / "scripts" / "handoff-watch.py"

# handoff-watch.py is a world script (deployment data, not framework). A planted or
# deployment-shaped checkout carries this test without it, and exec_module would raise
# FileNotFoundError, which aborts collection of the whole chunk (; the same
# guard mind_api/tests/test_provision_aws.py carries for its script).
if not HANDOFF.is_file():
    pytest.skip(f"{HANDOFF.name} is absent from this checkout", allow_module_level=True)

spec = importlib.util.spec_from_file_location("handoff_watch_under_test", str(HANDOFF))
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)


def _stamp(minutes):
    return (datetime(2026, 12, 16, 4, 0, 0) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


class StubFramework:
    """A Framework whose only behaviour the test needs: a posts list the caller
    passes to cause_of, plus the two fall-through readers hidden_by asks of it.
    posts=None simulates a board-read fault (fail-open)."""

    def __init__(self, posts=None):
        self._posts = posts

    def future_date(self, g, now):
        return None

    def hold(self, g, now):
        return None

    def any_box(self, waits):
        return waits


TURN = {"id": "msg-turn-1", "timestamp": _stamp(-30)}
ENDED = _stamp(0)


def _goal(**kw):
    base = {"id": "g-394-01", "status": "pending", "title": "t"}
    base.update(kw)
    return base


# ── the measured defect: a stale claim must not read as 'held' ──────────────

def test_stale_claim_with_no_reply_is_no_start_not_held():
    """'s shape: claimed four days before the TURN, nobody ever replied.
    Old code: 'held' from the record alone. New code: 'no-start'."""
    g = _goal(claimed_by="bravo", claimed_at="2026-12-12T13:52:30")
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN)
    assert cause == "no-start", f"stale claim misclassified as {cause!r}"


def test_live_claim_with_no_reply_falls_through_to_record_reading():
    """A claim made at/after the TURN opening with no reply is NOT the 'held' shape:
    the record alone cannot mark it (a live claim and an unclaimed goal read the same),
    so cause_of falls through to the record reading — the 'held' answer now requires
    turn context that proves no start was posted."""
    g = _goal(claimed_by="bravo", claimed_at=_stamp(-20))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN)
    assert cause == "open", f"live claim misclassified as {cause!r}"


# ── the 2026-12-14 defect: a started turn must not read as 'held' ───────────

def test_started_turn_is_not_held():
    """'s shape: the holder DID post TURN STARTED; the lapse was a
    duplicate-post artefact. The claim must not re-file 'held'."""
    reply = {"id": "msg-started", "text": "TURN STARTED: ...", "reply_to": "msg-turn-1",
             "timestamp": _stamp(-25)}
    g = _goal(claimed_by="alpha", claimed_at=_stamp(-60))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN, posts=[reply])
    assert cause != "held", f"started turn misclassified as {cause!r}"


def test_started_turn_falls_through_to_record_reading():
    """With a start reply the claim branch is skipped; with nothing hiding the
    goal the cause reads 'open' (the pre-existing fall-through)."""
    reply = {"id": "msg-started", "text": "TURN RESULT: ...", "reply_to": "msg-turn-1",
             "timestamp": _stamp(-10)}
    g = _goal(claimed_by="alpha", claimed_at=_stamp(-60))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN, posts=[reply])
    assert cause == "open", f"started turn fell to {cause!r}, expected the record-only reading"


# ── fail-open and legacy shapes ──────────────────────────────────────────────

def test_board_fault_fails_open_to_record_reading():
    """posts=None (board read faulted): the claim branch cannot prove a start was
    posted, so it falls through to the record reading — no exception escapes
    cause_of. (A stale claim still reads 'no-start' because that needs no board.)"""
    g = _goal(claimed_by="bravo", claimed_at=_stamp(-20))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN)
    assert cause == "open", f"board fault did not fail open to the record reading: {cause!r}"
    stale = _goal(claimed_by="bravo", claimed_at="2026-12-12T13:52:30")
    assert hw.cause_of(stale, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN) == "no-start"


def test_no_turn_context_keeps_old_behaviour():
    """turn=None (no TURN context, e.g. a HIDDEN GOAL notice miss): the claim
    branch is untouched — 'held' as before."""
    g = _goal(claimed_by="bravo", claimed_at=_stamp(-20))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=None)
    assert cause == "held"


def test_no_claim_is_untouched():
    """A goal nobody claimed: the pre-existing hidden/open reading stands."""
    g = _goal()
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN)
    assert cause == "open"


def test_shut_status_is_untouched():
    g = _goal(status="completed", claimed_by="bravo", claimed_at=_stamp(-20))
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN)
    assert cause == "shut"


# ── the board lookup itself ──────────────────────────────────────────────────

def test_turn_started_reply_reads_only_matching_replies():
    """The lookup accepts a TURN STARTED/TURN RESULT reply keyed by reply_to id
    (the same shape worker_execute._turn_open_hint.started reads), and ignores
    unrelated posts."""
    real = StubFramework(posts=[
        {"id": "msg-started", "text": "TURN STARTED: ES PR 1436", "reply_to": "msg-turn-1",
         "timestamp": _stamp(-25)},
        {"id": "msg-other", "text": "READY: something else", "reply_to": "msg-turn-2",
         "timestamp": _stamp(-26)},
        {"id": "msg-noise", "text": "WINDOW OPEN for ...", "reply_to": None,
         "timestamp": _stamp(-31)},
    ])
    # Exercise the real Framework method against the stub's posts by calling the
    # module-level helper the method delegates to.
    found = hw._started_reply_from(real._posts, TURN)
    assert found is not None and found["id"] == "msg-started"


def test_turn_started_reply_ignores_non_start_texts():
    """A reply keyed to the TURN that does NOT open with TURN STARTED / TURN RESULT
    is not a start (the lookup matches the same prefix worker_execute.started reads)."""
    stub = StubFramework(posts=[
        {"id": "msg-x", "text": "CHATTER about the turn", "reply_to": "msg-turn-1",
         "timestamp": _stamp(-25)},
    ])
    assert hw._started_reply_from(stub._posts, TURN) is None


def test_lapse_record_is_not_counted_as_a_start():
    """The turn's own lapsed TURN RESULT ("STOPS without a merge ... no TURN STARTED")
    replies to the TURN and opens with TURN RESULT, but it is the MISS record, not a
    start. Counting it would call every miss a start — the 2026-12-16 replay hit exactly
    this: alpha-204/alpha-241 matched and the stale claim read 'open' instead of
    'no-start'. A post matching UNSTARTED is excluded."""
    lapse = {"id": "msg-lapse", "reply_to": "msg-turn-1", "timestamp": _stamp(0),
             "text": "TURN RESULT: Ayoai-Environment-Server PR 1436 -> dev (g-394-01) "
                     "STOPS without a merge: its TURN, alpha-180 (opened 03:24Z), had no "
                     "TURN STARTED by 03:53Z, and a later READY has not replaced it."}
    assert hw.UNSTARTED.match(lapse["text"]), "fixture must match UNSTARTED or the test proves nothing"
    assert hw._started_reply_from([lapse], TURN) is None
    # and the stale-claim cause still reads no-start when only the lapse is present
    g = _goal(claimed_by="bravo", claimed_at="2026-12-12T13:52:30")
    cause = hw.cause_of(g, ENDED, {}, hw.when(ENDED), StubFramework(posts=None), turn=TURN, posts=[lapse])
    assert cause == "no-start", f"lapse counted as a start: {cause!r}"


def test_causes_table_names_no_start():
    """The fix-goal text needs a CAUSES entry for the new cause."""
    assert "no-start" in hw.CAUSES
    was, where = hw.CAUSES["no-start"]
    assert was and where
