#!/usr/bin/env python3
"""Pins for the HIGH-goal pace forecast (, , core/scripts/pace_forecast.py).

THE RULE PINNED HERE: a session leaves a HIGH goal to faster sessions exactly when
k / R + P_fast < P_own, R being the goals a worker may take that the faster sessions live
NOW closed in the last P_own hours, and takes it whenever any input is missing. The worked
example in the module docstring is the first test, with the numbers measured
2026-10-07T05:25Z (zakcode Body workers 21.7 h per goal, Claude Code workers 1.2 h, 33
Claude Code closes in 21.7 h).

  1. The crossover lands where the arithmetic says, and the live count arms the forecast
     without scaling R.
  2. R counts closes inside the window, the window is P_own, and a close with no
     first-claim stamp still counts as throughput.
  3. Every missing input disarms the forecast, and a disarmed forecast takes.
  4. A pace is a MEDIAN of stamped worker closes, keyed on the close's harness, over the
     live and archive records with the live record winning. Only a close whose first claim
     and close both fall in the last PACE_WINDOW_HOURS counts (g-375-182, section 10).
  5. A live Body is one whose carrier body_hold calls live, whose state is active, whose
     agent is this one and whose harness is published.
  6. measure_basis wires the three readers together.
  7. Each walk's gate-firings row carries enough to recompute every decision in it, and
     logging never raises (the goal's check: "every forecast decision is logged with k,
     R, both finish times and the decision").
  8. R counts only sessions live now, and only goals a worker may take (g-375-157): a
     stopped or parked session's closes do not count, a goal counts when it is marked for a
     worker or a worker closed it (so a live reducer's own closes count only for goals marked
     for a worker), a sweep counts for whoever ran each goal, a field that is not text is
     judged and never raises, and the 2026-10-07 morning case, where the reducer closed
     unmarked goals, disarms.
  9. The reducer's walk applies the same forecast, to HIGH rows marked for a worker only,
     and writes a census the claim gate sanctions, and the reducer's pick runs it. An
     unmarked HIGH row is taken unforecast, and the rows below it are still judged: only a
     forecast take ends the walk. A ranking it yields whole reads as all-blocked,
     in the selector's own keys and with the selector's route marker, and the all-blocked
     handler's re-checks run the same walk, so a queue of yields never sends the loop
     straight back. A failed forecast shows every row, a missing session dir is said out
     loud, the walk imports on the standard library alone, and its forecast line prints
     before the ranking.
 10. The forecast cannot arm on a thin sample dominated by long first-claim-to-close runs
     (g-375-182). The 2026-10-13 shape, five Claude Code closes with three first claimed days
     before, reads 90 h over all five and has no pace over the closes that began in the
     window. MIN_PACE_SAMPLES stays small enough that a harness closing six still arms, the
     window is pinned to the queue's retention, and every basis logs the sample behind its
     paces so a bad reading can be recomputed after the queue evicts its closes.

Sections 1-3 and 7 drive the arithmetic through _basis, which credits every close of a
harness to a live session of it: the case where the live set and R already agreed.

Hermetic: every store is a tmp file, no carrier is read from a backend, and the firing
is captured by a spy, never written.
"""
from __future__ import annotations

import importlib.util
import json
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import pace_forecast as pf  # noqa: E402

NOW = datetime(2026, 10, 7, 6, 0, 0)


def _basis(own, closes, live, now=NOW):
    """basis() with `live` as {harness: Bodies live} and every close of a harness credited to
    its first live session, so R counts exactly the harness's closes."""
    live_sids = {h: [f"{h}-{i}" for i in range(n)] for h, n in live.items()}
    session_closes = {sids[0]: [close[1] for close in closes.get(h, ())]
                      for h, sids in live_sids.items() if sids}
    return pf.basis(own, closes, live_sids, session_closes, now)


def _runs(n, hours, ago=1.0, step=0.0, start=True):
    """n closes of `hours` each, the newest ending `ago` hours before NOW and each
    next one `step` hours earlier, as (first claim, close, goal id) like read_closes.
    start=False drops the first-claim stamp. A run only sets a pace when it began inside
    the last pf.PACE_WINDOW_HOURS, so `ago` + `hours` is kept under 72 where it should."""
    out = []
    for i in range(n):
        end = NOW - timedelta(hours=ago + i * step)
        out.append((end - timedelta(hours=hours) if start else None, end, f"g-r{i:02d}"))
    return out


# The 05:25Z reading: 33 Claude Code closes inside the 21.7 h window, zakcode's own
# closes earlier in the pace window (they set its pace, not the rate).
CLOSES = {"zakcode": _runs(5, 21.7, ago=30),
          "claude-code": _runs(33, 1.2, ago=0.5, step=0.6)}


# --- 1. the worked example ------------------------------------------------------

def test_the_crossover_is_where_the_two_finish_times_meet():
    b = _basis("zakcode", CLOSES, {"claude-code": 11, "zakcode": 7}, NOW)
    assert b["armed"] and b["window_hours"] == 21.7
    assert (b["rate_per_hour"], b["fast_pace_hours"], b["own_pace_hours"]) == (33 / 21.7, 1.2, 21.7)
    assert b["faster"] == {"claude-code": {"live": 11, "pace_hours": 1.2, "closed_in_window": 33}}
    assert pf.forecast(1, b)["decision"] == "yield"
    assert pf.forecast(31, b)["decision"] == "yield"     # 31 / 1.5207 + 1.2 = 21.58
    assert pf.forecast(32, b)["decision"] == "take"      # 32 / 1.5207 + 1.2 = 22.24


def test_the_live_count_arms_the_forecast_but_does_not_scale_the_rate():
    """The first draft modelled R as live / pace: 11 / 1.2 = 9.2 an hour, six times what
    the same workers closed. R is now what they closed, whatever the live count."""
    one = _basis("zakcode", CLOSES, {"claude-code": 1}, NOW)
    many = _basis("zakcode", CLOSES, {"claude-code": 11}, NOW)
    assert one["rate_per_hour"] == many["rate_per_hour"] == 33 / 21.7


def test_a_verdict_carries_its_numbers():
    v = pf.forecast(3, _basis("zakcode", CLOSES, {"claude-code": 5}, NOW))
    assert v == {"decision": "yield", "k": 3, "fast_finish_hours": round(3 / (33 / 21.7) + 1.2, 2),
                 "own_finish_hours": 21.7, "reason": "faster sessions finish it first"}


def test_equal_finish_times_take():
    """The fast path must be strictly sooner: on a tie the worker in hand keeps it."""
    closes = {"zakcode": _runs(5, 3.0, ago=50),
              "claude-code": _runs(5, 1.0, ago=50) + _runs(3, 1.0, ago=0.5, step=0.5)}
    b = _basis("zakcode", closes, {"claude-code": 1}, NOW)
    assert b["rate_per_hour"] == 1.0            # 3 closes in the 3 h window
    assert pf.forecast(2, b)["decision"] == "take"      # 2 / 1 + 1 == 3
    assert pf.forecast(1, b)["decision"] == "yield"


# --- 2. the rate ------------------------------------------------------------------

def test_the_window_is_the_own_pace_and_its_edge_is_inclusive():
    since = NOW - timedelta(hours=21.7)
    edge = [(since - timedelta(hours=1.2), since, "g-edge-in"),
            (since - timedelta(hours=1.2, seconds=1), since - timedelta(seconds=1), "g-edge-out")]
    closes = {"zakcode": _runs(5, 21.7, ago=30),
              "claude-code": _runs(5, 1.2, ago=60) + edge}
    b = _basis("zakcode", closes, {"claude-code": 2}, NOW)
    assert b["faster"]["claude-code"]["closed_in_window"] == 1
    assert b["rate_per_hour"] == 1 / 21.7


def test_a_close_with_no_first_claim_counts_as_throughput_but_not_as_pace():
    closes = {"zakcode": _runs(5, 21.7, ago=30),
              "claude-code": _runs(5, 1.2, ago=60) + _runs(3, 0, ago=1, step=1, start=False)}
    pace = pf.harness_paces(closes, NOW)["claude-code"]
    assert (pace["median_hours"], pace["n"]) == (1.2, 5)
    b = _basis("zakcode", closes, {"claude-code": 1}, NOW)
    assert b["faster"]["claude-code"]["closed_in_window"] == 3


def test_a_tiny_rate_is_kept_exact_and_never_divides_by_zero():
    """A rounded R could reach 0.0 and raise in forecast (found by the fresh-eyes review). The
    pace window now caps P_own at PACE_WINDOW_HOURS, so the smallest R is 1/72, but R is still
    exact, never rounded: one close in a 70 h window is 1/70 an hour."""
    closes = {"zakcode": _runs(5, 70, ago=1),
              "claude-code": _runs(5, 1.0, ago=70.5) + _runs(1, 1.0, ago=1)}   # 5 just outside R
    b = _basis("zakcode", closes, {"claude-code": 1}, NOW)
    assert b["armed"] and b["rate_per_hour"] == 1 / 70
    assert pf.forecast(1, b)["decision"] == "take"      # 70 + 1 > 70


def test_two_faster_harnesses_add_their_closes_and_the_slower_pace_is_used():
    closes = dict(CLOSES, other=_runs(5, 2.0, ago=1, step=1))
    b = _basis("zakcode", closes, {"claude-code": 2, "other": 2}, NOW)
    assert b["rate_per_hour"] == (33 + 5) / 21.7
    assert b["fast_pace_hours"] == 2.0, "the fast path is never flattered"


# --- 3. a missing input disarms -------------------------------------------------

@pytest.mark.parametrize("own, closes, live, reason", [
    ("", CLOSES, {"claude-code": 5}, "this session's harness is unknown"),
    ("zakcode", dict(CLOSES, zakcode=_runs(4, 21.7, ago=30)), {"claude-code": 5},
     "the zakcode pace has fewer than 5 worker closes that began and ended in the last 72 h"),
    ("zakcode", dict(CLOSES, **{"claude-code": _runs(4, 1.2, ago=1)}), {"claude-code": 5},
     "no live session is measured faster"),
    ("claude-code", CLOSES, {"zakcode": 7}, "no live session is measured faster"),
    ("zakcode", CLOSES, {"zakcode": 7}, "no live session is measured faster"),
    ("zakcode", CLOSES, {"claude-code": 0}, "no live session is measured faster"),
    ("zakcode", dict(CLOSES, **{"claude-code": _runs(9, 1.2, ago=30)}), {"claude-code": 5},
     "no live faster session closed a goal a worker may take in the last 21.7 h"),
])
def test_every_missing_input_disarms_and_a_disarmed_forecast_takes(own, closes, live, reason):
    b = _basis(own, closes, live, NOW)
    assert (b["armed"], b["reason"]) == (False, reason)
    assert pf.forecast(1, b) == {"decision": "take", "k": 1, "reason": reason}


# --- 4. paces from the world queue ------------------------------------------------

def _goal(gid, *, start, hours, harness="zakcode", role="worker", status="completed", sid=None,
          **fields):
    end = datetime.fromisoformat(start) + timedelta(hours=hours)
    goal = {"id": gid, "status": status, "started": start,
            "completed_at": end.strftime("%Y-%m-%dT%H:%M:%S"),
            "completed_by_role": role, "completed_by_harness": harness, **fields}
    if sid:
        # The usual close: the session that ran the goal closes it. A sweep passes its own
        # executed_by_sid, which wins.
        goal.setdefault("completed_by_sid", sid)
        goal.setdefault("executed_by_sid", sid)
    return goal


