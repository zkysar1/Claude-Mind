"""Two-Body simulation for the unit-level claim ().

Verification item (b) of that goal requires a mechanism "by which a second Body
starting the same unit is refused or warned BEFORE it writes code, demonstrated
on a real two-Body sequence or a test that simulates one". This file is that
simulation, replayed from the measured incident: two alpha Bodies, one goal
(g-326-422), one unit (reflection_focal_points.j2), built concurrently — PR #32
landed while PR #33 was still building the same template, and #33 was closed as
a duplicate.

`decide()` and `live_claims()` are pure, so the whole sequence runs without a
board, a daemon, or a second box. The records fed in are the real board record
shape (id / author / session_id / timestamp / type / text / tags).

TWO INVARIANTS PULL IN OPPOSITE DIRECTIONS and both are pinned:
  * a second Body on the SAME unit must be REFUSED — that is the point;
  * a second Body on a DIFFERENT unit, the SAME Body re-entering, and any
    EXPIRED claim must all pass — an over-blocking gate would stall the very
    multi-unit goals it exists to protect, and the goal is 11 units wide.

Non-vacuity is proven explicitly (guard-2435: a control that cannot fail is not
a control): the refusal is shown to depend on the claim record actually being
present, not on some unconditional deny.

guard-1165: no module-level os.environ mutation and no sys.modules stubs.
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import unit_claim  # noqa: E402
from unit_claim import (  # noqa: E402
    DEFAULT_LEASE_HOURS,
    decide,
    live_claims,
    parse_marker,
)

# The incident, verbatim.
GOAL = "g-326-422"
UNIT = "reflection_focal_points.j2"
BODY_A = "d1aec55b-2316-426c-8ada-0fd2e80c00eb"
BODY_B = "cd5fd3b9-5b97-439a-9914-196c1c8f5c00"

NOW = datetime(2026, 8, 19, 4, 0, 0)
LEASE = DEFAULT_LEASE_HOURS


def rec(verb, goal, unit, sid, when, *, author="alpha", msg_id="msg-x"):
    """One board record in the real stored shape."""
    return {
        "id": msg_id,
        "author": author,
        "session_id": sid,
        "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S"),
        "channel": "coordination",
        "type": "claim" if verb == "CLAIM" else "release",
        "text": f"UNIT-{verb} goal={goal} unit={unit}",
        "reply_to": None,
        "tags": ["unit-claim", goal],
    }


def verdict(records, *, sid=BODY_B, goal=GOAL, unit=UNIT, now=NOW):
    return decide(records, goal_id=goal, unit=unit, my_sid=sid,
                  now=now, lease_hours=LEASE)["verdict"]


# ---------------------------------------------------------------------------
# The sequence that was measured
# ---------------------------------------------------------------------------

def test_second_body_same_unit_is_refused():
    """THE incident. Body A holds the unit; Body B must not start it."""
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B) == "held"


def test_refusal_is_not_vacuous():
    """The same call with the claim REMOVED must pass.

    Without this, a mechanism that refused unconditionally would satisfy the
    test above and be worse than useless — it would block all 11 units.
    """
    assert verdict([], sid=BODY_B) == "free"


def test_second_body_different_unit_is_free():
    """Over-blocking is the failure mode that would stall a multi-unit goal."""
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B, unit="hypothesis_discovery.j2") == "free"


def test_same_unit_on_a_different_goal_is_free():
    """Keys are (goal, unit). A same-named unit elsewhere is unrelated work."""
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B, goal="g-115-5205") == "free"


def test_holder_re_entering_is_already_mine_not_refused():
    """An autocompact resume re-enters the loop mid-iteration and re-runs this.

    Refusing the holder its own unit would make the mechanism fire hardest
    against the Body that is correctly doing the work.
    """
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_A) == "already-mine"


# ---------------------------------------------------------------------------
# Lease + release
# ---------------------------------------------------------------------------

def test_expired_claim_does_not_wedge_the_unit():
    """A dead Body must not hold a unit forever."""
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(hours=LEASE + 1))]
    assert verdict(board, sid=BODY_B) == "free"


def test_claim_just_inside_the_lease_still_holds():
    """Boundary, so the expiry test above cannot pass for the wrong reason."""
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(hours=LEASE - 0.1))]
    assert verdict(board, sid=BODY_B) == "held"


def test_release_by_the_holder_frees_the_unit():
    board = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=40)),
        rec("RELEASE", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=10)),
    ]
    assert verdict(board, sid=BODY_B) == "free"


def test_release_by_a_different_body_does_not_free_the_unit():
    """Otherwise a peer could free a live unit and re-create the collision."""
    board = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=40)),
        rec("RELEASE", GOAL, UNIT, BODY_B, NOW - timedelta(minutes=10)),
    ]
    assert verdict(board, sid=BODY_B) == "held"


def test_reclaim_after_release_holds_again():
    """A release older than the newest claim is spent, not a standing free."""
    board = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=90)),
        rec("RELEASE", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=60)),
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=30)),
    ]
    assert verdict(board, sid=BODY_B) == "held"


def test_a_peers_release_cannot_resurrect_a_shadowed_live_claim():
    """[A claims, B claims anyway, B releases] must still read HELD — by A.

    Newest-claim-only bookkeeping resolves this to "free": B's release cancels
    the record that shadowed A's, and A's still-live claim was already
    discarded. The unit then reads free while A is mid-build — the exact
    duplicate this module prevents. B's claim here is what --force or a sync
    race produces, so the sequence is reachable in production.
    """
    board = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=50), msg_id="a1"),
        rec("CLAIM", GOAL, UNIT, BODY_B, NOW - timedelta(minutes=30), msg_id="b1"),
        rec("RELEASE", GOAL, UNIT, BODY_B, NOW - timedelta(minutes=10), msg_id="b2"),
    ]
    live = live_claims(board, now=NOW, lease_hours=LEASE)
    holder = live.get((GOAL, UNIT))
    assert holder is not None, "A's live claim was lost when B released its own"
    assert holder["session_id"] == BODY_A
    # A itself re-entering still gets its own unit back, not a refusal.
    assert verdict(board, sid=BODY_A) == "already-mine"


def test_record_order_does_not_change_the_verdict():
    """Two boxes interleave on sync, so arrival order is not causal order."""
    records = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=90), msg_id="m1"),
        rec("RELEASE", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=60), msg_id="m2"),
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=30), msg_id="m3"),
    ]
    assert verdict(records, sid=BODY_B) == "held"
    assert verdict(list(reversed(records)), sid=BODY_B) == "held"


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

def test_missing_session_id_refuses_rather_than_assuming_ours():
    """Mirrors aspirations.py cmd_update_goal `_sid_unprovable`.

    If the check goes quiet whenever the caller omits the sid, unsetting
    MIND_SID defeats it entirely.
    """
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid="") == "unprovable"


def test_agent_name_alone_cannot_separate_two_bodies():
    """Both Bodies post as author `alpha`; only the session id differs.

    This is why the verdict keys on session_id — an agent-name comparison is
    False for the two-body collision (the same reason _merge_goal needs
    _diff_body alongside _diff_agent).
    """
    board = [rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20),
                 author="alpha")]
    assert board[0]["author"] == "alpha"
    assert verdict(board, sid=BODY_B) == "held"


# ---------------------------------------------------------------------------
# The marker is structured, never prose (verification item (c))
# ---------------------------------------------------------------------------

def test_marker_parses():
    assert parse_marker(f"UNIT-CLAIM goal={GOAL} unit={UNIT}") == ("CLAIM", GOAL, UNIT)
    assert parse_marker(f"UNIT-RELEASE goal={GOAL} unit={UNIT}") == ("RELEASE", GOAL, UNIT)


def test_a_prose_handoff_note_is_not_a_claim():
    """The goal is explicit that a prose remedy is wrong by construction.

    A note naming the next unit is a MAGNET — it steers every reader to the same
    unit. This asserts such a note carries no claim weight here.
    """
    prose = ("reflection_focal_points.j2 (52 lines) or hypothesis_discovery.j2 "
             "(65) look like the next rungs")
    assert parse_marker(prose) is None
    board = [dict(rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=20)),
                  text=prose)]
    assert live_claims(board, now=NOW, lease_hours=LEASE) == {}
    assert verdict(board, sid=BODY_B) == "free"


def test_marker_must_be_a_whole_line():
    """A marker quoted inside a sentence must not register as a claim."""
    quoted = f"I was going to post UNIT-CLAIM goal={GOAL} unit={UNIT} but did not"
    assert parse_marker(quoted) is None


def test_marker_embedded_in_a_multiline_post_is_found():
    """The real post carries the marker plus an optional note line."""
    text = f"UNIT-CLAIM goal={GOAL} unit={UNIT}\nforced: resuming after a lost sid"
    assert parse_marker(text) == ("CLAIM", GOAL, UNIT)


def test_unparseable_timestamp_KEEPS_the_claim():
    """Fail direction: an unageable claim HOLDS rather than reading free.

    Adopted from goal-pickup-coordination-check.supersede_released_claims —
    "a false yield is cheaper than a missed race". Dropping the record would
    report the unit free, failing in the duplicate-producing direction.
    `--force` clears it, an escape hatch that probe does not have.
    """
    bad = dict(rec("CLAIM", GOAL, UNIT, BODY_A, NOW), timestamp="not-a-time")
    assert (GOAL, UNIT) in live_claims([bad], now=NOW, lease_hours=LEASE)
    assert verdict([bad], sid=BODY_B) == "held"


def test_unparseable_release_supersedes_nothing():
    """A release that cannot be shown to postdate a claim must not clear it."""
    board = [
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=30)),
        dict(rec("RELEASE", GOAL, UNIT, BODY_A, NOW), timestamp="not-a-time"),
    ]
    assert verdict(board, sid=BODY_B) == "held"


def test_a_well_formed_claim_wins_the_holder_slot_over_a_malformed_peer():
    """The malformed record still blocks, but does not misattribute the unit."""
    board = [
        dict(rec("CLAIM", GOAL, UNIT, BODY_B, NOW, msg_id="bad"), timestamp="nope"),
        rec("CLAIM", GOAL, UNIT, BODY_A, NOW - timedelta(minutes=5), msg_id="good"),
    ]
    holder = live_claims(board, now=NOW, lease_hours=LEASE)[(GOAL, UNIT)]
    assert holder["session_id"] == BODY_A


# ---------------------------------------------------------------------------
# The same unit spelled two ways ()
# ---------------------------------------------------------------------------
# Measured 2026-08-22: one Body held `unknown-flag-aspirations-read`, another
# acquired `unknown-flag-aspirations-read.sh` for the IDENTICAL wrapper, and both
# acquires returned rc=0. A trailing `.sh` (or a different case) is the whole
# difference, so those spellings are one unit; a genuinely different unit is not.

def test_the_same_unit_spelled_with_a_trailing_sh_is_refused():
    board = [rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B, unit="unknown-flag-aspirations-read.sh") == "held"


def test_the_same_unit_spelled_the_other_way_round_is_refused():
    board = [rec("CLAIM", GOAL, "unknown-flag-aspirations-read.sh", BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B, unit="unknown-flag-aspirations-read") == "held"


def test_the_same_unit_in_a_different_case_is_refused():
    board = [rec("CLAIM", GOAL, "Reflection_Focal_Points.j2", BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_B, unit="reflection_focal_points.j2") == "held"


def test_a_distinct_near_neighbour_unit_is_still_free():
    """The fix must not block real work: units that merely look alike stay claimable."""
    board = [rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20))]
    for near in ("unknown-flag-aspirations-write", "unknown-flag-aspirations-read.j2",
                 "unknown-flag-aspirations-reader", "unknown-flag-aspirations-read.sh.bak"):
        assert verdict(board, sid=BODY_B, unit=near) == "free", near


def test_the_holder_re_entering_under_the_other_spelling_is_already_mine():
    board = [rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20))]
    assert verdict(board, sid=BODY_A, unit="unknown-flag-aspirations-read.sh") == "already-mine"


def test_the_other_spelling_is_free_once_the_holder_releases():
    board = [
        rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20)),
        rec("RELEASE", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=5)),
    ]
    assert verdict(board, sid=BODY_B, unit="unknown-flag-aspirations-read.sh") == "free"


def test_a_release_under_the_other_spelling_frees_the_unit():
    """`acquire` answers already-mine for the other spelling, so the holder may release by it."""
    board = [
        rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20)),
        rec("RELEASE", GOAL, "unknown-flag-aspirations-read.sh", BODY_A, NOW - timedelta(minutes=5)),
    ]
    for spelling in ("unknown-flag-aspirations-read", "unknown-flag-aspirations-read.sh"):
        assert verdict(board, sid=BODY_B, unit=spelling) == "free", spelling


def test_a_peers_release_under_the_other_spelling_frees_nothing():
    """Control: normalising the release must keep it scoped to the releasing session."""
    board = [
        rec("CLAIM", GOAL, "unknown-flag-aspirations-read", BODY_A, NOW - timedelta(minutes=20)),
        rec("RELEASE", GOAL, "unknown-flag-aspirations-read.sh", BODY_B, NOW - timedelta(minutes=5)),
    ]
    assert verdict(board, sid=BODY_B, unit="unknown-flag-aspirations-read") == "held"


def _cli_on_a_memory_board(monkeypatch, goal_rows=None):
    """`main()` against an in-memory board. Returns ``(board, run)``; ``run(sid, *argv)`` -> rc.

    ``goal_rows`` is what the goal's own record read returns (``{store: record}``, ``{}``
    or None); left out, the goal reads OPEN and claimed by whichever session calls, so no
    test here reaches the live store."""
    board = []
    if goal_rows is None:
        def _rows(goal_id):
            return {"world": {"id": GOAL, "source": "world", "status": "in-progress",
                              "claimed_by_sid": os.environ.get("MIND_SID", "")}}
    else:
        fixed = None if goal_rows == "unreadable" else goal_rows

        def _rows(goal_id):
            return fixed
    monkeypatch.setattr(unit_claim, "_goal_rows", _rows)

    def fake_post(verb, goal_id, unit, note):
        msg_id = f"msg-{len(board)}"
        board.append(rec(verb, goal_id, unit, os.environ["MIND_SID"], datetime.now(),
                         msg_id=msg_id))
        return msg_id

    monkeypatch.setattr(unit_claim, "_read_board", lambda since_hours, *, fresh=True: list(board))
    monkeypatch.setattr(unit_claim, "_post", fake_post)
    monkeypatch.setattr(unit_claim, "load_lease_hours", lambda *a, **k: LEASE)

    def run(sid, *argv):
        monkeypatch.setenv("MIND_SID", sid)
        return unit_claim.main(list(argv))

    return board, run


def test_status_flags_two_live_rows_that_are_one_unit(monkeypatch, capsys):
    """A forced duplicate (or claims posted before the spellings were unified) must not read as two units.

    The goal's aggravating factor: `live_units` showed two plausible, distinct rows
    and gave a human no way to notice the collision.
    """
    board, run = _cli_on_a_memory_board(monkeypatch)
    assert run(BODY_A, "acquire", GOAL, "build-x") == 0
    assert run(BODY_B, "acquire", GOAL, "build-x.sh", "--force", "holder provably dead") == 0
    assert run(BODY_B, "acquire", GOAL, "build-y") == 0
    capsys.readouterr()                                      # drop the acquire chatter

    assert run(BODY_B, "status", GOAL, "--json") == 0
    rows = {r["unit"]: r for r in json.loads(capsys.readouterr().out)["live_units"]}
    assert rows["build-x"]["same_unit_as"] == ["build-x.sh"]
    assert rows["build-x.sh"]["same_unit_as"] == ["build-x"]
    assert "same_unit_as" not in rows["build-y"]             # a distinct unit is not flagged

    assert run(BODY_B, "status", GOAL) == 0
    flagged = [ln for ln in capsys.readouterr().out.splitlines() if "SAME UNIT AS" in ln]
    assert len(flagged) == 2                                 # the plain-text rows say it too


def test_the_two_spellings_through_the_cli(monkeypatch):
    """The incident at the level it was observed: two `acquire` calls, both rc=0.

    Drives `main()` against an in-memory board, so the wiring (acquire -> decide,
    release -> the marker it posts) is pinned along with the pure logic.
    """
    board, run = _cli_on_a_memory_board(monkeypatch)

    assert run(BODY_A, "acquire", GOAL, "build-x") == 0
    assert run(BODY_B, "acquire", GOAL, "build-x.sh") == 1   # was rc 0: the incident
    assert len(board) == 1                                   # a refusal posts nothing
    assert run(BODY_B, "acquire", GOAL, "build-x.j2") == 0   # a distinct unit stays claimable
    assert run(BODY_A, "acquire", GOAL, "build-x.sh") == 0   # already mine, either spelling
    assert len(board) == 2                                   # re-entry posts nothing
    assert run(BODY_A, "release", GOAL, "build-x.sh") == 0   # release by the spelling it was told
    assert run(BODY_B, "acquire", GOAL, "build-x") == 0      # so the unit is free again


# ---------------------------------------------------------------------------
# A closed goal has no unit left to start (measured 2026-11-09, )
# ---------------------------------------------------------------------------

CLOSED_GOAL = "g-374-1592"
CLOSER = "6a98a167-28f2-40b7-8adb-eeb6f28ff377"


def _row(status, *, source="world", **extra):
    """One goal record as the per-goal query returns it (id, source queue, status, ...)."""
    return {"id": CLOSED_GOAL, "source": source, "status": status, **extra}


def test_a_unit_of_a_completed_goal_is_refused(monkeypatch, capsys):
    """The incident: another session completed the goal at 01:51:03 and a Body
    unit-claimed it at 02:03:16 with rc 0, because the board held no live claim."""
    rows = {"world": _row("completed", completed_at="2026-11-09T01:51:03",
                          completed_by_sid=CLOSER)}
    board, run = _cli_on_a_memory_board(monkeypatch, goal_rows=rows)
    assert run(BODY_B, "acquire", CLOSED_GOAL, "next-unit", "--json") == 1
    assert board == []                                       # a refusal posts nothing
    out = capsys.readouterr()
    assert json.loads(out.out)["verdict"] == "terminal"
    assert "CLOSED" in out.err and CLOSER in out.err         # names who closed it
    assert run(BODY_B, "release", CLOSED_GOAL, "next-unit") == 0  # letting go still works


def test_the_same_acquire_on_an_open_goal_is_granted(monkeypatch):
    """Non-vacuity (guard-2435): the refusal above turns on the goal's status alone."""
    board, run = _cli_on_a_memory_board(
        monkeypatch, goal_rows={"world": _row("in-progress", claimed_by_sid=BODY_B)})
    assert run(BODY_B, "acquire", CLOSED_GOAL, "next-unit") == 0
    assert len(board) == 1


