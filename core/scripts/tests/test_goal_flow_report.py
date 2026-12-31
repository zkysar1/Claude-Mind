"""goal-flow-report.py: the filed tier, the window counts, the unvetted indicator, censoring."""

import datetime as dt
import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("goal_flow_report", SCRIPTS / "goal-flow-report.py")
gfr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gfr)

NOW = dt.datetime(2026, 11, 13, 14, 0, 0)
CFG = {"enabled": True, "exempt": {"user_directive", "unblock"},
       "tier": {"idea", "investigate"}, "eviction_age": dt.timedelta(days=3)}


def ts(hours_ago):
    return (NOW - dt.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def g(gid, status="pending", hours_ago=2, origin="idea:x", **kw):
    out = {"id": gid, "status": status, "created_at": ts(hours_ago), "origin_signal": origin,
           "priority": "MEDIUM", "filed_by_agent": "agent-a"}
    out.update(kw)
    return out


def row(gid, verdict, hours_ago, frm="candidate", **ev):
    return {"ts": ts(hours_ago), "agent": "agent-a", "goal_id": gid, "verdict": verdict,
            "evidence": {"from": frm, "to": "pending" if verdict == "promote" else "candidate", **ev}}


def terminal_dt(goal):
    return gfr.parse_naive_iso(goal.get("completed_at"))


def active(live):
    return [a for a in live if a.get("status") == "active"]


def build(goals, rows, windows=(("24h", dt.timedelta(hours=24)),), lanes=None):
    live = [{"id": "asp-1", "status": "active", "goals": goals}]
    return gfr.build(NOW, list(windows), live, [], rows, CFG, lanes, terminal_dt, active,
                     {"state": "normal", "depth_days": 19.2})


def test_the_filed_tier_is_read_from_the_earliest_ledger_row():
    assert gfr.filed_tier(g("a", status="candidate"), []) == "candidate"
    assert gfr.filed_tier(g("b"), []) == "committed"
    promoted = [(NOW, row("c", "promote", 1))]
    assert gfr.filed_tier(g("c"), promoted) == "candidate"          # promoted since
    demoted = [(NOW, row("d", "demote", 1, frm="pending"))]
    assert gfr.filed_tier(g("d", status="candidate"), demoted) == "committed"  # parked since


def test_a_window_splits_what_was_filed_and_counts_the_unvetted_inflow():
    goals = [
        g("g-1", status="candidate"),                                  # parked at filing
        g("g-2", origin="user_directive:do it"),                       # exempt lane, committed
        g("g-3", origin="board_post:read it"),                         # other head, unvetted
        g("g-4", origin="idea:y", priority="HIGH"),                    # HIGH bypass, unvetted
        g("g-5", hours_ago=30),                                        # outside the window
        g("g-6", status="pending", hours_ago=40),                      # promoted below
        g("g-7", status="pending", hours_ago=40),                      # promoted with a class
        g("g-8", status="completed", hours_ago=50, completed_at=ts(3)),
        g("g-9", status="pending", recurring=True, lastAchievedAt=ts(1)),
    ]
    rows = [row("g-6", "promote", 5),
            row("g-7", "promote", 4, progress_note="GROOM promote: NECESSITY defect cites rb-1. x"),
            row("g-1", "keep", 1)]
    w = build(goals, rows)["windows"]["24h"]["current"]["world"]
    assert w["added"]["total"] == 4 and w["added"]["as_candidate"] == 1
    assert w["added"]["as_committed"] == 3 and w["added"]["high"] == 1
    assert w["promoted"] == 2 and w["promoted_necessity"] == {"unstated": 1, "defect": 1}
    ci = w["committed_inflow"]
    assert (ci["filed_exempt"], ci["filed_tier"], ci["filed_other"], ci["promoted"]) == (1, 1, 1, 2)
    # unvetted: the board_post filing, the HIGH idea filing, and the promote naming no class
    assert ci["unvetted"] == 3 and ci["total"] == 5
    assert w["completed"] == 1 and w["recurring_runs"] == 1 and w["kept"] == 1
    assert w["net_committed"] == 5 - 1


def test_a_rehome_pointer_is_a_move_not_a_drop_and_a_candidate_close_is_not_a_committed_drop():
    goals = [g("g-1", status="superseded", rehomed_to="asp-2", completed_at=ts(1)),
             g("g-2", status="skipped", hours_ago=30, completed_at=ts(1)),
             g("g-3", status="skipped", hours_ago=30, completed_at=ts(1))]
    rows = [row("g-3", "close-moot", 1)]
    w = build(goals, rows)["windows"]["24h"]["current"]["world"]
    assert w["committed_dropped"] == 1 and w["candidate_closed"] == 1


def test_a_window_past_the_eviction_age_says_it_is_censored():
    rep = build([g("g-1")], [], windows=(("24h", dt.timedelta(hours=24)),
                                         ("7d", dt.timedelta(days=7))))
    assert rep["windows"]["24h"]["censored"] is False
    assert rep["windows"]["24h"]["previous_censored"] is False
    assert rep["windows"]["7d"]["censored"] is True
    assert set(gfr.record_row(rep)["windows"]) == {"24h"}  # only uncensored windows are recorded


def test_a_promoted_goal_that_reads_candidate_again_is_counted_as_reverted():
    goals = [g("g-1", status="candidate", hours_ago=40), g("g-2", status="candidate", hours_ago=40)]
    rows = [row("g-1", "promote", 30), row("g-2", "demote", 2, frm="pending")]
    now = build(goals, rows)["now"]["world"]
    assert now["candidates"] == 2 and now["reverted_without_a_row"] == 1
    assert now["reverted_sample"] == ["g-1"]


def test_the_lane_scope_counts_only_its_aspirations():
    live_goals = [g("g-1")]
    live = [{"id": "asp-1", "status": "active", "goals": live_goals},
            {"id": "asp-2", "status": "active", "goals": [g("g-2"), g("g-3")]}]
    rep = gfr.build(NOW, [("24h", dt.timedelta(hours=24))], live, [], [], CFG, ["asp-2"],
                    terminal_dt, active, {})
    w = rep["windows"]["24h"]["current"]
    assert w["world"]["added"]["total"] == 3 and w["focus_lanes"]["added"]["total"] == 2
    assert "24h" in gfr.line(rep)


def _daily_row(days_ago, offset_min=0, completed=10, added=20, parked=12, committed=8, queued=0, candidates=0):
    t = NOW - dt.timedelta(days=days_ago) - dt.timedelta(minutes=offset_min)
    return {"ts": t.strftime("%Y-%m-%dT%H:%M:%S"),
            "now": {"world": {"committed_open": queued, "candidates": candidates}},
            "windows": {"24h": {"world": {"completed": completed, "added": added,
                                          "added_parked": parked, "added_committed": committed}}}}


def test_the_line_names_the_window_its_numbers_come_from():
    both = build([g("a")], [], windows=(("24h", dt.timedelta(hours=24)), ("7d", dt.timedelta(days=7))))
    assert gfr.line(both).startswith("24h:")
    assert gfr.line(both, "7d").startswith("7d:")
    only_week = build([g("a")], [], windows=(("7d", dt.timedelta(days=7)),))
    assert gfr.line(only_week).startswith("7d:")      # it used to say 24h over the 7d numbers


def test_the_weekly_total_tiles_the_recorded_daily_windows():
    rows = [_daily_row(k, offset_min=10 * k, queued=100 + k, candidates=500 + 10 * k) for k in range(8)]
    wk = gfr.weekly_from_series(rows, NOW)
    assert (wk["days_found"], wk["completed"], wk["added"], wk["added_parked"],
            wk["added_committed"]) == (7, 70, 140, 84, 56)
    assert wk["ago"] == {"committed_open": 107, "candidates": 570}   # the row nearest now - 7 d
    gappy = [r for i, r in enumerate(rows) if i not in (2, 5)]
    assert gfr.weekly_from_series(gappy, NOW)["days_found"] == 5
    assert gfr.weekly_from_series(gappy, NOW)["completed"] == 50
    assert gfr.weekly_from_series([_daily_row(0, offset_min=180)], NOW)["days_found"] == 0  # 3 h off a tile
    assert gfr.weekly_from_series(rows[:7], NOW)["ago"] is None      # no row within 90 min of a week back


def test_the_ledger_line_carries_every_headline_number_and_the_band():
    goals = [g(f"p{i}") for i in range(60)] + [g(f"c{i}", status="candidate") for i in range(40)]
    rep = build(goals, [], windows=(("7d", dt.timedelta(days=7)),))
    rows = [_daily_row(k, offset_min=10 * k, queued=40 if k == 7 else 0, candidates=25 if k == 7 else 0)
            for k in range(8)]
    wk = gfr.weekly_from_series(rows, NOW)
    text = gfr.ledger_line(rep, wk, 532)
    for part in ("FLOW LEDGER 7d (7 of 7 daily rows)", "created 140 (84 parked, 56 committed)",
                 "completed 70", "net flow of committed goals +20 against a target of about +20 a week",
                 "AT OR UNDER TARGET (parked ideas +15, no target)",
                 "open backlog 60 committed + 40 candidates", "selector scan 532"):
        assert part in text, part
    assert "selector scan not read" in gfr.ledger_line(rep, wk)
    assert gfr.net_verdict(20) == "AT OR UNDER TARGET"
    assert gfr.net_verdict(21) == gfr.net_verdict(100) == "ABOVE TARGET"
    assert gfr.net_verdict(101).startswith("OVER THE ALARM LINE")
    gappy = gfr.weekly_from_series([_daily_row(k, offset_min=10 * k) for k in range(4)], NOW)
    gtext = gfr.ledger_line(rep, gappy, 532)
    assert "(4 of 7 daily rows, PARTIAL)" in gtext and "net flow NOT READ" in gtext
    none = gfr.ledger_line(rep, gfr.weekly_from_series([], NOW), 532)
    assert "created and completed NOT READ" in none and "net flow NOT READ" in none
    assert "created 0" not in none and "committed goals +" not in none


def test_parked_ideas_do_not_count_as_growth_and_a_move_between_the_piles_shows_both():
    """Owner, 2026-12-26: "only commit to it if we actually need it right, but the ideas should still go
    to parked and not committed". 500 new ideas are no commitment; 21 more committed goals are."""
    def line(committed, ideas):
        goals = [g(f"p{i}") for i in range(committed)] + [g(f"c{i}", status="candidate") for i in range(ideas)]
        rep = build(goals, [], windows=(("7d", dt.timedelta(days=7)),))
        rows = [_daily_row(k, offset_min=10 * k, queued=100, candidates=0) for k in range(8)]
        return gfr.ledger_line(rep, gfr.weekly_from_series(rows, NOW), 5)
    assert "committed goals +0 " in line(100, 500) and "AT OR UNDER TARGET (parked ideas +500" in line(100, 500)
    assert "ABOVE TARGET (parked ideas +0" in line(121, 0)
    assert "committed goals -60 " in line(40, 60) and "(parked ideas +60, no target)" in line(40, 60)


def test_the_net_flow_is_the_stock_change_so_an_exit_with_no_completion_row_still_shows():
    rep = build([g(f"p{i}") for i in range(50)], [], windows=(("7d", dt.timedelta(days=7)),))
    rows = [_daily_row(k, offset_min=10 * k, completed=0, added=0, parked=0, committed=0,
                       queued=100 if k == 7 else 0) for k in range(8)]
    text = gfr.ledger_line(rep, gfr.weekly_from_series(rows, NOW), 5)
    assert "created 0 (0 parked, 0 committed), completed 0" in text      # the flows saw none of it
    assert "committed goals -50 " in text and "AT OR UNDER TARGET (parked ideas +0, no target)" in text


def test_a_goal_with_only_a_created_date_is_counted_by_it_and_created_at_wins_when_both_exist():
    legacy = g("g-1")
    del legacy["created_at"]
    legacy["created_date"] = "2026-11-13"                              # midnight, inside the 24h window
    old = g("g-2")
    del old["created_at"]
    old["created_date"] = "2026-11-10"                                 # three days back
    both = g("g-3", hours_ago=30, created_date="2026-11-13")           # created_at says outside, and wins
    w = build([legacy, old, both], [])["windows"]["24h"]["current"]["world"]
    assert w["added"]["total"] == 1


def test_the_series_reader_treats_a_missing_file_as_empty_and_skips_a_torn_line(tmp_path):
    assert gfr.read_series(tmp_path) == []                           # no readings directory at all
    (tmp_path / "readings").mkdir()
    assert gfr.read_series(tmp_path) == []                           # a directory, no series file
    first, second = _daily_row(1), _daily_row(0)
    (tmp_path / "readings" / "goal-flow.jsonl").write_text(
        "\n".join([json.dumps(first), "{not json", "[1, 2]", json.dumps(second)]) + "\n", encoding="utf-8")
    assert [r["ts"] for r in gfr.read_series(tmp_path)] == [first["ts"], second["ts"]]  # torn and non-object lines skipped


def test_the_snapshot_counts_the_section_10_stocks_by_the_day_21_definitions():
    goals = [
        g("g-p1", status="pending"),
        g("g-p2", status="pending", recurring=True),        # recurring goals are IN the pending stock
        g("g-ip", status="in-progress"),                    # open committed, not pending
        g("g-c1", status="candidate", hours_ago=48),        # untouched, and the oldest of them
        g("g-c2", status="candidate", hours_ago=10),        # untouched
        g("g-c3", status="candidate", hours_ago=72, groom_touched_at=ts(5)),   # touched: neither untouched nor the oldest
        g("g-c4", status="candidate", hours_ago=30, groom_touched_at=None),    # a null stamp reads untouched
        g("g-done", status="completed"),
    ]
    now = build(goals, [])["now"]["world"]
    assert now["pending_incl_recurring"] == 2
    assert now["committed_open"] == 2                       # recurring stays out of it: the two stocks differ on purpose
    assert now["candidates"] == 4
    assert now["untouched_candidates"] == 3
    assert now["oldest_untouched_days"] == 2.0              # g-c1 at 48 h, not the touched g-c3 at 72 h


def test_the_section_10_stocks_follow_the_scope_and_skip_inactive_aspirations():
    live = [{"id": "asp-1", "status": "active", "goals": [g("g-1", status="pending"), g("g-2", status="candidate")]},
            {"id": "asp-2", "status": "active",
             "goals": [g("g-3", status="pending", recurring=True), g("g-4", status="candidate")]},
            {"id": "asp-3", "status": "paused", "goals": [g("g-5", status="pending"), g("g-6", status="candidate")]}]
    rep = gfr.build(NOW, [("24h", dt.timedelta(hours=24))], live, [], [], CFG, ["asp-2"], terminal_dt, active, {})
    world, lane = rep["now"]["world"], rep["now"]["focus_lanes"]
    assert (world["pending_incl_recurring"], world["untouched_candidates"]) == (2, 2)   # the paused aspiration is not counted
    assert (lane["pending_incl_recurring"], lane["untouched_candidates"]) == (1, 1)     # only asp-2
    assert world["oldest_untouched_days"] == 0.08 == lane["oldest_untouched_days"]      # 2 h old, read for both scopes


def test_no_untouched_candidate_means_no_oldest_age_and_no_clock_leaves_it_unread():
    none = build([g("g-1", status="candidate", groom_touched_at=ts(3))], [])["now"]["world"]
    assert none["untouched_candidates"] == 0 and none["oldest_untouched_days"] is None
    snap = gfr.snapshot({"g-1": ("asp-1", g("g-1", status="candidate"))}, {}, lambda asp, goal: True, {"asp-1"})
    assert snap["untouched_candidates"] == 1 and snap["oldest_untouched_days"] is None   # no clock passed: no age computed


def test_a_created_date_dates_an_untouched_candidate_when_created_at_is_absent():
    goal = g("g-1", status="candidate")
    del goal["created_at"]
    goal["created_date"] = (NOW - dt.timedelta(days=3)).strftime("%Y-%m-%d")      # midnight, 3 d 14 h before NOW
    assert build([goal], [])["now"]["world"]["oldest_untouched_days"] == 3.58


def test_a_candidate_with_only_a_ledger_keep_row_and_no_goal_field_counts_as_touched():
    # : keep verdicts stopped writing groom_touched_at on 2026-11-23 (),
    # so a ledger keep row with no goal field must still read as touched.
    goals = [g("g-k", status="candidate", hours_ago=48),        # keep row only, no goal field
             g("g-n", status="candidate", hours_ago=30),        # nothing at all: untouched
             g("g-f", status="candidate", hours_ago=10, groom_touched_at=ts(3)),  # legacy field
             g("g-s", status="candidate", hours_ago=20)]        # a shelve row only
    rows = [row("g-k", "keep", 5), row("g-s", "shelve", 6)]
    rep = build(goals, rows)
    now = rep["now"]["world"]
    assert now["candidates"] == 4
    assert now["untouched_candidates"] == 1                     # only g-n: no field, no touch row
    assert now["oldest_untouched_days"] == 1.25                # g-n at 30 h, not the kept g-k at 48 h
    assert "keep/shelve/demote ledger row" in rep["untouched_definition"]  # the header says the definition


def test_the_recorded_row_carries_the_section_10_stocks_whole():
    rep = build([g("g-1", status="candidate"), g("g-2", status="pending", recurring=True)], [])
    rec = gfr.record_row(rep)
    assert rec["now"]["world"]["pending_incl_recurring"] == 1 and rec["now"]["world"]["untouched_candidates"] == 1
    assert json.loads(json.dumps(rec)) == rec               # the row stays plain JSON


INSTANT = dt.datetime(2026, 11, 27, 4, 1, 56)
FULL = {"candidates": 3400, "pending_incl_recurring": 1500, "untouched_candidates": 2800, "oldest_untouched_days": 125.5}


def _stock_row(minutes_from_instant, **stocks):
    t = INSTANT + dt.timedelta(minutes=minutes_from_instant)
    return {"ts": t.strftime("%Y-%m-%dT%H:%M:%S"), "now": {"world": dict(stocks)}}


def test_the_boundary_read_is_the_row_nearest_the_instant_with_its_lag_and_its_neighbours():
    rows = [_stock_row(-70, **FULL), _stock_row(-12, **FULL), _stock_row(48, **FULL), _stock_row(108, **FULL)]
    rep = gfr.at_report(rows, INSTANT)
    assert rep["found"] is True and rep["row_ts"] == "2026-11-27T03:49:56" and rep["lag_minutes"] == -12.0
    assert rep["before"] == "2026-11-27T03:49:56" and rep["after"] == "2026-11-27T04:49:56"
    assert rep["now"]["world"]["candidates"] == 3400 and rep["stocks_missing"] == []
    later = gfr.at_report([_stock_row(-40, **FULL), _stock_row(15, **FULL)], INSTANT)
    assert later["row_ts"] == "2026-11-27T04:16:56" and later["lag_minutes"] == 15.0      # the nearer row can be the later one
    exact = gfr.at_report([_stock_row(-5, **FULL), _stock_row(0, **FULL), _stock_row(5, **FULL)], INSTANT)
    assert exact["lag_minutes"] == 0.0 and exact["before"] == exact["row_ts"] == "2026-11-27T04:01:56"   # a row AT the instant is before it
    assert exact["after"] == "2026-11-27T04:06:56"                  # only a later row is after it


def test_the_tolerance_edge_is_inclusive_and_a_gap_is_an_unread_not_a_nearest_guess():
    assert gfr.at_report([_stock_row(-90, **FULL)], INSTANT)["found"] is True        # exactly 90 minutes off: read
    gap = gfr.at_report([_stock_row(-91, **FULL), _stock_row(240, **FULL)], INSTANT)
    assert gap["found"] is False and "row_ts" not in gap and "now" not in gap
    assert gap["before"] == "2026-11-27T02:30:56" and gap["after"] == "2026-11-27T08:01:56"   # the bracket is still named
    assert gfr.at_report([_stock_row(-91, **FULL)], INSTANT, tol=dt.timedelta(hours=2))["found"] is True
    empty = gfr.at_report([], INSTANT)
    assert empty["found"] is False and empty["rows_in_series"] == 0 and empty["before"] is None
    assert empty["tolerance_minutes"] == 90 and gfr.at_report([], INSTANT, tol=dt.timedelta(hours=2))["tolerance_minutes"] == 120
    unstamped = gfr.at_report([{"no": "ts"}, {"ts": "garbage"}, _stock_row(-5, **FULL)], INSTANT)
    assert unstamped["rows_in_series"] == 1                # only a row with a readable ts is in the series


def test_a_row_from_before_the_stocks_existed_names_what_it_did_not_record():
    old = _stock_row(-5, candidates=3000, committed_open=1400)      # the shape every row had before the three stocks
    assert gfr.at_report([old], INSTANT)["stocks_missing"] == ["pending_incl_recurring", "untouched_candidates"]
    hollow = _stock_row(-5, candidates=3000, pending_incl_recurring=None, untouched_candidates=2, oldest_untouched_days=None)
    assert gfr.at_report([hollow], INSTANT)["stocks_missing"] == ["pending_incl_recurring", "oldest_untouched_days"]
    nothing = _stock_row(-5, candidates=3000, pending_incl_recurring=0, untouched_candidates=0, oldest_untouched_days=None)
    assert gfr.at_report([nothing], INSTANT)["stocks_missing"] == []      # no untouched candidate: no age to record
    boolish = _stock_row(-5, candidates=True, pending_incl_recurring=1, untouched_candidates=1, oldest_untouched_days=1.0)
    assert gfr.at_report([boolish], INSTANT)["stocks_missing"] == ["candidates"]   # a bool is not a count


def test_the_at_flag_reads_only_the_series_and_exits_2_when_it_cannot_answer(tmp_path, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    (tmp_path / "readings").mkdir()
    (tmp_path / "readings" / "goal-flow.jsonl").write_text(json.dumps(_stock_row(-12, **FULL)) + "\n", encoding="utf-8")
    assert gfr.main(["--at", "2026-11-27T04:01:56"]) == 0
    assert json.loads(capsys.readouterr().out)["row_ts"] == "2026-11-27T03:49:56"
    assert gfr.main(["--at", "2026-12-30T04:01:56Z"]) == 2          # a trailing Z parses; no row within 90 minutes: an unread
    assert json.loads(capsys.readouterr().out)["found"] is False
    assert gfr.main(["--at", "yesterday"]) == 2
    assert "not an ISO instant" in json.loads(capsys.readouterr().out)["error"]


SHIPPED = dict(CFG, exempt=CFG["exempt"] | {"decomposition"})   # decomposition is exempt, as shipped


def _inflow(goals, rows, cfg=SHIPPED):
    live = [{"id": "asp-1", "status": "active", "goals": goals}]
    rep = gfr.build(NOW, [("24h", dt.timedelta(hours=24))], live, [], rows, cfg, None, terminal_dt,
                    active, {})
    return rep, rep["windows"]["24h"]["current"]["world"]["committed_inflow"]


def test_every_unit_of_committed_inflow_has_one_door_and_the_unreviewed_doors_are_named():
    goals = [
        g("p-1", status="decomposed", hours_ago=30),                          # an HTN parent
        g("p-2", status="completed", hours_ago=30, completed_at=ts(26)),      # a closed goal
        g("g-1", origin="decomposition:p-1"),                                 # its HTN child
        g("g-2", origin="decomposition:p-2"),                                 # a close carrier under that label
        g("g-3", origin="decomposition:g-gone"),                              # parent unread: a carrier
        g("g-4", origin="residual:p-2"),                                      # a residual carrier
        g("g-5", origin="user-directed:x"),                                   # the owner's, hyphen spelling
        g("g-6", origin="chat-goal:x"),                                       # the owner's chat lane
        g("g-7", origin="routing-mismatch:x"),                                # a detector
        g("g-8", origin="maintain:x", status="completed", completed_at=ts(1)),  # inline-fix bookkeeping
        g("g-9", origin="investigate:x", hypothesis_id="h-1"),                # a resolve goal
        g("g-10", origin="board_post:x"),                                     # an unknown head fails open
        g("g-11", origin="idea:x", priority="HIGH"),                          # HIGH skips the tier
        g("g-12", origin="idea:x"),                                           # a tier head pending, no reason read
    ] + [g(f"c-{i}", hours_ago=40) for i in range(1, 8)]
    rows = [row("c-1", "promote", 5),                                         # a raw status write
            row("c-2", "promote", 4, promoted_by="priority-raise"),
            row("c-3", "promote", 4, promoted_by="owner"),                    # a stamp nothing verifies
            row("c-4", "promote", 3, progress_note="GROOM promote: NECESSITY defect cites rb-1. x"),
            row("c-5", "promote", 3, promoted_by="starvation-failsafe"),      # the stamp, no reason
            row("c-6", "promote", 3, promoted_by="starvation-failsafe",       # the stamp and its reason
                progress_note="STARVATION fleet-wide: 0 executable < 3\nNECESSITY blocker cites g-9"),
            row("c-7", "promote", 3, promoted_by="starvation-failsafe",       # the intake lane
                progress_note="INTAKE candidate-intake: grooming declined, batch 5")]
    rep, ci = _inflow(goals, rows)
    assert ci["by_door"] == {"carrier": 3, "exempt": 1, "user": 2, "detection": 1, "receipt": 1,
                             "resolve": 1, "fail_open": 1, "high": 1, "tier_other": 1, "bare": 1,
                             "priority-raise": 1, "claimed": 1, "groomer": 1, "starvation": 1,
                             "starvation_unreasoned": 1, "intake": 1}
    assert sum(ci["by_door"].values()) == ci["total"] == 19        # the doors partition the inflow
    assert ci["unvetted_by_door"] == {"carrier": 3, "fail_open": 1, "high": 1, "tier_other": 1,
                                      "bare": 1, "priority-raise": 1, "claimed": 1,
                                      "starvation_unreasoned": 1, "intake": 1}
    assert ci["unvetted"] == 11 and ci["unvetted_pct"] == 57.9
    assert dict(ci["top_unvetted_origins"]) == {"decomposition": 2, "residual": 1, "board_post": 1, "idea": 2}
    assert "unvetted 11 (57.9%, carrier 3, " in gfr.line(rep)
    rec = gfr.record_row(rep)
    # 3 was P7's user_unproven; 4 's continuation; 5 's starvation reason;
    # 6 the interactive owner label over a goal that quotes nothing the owner typed
    assert rec["unvetted_def"] == gfr.UNVETTED_DEF == 6
    assert rec["windows"]["24h"]["world"]["unvetted_by_door"]["carrier"] == 3


def test_a_carrier_inherits_the_door_its_parent_entered_through():
    """A carrier carries the rest of its parent's own scope, so it reads continuation (vetted) when
    the parent entered through a vetted door and carrier (unvetted) when the parent's door was
    unvetted or the parent cannot be read (g-115-16777, item 1)."""
    goals = [
        g("p-user", status="completed", hours_ago=30, completed_at=ts(26), origin="user-directed:x"),
        g("p-idea", status="completed", hours_ago=30, completed_at=ts(26)),     # tier head, unvetted door
        g("p-groom", status="completed", hours_ago=30, completed_at=ts(26)),    # promoted by a groomer
        g("p-bare", status="completed", hours_ago=30, completed_at=ts(26)),     # promoted by a raw write
        g("c-user", origin="residual:p-user"),
        g("c-idea", origin="residual:p-idea"),
        g("c-groom", origin="decomposition:p-groom"),
        g("c-bare", origin="residual:p-bare"),
        g("c-gone", origin="residual:g-gone"),
        g("c-chain", origin="residual:c-user"),        # a continuation of a continuation
        g("c-chain-bad", origin="residual:c-idea"),    # a carrier of a carrier stays unvetted
    ]
    rows = [row("p-groom", "promote", 40, progress_note="GROOM promote: NECESSITY defect cites rb-1. x"),
            row("p-bare", "promote", 40)]
    _rep, ci = _inflow(goals, rows)
    assert ci["by_door"].get("continuation") == 3     # c-user, c-groom and c-chain
    assert ci["by_door"].get("carrier") == 4
    assert ci["unvetted_by_door"].get("carrier") == 4
    assert "continuation" not in ci["unvetted_by_door"]
    assert gfr.filing_door(goals[4], "residual", SHIPPED, gfr.index_goals(
        [{"id": "asp-1", "goals": goals}], []), gfr.ledger_by_goal(rows)) == "continuation"


def test_a_carrier_filed_as_a_candidate_counts_as_parked_beside_the_doors():
    """A free-text residual carrier files as a candidate ( item 2): the report counts it
    apart from the committed doors, and does not count a candidate of any other origin."""
    goals = [g("k-1", status="candidate", origin="residual:p-x"),
             g("k-2", status="candidate", origin="decomposition:p-y"),
             g("k-3", status="candidate", origin="idea:z"),
             g("k-4", origin="residual:p-x")]
    w = build(goals, [])["windows"]["24h"]["current"]["world"]
    assert w["added"]["as_candidate"] == 3 and w["added"]["carriers_parked"] == 2
    assert w["committed_inflow"]["by_door"].get("carrier") == 1      # only the committed one has a door


def test_a_parent_cycle_or_an_unpromoted_candidate_parent_reads_carrier():
    goals = [g("a-1", origin="residual:a-2"), g("a-2", origin="residual:a-1"),
             g("p-cand", status="candidate", hours_ago=30), g("c-cand", origin="residual:p-cand")]
    _rep, ci = _inflow(goals, [])
    assert ci["by_door"].get("carrier") == 3 and "continuation" not in ci["by_door"]


def test_an_owner_head_reads_the_user_door_though_exempt_and_a_review_ask_reads_exempt():
    """P4 (2026-11-29) put every owner head and review_request in exempt_origins, so the user
    door is read before the exempt one or it is never reached. A review ask filed under
    board_post: fails open (unvetted); under review_request: it reads exempt."""
    cfg = dict(SHIPPED, exempt=SHIPPED["exempt"] | {"user_directed", "user-directed", "chat-goal",
                                                    "pending_question", "review_request"})
    goals = [g("g-1", origin="user-directed:x"), g("g-2", origin="pending_question:pq-1"),
             g("g-3", origin="chat-goal:x"), g("g-4", origin="user_directed:y"),
             g("g-5", origin="review_request:msg-1"), g("g-6", origin="board_post:msg-2")]
    _, ci = _inflow(goals, [], cfg)
    assert ci["by_door"] == {"user": 4, "exempt": 1, "fail_open": 1}
    assert ci["unvetted_by_door"] == {"fail_open": 1} and ci["unvetted"] == 1


def test_an_owner_label_nothing_backed_reads_the_unvetted_user_unproven_door():
    """P7 (2026-11-30): the add path stamps owner_ask_provenance. A `none` stamp is an owner
    label no interactive session, cite or question backed, so it is unvetted. A goal filed
    before the stamp existed carries no stamp and still reads the user door."""
    cfg = dict(SHIPPED, exempt=SHIPPED["exempt"] | {"user_directed"})
    goals = [g("g-1", origin="user_directive",
               owner_ask_provenance={"kind": "none", "session_mode": "autonomous"}),
             g("g-2", origin="user_directed:x",
               owner_ask_provenance={"kind": "interactive", "session_mode": "assistant"}),
             g("g-3", origin="user_directed:y", owner_ask_provenance={"kind": "cited", "session_mode": None}),
             g("g-4", origin="user_directive"),
             g("g-5", origin="user_directive", owner_ask_provenance={
                 "kind": "interactive", "session_mode": "assistant", "quotes_owner": True}),
             g("g-6", origin="user_directive", priority="HIGH", owner_ask_provenance={
                 "kind": "interactive", "session_mode": "assistant", "quotes_owner": False})]
    _, ci = _inflow(goals, [], cfg)
    assert ci["by_door"] == {"user_unproven": 2, "user": 4}
    assert ci["unvetted_by_door"] == {"user_unproven": 2} and ci["unvetted"] == 2


def test_an_unlisted_head_filed_high_reads_the_high_door():
    """The routing gate parks every head it does not name since 2026-12-26, so what is left of
    fail_open is a new aspiration's seed. HIGH is the filer's own word whatever the head."""
    goals = [g("g-1", origin="successor:g-9", priority="HIGH"), g("g-2", origin="successor:g-9"),
             g("g-3", origin="idea:x", priority="HIGH")]
    _, ci = _inflow(goals, [])
    assert ci["by_door"] == {"high": 2, "fail_open": 1} and ci["unvetted"] == 3


def test_a_window_of_relabelled_carriers_is_exempt_by_label_and_unvetted_by_door():
    # guard-6564: the limiting case, where the label-based count reads zero
    goals = [g("p-1", status="completed", hours_ago=30, completed_at=ts(26)),
             g("g-1", origin="decomposition:p-1"), g("g-2", origin="decomposition:p-1")]
    _rep, ci = _inflow(goals, [])
    assert ci["filed_exempt"] == 2
    assert ci["unvetted"] == 2 and ci["unvetted_by_door"] == {"carrier": 2}


def test_a_groom_note_without_a_class_is_the_groomer_and_only_a_bare_write_is_bare():
    assert gfr.promoter(row("a", "promote", 1, progress_note="GROOM promote (2026-11-14): HIGH")) == "groomer"
    assert gfr.promoter(row("a", "promote", 1, progress_note="moved by hand")) == "bare"
    assert gfr.promoter(row("a", "promote", 1)) == "bare"
    assert gfr.promoter(row("a", "promote", 1, promoted_by="kill-switch-drain")) == "drain"
    assert gfr.promoter(row("a", "promote", 1, promoted_by="owner-directive")) == "claimed"


def test_a_starvation_stamp_reads_vetted_only_beside_its_reason():
    """: the stamp alone is not a reason; the fail-safe's companion line is.
    The candidate-intake lane rides the same stamp and is its own unvetted door."""
    stamp = {"promoted_by": "starvation-failsafe"}
    lead = "STARVATION fleet-wide: 0 executable < 3"
    assert gfr.promoter(row("a", "promote", 1, **stamp)) == "starvation_unreasoned"
    assert gfr.promoter(row("a", "promote", 1, progress_note=lead, **stamp)) == "starvation_unreasoned"
    assert gfr.promoter(row("a", "promote", 1, progress_note=f"{lead}\nNECESSITY closing cites asp-9",
                            **stamp)) == "starvation"
    assert gfr.promoter(row("a", "promote", 1, progress_note=f"{lead}\nPRIORITY HIGH",
                            **stamp)) == "starvation"
    assert gfr.promoter(row("a", "promote", 1, progress_note=f"{lead}\nPRIORITY HIGHER",
                            **stamp)) == "starvation_unreasoned"
    # : a parked worker's supply pull names its park post, so it is reasoned
    park = "STARVATION worker-census: worker-census, agent: alpha"
    assert gfr.promoter(row("a", "promote", 1, progress_note=f"{park}\nNECESSITY supply cites "
                            "msg-20261218-190000-alpha-001", **stamp)) == "starvation"
    assert gfr.promoter(row("a", "promote", 1, progress_note="INTAKE candidate-intake: grooming "
                            "declined, batch 5", **stamp)) == "intake"
    assert {"starvation_unreasoned", "intake"} <= gfr.UNVETTED_DOORS
    assert "starvation" not in gfr.UNVETTED_DOORS


def test_a_shelve_is_counted_beside_the_keeps_and_moves_no_goal():
    """A shelve (owner 2026-12-09) writes only its ledger row: the window counts it beside the keeps,
    and it moves nothing into or out of the committed work (guard-6771: a new verdict joins the
    partition, or the flow silently drops it)."""
    goals = [g("g-1", status="candidate"), g("g-2", status="candidate")]
    rows = [row("g-1", "shelve", 1), row("g-2", "keep", 2)]
    w = build(goals, rows)["windows"]["24h"]["current"]["world"]
    assert (w["shelved"], w["kept"]) == (1, 1)
    assert (w["promoted"], w["demoted"], w["candidate_closed"], w["candidate_merged"]) == (0, 0, 0, 0)