def _view(paces):
    """{harness: (median hours, n)} of harness_paces' result, the part most tests read."""
    return {h: (p["median_hours"], p["n"]) for h, p in paces.items()}


def _world(tmp_path, live_goals, archive_goals=()):
    world = tmp_path / "world"
    world.mkdir()
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-1", "goals": list(live_goals)}) + "\n", encoding="utf-8")
    if archive_goals:
        (world / "aspirations-archive.jsonl").write_text(
            json.dumps({"id": "asp-0", "goals": list(archive_goals)}) + "\n", encoding="utf-8")
    return world


def test_worker_closes_and_paces_come_from_stamped_worker_closes(tmp_path):
    s = "2026-10-01T00:00:00"
    no_start = _goal("g-1-10", start=s, hours=1)
    no_start.pop("started")
    world = _world(tmp_path, [
        _goal("g-1-01", start=s, hours=1), _goal("g-1-02", start=s, hours=2),
        _goal("g-1-03", start=s, hours=90),           # one long tail does not move a median
        _goal("g-1-04", start=s, hours=1, harness="claude-code"),
        _goal("g-1-05", start=s, hours=500, role=""),           # not a worker close
        _goal("g-1-06", start=s, hours=500, harness=""),        # unstamped: unknown
        _goal("g-1-07", start=s, hours=500, status="pending"),  # not closed
        dict(_goal("g-1-08", start=s, hours=1), completed_at="not a time"),
        dict(_goal("g-1-09", start=s, hours=1), completed_at=s),  # zero length
        no_start,
    ])
    closes, by_session = pf.read_closes(world)
    assert {h: len(v) for h, v in closes.items()} == {"zakcode": 5, "claude-code": 1}, \
        "g-1-09 and g-1-10 are closes: throughput, though they carry no duration"
    assert _view(pf.harness_paces(closes, datetime(2026, 10, 2))) == {
        "claude-code": (1.0, 1), "zakcode": (2.0, 3)}
    assert by_session == {}, "no session was asked for"


def test_the_archive_counts_and_the_live_record_wins_a_goal_in_both(tmp_path):
    s = "2026-09-20T00:00:00"
    world = _world(tmp_path,
                   [_goal("g-2-01", start=s, hours=4)],
                   [_goal("g-2-01", start=s, hours=400), _goal("g-2-02", start=s, hours=6)])
    paces = pf.harness_paces(pf.read_closes(world)[0], datetime(2026, 9, 21))
    assert _view(paces) == {"zakcode": (5.0, 2)}


def test_session_closes_are_the_asked_sessions_closes_of_work_a_worker_may_take(tmp_path):
    """R's input: by the sid of the session that ran each goal, and only goals a worker may take,
    marked for one or closed by one. The reducer's own closes carry no role or harness stamp, so
    its close of an unmarked goal says nothing and counts for nobody, and a goal only the reducer
    may take never counts, whoever closed it. "Marked" is worker_execute's verdict, not the role
    field alone: a skill a worker may run marks a goal, and a reducer skill beside a worker role
    makes it reducer-only."""
    s = "2026-10-06T00:00:00"
    world = _world(tmp_path, [
        _goal("g-5-01", start=s, hours=1, sid="r1", role=None, harness=None,
              executable_by_role="worker"),
        _goal("g-5-02", start=s, hours=2, sid="r1", role=None, harness=None, skill="/reflect"),
        _goal("g-5-03", start=s, hours=3, sid="r1", role=None, harness=None,
              executable_by_role="reducer"),
        _goal("g-5-04", start=s, hours=4, sid="w1", harness="claude-code"),   # a worker's: counts
        _goal("g-5-05", start=s, hours=5, sid="w2", harness="claude-code"),   # not asked for
        _goal("g-5-06", start=s, hours=6, sid="r1", status="pending"),        # not closed
        _goal("g-5-07", start=s, hours=7, sid="r1", role=None, harness=None),  # unmarked
        _goal("g-5-08", start=s, hours=8, sid="w1", harness="claude-code", skill="/reflect"),
        _goal("g-5-09", start=s, hours=9, sid="r1", role=None, harness=None,
              executable_by_role="worker", skill="/reflect"),                 # contradicted
        _goal("g-5-10", start=s, hours=10, sid="r1", role=None, harness=None, skill="/tree"),
    ])
    closes, by_session = pf.read_closes(world, ["r1", "w1", ""])
    assert by_session == {"r1": [datetime(2026, 10, 6, 1, 0), datetime(2026, 10, 6, 10, 0)],
                          "w1": [datetime(2026, 10, 6, 4, 0)]}
    assert {h: len(v) for h, v in closes.items()} == {"claude-code": 3}, \
        "the paces still come from every stamped worker close, asked for or not"


def test_a_close_counts_for_the_session_that_ran_it(tmp_path):
    """A sweep that closes another session's work credits that session, never the sweeper, and a
    goal no session ran counts for none. The sweeper's own close is the control. Every goal is
    marked for a worker, so the crediting alone decides."""
    s = "2026-10-06T00:00:00"
    worker = {"role": None, "harness": None, "executable_by_role": "worker"}
    world = _world(tmp_path, [
        _goal("g-5-11", start=s, hours=1, sid="r1", **worker),
        _goal("g-5-12", start=s, hours=2, sid="r1", executed_by_sid="w1", **worker),
        _goal("g-5-13", start=s, hours=3, sid="r1", executed_by_sid=None, **worker),
    ])
    assert pf.read_closes(world, ["r1", "w1"])[1] == {
        "r1": [datetime(2026, 10, 6, 1, 0)], "w1": [datetime(2026, 10, 6, 2, 0)]}


def test_a_field_that_is_not_text_is_judged_never_raised(tmp_path):
    """goal_eligibility strips each field. A value that is not text reaches it as text and reads
    as unrecognised, its documented fallback, so one bad record cannot take a walk or R down."""
    for bad in ({"executable_by_role": True}, {"executable_by_role": ["worker"]}, {"source": 7},
                {"skill": ["/reflect"]}):
        assert pf._worker_word(dict(bad)) in {"eligible", "undetermined", "reducer-only"}, bad
    s = "2026-10-06T00:00:00"
    world = _world(tmp_path, [_goal("g-5-21", start=s, hours=1, sid="w1", executable_by_role=True)])
    assert pf.read_closes(world, ["w1"])[1] == {"w1": [datetime(2026, 10, 6, 1, 0)]}


def test_an_offset_timestamp_is_read_as_utc():
    assert pf._stamp("2026-10-07T02:00:00+02:00") == datetime(2026, 10, 7, 0, 0, 0)
    assert pf._stamp("2026-10-07T00:00:00Z") == datetime(2026, 10, 7, 0, 0, 0)
    assert pf._stamp(None) is None and pf._stamp("") is None


# --- 5. live Bodies ----------------------------------------------------------------

def _carrier(sid, *, agent="alpha", harness="claude-code", state="active", age_min=5):
    ts = (NOW - timedelta(minutes=age_min)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"agent": agent, "sid": sid,
            "doc": {"sid": sid, "ts": ts, "body_state": state, "harness": harness}}


def test_only_live_active_bodies_of_this_agent_with_a_harness_count():
    rows = [
        _carrier("s1"), _carrier("s2"), _carrier("s3", harness="zakcode"),
        _carrier("s4", state="parked"),           # takes nothing until it resumes
        _carrier("s5", state=""),                 # an interactive session, no Body manifest
        _carrier("s6", age_min=101),              # stale past the carrier window
        _carrier("s7", agent="bravo"),            # another agent's queue
        _carrier("s8", harness=""),               # no harness published yet
        _carrier("s9", state="closed-stale"),
        {"agent": "alpha", "sid": "s10", "doc": {}},
        "not a row",
    ]
    assert pf.live_sessions(rows, "alpha", NOW) == {"claude-code": ["s1", "s2"], "zakcode": ["s3"]}


def test_a_carrier_written_for_another_sid_is_not_its_bodys():
    row = _carrier("s1")
    row["doc"]["sid"] = "someone-else"
    assert pf.live_sessions([row], "alpha", NOW) == {}


def test_own_harness_is_what_this_sessions_carrier_publishes():
    rows = [_carrier("s1", harness="claude-code"), _carrier("me", harness="zakcode")]
    assert pf.own_harness(rows, "me") == "zakcode"
    assert pf.own_harness(rows, "absent") == ""
    assert pf.own_harness(rows, "") == ""


# --- 6. the wiring ------------------------------------------------------------------