# -- the goal claim a unit lease rests on () ----------------------

def test_a_session_that_does_not_hold_the_goal_claim_is_refused(monkeypatch, capsys):
    """The 2026-11-07 case: the goal is held by another session and acquire was granted."""
    rows = {"world": _row("in-progress", claimed_by_sid=BODY_A)}
    board, run = _cli_on_a_memory_board(monkeypatch, goal_rows=rows)
    assert run(BODY_B, "acquire", CLOSED_GOAL, "u5", "--json") == 1
    assert board == []                                       # a refusal posts nothing
    out = capsys.readouterr()
    assert json.loads(out.out)["verdict"] == "not-goal-holder"
    assert BODY_A in out.err and CLOSED_GOAL in out.err      # names the goal and the holder
    # Non-vacuity: the holder's own acquire on the same record is granted.
    assert run(BODY_A, "acquire", CLOSED_GOAL, "u5") == 0
    assert len(board) == 1


def test_an_unclaimed_goal_refuses_every_session(monkeypatch, capsys):
    """No claim on the goal at all: a lease would invent a holder."""
    board, run = _cli_on_a_memory_board(
        monkeypatch, goal_rows={"world": _row("pending", claimed_by_sid=None)})
    assert run(BODY_B, "acquire", CLOSED_GOAL, "u5") == 1
    assert board == []
    assert "held by no session" in capsys.readouterr().err


