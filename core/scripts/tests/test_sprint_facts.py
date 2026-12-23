"""sprint-facts: the /sprint-planning facts sheet (item 62 of the research hub's
LLM-call inventory). Pins the arithmetic the model used to do by hand, and that
an unreadable source prints NOT READ rather than a zero."""
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("_sprint_facts_uut", SCRIPTS / "sprint-facts.py")
sf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sf)

NOW = datetime(2026, 12, 10, 12, 0, 0)


def test_selftest_passes(capsys):
    assert sf.main(["--selftest"]) == 0
    assert "OK" in capsys.readouterr().out


def test_terminal_statuses_come_from_aspirations():
    import aspirations
    assert sf.TERMINAL_GOAL_STATUSES == aspirations.TERMINAL_GOAL_STATUSES


def test_recurring_ratio_matches_the_guard_4732_formula():
    g = {"id": "g-9-1", "status": "pending", "recurring": True, "interval_hours": 4,
         "created_at": "2026-12-01T00:00:00Z", "lastAchievedAt": "2026-12-08T00:00:00",
         "achievedCount": 14}
    (r,) = sf.recurring_ratios([{"goals": [g]}], NOW)
    assert r["avg_gap_h"] == 12.0          # 168 h / 14
    assert r["fiction"] == 3.0             # 12 / 4
    assert r["stale"] == 5.0               # 60 h since / 12


def test_closed_recurring_goals_are_not_listed():
    g = {"id": "g-9-2", "status": "completed", "recurring": True, "interval_hours": 4}
    assert sf.recurring_ratios([{"goals": [g]}], NOW) == []


def test_zombie_needs_both_the_ratio_and_an_all_parked_remainder():
    live = {"id": "asp-3", "goals": [{"status": "completed"}] * 8
            + [{"id": "g-3-9", "status": "pending"}, {"id": "g-3-10", "status": "blocked"}]}
    parked = {"id": "asp-4", "goals": [{"status": "completed"}] * 8
              + [{"id": "g-4-9", "status": "pending", "defer_reason": "precondition_unmet: x"},
                 {"id": "g-4-10", "status": "blocked"}]}
    young = {"id": "asp-5", "goals": [{"status": "completed"}, {"id": "g-5-2", "status": "blocked"}]}
    assert [z["id"] for z in sf.zombie_candidates([live, parked, young])] == ["asp-4"]


def test_routing_counts_each_goal_once_across_agents():
    rows = {"alpha": [{"goal_id": "g-1", "intended_agent": "ghost"}],
            "bravo": [{"goal_id": "g-1", "intended_agent": "ghost"}]}
    r = sf.routing_mismatches(rows, ["alpha", "bravo"])
    assert r == {"rows": 1, "intended_agent_present": 1, "mismatches": {"ghost": ["g-1"]}}


def test_unreadable_sources_print_not_read(monkeypatch, capsys):
    def fake_run(argv, agent=None):
        name = Path(argv[1]).name
        if name == "team-state-read.sh":
            return json.dumps({"agent_status": {"alpha": {}}}), None
        if name == "aspirations-read.sh":
            return json.dumps([{"id": "asp-1", "goals": [{"id": "g-1-1", "status": "pending"}]}]), None
        if name == "goal-selector.sh":
            return None, "exit 1: daemon down"
        return None, "exit 2: no world"

    monkeypatch.setattr(sf, "_run", fake_run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sf.main([]) == 0
    out = capsys.readouterr().out
    assert "NOT READ alpha selector: exit 1: daemon down" in out
    assert "flow ledger (verbatim): NOT READ" in out
    assert "NOT READ tier counts: exit 2: no world" in out
    assert "non_terminal_goals 2" in out    # world + alpha's queue, same fixture
    assert "selectable_for_alpha None" in out


def test_unknown_argument_is_refused(capsys):
    assert sf.main(["--bogus"]) == 2