def test_measure_basis_reads_carriers_and_closes_once_each(tmp_path, monkeypatch):
    import _paths
    import worker_stall
    old = (NOW - timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%S")
    recent = (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    world = _world(tmp_path, [_goal(f"g-3-{i:02d}", start=old, hours=20) for i in range(5)]
                   + [_goal(f"g-4-{i:02d}", start=recent, hours=1, harness="claude-code",
                            sid=("c1", "c2")[i % 2]) for i in range(5)])
    rows = [_carrier("me", harness="zakcode"), _carrier("c1"), _carrier("c2")]
    calls = []
    monkeypatch.setattr(worker_stall, "enumerate_carriers",
                        lambda root: (calls.append(root) or rows, {"read_via": "authoritative"}))
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    b = pf.measure_basis("alpha", "me", now=NOW)
    assert calls == [tmp_path / "agents"]
    assert b["armed"] and b["own_harness"] == "zakcode" and b["own_pace_hours"] == 20.0
    assert b["faster"] == {"claude-code": {"live": 2, "pace_hours": 1.0, "closed_in_window": 5}}
    assert b["rate_per_hour"] == 0.25 and b["carriers_read_via"] == "authoritative"
    assert pf.forecast(1, b)["decision"] == "yield"       # 1 / 0.25 + 1 = 5 < 20


# --- 7. the log ---------------------------------------------------------------------

def _walk(b, ks):
    """worker_view's census entries for HIGH rows at places `ks`."""
    out = []
    for k in ks:
        v = pf.forecast(k, b)
        out.append({"goal_id": f"g-9-{k:02d}", "k": k, "decision": v["decision"],
                    "fast_finish_hours": v.get("fast_finish_hours")})
    return out


def test_a_logged_walk_lets_a_reader_recompute_every_decision():
    b = dict(_basis("zakcode", CLOSES, {"claude-code": 11}, NOW), carriers_read_via="authoritative")
    path, decision, extra = pf.walk_firing(b, _walk(b, range(1, 41)))
    assert (path, decision) == ("yielded", "block")
    assert (extra["high_rows"], extra["yielded"]) == (40, 31)
    logged = extra["basis"]
    assert logged["carriers_read_via"] == "authoritative" and "error" not in logged
    for goal_id, k, fast_finish, logged_decision in extra["forecasts"]:
        fast = k / logged["rate_per_hour"] + logged["fast_pace_hours"]
        assert fast_finish == round(fast, 2)
        assert logged_decision == ("yield" if fast < logged["own_pace_hours"] else "take"), goal_id
    json.dumps(extra)  # the row is stored verbatim, so it must serialize


@pytest.mark.parametrize("walk_basis, ks, want", [
    (_basis("zakcode", CLOSES, {"claude-code": 11}, NOW), [40, 50], ("all_taken", "pass")),
    (_basis("claude-code", CLOSES, {"zakcode": 7}, NOW), [1, 2], ("disarmed", "noop")),
    ({"armed": False, "error": "OSError: boom", "reason": "forecast unavailable (OSError: boom)"},
     [1], ("measure_failed", "fail_open")),
])
def test_each_path_maps_to_its_decision(walk_basis, ks, want):
    path, decision, extra = pf.walk_firing(walk_basis, _walk(walk_basis, ks))
    assert (path, decision) == want and extra["decision_path"] == path
    assert extra["high_rows"] == len(ks)
    if not walk_basis.get("armed"):
        assert "forecasts" not in extra, "a disarmed walk took every row for the logged reason"
        assert extra["basis"]["reason"] == walk_basis["reason"]


def test_log_walk_writes_one_firing_under_the_registered_id(monkeypatch):
    import _gate_log
    seen = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **kw: seen.append((a, kw)))
    b = _basis("zakcode", CLOSES, {"claude-code": 11}, NOW)
    pf.log_walk(b, _walk(b, [1, 40]), caller=pf.WALK_CALLER)
    ((args, kwargs),) = seen
    assert args == (pf.GATE_ID, "block")
    assert kwargs["caller"] == "pace_forecast.py walk", "the row names the walk that logged it"
    assert kwargs["trigger_matched"] == "yielded" and kwargs["extra"]["yielded"] == 1


def test_log_walk_never_raises(monkeypatch):
    import _gate_log

    def boom(*_a, **_kw):
        raise OSError("spool unwritable")

    monkeypatch.setattr(_gate_log, "log", boom)
    pf.log_walk(_basis("zakcode", CLOSES, {"claude-code": 1}, NOW), [], caller=pf.WALK_CALLER)
    pf.log_walk({"armed": True}, None, caller=pf.WALK_CALLER)  # a malformed call is swallowed too


def test_the_gate_id_is_registered_and_every_decision_is_valid():
    import yaml
    import _gate_log
    registry = yaml.safe_load(
        (CORE_SCRIPTS.parent / "config" / "gates.yaml").read_text(encoding="utf-8"))
    entries = [g for g in registry["gates"] if g.get("id") == pf.GATE_ID]
    assert len(entries) == 1, f"{pf.GATE_ID} not registered exactly once"
    assert entries[0]["instrumented"] is True
    assert entries[0]["script"] == "core/scripts/pace_forecast.py"
    assert {s.get("file") for s in entries[0]["sites"]} == {
        "core/scripts/worker_execute.py", "core/scripts/pace_forecast.py"}, "both walks are sites"
    assert set(pf.DECISION_BY_PATH) == {"yielded", "all_taken", "disarmed", "measure_failed"}
    for path, decision in pf.DECISION_BY_PATH.items():
        assert decision in _gate_log._VALID_DECISIONS, f"{path} -> {decision}"


# --- 8. R counts sessions live now, and only work a worker may take () -----------

def test_a_stopped_sessions_closes_stop_counting():
    """The 33 closes came from seven sessions. With two of them live, R is those two's closes
    alone: the live count no longer stands in for the five that stopped."""
    ends = [close[1] for close in CLOSES["claude-code"]]
    sids = [f"w{i}" for i in range(7)]
    by_session = {sid: ends[i::7] for i, sid in enumerate(sids)}
    two = pf.basis("zakcode", CLOSES, {"claude-code": ["w0", "w1"]}, by_session, NOW)
    assert two["faster"]["claude-code"] == {"live": 2, "pace_hours": 1.2, "closed_in_window": 10}
    assert two["rate_per_hour"] == 10 / 21.7
    seven = pf.basis("zakcode", CLOSES, {"claude-code": sids}, by_session, NOW)
    assert seven["rate_per_hour"] == 33 / 21.7, "positive control: all seven live is the whole R"


def _morning(tmp_path, monkeypatch, *, reducer_work, reducer_state="active", workers_back=0):
    """2026-10-07 from 04:15Z: seven Claude Code workers stopped, the Claude Code reducer r1
    live, this zakcode Body measuring. `reducer_work` is what r1 closed in the window."""
    import _paths
    import worker_stall
    old = (NOW - timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%S")
    recent = (NOW - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%S")
    goals = ([_goal(f"g-6-{i:02d}", start=old, hours=21.7) for i in range(5)]
             + [_goal(f"g-7-{i:02d}", start=recent, hours=1.2, harness="claude-code",
                      sid=f"w{i % 7}") for i in range(33)]
             + [_goal(f"g-8-{i:02d}", start=recent, hours=1, role=None, harness=None, sid="r1",
                      **fields) for i, fields in enumerate(reducer_work)])
    world = _world(tmp_path, goals)
    rows = ([_carrier("me", harness="zakcode"), _carrier("r1", state=reducer_state)]
            + [_carrier(f"w{i}", age_min=5 if i < workers_back else 300) for i in range(7)])
    monkeypatch.setattr(worker_stall, "enumerate_carriers",
                        lambda root: (rows, {"read_via": "authoritative"}))
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    return pf.measure_basis("alpha", "me", now=NOW)


ONLY_THE_REDUCERS = [{"skill": "/reflect"}, {"executable_by_role": "reducer"}, {"skill": "/reflect"}]
# What a reducer mostly closes: goals with neither a skill nor a role.
UNMARKED = [{}, {"skill": None}, {}]
MARKED_FOR_A_WORKER = [{"executable_by_role": "worker"}] * 3
# r1 closes three goals the stopped workers w0..w2 ran: a sweep.
SWEPT = [{"executed_by_sid": f"w{i}", "executable_by_role": "worker"} for i in range(3)]
SWEPT_UNMARKED = [{"executed_by_sid": f"w{i}"} for i in range(3)]
NOTHING_CLOSED = "no live faster session closed a goal a worker may take in the last 21.7 h"


@pytest.mark.parametrize("reducer_work, reducer_state, workers_back, live, closed, reason", [
    # The first version stayed armed on both, on the stopped workers' 33 closes; the second on
    # the reducer's closes of unmarked goals, which say nothing about a worker's places.
    (ONLY_THE_REDUCERS, "active", 0, 1, 0, NOTHING_CLOSED),
    (UNMARKED, "active", 0, 1, 0, NOTHING_CLOSED),
    (MARKED_FOR_A_WORKER, "active", 0, 1, 3, None),  # the reducer counts for goals marked so
    (UNMARKED, "parked", 0, None, None, "no live session is measured faster"),
    (ONLY_THE_REDUCERS, "active", 1, 2, 5, None),    # one worker back: its five closes
    # A sweep counts for whoever ran each goal: nobody live, then w0 for the one it ran...
    (SWEPT, "active", 0, 1, 0, NOTHING_CLOSED),
    (SWEPT, "active", 1, 2, 6, None),
    # ...and a sweep of an unmarked goal counts for nobody.
    (SWEPT_UNMARKED, "active", 1, 2, 5, None),
])
def test_the_morning_of_2026_10_07(tmp_path, monkeypatch, reducer_work, reducer_state,
                                   workers_back, live, closed, reason):
    b = _morning(tmp_path, monkeypatch, reducer_work=reducer_work, reducer_state=reducer_state,
                 workers_back=workers_back)
    if live is None:
        assert b["faster"] == {}
    else:
        assert b["faster"] == {"claude-code": {"live": live, "pace_hours": 1.2,
                                               "closed_in_window": closed}}
    if reason is not None:
        assert (b["armed"], b["reason"]) == (False, reason)
        assert pf.forecast(1, b)["decision"] == "take", "a disarmed forecast takes"
    else:
        assert b["armed"] and b["rate_per_hour"] == closed / 21.7


# --- 9. the reducer's walk () ------------------------------------------------------

def _full(i, *, priority="HIGH", **fields):
    """A full selector row, the reducer's shape: its priority only as raw's number. Marked for
    a worker, so the reducer may leave it to faster ones; executable_by_role=None gives the
    unmarked kind most goals are."""
    return {"goal_id": f"g-950-{i:02d}", "source": "world", "skill": None,
            "executable_by_role": "worker",
            "raw": {"priority": {"HIGH": 3, "MEDIUM": 2, "LOW": 1}[priority]}, **fields}


def _stub_pace(yield_through, calls=None):
    """pace(k) that yields places 1..yield_through and takes every later one."""
    def pace(k):
        if calls is not None:
            calls.append(k)
        if k <= yield_through:
            return {"decision": "yield", "k": k, "fast_finish_hours": float(k), "own_finish_hours": 20.0}
        return {"decision": "take", "k": k, "fast_finish_hours": 99.0, "own_finish_hours": 20.0}
    return pace


def test_the_reducer_walk_drops_yielded_high_rows_and_keeps_the_scorer_order():
    rows = [_full(0), _full(1, priority="MEDIUM"), _full(2), _full(3), _full(4)]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=3))
    assert [r["goal_id"] for r in kept] == ["g-950-01", "g-950-03", "g-950-04"]
    assert kept[0] is rows[1], "rows pass through as the selector wrote them"
    assert [(f["goal_id"], f["k"], f["decision"]) for f in census["forecasts"]] == [
        ("g-950-00", 1, "yield"), ("g-950-02", 3, "yield"), ("g-950-03", 4, "take")]
    assert (census["scorer_top"], census["scorer_top_yielded"], census["pace_yielded"]) == (
        "g-950-00", True, 2)
    assert census["rows"] == [{"goal_id": g} for g in ("g-950-01", "g-950-03", "g-950-04")]


def test_a_row_only_the_reducer_can_take_is_kept_never_forecast_and_never_a_place():
    calls = []
    rows = [_full(0, skill="/reflect"),               # a reducer lifecycle stage
            _full(1, executable_by_role="reducer"),   # declared reducer-only
            _full(2, source="agent"),                 # agent queue: open only on the claim box
            _full(3), _full(4)]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=1, calls=calls))
    assert calls == [1, 2], "the first row a worker may take is place 1"
    assert [r["goal_id"] for r in kept] == ["g-950-00", "g-950-01", "g-950-02", "g-950-04"]
    assert census["scorer_top_yielded"] is False and census["pace_yielded"] == 1


def test_the_reducer_never_leaves_an_unmarked_goal_to_the_workers():
    """Most goals carry neither a skill nor a role. If one is reducer-only work no field marks, a
    worker releases it, so leaving it would leave it to nobody: the reducer takes it unforecast.
    It is still a place k, so the marked row below it is forecast at place 2. The same rows
    marked for a worker are the control, and an unmarked MEDIUM row is a place k the same way."""
    calls = []
    rows = [_full(0, executable_by_role=None), _full(1)]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=9, calls=calls))
    assert (calls, kept, census["pace_yielded"]) == ([2], rows[:1], 1)
    calls.clear()
    kept, census = pf.reducer_view([_full(0), _full(1)], _stub_pace(yield_through=9, calls=calls))
    assert (calls, kept, census["pace_yielded"]) == ([1, 2], [], 2), "control: marked rows"
    calls.clear()
    rows = [_full(0, priority="MEDIUM", executable_by_role=None), _full(1)]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=9, calls=calls))
    assert calls == [2] and [r["goal_id"] for r in kept] == ["g-950-00"]