def test_force_still_overrides_the_goal_claim_check(monkeypatch):
    board, run = _cli_on_a_memory_board(
        monkeypatch, goal_rows={"world": _row("in-progress", claimed_by_sid=BODY_A)})
    assert run(BODY_B, "acquire", CLOSED_GOAL, "u5", "--force", "holder is dead") == 0
    assert len(board) == 1


def test_release_does_not_need_the_goal_claim(monkeypatch):
    """Letting go of a lease must work for a session that lost its claim."""
    rows = {"world": _row("in-progress", claimed_by_sid=BODY_A)}
    board, run = _cli_on_a_memory_board(monkeypatch, goal_rows=rows)
    assert run(BODY_B, "release", CLOSED_GOAL, "u5") == 0


def test_goal_claim_holder_reads_clean_rows_only():
    me = "me-sid"
    assert unit_claim.goal_claim_holder({"world": _row("pending", claimed_by_sid=me)}, me)[0] == "mine"
    assert unit_claim.goal_claim_holder({"world": _row("pending", claimed_by_sid="x")}, me)[0] == "other"
    # a peer-mirror row can lag the store of record: it is no evidence either way
    assert unit_claim.goal_claim_holder(
        {"world": _row("pending", claimed_by_sid="x", read_from="peer")}, me)[0] == "unknown"
    assert unit_claim.goal_claim_holder({}, me)[0] == "unknown"
    assert unit_claim.goal_claim_holder(None, me)[0] == "unknown"
    assert unit_claim.goal_claim_holder({"world": _row("pending", claimed_by_sid="x")}, "")[0] == "unknown"
    # the same id held in two queues: holding either copy is holding the goal
    both = {"world": _row("pending", claimed_by_sid="x"),
            "agent": _row("pending", source="agent", claimed_by_sid=me)}
    assert unit_claim.goal_claim_holder(both, me)[0] == "mine"


