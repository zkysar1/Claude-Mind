"""gates/body_hold.py: the long-hold predicate the selector and the claim endpoint share ().

A worker Body keeps its goal past the claim timeout while its row names the goal, the
row's claim stamp is readable, and its own carrier is fresh and not closed. The 48 h cap
is an alert threshold, never a release (g-115-12671): a live Body keeps its goal past it
and the hold is flagged `past_cap`. Each conjunct is pinned alone, at its boundary, and
against the inputs a failed read leaves behind (None), so a change to any one of them
shows up here before it can desync the two consumers.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from gates.body_hold import (  # noqa: E402
    BLOCKED_AT,
    BLOCKED_KIND,
    BLOCKED_UNTIL,
    CARRIER_FRESH_MINUTES,
    CLOSED_BODY_STATES,
    MAX_BLOCK_HOURS,
    MAX_BODY_HOLD_HOURS,
    evaluate,
    evaluate_carrier,
    hold_age_hours,
    is_past_cap,
)

NOW = datetime(2026, 9, 27, 21, 0, 0)
SID = "47b99d45-0000-4000-8000-000000000001"
GOAL = "g-306-523"


def _stamp(**ago) -> str:
    return (NOW - timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _row(**ago) -> dict:
    return {"goal_id": GOAL, "claimed_at": _stamp(**ago), "phase": "4"}


def _carrier(sid: str = SID, body_state: str = "active", **ago) -> dict:
    return {"sid": sid, "agent": "alpha", "host": "test-box", "ts": _stamp(**ago),
            "body_state": body_state}


def _eval(row, carrier) -> dict:
    return evaluate(row, carrier, goal_id=GOAL, sid=SID, now=NOW)


def test_a_body_hours_into_its_goal_with_a_fresh_carrier_holds_it():
    # The measured shape: claimed 6 h 40 m ago, carrier 25 minutes old.
    got = _eval(_row(hours=6, minutes=40), _carrier(minutes=25))
    assert got["holds"] is True and got["failed"] == [] and got["reason"] == "holds"
    assert got["past_cap"] is False
    assert abs(got["hold_hours"] - (6 + 40 / 60)) < 1e-9


def test_a_body_past_a_day_on_its_goal_with_a_fresh_carrier_holds_it():
    # The measured shape behind the cap (2026-10-16, ): a live Body claimed
    #  at 07:16:08 the day before, lost it to a takeover 26 h 25 m in, and still
    # completed it 44 minutes later while the taker worked the completed goal for 4 h.
    got = _eval(_row(hours=26, minutes=25), _carrier(minutes=25))
    assert got["holds"] is True and got["failed"] == [] and got["reason"] == "holds"
    assert got["past_cap"] is False


def test_a_live_body_keeps_its_goal_past_the_cap_and_the_hold_is_flagged():
    # : the cap used to release here (`within_hold_cap`) and a live holder lost
    # its goal. It now keeps it and reports how long, so a watchdog can alert on it. Fails
    # on the pre-fix predicate, which answered holds=False, failed=["within_hold_cap"].
    for hours in (MAX_BODY_HOLD_HOURS + 1, 100, 24 * 30):
        got = _eval(_row(hours=hours), _carrier(minutes=25))
        assert got["holds"] is True, hours
        assert got["failed"] == [], hours
        assert got["past_cap"] is True, hours
        assert abs(got["hold_hours"] - hours) < 1e-9, hours
        assert f"{MAX_BODY_HOLD_HOURS}h cap" in got["reason"] and "alert" in got["reason"]


def test_past_the_cap_a_dead_carrier_still_releases_for_the_carrier_alone():
    # The cap is no release conjunct at all: whatever releases a hold past it is the carrier
    # or the row, named, and `past_cap` stays True so a reader can see the hold was old.
    cases = {
        "carrier_fresh": (_row(hours=60), _carrier(minutes=CARRIER_FRESH_MINUTES, seconds=1)),
        "carrier_is_its_own": (_row(hours=60), _carrier(sid="some-other-body", minutes=5)),
        "carrier_not_closed": (_row(hours=60), _carrier(body_state="merged", minutes=5)),
        "row_names_goal": ({**_row(hours=60), "goal_id": "g-999-99"}, _carrier(minutes=5)),
    }
    for conjunct, (row, carrier) in cases.items():
        got = _eval(row, carrier)
        assert got["holds"] is False, conjunct
        assert got["failed"] == [conjunct], (conjunct, got)
        assert got["past_cap"] is True, conjunct


def test_each_conjunct_alone_releases_the_goal_and_is_named():
    cases = {
        "row_names_goal": ({**_row(hours=6), "goal_id": "g-999-99"}, _carrier(minutes=5)),
        "claimed_at_readable": ({**_row(hours=6), "claimed_at": None}, _carrier(minutes=5)),
        "carrier_fresh": (_row(hours=6), _carrier(minutes=CARRIER_FRESH_MINUTES, seconds=1)),
        "carrier_is_its_own": (_row(hours=6), _carrier(sid="some-other-body", minutes=5)),
        "carrier_not_closed": (_row(hours=6), _carrier(body_state="closed-graceful", minutes=5)),
    }
    for conjunct, (row, carrier) in cases.items():
        got = _eval(row, carrier)
        assert got["holds"] is False, conjunct
        assert got["failed"] == [conjunct], (conjunct, got)


def test_the_boundaries_are_inclusive():
    assert _eval(_row(hours=6), _carrier(minutes=CARRIER_FRESH_MINUTES))["holds"]
    # Exactly the cap is not past it; a second more is. Either way the hold stands.
    at = _eval(_row(hours=MAX_BODY_HOLD_HOURS), _carrier(minutes=5))
    assert at["holds"] and at["past_cap"] is False
    over = _eval(_row(hours=MAX_BODY_HOLD_HOURS, seconds=1), _carrier(minutes=5))
    assert over["holds"] and over["past_cap"] is True


def test_unread_inputs_fail_every_conjunct_they_feed_not_just_the_first():
    # A failed read leaves None; the predicate must report every consequence
    # (guard-3644), and must release: missing evidence never keeps a claim.
    got = _eval(None, None)
    assert got["holds"] is False
    assert got["failed"] == ["row_names_goal", "claimed_at_readable", "carrier_fresh",
                             "carrier_is_its_own"]
    assert got["past_cap"] is False and got["hold_hours"] is None
    assert _eval(_row(hours=6), None)["failed"] == ["carrier_fresh", "carrier_is_its_own"]


def test_unparseable_stamps_release():
    assert _eval({**_row(hours=6), "claimed_at": "yesterday"}, _carrier(minutes=5))[
        "failed"] == ["claimed_at_readable"]
    assert _eval(_row(hours=6), {**_carrier(minutes=5), "ts": ""})["failed"] == [
        "carrier_fresh"]


def test_the_hold_clock_is_one_function_both_consumers_and_the_probe_read():
    assert hold_age_hours(_stamp(hours=3), now=NOW) == 3.0
    assert hold_age_hours(None, now=NOW) is None
    assert hold_age_hours("yesterday", now=NOW) is None
    assert is_past_cap(None) is False
    assert is_past_cap(float(MAX_BODY_HOLD_HOURS)) is False
    assert is_past_cap(MAX_BODY_HOLD_HOURS + 0.001) is True


def test_a_parked_body_is_alive_and_keeps_its_goal():
    # `parked` is resumable (): only the CLOSED set withdraws liveness.
    assert "parked" not in CLOSED_BODY_STATES
    assert _eval(_row(hours=6), _carrier(body_state="parked", minutes=5))["holds"]


def test_the_windows_are_the_measured_ones():
    # 48 h: the ALERT threshold, above the longest legitimate hold measured (27 h 9 m,
    #  on 2026-10-16; the earlier 24 h cap, sized on a 17 h measurement, took that
    # goal from its live holder). 100 min: above the longest worker cycle measured (92 min),
    # the carrier's write cadence.
    assert MAX_BODY_HOLD_HOURS == 48
    assert CARRIER_FRESH_MINUTES == 100
    # 8 days: the longest provider window is the weekly one, plus a day of margin. A record
    # reaching further is refused, so a corrupt stamp cannot pin a claim.
    assert MAX_BLOCK_HOURS == 24 * 8


# --- a Body whose provider refused it records the reset () --------------------
def _ahead(**ahead) -> str:
    return (NOW + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M:%S")


def _blocked(*, ticked: dict, recorded: dict, reset: dict, **fields) -> dict:
    """A carrier last ticked `ticked` ago that recorded, `recorded` ago, a reset `reset`
    from now (negative values reach back). `fields` replace any key, None removes it."""
    doc = _carrier(**ticked)
    doc.update({BLOCKED_AT: _stamp(**recorded), BLOCKED_UNTIL: _ahead(**reset),
                BLOCKED_KIND: "five_hour"})
    for key, value in fields.items():
        if value is None:
            doc.pop(key, None)
        else:
            doc[key] = value
    return doc


def _judge(carrier) -> dict:
    return evaluate_carrier(carrier, sid=SID, now=NOW)


def test_a_reset_still_ahead_keeps_a_carrier_older_than_the_window_and_only_that_carrier():
    # THE FIX, both directions in one place: the 171-211 min silences the sweep released.
    # 150 min since the last tick is past the 100 min window; the record says the Body is
    # waiting on its provider for two more hours.
    carrier = _blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset={"hours": 2})
    got = _judge(carrier)
    assert got["live"] is True and got["failed"] == []
    assert got["blocked_until"] == _ahead(hours=2)
    assert abs(got["age_minutes"] - 150) < 1e-9, "age_minutes stays the age of ts itself"
    # The same carrier without the record is released as before.
    bare = {k: v for k, v in carrier.items()
            if k not in (BLOCKED_UNTIL, BLOCKED_AT, BLOCKED_KIND)}
    got = _judge(bare)
    assert got["live"] is False and got["failed"] == ["carrier_fresh"]
    assert got["blocked_until"] is None


def test_once_the_reset_has_passed_the_body_has_the_usual_window_to_tick_again():
    ticked, recorded = {"hours": 8}, {"hours": 7}
    past = lambda **ago: _blocked(ticked=ticked, recorded=recorded,  # noqa: E731
                                  reset={k: -v for k, v in ago.items()})
    assert _judge(past(minutes=30))["live"] is True
    assert _judge(past(minutes=CARRIER_FRESH_MINUTES))["live"] is True
    late = _judge(past(minutes=CARRIER_FRESH_MINUTES, seconds=1))
    assert late["live"] is False and late["failed"] == ["carrier_fresh"]
    assert late["blocked_until"] is None, "the record is not what kept it, so it reports none"


def test_a_record_that_was_not_needed_is_not_reported():
    # A fresh ts needs no record. blocked_until names the record only when it decided.
    got = _judge(_blocked(ticked={"minutes": 5}, recorded={"minutes": 4}, reset={"hours": 1}))
    assert got["live"] is True and got["blocked_until"] is None


@pytest.mark.parametrize("name,fields,reset", [
    ("an unparseable reset", {BLOCKED_UNTIL: "soon"}, {"hours": 2}),
    ("an unparseable recording time", {BLOCKED_AT: "earlier"}, {"hours": 2}),
    ("no recording time", {BLOCKED_AT: None}, {"hours": 2}),
    ("no reset", {BLOCKED_UNTIL: None}, {"hours": 2}),
    ("a reset equal to the recording time", {BLOCKED_UNTIL: _stamp(minutes=140)}, {"hours": 2}),
    ("a reset before the recording time", {BLOCKED_UNTIL: _stamp(minutes=141)}, {"hours": 2}),
    ("a reset reaching past the cap", {}, {"hours": MAX_BLOCK_HOURS, "minutes": 1 - 140}),
    ("a record older than the carrier's last tick", {BLOCKED_AT: _stamp(minutes=151)},
     {"hours": 2}),
])
def test_every_unusable_record_leaves_the_verdict_what_it_was(name, fields, reset):
    carrier = _blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset=reset, **fields)
    got = _judge(carrier)
    assert got["live"] is False, name
    assert got["failed"] == ["carrier_fresh"], name
    assert got["blocked_until"] is None, name


def test_the_cap_is_inclusive_at_the_reset_it_bounds():
    # recorded 140 min ago; a reset exactly MAX_BLOCK_HOURS after that is honoured, a second
    # further is refused.
    edge = {"hours": MAX_BLOCK_HOURS, "minutes": -140}
    assert _judge(_blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset=edge))["live"]
    over = {**edge, "seconds": 1}
    assert not _judge(_blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset=over))["live"]


def test_a_record_withdraws_no_other_conjunct():
    stale_but_blocked = dict(ticked={"minutes": 150}, recorded={"minutes": 140}, reset={"hours": 2})
    closed = _judge(_blocked(**stale_but_blocked, body_state="closed-graceful"))
    assert closed["live"] is False and closed["failed"] == ["carrier_not_closed"]
    foreign = _judge(_blocked(**stale_but_blocked, sid="some-other-body"))
    assert foreign["live"] is False and foreign["failed"] == ["carrier_is_its_own"]
    both = _judge(_blocked(**stale_but_blocked, sid="some-other-body", body_state="merged"))
    assert both["failed"] == ["carrier_is_its_own", "carrier_not_closed"]


def test_a_record_cannot_stand_in_for_a_missing_ts():
    got = _judge(_blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset={"hours": 2},
                          ts=""))
    assert got["live"] is False and got["failed"] == ["carrier_fresh"]
    assert got["age_minutes"] is None and got["blocked_until"] is None


def test_the_hold_predicate_the_selector_and_the_claim_endpoint_share_honours_the_record():
    waiting = _blocked(ticked={"minutes": 150}, recorded={"minutes": 140}, reset={"hours": 2})
    assert _eval(_row(hours=6), waiting)["holds"] is True
    bare = {k: v for k, v in waiting.items() if not k.startswith("blocked_")}
    got = _eval(_row(hours=6), bare)
    assert got["holds"] is False and got["failed"] == ["carrier_fresh"]