def test_after_a_yield_an_unmarked_high_row_is_kept_and_the_rows_below_it_are_judged():
    """A yield, then a row of every other kind, then a marked HIGH row. The rows a worker may not
    take or need not be forecast stay where they are, the unmarked HIGH row among them, and the
    marked HIGH row below them is still forecast, at place 4: an unforecast take proves nothing
    about later rows, only a forecast one does. Yielding through place 3 is the control, where
    place 4 is taken and the walk ends there."""
    rows = [_full(0), _full(1, priority="MEDIUM", executable_by_role=None),
            _full(2, executable_by_role="reducer"), _full(3, executable_by_role=None), _full(4)]
    calls = []
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=9, calls=calls))
    assert calls == [1, 4], "the unmarked HIGH row is place 3 and is never forecast"
    assert kept == rows[1:4]
    assert (census["scorer_top_yielded"], census["pace_yielded"]) == (True, 2)
    assert census["rows"] == [{"goal_id": r["goal_id"]} for r in rows[1:4]]
    calls.clear()
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=3, calls=calls))
    assert (calls, kept, census["pace_yielded"]) == ([1, 4], rows[1:], 1), "control: place 4 takes"


def test_the_walk_stops_judging_at_its_first_high_take(monkeypatch):
    """forecast() only grows with k, so after one HIGH take no later row can yield: the rest
    of the ranking passes through unjudged, which keeps the reducer's walk cheap."""
    judged = []
    real = pf._worker_word
    monkeypatch.setattr(pf, "_worker_word", lambda row: judged.append(row["goal_id"]) or real(row))
    rows = [_full(0, priority="MEDIUM"), _full(1), _full(2), _full(3, skill="/reflect")]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=0))
    assert judged == ["g-950-00", "g-950-01"] and kept == rows and census["walked"] == 2


def test_the_census_lists_at_most_census_rows_kept_rows():
    rows = [_full(i, priority="MEDIUM") for i in range(pf.CENSUS_ROWS + 5)]
    kept, census = pf.reducer_view(rows, _stub_pace(yield_through=0))
    assert len(kept) == len(rows) and len(census["rows"]) == pf.CENSUS_ROWS


def test_a_full_row_names_its_priority_through_raw():
    assert pf._priority({"raw": {"priority": 3}}) == "HIGH"
    assert pf._priority({"raw": {"priority": 2}}) == "MEDIUM"
    assert pf._priority({"priority": "high"}) == "HIGH"
    assert pf._priority({}) is None
    src = (CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    assert 'PRIORITY_MAP = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}' in src, "the mirrored map moved"
    assert pf._RAW_PRIORITY_NAMES == {3: "HIGH", 2: "MEDIUM", 1: "LOW"}


ARMED = {"own_harness": "zakcode", "own_pace_hours": 20.0, "window_hours": 20.0,
         "rate_per_hour": 1.0, "fast_pace_hours": 1.0, "armed": True,
         "faster": {"claude-code": {"live": 2, "pace_hours": 1.0, "closed_in_window": 20}},
         "reason": "live faster sessions closed 20 goal(s) a worker may take in the last 20 h, 2 live now"}
DISARMED = {"own_harness": "claude-code", "own_pace_hours": 1.2, "armed": False,
            "reason": "no live session is measured faster"}


def _run_walk(tmp_path, monkeypatch, capsys, raw, basis=ARMED, session=True, top=None):
    """walk_main on `raw` with a stand-in measurement and log; return (rc, stdout, stderr,
    census written or None, measurement calls, logged walks). session=False leaves the
    session dir uncreated; top is `walk --top N`."""
    import _paths
    measured, logged = [], []
    monkeypatch.setattr(pf, "measure_basis",
                        lambda agent, sid, now=None: measured.append((agent, sid)) or dict(basis))
    monkeypatch.setattr(pf, "log_walk", lambda b, f, *, caller: logged.append((b, f, caller)))
    sess = tmp_path / "sessions" / "sid-r"
    if session:
        sess.mkdir(parents=True)
    monkeypatch.setattr(_paths, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "sid-r")
    rc = pf.walk_main(raw.encode("utf-8"), top=top)
    cap = capsys.readouterr()
    census = sess / "select-census.json"
    doc = json.loads(census.read_text(encoding="utf-8")) if census.exists() else None
    return rc, cap.out, cap.err, doc, measured, logged


def _load_claim_gate():
    spec = importlib.util.spec_from_file_location("scorer_verdict_gate_t",
                                                  CORE_SCRIPTS / "scorer-verdict-gate.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def test_a_yielded_top_is_hidden_and_its_census_sanctions_the_claim_at_the_gate(
        tmp_path, monkeypatch, capsys):
    rows = [_full(0), _full(1, priority="MEDIUM"), _full(2), _full(3, skill="/reflect")]
    rc, out, err, doc, measured, logged = _run_walk(
        tmp_path, monkeypatch, capsys, json.dumps(rows, indent=2) + "\n")
    assert rc == 0 and [r["goal_id"] for r in json.loads(out)] == ["g-950-01", "g-950-03"]
    assert measured == [("alpha", "sid-r")], "one measurement per walk"
    assert "2 HIGH row(s) left to faster sessions" in err
    assert (doc["walker"], doc["sid"], doc["scorer_top"], doc["scorer_top_yielded"]) == (
        "reducer", "sid-r", "g-950-00", True)
    assert doc["pace"] == ARMED and logged == [(ARMED, doc["forecasts"], pf.WALK_CALLER)]
    # The consumer reads this census exactly as it reads a worker's.
    gate = _load_claim_gate()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    verdict = {"top_goal_id": "g-950-00", "ts": now.strftime("%Y-%m-%dT%H:%M:%S")}
    path, code, _msg, event = gate._classify(verdict, "g-950-01", "", now,
                                             census=doc, census_now=now)
    assert (path, code, event["code"]) == ("walk_yielded_top", 0, "pace-yield")
    path, code, _msg, _event = gate._classify(verdict, "g-950-01", "", now,
                                              census=dict(doc, scorer_top_yielded=False),
                                              census_now=now)
    assert (path, code) == ("unsanctioned_deviation", 2), "negative control: no yield, no sanction"
    # A yield binds the claim as well as the skip (): the walk's own census refuses the
    # claim of each goal it yielded, the top and the one below it, under any code but the audited
    # override, and still passes the row it kept.
    yielded = [f for f in doc["forecasts"] if f["decision"] == "yield"]
    assert [f["goal_id"] for f in yielded] == ["g-950-00", "g-950-02"]
    for entry in yielded:
        path, code, msg, event = gate._classify(verdict, entry["goal_id"], "", now,
                                                census=doc, census_now=now)
        assert (path, code, event) == ("claimed_yielded_goal", 2, None)
        assert msg.startswith(f"scorer-sovereignty: {entry['goal_id']} was left to faster sessions")
        assert f"k={entry['k']}" in msg and "against 20.0 h here" in msg and "the first is g-950-01" in msg
        assert gate._classify(verdict, entry["goal_id"], "meta-tiebreaker", now,
                              census=doc, census_now=now)[:2] == ("claimed_yielded_goal", 2)
        path, code, _msg, event = gate._classify(verdict, entry["goal_id"], "force-override", now,
                                                 census=doc, census_now=now)
        assert (path, code, event["code"]) == ("sanctioned_deviation", 0, "force-override")
    assert gate._classify(verdict, "g-950-03", "", now, census=doc, census_now=now)[:2] == (
        "walk_yielded_top", 0), "the kept rows are not refused"


def test_nothing_yielded_passes_the_selector_output_through_byte_for_byte(
        tmp_path, monkeypatch, capsys):
    """The everyday case: a Claude Code reducer, whose harness nothing beats. The pick's full
    rows print as json.dumps(indent=2) would print them, so the selector's brief `--top` shape,
    one compact row per line, is the one that shows a walk rewriting what it was given."""
    rows = [_full(0, priority="MEDIUM"), _full(1), _full(2)]
    raw = json.dumps(rows, indent=2) + "\n"
    rc, out, err, doc, measured, logged = _run_walk(tmp_path, monkeypatch, capsys, raw,
                                                    basis=DISARMED)
    assert (rc, out) == (0, raw)
    assert "HIGH-goal pace forecast: no live session is measured faster; 0 HIGH row(s)" in err
    assert (doc["scorer_top_yielded"], doc["pace_yielded"]) == (False, 0)
    assert len(logged) == 1 and logged[0][2] == pf.WALK_CALLER
    brief = "[\n" + ",\n".join(json.dumps(r) for r in rows) + "\n]\n"
    assert _run_walk(tmp_path / "brief", monkeypatch, capsys, brief, basis=DISARMED)[:2] == (
        0, brief)


def test_a_non_ascii_title_survives_both_paths(tmp_path, monkeypatch, capsys):
    """The walk writes UTF-8 bytes itself, so no console codec can refuse or rewrite a title."""
    title = "naïve — ünïcode ✓"
    raw = json.dumps([_full(0, priority="MEDIUM", title=title)], indent=2,
                     ensure_ascii=False) + "\n"
    assert _run_walk(tmp_path, monkeypatch, capsys, raw)[:2] == (0, raw)
    raw = json.dumps([_full(0), _full(1, priority="MEDIUM", title=title)], indent=2,
                     ensure_ascii=False) + "\n"
    rc, out, err, doc, measured, logged = _run_walk(tmp_path / "again", monkeypatch, capsys, raw)
    assert rc == 0 and [r["title"] for r in json.loads(out)] == [title]


def test_a_ranking_left_wholly_to_faster_sessions_reads_as_all_blocked(
        tmp_path, monkeypatch, capsys):
    """An empty list would read as an empty queue: the loop would generate work, re-check, find
    the yields again and re-enter at once. All-blocked sends it to the handler's wait instead."""
    rows = [_full(0, title="first"), _full(1)]
    rc, out, err, doc, measured, logged = _run_walk(
        tmp_path, monkeypatch, capsys, json.dumps(rows, indent=2) + "\n")
    report = json.loads(out)
    assert rc == 0 and report["all_blocked"] is True and report["candidates"] == []
    assert (report["blocked_count"], report["by_reason"]) == (2, {pf.YIELD_REASON: 2})
    assert [(b["goal_id"], b["title"], b["reason"]) for b in report["blocked_goals"]] == [
        ("g-950-00", "first", pf.YIELD_REASON), ("g-950-01", "", pf.YIELD_REASON)]
    assert report["blocked_goals"][0]["detail"] == (
        "faster sessions finish it first: in 2.0 h, against 20.0 h here")
    assert "2 HIGH row(s) left to faster sessions" in err
    assert (doc["scorer_top_yielded"], doc["rows"]) == (True, [])
    # Negative control: one row it may not judge keeps the list, and so the pick.
    rows.append(_full(2, priority="MEDIUM"))
    rc, out, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys,
                            json.dumps(rows, indent=2) + "\n")
    assert [r["goal_id"] for r in json.loads(out)] == ["g-950-02"]