def test_every_terminal_status_refuses_and_no_open_one_does():
    from aspirations import TERMINAL_GOAL_STATUSES
    assert TERMINAL_GOAL_STATUSES                            # an empty set would pass vacuously
    for st in sorted(TERMINAL_GOAL_STATUSES):
        assert unit_claim.goal_closed({"world": _row(st)})[0] == "terminal", st
    for st in ("pending", "in-progress", "blocked", "candidate", ""):
        assert unit_claim.goal_closed({"world": _row(st)})[0] == "open", st


def test_one_open_copy_keeps_the_goal_open():
    """Two queues can hold one id: a refusal needs EVERY clean copy closed."""
    rows = {"world": _row("completed"), "agent": _row("pending", source="agent")}
    assert unit_claim.goal_closed(rows)[0] == "open"


def test_a_peer_mirror_row_is_no_evidence():
    """`read_from` marks a peer-mirror row, which can lag the store of record."""
    assert unit_claim.goal_closed({"world": _row("completed", read_from="peer")})[0] == "unknown"
    rows = {"world": _row("pending"), "agent": _row("completed", source="agent", read_from="peer")}
    assert unit_claim.goal_closed(rows)[0] == "open"


def test_an_unread_goal_decides_from_the_board_and_says_so(monkeypatch, capsys):
    """No record (the query failed, or the id was evicted) is no evidence either way."""
    for rows in ("unreadable", {}):
        board, run = _cli_on_a_memory_board(monkeypatch, goal_rows=rows)
        assert run(BODY_B, "acquire", CLOSED_GOAL, "next-unit") == 0
        assert len(board) == 1
        assert "NOT checked" in capsys.readouterr().err


