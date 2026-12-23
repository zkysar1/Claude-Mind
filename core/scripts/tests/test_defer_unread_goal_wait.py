"""test_defer_unread_goal_wait.py: a precondition_unmet defer that waits on a live goal in
words nothing reads is refused at write time (g-378-19518).

Pins core/scripts/gates/defer_unread_goal_wait.py. The gate reads with the two sweeps' own
functions, loaded by path from core/scripts/precondition-defer-recheck.py and
core/scripts/defer-recheck.py, so the readable forms below are exactly the ones defer-recheck
clears, and the covered form is exactly the one precondition-defer-recheck accepts. Every
allow case is a shape that shares the trigger (the prefix and a goal id) and must still pass.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from gates import defer_unread_goal_wait as gate  # noqa: E402
from gates.defer_unread_goal_wait import (  # noqa: E402
    GATE_ID, MESSAGE_PREFIX, NO_RECORD_SKIP, PREFIX_SKIP, evaluate)

GID = "g-1-1"
OTHER = "g-9-2"
UNREAD = "precondition_unmet: waits for g-9-2 to close; its run has to end first."
NOW = datetime(2026, 12, 21, 10, 0, 0)
LIVE = {"g-9-2": "pending", "g-9-3": "in-progress", "g-9-4": "completed"}


def _record(*preconditions, **fields):
    rec = {"id": GID, "status": "pending",
           "verification": {"outcomes": ["done"], "preconditions": list(preconditions)}}
    rec.update(fields)
    return rec


def _status(table=None):
    table = LIVE if table is None else table
    calls = []

    def look(gid):
        calls.append(gid)
        return table.get(gid)

    look.calls = calls
    return look


def _judge(text, record=None, look=None):
    return evaluate(GID, text, goal_record=_record() if record is None else record,
                    status_of=_status() if look is None else look, now=NOW)


# --- the refusal ---------------------------------------------------------------------------------

def test_a_wait_on_a_live_goal_in_unread_words_is_refused():
    look = _status()
    v = _judge(UNREAD, look=look)
    assert (v["refuse"], v["gate"], v["skip_reason"]) == (True, GATE_ID, None)
    assert (v["named"], v["waits"], v["exempt"]) == ([OTHER], [OTHER], {})
    assert look.calls == [OTHER]
    msg = v["message"]
    assert msg.startswith(MESSAGE_PREFIX + " REFUSED")
    for needle in (OTHER, GID, "goal-precondition-set.sh", "goal_completed_after", "blocked_by",
                   "depends on: <id>", "--force-defer"):
        assert needle in msg, needle


@pytest.mark.parametrize("status", ["pending", "in-progress", "blocked"])
def test_every_open_status_counts_as_live(status):
    assert _judge(UNREAD, look=_status({OTHER: status}))["refuse"] is True


def test_the_id_is_looked_up_lowercased_and_reported_as_written():
    look = _status()
    v = _judge("  precondition_unmet: waits for G-9-2 to close", look=look)
    assert v["refuse"] is True and v["waits"] == ["G-9-2"] and look.calls == ["g-9-2"]


def test_only_the_unread_live_id_is_refused_in_a_mixed_defer():
    text = ("precondition_unmet: depends on: g-9-2; also waits for g-9-3 and for g-9-4; "
            "g-9-5 is the parent that holds the notes.")
    v = _judge(text)
    assert v["refuse"] is True and v["waits"] == ["g-9-3"]
    assert v["exempt"] == {"g-9-2": "read by defer-recheck", "g-9-4": "terminal: completed",
                           "g-9-5": "not in a live store"}
    assert "g-9-3" in v["message"] and "g-9-2" not in v["message"]


def test_braces_and_percent_signs_in_the_text_leave_the_message_whole():
    v = _judge('precondition_unmet: waits for g-9-2 {"run": "%s"} {0} %(x)s')
    assert v["refuse"] is True and OTHER in v["message"] and GID in v["message"]


# --- the allow cases that share the trigger --------------------------------------------------------

def test_a_stored_goal_completed_after_covers_the_id():
    pc = {"id": "pc-wait-1", "type": "goal_completed_after", "goal_id": OTHER,
          "after_ref": "2026-12-21T09:00:00"}
    look = _status()
    v = _judge(UNREAD, record=_record(pc), look=look)
    assert (v["refuse"], v["named"], v["waits"]) == (False, [], [])
    assert look.calls == []


@pytest.mark.parametrize("pc", [{"id": "pc-untyped", "goal_id": OTHER},
                                "goal_completed_after " + OTHER])
def test_a_precondition_the_sweep_does_not_read_covers_nothing(pc):
    # precondition-defer-recheck keeps only dict entries that carry a "type"; an entry it drops
    # cannot release the defer, so it cannot cover the id either.
    assert _judge(UNREAD, record=_record(pc))["refuse"] is True


READABLE = [
    "precondition_unmet: depends on: g-9-2 (its run ends first)",
    "precondition_unmet: blocked on g-9-2 closing its run",
    "precondition_unmet: awaiting g-9-2",
    "precondition_unmet: holds until g-9-2 closes",
    "precondition_unmet: g-9-2 completes the run first",
    "precondition_unmet: gated on g-9-2 and g-9-3.",
]


@pytest.mark.parametrize("text", READABLE)
def test_a_wait_defer_recheck_reads_is_let_through(text):
    look = _status()
    v = _judge(text, look=look)
    assert v["refuse"] is False and v["waits"] == [] and v["named"]
    assert all(v["exempt"][g] == "read by defer-recheck" for g in v["named"])
    assert look.calls == []  # no store lookup when the sweep already reads every id


@pytest.mark.parametrize("status", ["completed", "skipped", "superseded", "expired", "decomposed"])
def test_a_wait_on_a_terminal_goal_is_let_through(status):
    v = _judge(UNREAD, look=_status({OTHER: status}))
    assert v["refuse"] is False and v["exempt"] == {OTHER: "terminal: " + status}


def test_an_id_no_live_store_holds_is_not_judged_here():
    v = _judge(UNREAD, look=_status({}))
    assert v["refuse"] is False and v["exempt"] == {OTHER: "not in a live store"}


def test_a_future_deferred_until_holds_the_goal_and_a_past_one_does_not():
    look = _status()
    v = _judge(UNREAD, record=_record(deferred_until="2026-12-22T00:00:00"), look=look)
    assert v["refuse"] is False and v["exempt"] == {OTHER: "a future deferred_until holds the goal"}
    assert look.calls == []
    assert _judge(UNREAD, record=_record(deferred_until="2026-12-20T00:00:00"))["refuse"] is True
    assert _judge(UNREAD, record=_record(deferred_until="not a date"))["refuse"] is True


@pytest.mark.parametrize("text", ["human_blocked: waits for g-9-2", "waits for g-9-2", "", None, 42])
def test_a_defer_without_the_prefix_is_not_judged(text):
    v = _judge(text)
    assert (v["refuse"], v["skip_reason"], v["named"]) == (False, PREFIX_SKIP, [])


def test_a_defer_naming_only_its_own_goal_is_not_a_wait():
    v = _judge("precondition_unmet: g-1-1 waits for its run window [g-1-1-progress-bravo-0101]")
    assert (v["refuse"], v["named"]) == (False, [])


def test_no_goal_record_is_not_judged():
    v = evaluate(GID, UNREAD, goal_record=None, status_of=_status(), now=NOW)
    assert (v["refuse"], v["skip_reason"]) == (False, NO_RECORD_SKIP)


# --- the date this write pairs (guard-4951, guard-7967) ------------------------------------------------

PAIRS = [
    "precondition_unmet: waits for g-9-2 to close; recheck after 2026-12-23T08:00:00.",
    "precondition_unmet: waits for g-9-2 to close; held until 2026-12-23.",
    "precondition_unmet: waits for g-9-2 to close; not before 2026-12-23T08:00:00",
]


@pytest.mark.parametrize("text", PAIRS)
def test_a_future_date_the_text_pairs_holds_the_goal(text):
    # The write pairs this date as deferred_until AFTER the gate has run, so judging the stored
    # record alone refused a correctly dated defer (measured live on 2026-12-21, 's shape).
    look = _status()
    v = _judge(text, look=look)
    assert v["refuse"] is False and v["waits"] == []
    assert v["exempt"] == {OTHER: "the defer's own date pairs a future deferred_until"}
    assert look.calls == []


def test_a_future_date_in_the_text_replaces_a_lapsed_stored_one():
    v = _judge(PAIRS[0], record=_record(deferred_until="2026-12-20T00:00:00"))
    assert v["refuse"] is False
    assert v["exempt"] == {OTHER: "the defer's own date pairs a future deferred_until"}


SKIPPED_DATES = [
    "precondition_unmet: waits for g-9-2 to close; net 2026-12-23T08:00:00",
    "precondition_unmet: waits for g-9-2 to close by 2026-12-23T08:00:00",
    "precondition_unmet: waits for g-9-2 to close; opened 2026-12-20T08:00:00",
]


@pytest.mark.parametrize("text", SKIPPED_DATES)
def test_a_date_the_reader_does_not_pair_leaves_the_refusal(text):
    # A net date, a due date and a past date never become deferred_until, so the defer clock is
    # still the only exit.
    v = _judge(text)
    assert v["refuse"] is True and v["waits"] == [OTHER]


def test_the_message_routes_a_recurring_goal_and_a_date_wait():
    # blocked_by and 'depends on' wait for a completed status a recurring goal never reaches.
    msg = _judge(UNREAD)["message"]
    for needle in ("A recurring goal never completes", "only (1) clears", "set deferred_until",
                   "'until', 'after' or 'not before'", "never 'by', 'due' or 'net'"):
        assert needle in msg, needle


# --- fail-open ---------------------------------------------------------------------------------------

def test_a_status_lookup_that_raises_fails_open():
    def boom(gid):
        raise RuntimeError("store unreadable")

    v = _judge(UNREAD, look=boom)
    assert (v["refuse"], v["waits"], v["message"]) == (False, [], None)
    assert "failed internally" in v["skip_reason"] and "RuntimeError" in v["skip_reason"]


def test_no_status_lookup_fails_open():
    v = evaluate(GID, UNREAD, goal_record=_record(), status_of=None, now=NOW)
    assert v["refuse"] is False and "failed internally" in v["skip_reason"]
    # The named reason, not the generic catch-all: both say "failed internally".
    assert "no goal status lookup supplied" in v["skip_reason"]


@pytest.mark.parametrize("loader", ["_dep_reader", "_uncovered_refs"])
def test_a_parser_that_cannot_load_fails_open(monkeypatch, loader):
    monkeypatch.setattr(gate, loader, lambda: None)
    v = _judge(UNREAD)
    assert v["refuse"] is False and "failed internally" in v["skip_reason"]
    assert "parsers failed internally to load" in v["skip_reason"]


# --- one reader, not a copy ----------------------------------------------------------------------------

def test_the_gate_reads_with_the_sweeps_own_functions():
    assert Path(gate._uncovered_refs().__code__.co_filename).name == "precondition-defer-recheck.py"
    assert Path(gate._dep_reader().__code__.co_filename).name == "defer-recheck.py"


def test_the_gate_pairs_dates_with_the_writers_own_function():
    from gates import defer_date
    assert gate.regate is defer_date.regate