def test_the_all_yielded_report_has_the_keys_goal_selector_gives_its_own():
    """aspirations-select and the all-blocked handler read the report by the selector's keys, so
    they are pinned to the selector's source, not to a copy of them."""
    src = (CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8")
    at = src.index('"all_blocked": True')
    block = src[src.rindex("print(json.dumps({", 0, at):src.index("}, indent=2))", at)]
    selector_keys = set(re.findall(r'"(\w+)":', block))
    assert {"all_blocked", "blocked_goals", "detail"} <= selector_keys, "the block was not found"
    census = {"forecasts": [{"goal_id": "g-950-00", "k": 1, "decision": "yield",
                             "fast_finish_hours": 2.0}]}
    report = pf.all_yielded_report([_full(0)], census, ARMED)
    assert set(report) | set(report["blocked_goals"][0]) == selector_keys


def test_the_all_blocked_report_passes_through_and_writes_no_census(tmp_path, monkeypatch, capsys):
    raw = json.dumps({"all_blocked": True, "blocked_count": 2, "by_reason": {}}) + "\n"
    assert _run_walk(tmp_path, monkeypatch, capsys, raw)[:2] == (0, raw)
    rc, out, err, doc, measured, logged = _run_walk(tmp_path / "again", monkeypatch, capsys, raw)
    assert (doc, measured, logged) == (None, [], [])


def test_a_walk_that_fails_shows_every_row(tmp_path, monkeypatch, capsys):
    """Nothing in the forecast may cost the reducer its pick: a failure prints a warning and
    passes the selector's output through, as before the forecast existed."""
    raw = json.dumps([_full(0), _full(1, priority="MEDIUM")], indent=2) + "\n"
    rc, out, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw)
    assert rc == 0 and out != raw, "control: this ranking yields its top"

    def boom(row):
        raise RuntimeError("eligibility unreadable")

    monkeypatch.setattr(pf, "_worker_word", boom)
    rc, out, err, doc, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys, raw)
    assert (rc, out, doc) == (0, raw, None)
    assert "[pace-walk] WARNING: the HIGH-goal pace forecast failed (RuntimeError" in err


def test_a_missing_session_dir_is_said_out_loud(tmp_path, monkeypatch, capsys):
    """write_select_census skips a missing dir in silence, and the claim gate then refuses a
    claim below the yielded top with nothing to say why, so the walk says it. The ranking and the
    logged walk are the control run's: a missing census costs the pick nothing."""
    raw = json.dumps([_full(0), _full(1, priority="MEDIUM")], indent=2) + "\n"
    rc, out, err, doc, _, logged = _run_walk(tmp_path, monkeypatch, capsys, raw)
    assert doc is not None and "no select census written" not in err, "control: the dir exists"
    rc, out_missing, err, doc, _, logged_missing = _run_walk(
        tmp_path / "again", monkeypatch, capsys, raw, session=False)
    assert (rc, doc) == (0, None)
    assert (out_missing, logged_missing) == (out, logged), "the control's ranking and log"
    assert "[pace-walk] WARNING: no select census written (FileNotFoundError: no session dir" in err


def test_the_walk_starts_on_the_standard_library_alone():
    """A module the forecast needs that will not import must fail inside walk_main's guard, so
    importing the walk itself pulls in nothing else. Loading one on use is the control."""
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import pace_forecast as pf; "
            "names = ('body_hold', 'worker_execute', 'worker_stall', '_paths', '_gate_log', '_ranking_summary'); "
            "print(sorted(m for m in names if m in sys.modules)); "
            "pf.live_sessions([], 'a', None); print('body_hold' in sys.modules)")
    r = subprocess.run([sys.executable, "-c", code, str(CORE_SCRIPTS)], env=env,
                       capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout.split()) == (0, ["[]", "True"]), r.stderr[-400:]


def _spy_subprocess(monkeypatch):
    import subprocess
    calls = []

    def run(argv, **_kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_the_all_yielded_route_leaves_the_selectors_marker(tmp_path, monkeypatch, capsys):
    """dry-spin-guard tells a handler that ran from a narrated one by the marker the route leaves
    (g-357-88), so the walk's all-blocked route leaves it, before the report prints."""
    calls = _spy_subprocess(monkeypatch)
    order = []
    real_write = pf._write
    monkeypatch.setattr(pf, "_write", lambda data: order.append(len(calls)) or real_write(data))
    monkeypatch.setenv("GOAL_SELECTOR_ALLBLOCKED_MARKER", "1")
    rc, out, *_ = _run_walk(tmp_path, monkeypatch, capsys,
                            json.dumps([_full(0), _full(1)], indent=2) + "\n")
    assert rc == 0 and json.loads(out)["all_blocked"] is True
    assert calls == [[sys.executable, str(CORE_SCRIPTS / "loop-state-bump-counters.py"),
                      "--all-blocked-marker"]]
    assert order == [1], "the marker is written before the report prints"
    calls.clear()
    rc, out, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys,
                            json.dumps([_full(0), _full(1, priority="MEDIUM")], indent=2) + "\n")
    assert isinstance(json.loads(out), list) and calls == [], "a kept row is a pick, not a route"


def test_under_pytest_the_marker_waits_for_its_opt_in(tmp_path, monkeypatch, capsys):
    """A fixture marker in a real deployment's loop_state would read as a live route, so pytest
    gets none unless it opts in, as goal-selector refuses it. The test above is the control."""
    calls = _spy_subprocess(monkeypatch)
    monkeypatch.delenv("GOAL_SELECTOR_ALLBLOCKED_MARKER", raising=False)
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys,
                                 json.dumps([_full(0)], indent=2) + "\n")
    assert json.loads(out)["all_blocked"] is True and calls == []
    assert "all_blocked marker SUPPRESSED under pytest" in err


def test_the_forecast_speaks_before_the_ranking(tmp_path, monkeypatch, capsys):
    """The full ranking can run to megabytes, and a line printed after it is the one a reader's
    view cuts, so the forecast's line goes first."""
    seen = []
    real_write = pf._write

    def spy(data):
        seen.append(capsys.readouterr().err)
        real_write(data)

    monkeypatch.setattr(pf, "_write", spy)
    _run_walk(tmp_path, monkeypatch, capsys,
              json.dumps([_full(0), _full(1, priority="MEDIUM")], indent=2) + "\n")
    assert len(seen) == 1 and "HIGH-goal pace forecast" in seen[0]


@pytest.mark.parametrize("raw, says", [("", "no selector output"), ("  \n", "no selector output"),
                                       ("[{not json", "is not JSON")])
def test_no_selector_output_fails_and_never_reads_as_an_empty_queue(
        raw, says, tmp_path, monkeypatch, capsys):
    rc, out, err, doc, measured, logged = _run_walk(tmp_path, monkeypatch, capsys, raw)
    assert (rc, out, doc, measured) == (3, "", None, []) and "[pace-walk] FATAL" in err
    assert says in err


