"""test_agent_watchdog_body_hold_cap.py -- BodyHoldCapProbe (agent-watchdog.py), .

THE CONTRACT THIS PROBE CARRIES. gates/body_hold.py no longer takes a goal back from a
live Body at MAX_BODY_HOLD_HOURS: a Body whose carrier is live keeps its goal for as long
as it heartbeats, and the owner accepted the cost -- a Body that is stuck but still
heartbeating keeps its goal until someone acts. The probe is how someone finds out:

  1. POSITIVE CONTROL -- a live hold past the cap: one critical event that names the
     goal, the holder sid and the hold age, and ONE Investigate goal (the consumer that
     decides; an event alone reaches a box-local log nobody reads).
  2. Edge-triggered: a persistent hold neither re-alerts nor re-files, so a goal an
     investigator closed as "still progressing" is not overruled; the clear path emits
     `body_hold_cap_cleared`.
  3. No alert inside the cap, and none when the carrier is not live -- stale, absent,
     another Body's, or closed. A dead holder is the stranded-claim sweep's.
  4. A carrier that cannot be READ keeps the previous state; it is neither a clear nor a
     new alert.
  5. A failed filing retries on the next poll without a second event.
  6. Pacing, state round-trip, registration for the reducer only.
  7. Filing shape (argv, JSON body, dedup) through a captured subprocess.run -- no test
     writes production queue state (guard-1094).
  8. Both claimed statuses are read, and the wrapper's `unknown_goal_field` refusal is
     zero claims while any other failure is a failure.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from gates.body_hold import CARRIER_FRESH_MINUTES, MAX_BODY_HOLD_HOURS  # noqa: E402


def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_body_hold_cap", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()
SID = "46cfb366-0000-4000-8000-00000000aaaa"
OTHER_SID = "76538359-0000-4000-8000-00000000bbbb"
GOAL = "g-369-369"
PAST_CAP = MAX_BODY_HOLD_HOURS + 7


class _Ctx:
    def __init__(self, root: Path) -> None:
        self.agent_name = "testagent"
        self.project_root_path = root
        self.agent_dir = root / "agents" / "testagent"


def _ago(**kw) -> str:
    return (datetime.now() - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%S")


def _claimed(goal_id=GOAL, sid=SID, hours=PAST_CAP, status="in-progress"):
    return {"id": goal_id, "status": status, "claimed_by": "testagent",
            "claimed_by_sid": sid, "claimed_at": _ago(hours=hours),
            "title": "A goal one Body has worked for a long time", "source": "world"}


def _carrier(sid=SID, minutes=5, body_state="active"):
    return {"sid": sid, "agent": "testagent", "host": "box-x",
            "ts": _ago(minutes=minutes), "body_state": body_state}


def _probe(tmp_path, goals=None, carriers=None, file_result=None):
    """A probe with its three I/O seams replaced: the claimed-goal query, the carrier read
    and the goal filing. `goals` maps status -> records; `carriers` maps sid -> doc,
    None (no carrier) or an Exception (unreadable)."""
    goals = {} if goals is None else goals
    carriers = {} if carriers is None else carriers
    p = WD.BodyHoldCapProbe(_Ctx(tmp_path))
    p.filed = []
    p.queried = []
    p.world = goals
    p.carriers = carriers

    def query(status):
        p.queried.append(status)
        return list(p.world.get(status, []))

    def read_carrier(sid):
        c = p.carriers.get(sid)
        if isinstance(c, Exception):
            raise c
        return c

    def file_goal(hold):
        p.filed.append(hold["key"])
        return dict(file_result or {"filed": True, "goal_id": "g-115-90001", "error": None})

    p._query_claimed = query
    p._read_carrier = read_carrier
    p._file_goal = file_goal
    return p


def _again(p):
    """Defeat the pacing so the next check() polls."""
    p.last_polled = None
    return p.check()


def test_a_live_hold_past_the_cap_alerts_naming_goal_sid_and_age_and_files_one_goal(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()})
    events = p.check()
    assert len(events) == 1
    ev = events[0]
    assert (ev.event, ev.severity, ev.probe) == ("body_hold_cap", "critical", "body-hold-cap")
    assert ev.payload["goal_id"] == GOAL and ev.payload["holder_sid"] == SID
    assert abs(ev.payload["hold_hours"] - PAST_CAP) < 0.1
    assert GOAL in ev.summary and SID in ev.summary and f"{PAST_CAP}" in ev.summary
    assert ev.payload["goal"]["filed"] is True
    assert p.filed == [f"{GOAL}|{SID}"], "exactly one goal is the consumer of the alert"


def test_the_alert_is_edge_triggered_once_per_hold_and_clears(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()})
    assert len(p.check()) == 1
    assert _again(p) == [], "a persistent hold does not re-alert"
    assert _again(p) == []
    assert p.filed == [f"{GOAL}|{SID}"], "and does not re-file after the first goal"
    p.world = {}                                   # the Body completed or released it
    cleared = _again(p)
    assert [e.event for e in cleared] == ["body_hold_cap_cleared"]
    assert cleared[0].severity == "info" and cleared[0].payload["goal_id"] == GOAL
    assert _again(p) == []


def test_a_new_hold_after_a_clear_alerts_again(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()})
    p.check()
    p.world = {}
    _again(p)
    p.world = {"in-progress": [_claimed(sid=OTHER_SID)]}
    p.carriers = {OTHER_SID: _carrier(sid=OTHER_SID)}
    events = _again(p)
    assert [e.event for e in events] == ["body_hold_cap"]
    assert events[0].payload["holder_sid"] == OTHER_SID


def test_no_alert_inside_the_cap_or_when_the_carrier_is_not_live(tmp_path):
    cases = {
        "inside the cap": ({"in-progress": [_claimed(hours=MAX_BODY_HOLD_HOURS - 1)]},
                           {SID: _carrier()}),
        "stale carrier": ({"in-progress": [_claimed()]},
                          {SID: _carrier(minutes=CARRIER_FRESH_MINUTES + 1)}),
        "no carrier": ({"in-progress": [_claimed()]}, {}),
        "another Body's carrier": ({"in-progress": [_claimed()]},
                                   {SID: _carrier(sid=OTHER_SID)}),
        "closed Body": ({"in-progress": [_claimed()]},
                        {SID: _carrier(body_state="closed-graceful")}),
        "no claimed_by_sid": ({"in-progress": [{**_claimed(), "claimed_by_sid": None}]},
                              {SID: _carrier()}),
        "claim stamp unreadable": ({"in-progress": [{**_claimed(), "claimed_at": "yesterday"}]},
                                   {SID: _carrier()}),
    }
    for name, (goals, carriers) in cases.items():
        p = _probe(tmp_path, goals, carriers)
        assert p.check() == [], name
        assert p.filed == [], name


def test_a_carrier_that_cannot_be_read_keeps_the_previous_state(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()})
    assert len(p.check()) == 1
    p.carriers = {SID: OSError("store unreachable")}
    assert _again(p) == [], "an unreadable carrier is neither a clear nor a new alert"
    assert p.prev == [f"{GOAL}|{SID}"]
    p.carriers = {SID: _carrier()}
    assert _again(p) == [], "and the hold is still the same hold afterwards"
    assert p.filed == [f"{GOAL}|{SID}"]


def test_a_failed_filing_retries_on_the_next_poll_without_a_second_event(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()},
               file_result={"filed": False, "goal_id": None, "error": "daemon down"})
    events = p.check()
    assert len(events) == 1 and "NOT filed" in events[0].summary and "daemon down" in events[0].summary
    assert p.unfiled == [f"{GOAL}|{SID}"]
    assert _again(p) == [], "the retry carries no second event"
    assert p.filed == [f"{GOAL}|{SID}"] * 2, "but it does file again"
    p._file_goal = lambda hold: {"filed": True, "goal_id": "g-115-90002", "error": None}
    assert _again(p) == []
    assert p.unfiled == []


def test_a_failed_claim_query_alerts_nothing_and_changes_nothing(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()})
    p.check()
    p._query_claimed = lambda status: (_ for _ in ()).throw(RuntimeError("daemon down"))
    assert _again(p) == []
    assert p.prev == [f"{GOAL}|{SID}"], "an unanswered query is not a clear"


def test_pacing_and_state_round_trip(tmp_path):
    p = _probe(tmp_path, {"in-progress": [_claimed()]}, {SID: _carrier()},
               file_result={"filed": False, "goal_id": None, "error": "x"})
    assert len(p.check()) == 1
    assert p.check() == [], "a second check inside INTERVAL_MIN does not poll"
    assert p.queried == ["in-progress", "pending"], "one poll read both claimed statuses"
    q = WD.BodyHoldCapProbe(_Ctx(tmp_path))
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    assert (q.prev, q.unfiled, q.last_polled) == (p.prev, p.unfiled, p.last_polled)
    q.from_dict({"prev": "garbage", "last_polled": "x"})
    assert (q.prev, q.unfiled, q.last_polled) == ([], [], None)


def test_a_claim_made_before_the_start_is_covered_too(tmp_path):
    p = _probe(tmp_path, {"pending": [_claimed(status="pending")]}, {SID: _carrier()})
    assert [e.event for e in p.check()] == ["body_hold_cap"]


def test_registered_for_the_reducer_only(tmp_path):
    reducer = _Ctx(tmp_path)
    reducer.body_role = "reducer"
    worker = _Ctx(tmp_path)
    worker.body_role = "worker"
    assert "body-hold-cap" in [p.name for p in WD.build_probes(reducer)]
    assert "body-hold-cap" not in [p.name for p in WD.build_probes(worker)]
    assert "body-hold-cap" not in WD.WORKER_SAFE_PROBES


# --- the real I/O seams ------------------------------------------------------------

class _Proc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_the_wrappers_unknown_goal_field_refusal_is_zero_claims_not_a_failure(
        tmp_path, monkeypatch):
    p = WD.BodyHoldCapProbe(_Ctx(tmp_path))
    refusal = '{"error": "unknown_goal_field", "detail": "unknown goal field: claimed_by"}'
    monkeypatch.setattr(WD.subprocess, "run", lambda *a, **k: _Proc(1, "", refusal))
    assert p._query_claimed("in-progress") == []
    monkeypatch.setattr(WD.subprocess, "run", lambda *a, **k: _Proc(1, "", "daemon down"))
    with pytest.raises(RuntimeError):
        p._query_claimed("in-progress")
    monkeypatch.setattr(WD.subprocess, "run", lambda *a, **k: _Proc(0, "{}", ""))
    with pytest.raises(RuntimeError):
        p._query_claimed("in-progress")


def test_the_query_asks_for_this_agents_claims_in_the_given_status(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(WD.subprocess, "run",
                        lambda argv, **k: seen.append(argv) or _Proc(0, "[]", ""))
    WD.BodyHoldCapProbe(_Ctx(tmp_path))._query_claimed("pending")
    argv = seen[0]
    assert "core/scripts/aspirations-query.sh" in argv
    assert argv[argv.index("--goal-status") + 1] == "pending"
    i = argv.index("--goal-field")
    assert argv[i + 1:i + 3] == ["claimed_by", "testagent"] and "--full" in argv


# --- the goal it files -------------------------------------------------------------

def _hold():
    return {"key": f"{GOAL}|{SID}", "goal_id": GOAL, "holder_sid": SID,
            "holder_agent": "testagent", "holder_host": "box-x", "hold_hours": 55.2,
            "cap_hours": MAX_BODY_HOLD_HOURS, "claimed_at": "2026-10-15T07:16:08",
            "carrier_age_minutes": 5.0, "title": "T", "source": "world"}


def _filing(tmp_path, monkeypatch, *, dedup=False, rc=0, out='{"id": "g-115-90003"}'):
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: dedup)
    calls = []
    monkeypatch.setattr(WD.subprocess, "run",
                        lambda argv, **k: calls.append((argv, k)) or _Proc(rc, out, "boom"))
    p = WD.BodyHoldCapProbe(_Ctx(tmp_path))
    p.REFUSE_WRITES_UNDER_PYTEST = False      # this test stubs the write boundary
    return p, calls


def test_the_filed_goal_names_the_hold_and_dedups_per_hold(tmp_path, monkeypatch):
    p, calls = _filing(tmp_path, monkeypatch)
    got = p._file_goal(_hold())
    assert got == {"filed": True, "goal_id": "g-115-90003", "error": None}
    argv, kw = calls[0]
    assert "core/scripts/aspirations-add-goal.sh" in argv and "--override-duplication" in argv
    body = json.loads(kw["input"])
    assert body["title"].startswith("Investigate: ")
    assert SID[:8] in body["title"] and GOAL in body["title"] and "55 h" in body["title"]
    assert body["origin_signal"] == f"drift_detected:body-hold-cap:{GOAL}:{SID}"
    assert body["participants"] == ["agent"] and body["priority"] == "MEDIUM"
    desc = body["description"]
    assert SID in desc and "55.2 h" in desc and "aspirations-release.sh" in desc
    assert "BodyHoldCapProbe" in desc and "g-115-12671" in desc


def test_an_open_goal_for_the_same_hold_dedups_and_files_nothing(tmp_path, monkeypatch):
    p, calls = _filing(tmp_path, monkeypatch, dedup=True)
    got = p._file_goal(_hold())
    assert got["dedup"] is True and got["filed"] is False and calls == []


def test_a_filing_failure_is_reported_not_raised(tmp_path, monkeypatch):
    p, _ = _filing(tmp_path, monkeypatch, rc=1)
    got = p._file_goal(_hold())
    assert got["filed"] is False and "boom" in got["error"]


def test_writes_are_refused_under_pytest_by_default(tmp_path):
    got = WD.BodyHoldCapProbe(_Ctx(tmp_path))._file_goal(_hold())
    assert got["filed"] is False and "pytest" in got["error"]
