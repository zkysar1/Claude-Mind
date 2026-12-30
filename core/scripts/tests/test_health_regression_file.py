"""Tests for health-regression-file.py (precheck Phase 0.5h goal filing).

Every test injects a fake `run`, so no goal store is read or written.
"""
import importlib.util
import json
from pathlib import Path

import pytest

import _paths

SCRIPT = Path(__file__).resolve().parent.parent / "health-regression-file.py"
_spec = importlib.util.spec_from_file_location("health_regression_file", SCRIPT)
hrf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hrf)

TRIP = {
    "tripped": True, "signal": "tree_writes", "window": ["2026-12-01T00:00:00", "2026-12-02T00:00:00"],
    "composite": 0.41, "baseline": 0.62, "composite_trend": -0.03, "consecutive": 4,
    "evolution_change_in_window": True, "calibrated": True, "revert_eligible": True,
    "candidates": [{"score": 0.9, "ring": "3", "authority": "auto-revert",
                    "path": "core/scripts/x.py", "commit": "abc123"}],
    "dedup_key": "health-regression:tree_writes:2026-12-02",
    "calibration_just_completed": False,
}


@pytest.fixture(autouse=True)
def agent_queue(tmp_path, monkeypatch):
    """The agent's own queue as init-agent.sh seeds it, never the box's live one."""
    queue = tmp_path / "agent-queue"
    queue.mkdir()
    (queue / "aspirations.jsonl").write_text(
        '{"id": "asp-001", "title": "Maintain Agent Health", "status": "active", "goals": []}\n',
        encoding="utf-8")
    monkeypatch.setattr(_paths, "AGENT_DIR", queue)
    return queue / "aspirations.jsonl"


RETIRED_SEED = (
    '{"id": "asp-001", "title": "Maintain Agent Health", "status": "retired", "goals": []}\n'
    '{"id": "asp-006", "title": "Agent health upkeep", "status": "active", "goals": []}\n')


class Fake:
    asp = "asp-001"

    def __init__(self, existing=(), add_rc=0, query_rc=0):
        self.existing = set(existing)
        self.calls = []
        self.added = []
        self.add_rc = add_rc
        self.query_rc = query_rc

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args))
        if script == "aspirations-query.sh":
            if self.query_rc:
                return self.query_rc, "", "daemon down"
            sig = args[args.index("--goal-field") + 2]
            rows = [{"goal_id": "g-001-09"}] if sig in self.existing else []
            return 0, json.dumps(rows), ""
        if script == "aspirations-add-goal.sh":
            assert args == (self.asp, "--source", "agent")
            goal = json.loads(stdin)
            self.added.append(goal)
            return self.add_rc, json.dumps({"id": "g-001-%02d" % (10 + len(self.added))}, indent=2), ""
        raise AssertionError(script)


def test_quiet_verdict_files_nothing_and_queries_nothing():
    run = Fake()
    r = hrf.file_goals({"tripped": False, "reason": "interval not elapsed (3/10)"}, run)
    assert r == {"calibration": "not-due", "investigate": "not-tripped", "goal_ids": {}, "errors": []}
    assert run.calls == []


def test_trip_files_one_investigate_with_the_composed_description():
    run = Fake()
    r = hrf.file_goals(TRIP, run)
    assert r["investigate"] == "filed" and r["goal_ids"]["investigate"] == "g-001-11"
    (g,) = run.added
    assert g["title"] == "Investigate: health regression on tree_writes"
    assert g["origin_signal"] == "investigate:health-regression-tree_writes"
    assert g["participants"] == ["agent"] and g["priority"] == "MEDIUM"
    d = g["description"]
    for part in ("2026-12-01T00:00:00 -> 2026-12-02T00:00:00", "Composite 0.41 vs baseline 0.62",
                 "0.9 ring=3 auto-revert core/scripts/x.py (abc123)", "intended evolution experiment",
                 "revert_eligible: True", "dedup:health-regression:tree_writes:2026-12-02"):
        assert part in d, part
    q = run.calls[0]
    assert q[1] == ("--goal-status", "candidate,pending,in-progress,blocked", "--goal-field", "origin_signal",
                    "investigate:health-regression-tree_writes")


def test_an_agent_that_retired_the_seeded_aspiration_gets_its_live_home(agent_queue):
    agent_queue.write_text(RETIRED_SEED, encoding="utf-8")
    run = Fake()
    run.asp = "asp-006"
    assert hrf.file_goals(TRIP, run)["investigate"] == "filed" and len(run.added) == 1


def test_open_investigate_dedups():
    run = Fake(existing={"investigate:health-regression-tree_writes"})
    r = hrf.file_goals(TRIP, run)
    assert r["investigate"] == "exists" and run.added == []


def test_calibration_edge_files_once_and_dedups_on_completed_too():
    v = {"tripped": False, "calibration_just_completed": True,
         "calibration": {"days": 31, "records": 57}, "calibration_dedup_key": "health-ledger-calibration-complete"}
    run = Fake()
    r = hrf.file_goals(v, run)
    assert r["calibration"] == "filed"
    (g,) = run.added
    assert g["origin_signal"] == "idea:health-ledger-calibration-complete"
    assert g["participants"] == ["agent", "user"] and g["status"] == "pending"
    assert "(31 days / 57 records)" in g["description"]
    assert run.calls[0][1][:2] == ("--goal-status", "candidate,pending,in-progress,blocked,completed")
    run2 = Fake(existing={"idea:health-ledger-calibration-complete"})
    assert hrf.file_goals(v, run2)["calibration"] == "exists" and run2.added == []


def test_unreadable_query_is_an_error_not_a_duplicate_filing():
    run = Fake(query_rc=1)
    r = hrf.file_goals(TRIP, run)
    assert r["investigate"] == "error" and run.added == [] and r["errors"]


def test_failed_add_is_reported():
    run = Fake(add_rc=2)
    r = hrf.file_goals(TRIP, run)
    assert r["investigate"] == "error" and "exit 2" in r["errors"][0]


def test_main_reads_stdin_and_never_fails(capsys):
    run = Fake()
    assert hrf.main([], run=run, stdin=json.dumps(TRIP)) == 0
    assert json.loads(capsys.readouterr().out)["investigate"] == "filed"
    assert hrf.main([], run=run, stdin="not json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["investigate"] == "error" and "unreadable verdict" in out["errors"][0]


def test_calibration_text_matches_the_digest_original():
    d = hrf.calibration_goal({"calibration": {"days": 1, "records": 2}})["description"]
    for part in ("collect-only -> detect-and-report is LOW risk", "user-paced authority",
                 "core/config/conventions/health-ledger.md section 10"):
        assert part in d