def test_the_command_line_takes_walk_and_nothing_else():
    import os
    import subprocess
    # The whole MIND_ namespace goes (rb-2312): an inherited agent and sid would aim the
    # child's census write and gate log at a live session.
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    script = str(CORE_SCRIPTS / "pace_forecast.py")
    ok = subprocess.run([sys.executable, script, "walk"], input="[]\n", env=env,
                        capture_output=True, text=True, timeout=60)
    assert (ok.returncode, ok.stdout) == (0, "[]\n")
    bad = subprocess.run([sys.executable, script], input="[]\n", env=env,
                         capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and "usage" in bad.stderr


def _selector_calls(skill):
    """Every line of a skill that runs the selector, in any spelling (`Bash: goal-selector.sh`,
    `bash core/scripts/goal-selector.sh`, a direct goal-selector.py), comment mark stripped."""
    text = (CORE_SCRIPTS.parent.parent / ".claude" / "skills" / skill
            / "SKILL.md").read_text(encoding="utf-8")
    return [ln.strip().lstrip("#").strip() for ln in text.splitlines()
            if "goal-selector" in ln and ("Bash:" in ln or "bash " in ln)]


def test_the_reducers_pick_pipes_the_selector_through_the_walk():
    """The call site is where this class of change goes wrong (guard-2783), so it is pinned: the
    skill's one selector call is the pipe, exactly. It asks for the --top brief (inventory item
    371): the pick reads only the first rows, and the full ranking runs to megabytes. It also
    asks the walk to run the partner-held filter on the rows shown (inventory item 455)."""
    calls = _selector_calls("aspirations-select")
    assert calls == [("Bash: goal-selector.sh | py -3 core/scripts/pace_forecast.py walk --top 15"
                      " --partner-filter")]


def test_the_all_blocked_re_checks_ask_through_the_same_walk():
    """A raw re-check would list the yields as new work and send the loop straight back to a
    pick that hides them again (the dry spin of g-115-2084). So every selector call in the
    handler is the walk's pipe, exactly, or the `blocked` listing, which picks nothing."""
    piped = "Bash: goal-selector.sh | py -3 core/scripts/pace_forecast.py walk"
    calls = _selector_calls("aspirations-all-blocked")
    assert sorted(set(calls)) == ["Bash: goal-selector.sh blocked", piped]
    assert calls.count(piped) == 4



# --- 9b. `walk --top N`: the reducer's pick reads a brief, the census still covers every row ---

def _rich(i, **fields):
    """A full selector row with the fields the brief keeps and the ones it drops."""
    row = _full(i, priority="MEDIUM", aspiration_id="asp-950", category="infra",
                title=f"goal {i}", score=float(20 - i), recurring=False, routed_to_me=False,
                intended_agent=None, cross_world_origin=None,
                breakdown={"urgency": 2.5, "noise": -0.25, "zero": 0.0, "value": 1.0, "age": 0.5},
                exploration_params={"epsilon": 0.85}, tags=["t"], progress_note="long note")
    row.update(fields)
    return row


def test_walk_top_prints_a_brief_of_the_first_rows_in_the_scorers_order(
        tmp_path, monkeypatch, capsys):
    rows = [_rich(0, reducer_only_pick=True, invocations_since_pick=4, score=1.0),
            _rich(1, title="x" * 200, recurring=True), _rich(2, cross_world_origin="i@w"),
            _rich(3, recurring=True), _rich(4), _rich(5)]
    rc, out, err, doc, *_ = _run_walk(tmp_path, monkeypatch, capsys,
                                      json.dumps(rows, indent=2) + "\n", basis=DISARMED, top=3)
    brief = json.loads(out)
    assert rc == 0 and [r["goal_id"] for r in brief] == ["g-950-00", "g-950-01", "g-950-02"], \
        "index 0 is the hoisted pick even though it scores lowest: never re-sorted (guard-5135)"
    assert len(out.splitlines()) == 5, "one compact row per line between the brackets"
    assert set(brief[1]) == set(pf._BRIEF_KEYS) | {"priority", "why"}
    assert brief[0]["reducer_only_pick"] is True and "invocations_since_pick" not in brief[0]
    assert (brief[0]["aspiration_id"], brief[0]["category"], brief[0]["priority"]) == (
        "asp-950", "infra", "MEDIUM")
    assert brief[0]["why"] == "urgency +2.5, value +1, age +0.5"
    assert len(brief[1]["title"]) == 160 and brief[1]["title"].endswith("...")
    assert brief[2]["cross_world_origin"] == "i@w"
    assert brief[2]["badge"] == "[foreign: i@w]" and "badge" not in brief[1], \
        "only the row that needs a badge carries one (item 427)"
    assert ("[pace-walk] --top 3: showing 3 of 6 rows in the scorer's order (index 0 is the "
            "pick); 2 of 6 recurring (--recurring 2/6).") in err
    assert "[pace-walk] 3 candidates; ranked list follows on stdout" in err, \
        "the ranking summary names the rows printed, as it does without --top"
    assert err.index("[pace-walk] 3 candidates") < err.index("--top 3: showing")
    assert doc["rows"] == [{"goal_id": r["goal_id"]} for r in rows], "the census lists every row"


# --- 9c. the badge: the text aspirations-select's display hints built by hand before item 427 ---
# Those hints read: append " [foreign: {cross_world_origin}]" when that field is non-null
# (), and " [routed to YOU (owner: {source.split(':',1)[1]})]" when routed_to_me is true
# (). Each case below is one row kind: its fields, then the badge those rules gave
# (None: no badge, and so no `badge` key).
_XW = "ident@other-world"
_BADGE_CASES = [
    ("native", dict(cross_world_origin=None, routed_to_me=False), None),
    ("no routing fields at all", {}, None),
    ("routed_to_me null", dict(routed_to_me=None), None),
    ("foreign", dict(cross_world_origin=_XW), f"[foreign: {_XW}]"),
    ("foreign, kept as written", dict(cross_world_origin=" i@w "), "[foreign:  i@w ]"),
    ("routed to me", dict(source="cross-agent:bravo", routed_to_me=True),
     "[routed to YOU (owner: bravo)]"),
    ("routed, owner past the first colon", dict(source="cross-agent:bravo:x", routed_to_me=True),
     "[routed to YOU (owner: bravo:x)]"),
    ("cross-agent source, routed_to_me false", dict(source="cross-agent:bravo", routed_to_me=False),
     None),
    ("foreign and routed", dict(cross_world_origin=_XW, source="cross-agent:bravo",
                                routed_to_me=True),
     f"[foreign: {_XW}] [routed to YOU (owner: bravo)]"),
]


@pytest.mark.parametrize("kind,fields,badge", _BADGE_CASES, ids=[c[0] for c in _BADGE_CASES])
def test_the_badge_is_the_text_the_display_hints_gave(kind, fields, badge):
    row = _full(1, **fields)
    (brief,) = pf.brief_rows([row], 1)
    assert brief.get("badge") == badge, kind
    assert ("badge" in brief) is (badge is not None), "a row that needs no badge has no key"
    assert "badge_note" not in brief, "every field here is readable"


def test_a_row_that_needs_no_badge_is_byte_identical_to_the_brief_before_item_427():
    """Every consumer of the brief (the walk's stdout, the kept-rows file, rows --ids, the
    partner-held and batch-plan filters) sees a native row exactly as before: the literal is the
    row the brief printed at f3ae54a0e8, key order included."""
    row = _full(7, priority="MEDIUM", aspiration_id="asp-950", category="infra", title="goal 7",
                score=13.0, recurring=False, routed_to_me=False, intended_agent=None,
                cross_world_origin=None, reducer_only_pick=True, tags=["t"],
                breakdown={"urgency": 2.5, "noise": -0.25, "value": 1.0})
    (brief,) = pf.brief_rows([row], 1)
    assert json.dumps(brief, ensure_ascii=False) == (
        '{"goal_id": "g-950-07", "aspiration_id": "asp-950", "source": "world", '
        '"title": "goal 7", "category": "infra", "skill": null, "score": 13.0, '
        '"recurring": false, "routed_to_me": false, "intended_agent": null, '
        '"cross_world_origin": null, "priority": "MEDIUM", "reducer_only_pick": true, '
        '"why": "urgency +2.5, value +1, noise -0.25"}')
    badged = pf.brief_rows([dict(row, cross_world_origin=_XW)], 1)[0]
    assert list(badged)[-1] == "badge", "control: a badge goes last, after every older key"


_UNREADABLE = [
    ("empty origin", dict(cross_world_origin=""), None, "cross_world_origin is ''"),
    ("origin not a string", dict(cross_world_origin={"world": "w"}), None,
     "cross_world_origin is {'world': 'w'}"),
    ("routed, source not cross-agent", dict(source="world", routed_to_me=True), None,
     "routed_to_me is true but source is 'world'"),
    ("routed, no owner", dict(source="cross-agent:", routed_to_me=True), None,
     "source is 'cross-agent:'"),
    ("routed, source null", dict(source=None, routed_to_me=True), None, "source is None"),
    ("routed_to_me not a boolean", dict(source="cross-agent:bravo", routed_to_me="yes"), None,
     "routed_to_me is 'yes', neither true nor false"),
    ("foreign readable, routing not", dict(cross_world_origin=_XW, source="world",
                                           routed_to_me=True),
     f"[foreign: {_XW}]", "source is 'world'"),
]


@pytest.mark.parametrize("kind,fields,badge,note", _UNREADABLE, ids=[c[0] for c in _UNREADABLE])
def test_an_unreadable_field_gets_a_note_and_no_guessed_badge(kind, fields, badge, note):
    (brief,) = pf.brief_rows([_full(1, **fields)], 1)
    assert brief.get("badge") == badge, kind
    assert note in brief["badge_note"], kind


def test_the_kept_rows_carry_the_badge_for_rows_ids(tmp_path, monkeypatch, capsys):
    """rows --ids answers from the saved brief, so a goal past the cut keeps its badge."""
    rows = [_rich(0), _rich(1), _rich(2, source="cross-agent:bravo", routed_to_me=True)]
    _run_walk(tmp_path, monkeypatch, capsys, json.dumps(rows) + "\n", basis=DISARMED, top=1)
    assert pf.rows_main(["g-950-02", "g-950-01"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert [r.get("badge") for r in got] == [None, "[routed to YOU (owner: bravo)]"]
    assert "badge" not in got[0]


def test_the_full_rows_fallback_says_how_to_badge(tmp_path, monkeypatch, capsys):
    """When the brief cannot be built the full rows print with no `badge`, so the warning
    carries the two rules the select skill no longer does."""
    monkeypatch.setattr(pf, "brief_rows", lambda rows, n: 1 / 0)
    err = _run_walk(tmp_path, monkeypatch, capsys, json.dumps([_rich(0)]) + "\n",
                    basis=DISARMED, top=1)[2]
    assert "with no `badge`" in err and "[foreign: <it>]" in err
    assert "[routed to YOU (owner: <source after 'cross-agent:'>)]" in err


def test_the_select_skill_appends_the_printed_badge():
    """The rendering rules live in brief_rows now; the skill keeps only what a badge means."""
    text = (CORE_SCRIPTS.parent.parent / ".claude" / "skills" / "aspirations-select"
            / "SKILL.md").read_text(encoding="utf-8")
    assert "append its `badge`" in text and "badge_note" in text
    # A walk without --top prints the full rows, which carry no badge, so every re-run keeps --top.
    assert "re-run this pipe with a larger --top before" in text
    assert "split(':',1)" not in text and "{cross_world_origin}]" not in text


def test_walk_top_writes_the_census_and_log_a_walk_without_it_writes(
        tmp_path, monkeypatch, capsys):
    """The claim gate reads the census, so --top changes what prints and nothing else: the same
    forecasts, the same kept rows, the same logged walk. The recurring count is over the rows
    kept, not the rows shown and not the yielded ones."""
    rows = [_rich(0, recurring=True, raw={"priority": 3}), _rich(1, recurring=True),
            _rich(2), _rich(3, recurring=True), _rich(4, recurring=True)]
    raw = json.dumps(rows, indent=2) + "\n"
    rc, out_full, _, full, _, logged_full = _run_walk(tmp_path, monkeypatch, capsys, raw)
    rc_top, out, err, doc, _, logged = _run_walk(tmp_path / "top", monkeypatch, capsys, raw,
                                                 top=2)
    assert (rc, rc_top) == (0, 0) and full["scorer_top_yielded"] is True, "control: the top yields"
    assert {k: v for k, v in doc.items() if k != "ts"} == {k: v for k, v in full.items() if k != "ts"}
    assert logged == logged_full
    assert [r["goal_id"] for r in json.loads(out)] == [r["goal_id"]
                                                       for r in json.loads(out_full)[:2]]
    assert "showing 2 of 4 rows" in err and "3 of 4 recurring" in err
    assert "1 HIGH row(s) left to faster sessions" in err


def test_walk_top_passes_the_reports_through_unchanged(tmp_path, monkeypatch, capsys):
    """Neither the selector's all-blocked object nor the walk's all-yielded report is a ranking,
    so --top cuts neither and adds no slice line."""
    raw = json.dumps({"all_blocked": True, "blocked_count": 2, "by_reason": {}}) + "\n"
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw, top=1)
    assert (rc, out) == (0, raw) and "--top" not in err
    yielded = json.dumps([_full(0), _full(1)], indent=2) + "\n"
    full = _run_walk(tmp_path / "full", monkeypatch, capsys, yielded)[1]
    rc, out, err, *_ = _run_walk(tmp_path / "top", monkeypatch, capsys, yielded, top=1)
    assert rc == 0 and out == full and json.loads(out)["all_blocked"] is True
    assert "--top" not in err


def test_walk_top_on_an_empty_ranking_prints_an_empty_list(tmp_path, monkeypatch, capsys):
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, "[]\n", top=5)
    assert (rc, out) == (0, "[]\n") and "showing 0 of 0 rows" in err


@pytest.mark.parametrize("raw", ["", "  \n", "[{not json"])
def test_walk_top_on_unreadable_input_fails_and_prints_no_brief(raw, tmp_path, monkeypatch, capsys):
    """An unreadable selector run must never read as an empty or short queue, --top or not."""
    rc, out, err, doc, measured, _ = _run_walk(tmp_path, monkeypatch, capsys, raw, top=5)
    assert (rc, out, doc, measured) == (3, "", None, []) and "[pace-walk] FATAL" in err


def test_a_brief_that_cannot_be_built_shows_every_row_in_full(tmp_path, monkeypatch, capsys):
    rows = [_rich(0), _rich(1), _rich(2)]
    raw = json.dumps(rows, indent=2) + "\n"
    rc, out, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw, basis=DISARMED, top=1)
    assert len(json.loads(out)) == 1, "control: the brief builds"

    def boom(rows, n):
        raise RuntimeError("bad row")

    monkeypatch.setattr(pf, "brief_rows", boom)
    rc, out, err, doc, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys, raw,
                                      basis=DISARMED, top=1)
    assert (rc, out) == (0, raw), "every full row, never an empty or partial list"
    assert "[pace-walk] WARNING: --top 1: no brief (RuntimeError: bad row)" in err
    assert "[pace-walk] 3 candidates" in err and "showing" not in err
    assert doc["rows"] == [{"goal_id": r["goal_id"]} for r in rows]


def test_a_failed_forecast_under_top_still_prints_the_brief_of_every_row(
        tmp_path, monkeypatch, capsys):
    raw = json.dumps([_rich(0), _rich(1), _rich(2)], indent=2) + "\n"

    def boom(row):
        raise RuntimeError("eligibility unreadable")

    monkeypatch.setattr(pf, "_worker_word", boom)
    rc, out, err, doc, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw, top=2)
    assert rc == 0 and doc is None
    assert [r["goal_id"] for r in json.loads(out)] == ["g-950-00", "g-950-01"]
    assert "showing 2 of 3 rows" in err
    assert "forecast failed (RuntimeError: eligibility unreadable); no row was dropped" in err


