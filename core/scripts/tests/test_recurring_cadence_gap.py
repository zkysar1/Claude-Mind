"""recurring-cadence-gap.py: sprint-planning L4's lived-cadence numbers."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("recurring_cadence_gap", HERE.parent / "recurring-cadence-gap.py")
rcg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rcg)

NOW = datetime(2026, 12, 18, 12, 0, 0)


def _goal(gid, interval=24, created="2026-12-01T12:00:00", last="2026-12-16T12:00:00",
          count=5, status="pending", recurring=True, **extra):
    g = {"id": gid, "title": "t " + gid, "status": status, "recurring": recurring,
         "interval_hours": interval, "created_at": created, "lastAchievedAt": last,
         "achievedCount": count}
    g.update(extra)
    return g


def _asp(aid, goals):
    return {"id": aid, "status": "active", "goals": goals}


def _runner(world, agent, rc=0):
    calls = []

    def run(cmd):
        calls.append(cmd)
        src = cmd[cmd.index("--source") + 1]
        return rc, json.dumps(world if src == "world" else agent), "boom" if rc else ""
    run.calls = calls
    return run


def test_computes_gap_fiction_stale_for_overdue_goal():
    # created Dec 1, last Dec 16, 5 closes: gap 72h; declared 24h; 48h since.
    run = _runner([_asp("asp-001", [_goal("g-001-01")])], [])
    r = rcg.collect(now=NOW, run=run)
    assert r["status"] == "ok" and r["scanned"] == {"recurring": 1, "overdue": 1}
    g = r["goals"][0]
    assert (g["source"], g["aspiration"]) == ("world", "asp-001")
    assert (g["hours_since"], g["overdue_h"], g["avg_gap_h"]) == (48.0, 24.0, 72.0)
    assert (g["fiction"], g["stale"], g["lived"]) == (3.0, 0.67, "slower")
    assert all("--active" in c for c in run.calls)


def test_matches_starvation_sweep_formula_and_sample_floor():
    g = _goal("g-1", count=2)
    assert rcg._lifetime_average_hours(g) is None
    r = rcg.collect(now=NOW, run=_runner([_asp("a", [g])], []))
    row = r["goals"][0]
    assert row["avg_gap_h"] is None and row["fiction"] is None and row["stale"] is None
    assert row["lived"] is None


def test_on_time_and_terminal_and_non_recurring_are_left_out_unless_all():
    goals = [_goal("g-on", last="2026-12-18T06:00:00"), _goal("g-done", status="completed"),
             _goal("g-plain", recurring=False)]
    r = rcg.collect(now=NOW, run=_runner([_asp("a", goals)], []))
    assert r["scanned"] == {"recurring": 1, "overdue": 0} and r["goals"] == []
    r = rcg.collect(now=NOW, show_all=True, run=_runner([_asp("a", goals)], []))
    assert [g["id"] for g in r["goals"]] == ["g-on"]
    assert r["goals"][0]["lived"] == "slower"


def test_never_achieved_sorts_first_then_most_overdue():
    goals = [_goal("g-a", last="2026-12-17T00:00:00"), _goal("g-b", last=None, count=0),
             _goal("g-c", last="2026-12-10T00:00:00")]
    r = rcg.collect(now=NOW, run=_runner([], [_asp("a", goals)]))
    assert [g["id"] for g in r["goals"]] == ["g-b", "g-c", "g-a"]
    assert r["goals"][0]["overdue_h"] is None and r["goals"][0]["source"] == "agent"


def test_parks_are_printed_not_dropped():
    goals = [_goal("g-s", cadence_signal="encoding_queue_nonempty"),
             _goal("g-d", deferred_until="2026-12-25T00:00:00"),
             _goal("g-p", deferred_until="2026-12-01T00:00:00")]
    r = {g["id"]: g for g in rcg.collect(now=NOW, run=_runner([_asp("a", goals)], []))["goals"]}
    assert r["g-s"]["cadence_signal"] == "encoding_queue_nonempty"
    assert r["g-d"]["deferred_until_future"] == "2026-12-25T00:00:00"
    assert r["g-p"]["deferred_until_future"] is None
    assert "parked: cadence_signal" in rcg.render({"status": "ok", "scanned": {"recurring": 3, "overdue": 3},
                                                     "goals": [r["g-s"]]})


def test_unreadable_read_exits_2(capsys):
    assert rcg.main(["--json"], run=_runner([], [], rc=1)) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "unreadable" and "--source world" in out["error"]


def test_sprint_planning_l4_calls_the_script():
    skill = (HERE.parents[2] / ".claude/skills/sprint-planning/SKILL.md").read_text()
    assert "recurring-cadence-gap.sh" in skill
