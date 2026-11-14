"""goal-flow-report.py: the filed tier, the window counts, the unvetted indicator, censoring."""

import datetime as dt
import importlib.util
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("goal_flow_report", SCRIPTS / "goal-flow-report.py")
gfr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gfr)

NOW = dt.datetime(2026, 11, 13, 14, 0, 0)
CFG = {"enabled": True, "exempt": {"user_directive", "unblock"},
       "tier": {"idea", "investigate", "successor"}, "eviction_age": dt.timedelta(days=3)}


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