def test_rows_answers_for_a_goal_past_the_cut(tmp_path, monkeypatch, capsys):
    """Phases 2.03 and 2.07 ask about goals by id. With only the first rows shown, a pinned or
    directive-targeted goal past the cut is still a candidate and must read as one (guard-1310);
    a goal the walk left to faster sessions must not."""
    rows = [_rich(0, raw={"priority": 3}), _rich(1), _rich(2, recurring=True),
            _rich(3, title="y" * 200)]
    out = _run_walk(tmp_path, monkeypatch, capsys, json.dumps(rows) + "\n", top=1)[1]
    assert [r["goal_id"] for r in json.loads(out)] == ["g-950-01"], \
        "control: the top yields and one row shows"
    assert pf.rows_main(["g-950-03", "g-950-02"]) == 0
    cap = capsys.readouterr()
    got = json.loads(cap.out)
    assert [r["goal_id"] for r in got] == ["g-950-02", "g-950-03"], "the scorer's order, not the asker's"
    assert got[0]["recurring"] is True and len(got[1]["title"]) == 160 and "not kept" not in cap.err
    assert pf.rows_main(["g-950-00", "g-950-99"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "[]\n" and "not kept by the walk" in cap.err
    assert "g-950-00, g-950-99" in cap.err


def test_rows_never_answers_from_a_walk_that_is_not_this_one(tmp_path, monkeypatch, capsys):
    """No walk, an old walk, a walk that kept nothing, or no session bound: all are "unknown"
    (exit 3, nothing on stdout), never an empty list, which would read as "not a candidate"."""
    raw = json.dumps([_rich(0), _rich(1)]) + "\n"
    _run_walk(tmp_path, monkeypatch, capsys, raw, basis=DISARMED)
    kept = tmp_path / "sessions" / "sid-r" / pf.KEPT_ROWS_FILENAME

    def ask():
        rc = pf.rows_main(["g-950-01"])
        cap = capsys.readouterr()
        return rc, cap.out, "UNKNOWN" in cap.err

    unknown = (3, "", True)
    assert not kept.exists() and ask() == unknown, "a walk without --top saves nothing"
    assert pf.walk_main(raw.encode(), top=1) == 0
    capsys.readouterr()
    assert ask()[0] == 0, "control"
    doc = json.loads(kept.read_text(encoding="utf-8"))
    kept.write_text(json.dumps(dict(doc, ts=doc["ts"] - pf.KEPT_ROWS_MAX_AGE_S - 1)), encoding="utf-8")
    assert ask() == unknown, "an old walk"
    assert pf.walk_main(raw.encode(), top=1) == 0
    assert pf.walk_main(json.dumps({"all_blocked": True}).encode(), top=1) == 0
    capsys.readouterr()
    assert not kept.exists() and ask() == unknown, "the all-blocked report took the old rows away"
    for bad in (b"", b"not json"):
        assert pf.walk_main(raw.encode(), top=1) == 0
        assert kept.exists(), "control"
        assert pf.walk_main(bad, top=1) == 3
        capsys.readouterr()
        assert not kept.exists() and ask() == unknown, "a walk that failed took the old rows away"
    monkeypatch.delenv("MIND_SID")
    assert ask() == unknown, "no session bound"


def test_the_saved_walk_says_how_many_rows_it_showed_and_a_full_walk_drops_it(
        tmp_path, monkeypatch, capsys):
    """load_kept_rows gives every kept row and the N the walk showed: the select filters read
    the rows shown (partner-held-goals --from-walk) and look ids up (select-batch-plan
    --ranked-ids) from it. A later walk without --top shows every row and saves none, so it must
    take the last --top walk's rows away: those filters would read rows it did not show."""
    raw = json.dumps([_rich(0), _rich(1), _rich(2)]) + "\n"
    _run_walk(tmp_path, monkeypatch, capsys, raw, basis=DISARMED, top=2)
    rows, top = pf.load_kept_rows()
    assert top == 2 and [r["goal_id"] for r in rows] == ["g-950-00", "g-950-01", "g-950-02"]
    assert pf.walk_main(raw.encode(), top=None) == 0
    capsys.readouterr()
    with pytest.raises(FileNotFoundError):
        pf.load_kept_rows()


def test_the_select_phases_look_past_the_rows_shown():
    """The two rules that name goals by id say where to look when a row is not among the 15."""
    text = (CORE_SCRIPTS.parent.parent / ".claude" / "skills" / "aspirations-select"
            / "SKILL.md").read_text(encoding="utf-8")
    assert "KEPT(ids) = Bash: py -3 core/scripts/pace_forecast.py rows --ids <ids>" in text
    lane = text.split("### Phase 2.03:", 1)[1].split("### Phase 2.05:", 1)[0]
    honor = text.split("### Phase 2.07:", 1)[1]
    assert "else in KEPT(lane.pin)" in lane and "else in KEPT(those ids)" in honor


def test_the_command_line_takes_walk_top_n():
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    script = str(CORE_SCRIPTS / "pace_forecast.py")
    rows = json.dumps([{"goal_id": "g-1", "recurring": True}, {"goal_id": "g-2"}])
    ok = subprocess.run([sys.executable, script, "walk", "--top", "1"], input=rows, env=env,
                        capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0 and [r["goal_id"] for r in json.loads(ok.stdout)] == ["g-1"]
    assert "showing 1 of 2 rows" in ok.stderr and "1 of 2 recurring" in ok.stderr
    r = subprocess.run([sys.executable, script, "rows", "--ids", "g-1"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert (r.returncode, r.stdout) == (3, "") and "UNKNOWN" in r.stderr, "no session bound"
    for bad in (["walk", "--top"], ["walk", "--top", "0"], ["walk", "--top", "x"],
                ["walk", "--top", "2", "extra"], ["walk", "--rows", "2"],
                ["rows"], ["rows", "--ids"], ["rows", "--ids", ", "]):
        r = subprocess.run([sys.executable, script, *bad], input=rows, env=env,
                           capture_output=True, text=True, timeout=60)
        assert (r.returncode, r.stdout) == (2, "") and "usage" in r.stderr, bad


# --- 9d. `walk --top N --partner-filter`: the walk runs select's partner-held filter (item 455) ---

def _stub_filter(monkeypatch, result, calls=None):
    """Replace the filter run with `result`: (rc, stdout, stderr), or an exception to raise."""
    def run():
        if calls is not None:
            calls.append(1)
        if isinstance(result, BaseException):
            raise result
        return result
    monkeypatch.setattr(pf, "_partner_filter_run", run)


def _filter_json(kept, dropped, **extra):
    return json.dumps({"kept": kept, "dropped": dropped, "partner_held_ids": [], **extra}) + "\n"


def _two_walks(tmp_path, monkeypatch, capsys, raw, top=3, basis=DISARMED):
    """(rc, stdout, stderr) of the same walk without and with --partner-filter."""
    import _paths
    monkeypatch.setattr(pf, "measure_basis", lambda agent, sid, now=None: dict(basis))
    monkeypatch.setattr(pf, "log_walk", lambda b, f, *, caller: None)
    (tmp_path / "sessions" / "sid-r").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_paths, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "sid-r")
    got = []
    for flag in (False, True):
        rc = pf.walk_main(raw.encode("utf-8"), top=top, partner_filter=flag)
        cap = capsys.readouterr()
        got.append((rc, cap.out, cap.err))
    return got


def test_without_the_flag_the_walk_never_runs_the_filter(tmp_path, monkeypatch, capsys):
    calls = []
    _stub_filter(monkeypatch, (0, _filter_json([], []), ""), calls)
    raw = json.dumps([_rich(i) for i in range(4)]) + "\n"
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw, basis=DISARMED, top=3)
    assert rc == 0 and calls == [] and "partner-held" not in err
    assert len(json.loads(out)) == 3, "control: the brief printed"


def test_the_flag_adds_the_partner_line_last_before_the_list_and_stdout_is_identical(
        tmp_path, monkeypatch, capsys):
    rows = [_rich(i, source="world") for i in range(4)]
    kept = [{"goal_id": "g-950-00"}]
    dropped = [{"goal_id": "g-950-01", "holder": "zeta"}, {"goal_id": "g-950-02", "holder": "bravo"}]
    _stub_filter(monkeypatch, (0, _filter_json(kept, dropped), ""))
    (rc0, out0, err0), (rc1, out1, err1) = _two_walks(
        tmp_path, monkeypatch, capsys, json.dumps(rows) + "\n")
    line = ("[pace-walk] partner-held: dropped g-950-01 (zeta), g-950-02 (bravo); "
            "kept 1 of 3 shown")
    assert (rc0, rc1) == (0, 0) and out1 == out0, "stdout is the walk's, byte for byte"
    assert err1 == err0 + line + "\n", "one line added, after every other [pace-walk] line"


def test_the_flag_reads_the_rows_this_walk_saved(tmp_path, monkeypatch, capsys):
    """The filter runs after the save: its --from-walk read sees this walk's rows."""
    seen = []

    def run():
        rows, top = pf.load_kept_rows()
        seen.append(([r["goal_id"] for r in rows[:top]], top))
        return 0, _filter_json([{"goal_id": g} for g in seen[0][0]], []), ""
    monkeypatch.setattr(pf, "_partner_filter_run", run)
    raw = json.dumps([_rich(i) for i in range(4)]) + "\n"
    err = _two_walks(tmp_path, monkeypatch, capsys, raw, top=2)[1][2]
    assert seen == [(["g-950-00", "g-950-01"], 2)]
    assert "[pace-walk] partner-held: dropped none; kept 2 of 2 shown" in err


def test_the_filters_error_keeps_every_row_and_says_why(tmp_path, monkeypatch, capsys):
    kept = [{"goal_id": "g-950-00"}, {"goal_id": "g-950-01"}]
    _stub_filter(monkeypatch, (0, _filter_json(kept, [], error="team-state-read.sh exit 1: x"), ""))
    err = _two_walks(tmp_path, monkeypatch, capsys, json.dumps([_rich(0), _rich(1)]) + "\n")[1][2]
    assert err.endswith("[pace-walk] partner-held: error team-state-read.sh exit 1: x: "
                        "every row kept\n")
    assert "dropped none" not in err


@pytest.mark.parametrize("result, reason", [
    ((3, "", "partner-held-goals: no saved walk (FileNotFoundError: x); pipe ...\n"),
     "rc 3: partner-held-goals: no saved walk (FileNotFoundError: x); pipe ..."),
    ((1, "", "Traceback (most recent call last):\n  boom\n"),
     "rc 1: Traceback (most recent call last):"),
    ((0, "", ""), "rc 0: no filter JSON on stdout"),
    ((0, "not json\n", "warn\n"), "rc 0: warn"),
    ((0, json.dumps([]) + "\n", ""), "rc 0: no filter JSON on stdout"),
    ((0, json.dumps({"kept": None, "dropped": []}) + "\n", ""), "rc 0: no filter JSON on stdout"),
    ((2, _filter_json([], []), ""), "rc 2: no filter JSON on stdout"),
    (TimeoutError("timed out after 120 s"), "TimeoutError: timed out after 120 s"),
])
def test_a_filter_that_cannot_answer_is_not_run_never_dropped_none(
        result, reason, tmp_path, monkeypatch, capsys):
    """A failed, silent or garbled run is NOT RUN with its reason, so select runs the filter
    itself; the walk's stdout and exit code are those of the walk without the flag."""
    _stub_filter(monkeypatch, result)
    rows = json.dumps([_rich(0), _rich(1)]) + "\n"
    (rc0, out0, err0), (rc1, out1, err1) = _two_walks(tmp_path, monkeypatch, capsys, rows)
    assert (rc1, out1) == (rc0, out0) == (0, out0)
    assert err1 == err0 + f"[pace-walk] partner-held: NOT RUN ({reason})\n"


def test_the_filter_runs_on_a_failed_forecast_but_not_on_a_report(tmp_path, monkeypatch, capsys):
    """A failed forecast still shows (and saves) a ranking, so the filter runs; a pass-through or
    the all-yielded report has no ranking to filter, and select returns before the filter."""
    calls = []
    _stub_filter(monkeypatch, (0, _filter_json([{"goal_id": "g-950-00"}], []), ""), calls)
    raw = json.dumps([_rich(0, raw={"priority": 3})]) + "\n"
    import _paths
    monkeypatch.setattr(_paths, "agent_session_dir", lambda agent, sid: tmp_path / sid)
    (tmp_path / "sid-r").mkdir()
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", "sid-r")
    with monkeypatch.context() as m:
        m.setattr(pf, "_worker_word", lambda row: 1 / 0)
        assert pf.walk_main(raw.encode(), top=1, partner_filter=True) == 0
    err = capsys.readouterr().err
    assert calls == [1] and "forecast failed (ZeroDivisionError" in err
    assert err.endswith("[pace-walk] partner-held: dropped none; kept 1 of 1 shown\n")
    assert pf.walk_main(json.dumps({"all_blocked": True}).encode(), top=1,
                        partner_filter=True) == 0
    assert calls == [1] and "partner-held" not in capsys.readouterr().err, "a pass-through"
    monkeypatch.setattr(pf, "measure_basis", lambda agent, sid, now=None: dict(ARMED))
    monkeypatch.setattr(pf, "log_walk", lambda b, f, *, caller: None)
    assert pf.walk_main(raw.encode(), top=1, partner_filter=True) == 0
    cap = capsys.readouterr()
    assert json.loads(cap.out)["all_blocked"] is True, "control: every row yielded"
    assert calls == [1] and "partner-held" not in cap.err, "the all-yielded report"


def test_the_filter_run_is_the_wrapper_from_walk_with_its_own_timeout(monkeypatch):
    import subprocess
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw.get("timeout")))
        return subprocess.CompletedProcess(argv, 0, "{}", "")
    monkeypatch.setattr(subprocess, "run", run)
    assert pf._partner_filter_run() == (0, "{}", "")
    (argv, timeout), = seen
    assert argv[-3:] == [(CORE_SCRIPTS / "partner-held-goals.sh").as_posix(), "filter",
                         "--from-walk"]
    assert timeout == 120


def test_the_command_line_takes_partner_filter_only_after_top_n():
    assert pf._cli_top(["walk"]) == (None, False)
    assert pf._cli_top(["walk", "--top", "15"]) == (15, False)
    assert pf._cli_top(["walk", "--top", "15", "--partner-filter"]) == (15, True)
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    script = str(CORE_SCRIPTS / "pace_forecast.py")
    for bad in (["walk", "--partner-filter"], ["walk", "--partner-filter", "--top", "1"],
                ["walk", "--top", "--partner-filter"], ["walk", "--top", "1", "--partner-filter",
                                                        "x"]):
        r = subprocess.run([sys.executable, script, *bad], input="[]\n", env=env,
                           capture_output=True, text=True, timeout=60)
        assert (r.returncode, r.stdout) == (2, "") and "usage" in r.stderr, bad
        assert "--partner-filter" in r.stderr

# --- 10. a thin sample cannot arm the forecast () --------------------------------------
#
# 2026-10-13T02:04:07 to 02:28:19: all 8 armed walks by Claude Code sessions read their own pace
# as 87.565 h against 9.706 h for zakcode and left 22 to 25 HIGH rows per walk to zakcode, the
# opposite of the measured order. The sample behind 87.565 was never logged and is gone, so the
# fixture below is the SHAPE that reading needs, not its data: a median over a handful of closes
# can read 87.565 h only when more than half of them ran at least that long, and a run that long
# began more than 72 h before it ended.

def _durations(*hours, ago=2.0):
    """One close per duration, all ending `ago` hours before NOW, as read_closes' triples."""
    end = NOW - timedelta(hours=ago)
    return [(end - timedelta(hours=h), end, f"g-t{i:02d}") for i, h in enumerate(hours)]


THIN = _durations(0.5, 0.8, 90, 95, 120)   # median 90 over all five; two began inside the window
ZAKCODE_SIX = _runs(6, 9.7, ago=2.0, step=6.0)   # zakcode closed six in the three days read


def test_a_thin_sample_dominated_by_long_first_claims_does_not_arm():
    spans = [(end - start).total_seconds() / 3600.0 for start, end, _gid in THIN]
    assert statistics.median(spans) == 90, "the fixture reads 90 h over every close, as before"
    b = _basis("claude-code", {"claude-code": THIN, "zakcode": ZAKCODE_SIX}, {"zakcode": 4}, NOW)
    assert b["own_pace_hours"] is None and b["armed"] is False
    assert b["reason"] == ("the claude-code pace has fewer than 5 worker closes that began and "
                           "ended in the last 72 h")
    assert pf.forecast(1, b)["decision"] == "take", "no pace, so the session keeps the old behaviour"
    sample = b["samples"]["claude-code"]
    assert (sample["n"], sample["min_hours"], sample["max_hours"]) == (2, 0.5, 0.8), \
        "only the two closes that began inside the window are the sample"


def test_the_same_harness_has_a_pace_once_its_window_sample_meets_the_rule():
    grown = {"claude-code": THIN + _runs(4, 1.0, ago=3.0, step=1.0), "zakcode": ZAKCODE_SIX}
    b = _basis("claude-code", grown, {"zakcode": 4}, NOW)
    assert (b["own_pace_hours"], b["samples"]["claude-code"]["n"]) == (1.0, 6)
    assert (b["armed"], b["reason"]) == (False, "no live session is measured faster")
    # The positive control: a zakcode walker beside the same Claude Code closes yields, which is
    # the order the 2026-10-13 reading inverted.
    z = _basis("zakcode", grown, {"claude-code": 2, "zakcode": 4}, NOW)
    assert z["armed"] and z["faster"]["claude-code"]["pace_hours"] == 1.0
    assert pf.forecast(1, z)["decision"] == "yield"


def test_the_2026_10_13_reading_does_not_arm_from_the_queue(tmp_path, monkeypatch):
    """The same shape read through the world queue and measure_basis: three Claude Code closes
    first claimed 92 to 122 h before NOW and closed two hours ago, beside two fresh ones."""
    import _paths
    import worker_stall

    def when(hours_ago):
        return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")

    cc = dict(harness="claude-code", sid="c1")
    goals = [_goal("g-10-00", start=when(2.5), hours=0.5, **cc),
             _goal("g-10-01", start=when(2.8), hours=0.8, **cc),
             _goal("g-10-02", start=when(92), hours=90, **cc),
             _goal("g-10-03", start=when(97), hours=95, **cc),
             _goal("g-10-04", start=when(122), hours=120, **cc)]
    goals += [_goal(f"g-11-{i:02d}", start=when(2 + 9.7 + 6 * i), hours=9.7, harness="zakcode",
                    sid=("z1", "z2")[i % 2]) for i in range(6)]
    world = _world(tmp_path, goals)
    closes, _by_session = pf.read_closes(world)
    assert statistics.median([(e - s).total_seconds() / 3600.0
                              for s, e, _gid in closes["claude-code"]]) == 90.0
    rows = [_carrier("me", harness="claude-code"), _carrier("z1", harness="zakcode"),
            _carrier("z2", harness="zakcode")]
    monkeypatch.setattr(worker_stall, "enumerate_carriers",
                        lambda root: (rows, {"read_via": "authoritative"}))
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    b = pf.measure_basis("alpha", "me", now=NOW)
    assert b["own_pace_hours"] is None and b["armed"] is False and b["faster"] == {}
    assert b["samples"]["zakcode"]["median_hours"] == 9.7, "zakcode's pace is still measured"


def test_a_close_counts_when_its_first_claim_is_exactly_at_the_window_edge():
    since = NOW - timedelta(hours=pf.PACE_WINDOW_HOURS)
    inside = [(since, since + timedelta(hours=3), f"g-in-{i}") for i in range(5)]
    outside = [(since - timedelta(seconds=1), since + timedelta(hours=3), f"g-out-{i}")
               for i in range(5)]
    assert _view(pf.harness_paces({"h": inside}, NOW)) == {"h": (3.0, 5)}
    assert pf.harness_paces({"h": outside}, NOW) == {}


def test_a_harness_that_closed_six_in_the_window_still_has_a_pace():
    """zakcode closed 6 in the three days the  window-2 census read. A larger minimum
    would disarm the very harness the forecast exists to serve."""
    assert pf.MIN_PACE_SAMPLES <= 6
    six = {"zakcode": _runs(6, 12.27, ago=2.0, step=6.0), "claude-code": CLOSES["claude-code"]}
    b = _basis("zakcode", six, {"claude-code": 3}, NOW)
    assert (b["own_pace_hours"], b["armed"]) == (12.27, True)


def test_the_pace_window_is_no_longer_than_the_queue_keeps_a_close():
    """The queue evicts a terminal goal after aspirations_eviction.age_days; a longer window would
    silently read a shorter one, and a thin sample is exactly what the window guards against."""
    import yaml
    config = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "aspirations.yaml")
                            .read_text(encoding="utf-8"))
    assert pf.PACE_WINDOW_HOURS <= config["aspirations_eviction"]["age_days"] * 24