def test_force_still_passes_a_closed_goal(monkeypatch):
    """The escape hatch stays: a goal re-opened after the read must stay workable."""
    board, run = _cli_on_a_memory_board(monkeypatch, goal_rows={"world": _row("completed")})
    assert run(BODY_B, "acquire", CLOSED_GOAL, "next-unit", "--force", "re-opened 02:10") == 0
    assert len(board) == 1


def test_the_goal_read_goes_through_the_per_goal_query(monkeypatch):
    """Wiring (guard-1943): `_goal_rows` asks the per-goal query for this id, keeps rows by
    queue, and drops a row whose id is another goal's."""
    calls = []

    class _Proc:
        returncode = 0
        stdout = json.dumps([_row("completed"),
                             {"id": "g-374-9999", "source": "agent", "status": "pending"}])
        stderr = ""

    def fake_run(argv, **_k):
        calls.append([str(a) for a in argv])
        return _Proc()

    monkeypatch.setattr(unit_claim.subprocess, "run", fake_run)
    rows = unit_claim._goal_rows(CLOSED_GOAL)
    assert len(calls) == 1 and calls[0][-4:] == ["--goal-field", "id", CLOSED_GOAL, "--full"]
    assert any(a.endswith("aspirations-query.sh") for a in calls[0])
    assert set(rows) == {"world"} and rows["world"]["status"] == "completed"
    assert unit_claim.goal_closed(rows)[0] == "terminal"