def test_every_basis_logs_the_sample_its_paces_came_from():
    b = _basis("zakcode", CLOSES, {"claude-code": 11}, NOW)
    z, c = b["samples"]["zakcode"], b["samples"]["claude-code"]
    assert (z["n"], z["min_hours"], z["median_hours"], z["max_hours"]) == (5, 21.7, 21.7, 21.7)
    assert (c["n"], c["median_hours"], len(c["goals"])) == (33, 1.2, 33)
    assert c["goals"][0] == ["g-r32", 1.2] and c["goals"][-1] == ["g-r00", 1.2], \
        "oldest first, so the newest close ends the list"
    disarmed = _basis("claude-code", {"claude-code": THIN}, {}, NOW)
    assert disarmed["armed"] is False and disarmed["samples"]["claude-code"]["n"] == 2


def test_the_logged_goal_list_is_capped_but_the_summary_covers_every_close():
    closes = {"claude-code": _runs(pf.PACE_LOG_GOALS + 5, 1.0, ago=1.0, step=0.5)}
    s = pf.harness_paces(closes, NOW)["claude-code"]
    listed = [g for g, _hours in s["goals"]]
    assert s["n"] == pf.PACE_LOG_GOALS + 5 and len(listed) == pf.PACE_LOG_GOALS
    assert "g-r00" in listed and "g-r44" not in listed, "the newest are listed, the oldest summarised"


def test_a_logged_walk_carries_the_samples_and_stays_serializable():
    b = _basis("zakcode", CLOSES, {"claude-code": 11}, NOW)
    _path, _decision, extra = pf.walk_firing(b, _walk(b, [1, 2]))
    assert extra["basis"]["samples"] == b["samples"]
    json.dumps(extra)


def test_the_world_reader_carries_each_closes_goal_id_into_the_sample(tmp_path, monkeypatch):
    import _paths
    import worker_stall
    old = (NOW - timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%S")
    recent = (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    world = _world(tmp_path, [_goal(f"g-3-{i:02d}", start=old, hours=20) for i in range(5)]
                   + [_goal(f"g-4-{i:02d}", start=recent, hours=1, harness="claude-code",
                            sid="c1") for i in range(5)])
    monkeypatch.setattr(worker_stall, "enumerate_carriers",
                        lambda root: ([_carrier("me", harness="zakcode"), _carrier("c1")],
                                      {"read_via": "authoritative"}))
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    samples = pf.measure_basis("alpha", "me", now=NOW)["samples"]
    assert sorted(g for g, _h in samples["zakcode"]["goals"]) == [f"g-3-{i:02d}" for i in range(5)]
    assert sorted(g for g, _h in samples["claude-code"]["goals"]) == [f"g-4-{i:02d}" for i in range(5)]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
