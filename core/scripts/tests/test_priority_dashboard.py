"""Unit tests for priority-dashboard.py — /priority-review Phases 1, 1.5 and 2.

`_run` is replaced with a FakeStore. The load-bearing properties: the
aggregate score is the sum of the ranked goals' scores per aspiration, world
rows sort by it and agent rows are numbered on after them, progress and OHS
delta follow the skill's rules, the mismatch detector gets every active
aspiration and its flags reach the rows, and a failed read is reported while
the dashboard still draws. Item 564: `ranked_goals` counts the select read's
rows (null when it failed), a failed aspiration read withholds the detector's
history write, and /sprint-planning Phase 1 step 2 makes the one call.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


@pytest.fixture
def mod(monkeypatch):
    spec = importlib.util.spec_from_file_location("priority_dashboard", str(SCRIPT_DIR / "priority-dashboard.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "_session_start", lambda: None)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    return m


WORLD = [
    {"id": "asp-001", "title": "Low scorer", "priority": "HIGH", "origin_signal": "user_directive",
     "progress": {"completed_goals": 1, "total_goals": 4, "recurring_goals": 0},
     "goals": [{"id": "g-001-01", "status": "completed"}, {"id": "g-001-02", "status": "completed"}]},
    {"id": "asp-002", "title": "High scorer with a title well past the width of the column",
     "priority": "medium", "goal_source": "agent-self",
     "goals": [{"id": "g-002-01", "status": "completed"}, {"id": "g-002-02", "status": "pending"},
               {"id": "g-002-03", "status": "pending", "recurring": True}]},
]
AGENT = [{"id": "asp-L01", "title": "Maintenance", "priority": "MEDIUM",
          "progress": {"completed_goals": 0, "total_goals": 2, "recurring_goals": 1}, "goals": []}]
RANKING = [
    {"goal_id": "g-002-02", "aspiration_id": "asp-002", "score": 10.5},
    {"goal_id": "g-002-09", "aspiration_id": "asp-002", "score": 2.0},
    {"goal_id": "g-001-03", "aspiration_id": "asp-001", "score": 3.25},
    {"goal_id": "g-L01-01", "aspiration_id": "asp-L01", "score": 1.0},
]
VELOCITY = {"entries": [
    {"goal_id": "g-001-01", "ohs_delta_since_previous_ohs_run": 0.3},
    {"goal_id": "g-001-02", "ohs_delta_since_previous_ohs_run": 0.15},
    {"goal_id": "g-002-01", "ohs_delta_since_previous_ohs_run": "no_ohs_data"},
    {"goal_id": "g-002-01", "learning_value": 0.5},
]}


class FakeStore:
    def __init__(self, fail=(), ranking=None, mismatch=None):
        self.fail = set(fail)
        self.ranking = RANKING if ranking is None else ranking
        self.mismatch = mismatch or {"flagged": [], "high_median": None}
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv, stdin))
        if name in self.fail:
            return 1, "", "boom"
        if name == "aspirations-read.sh":
            return 0, json.dumps(WORLD), ""
        if name == "agent-aspirations-read.sh":
            return 0, json.dumps(AGENT), ""
        if name == "goal-selector.sh":
            return 0, json.dumps(self.ranking), "[goal-selector] summary"
        if name == "pending-questions-read.sh":
            return 0, json.dumps([{"id": "pq-7", "type": "priority-review"}]), ""
        if name == "meta-read.sh":
            return 0, json.dumps(VELOCITY), ""
        if name == "priority-review-mismatch.sh":
            return 0, json.dumps(self.mismatch), ""
        return 2, "", "unexpected"


def test_rows_ranked_by_aggregate_score(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    res = mod.build()
    assert [r["id"] for r in res["world"]] == ["asp-002", "asp-001"]
    assert [r["score"] for r in res["world"]] == [12.5, 3.25]
    assert [r["rank"] for r in res["world"] + res["agent"]] == [1, 2, 3]
    assert res["agent"][0]["id"] == "asp-L01" and res["failures"] == []


def test_progress_ohs_source_and_priority(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    res = mod.build()
    a2, a1 = res["world"]
    assert a1["goals"] == "1/4" and a2["goals"] == "1/2+1r" and res["agent"][0]["goals"] == "0/2+1r"
    assert a1["ohs_delta"] == "+0.45" and a2["ohs_delta"] == "n/a"
    assert a1["source"] == "user" and a2["source"] == "agent" and res["agent"][0]["source"] == "-"
    assert a2["priority"] == "MEDIUM"
    assert res["pending_question_ids"] == ["pq-7"]


def test_mismatch_payload_and_flag(mod, monkeypatch):
    flag = {"asp_id": "asp-002", "run_count": 3, "score": 12.5, "high_median": 3.25}
    store = FakeStore(mismatch={"flagged": [flag], "high_median": 3.25})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.build()
    sent = [json.loads(c[2]) for c in store.calls if c[0] == "priority-review-mismatch.sh"][0]
    assert sent == [{"asp_id": "asp-002", "priority": "MEDIUM", "score": 12.5},
                    {"asp_id": "asp-001", "priority": "HIGH", "score": 3.25},
                    {"asp_id": "asp-L01", "priority": "MEDIUM", "score": 1.0}]
    assert res["world"][0]["flagged"] == flag and res["high_median"] == 3.25
    assert "Δ priority candidate" in res["text"] and "run_count=3" in res["text"]


def test_all_zero_and_no_mismatch_skip_the_detector(mod, monkeypatch):
    store = FakeStore(ranking=[])
    monkeypatch.setattr(mod, "_run", store)
    res = mod.build()
    assert res["mismatch_skipped"].startswith("all scores zero") and res["failures"] == []
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    res = mod.build(no_mismatch=True)
    assert res["mismatch_skipped"] == "--no-mismatch"
    assert not any(c[0] == "priority-review-mismatch.sh" for c in store.calls)


def test_render_layout(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    monkeypatch.setenv("MIND_AGENT", "alpha")
    text = mod.build()["text"]
    lines = text.splitlines()
    assert lines[0].startswith("═══ PRIORITY REVIEW")
    assert "Priority review requested — your input shapes what I work on next." in text
    row1 = next(line for line in lines if line.startswith(" 1. "))
    assert "asp-002" in row1 and "High scorer with a title well past the wi..." in row1
    assert row1.rstrip().endswith("agent")
    assert "Agent-Local Aspirations (alpha private queue):" in text
    row3 = next(line for line in lines if line.startswith(" 3. "))
    assert "asp-L01" in row3 and "0/2+1r" in row3
    assert lines[-1].startswith("═══")


def test_new_mark(mod, monkeypatch):
    world = [dict(WORLD[0], created_at="2026-12-18T09:00:00"), dict(WORLD[1], created_at="2026-12-17T09:00:00")]
    store = FakeStore()
    orig = store.__call__

    def call(name, *argv, stdin=None):
        if name == "aspirations-read.sh":
            return 0, json.dumps(world), ""
        return orig(name, *argv, stdin=stdin)
    monkeypatch.setattr(mod, "_run", call)
    monkeypatch.setattr(mod, "_session_start", lambda: "2026-12-18T08:00:00")
    res = mod.build()
    marks = {r["id"]: r["new"] for r in res["world"]}
    assert marks == {"asp-001": True, "asp-002": False}
    assert any(line.rstrip().endswith("NEW") and "asp-001" in line for line in res["text"].splitlines())


def test_failed_reads_are_reported_and_draw_anyway(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"goal-selector.sh", "meta-read.sh"}))
    res = mod.build()
    assert {f["read"] for f in res["failures"]} == {"goal-selector select", "improvement velocity"}
    assert [r["score"] for r in res["world"]] == [0.0, 0.0]
    assert res["mismatch_skipped"].startswith("all scores zero")
    assert "World Aspirations" in res["text"]
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"priority-review-mismatch.sh"}))
    assert mod.build()["failures"][0]["read"] == "priority-review-mismatch"


def test_cli(mod, monkeypatch, capsys):
    monkeypatch.setattr(mod, "_run", FakeStore())
    assert mod.main(["build", "--no-mismatch"]) == 0
    assert json.loads(capsys.readouterr().out)["mismatch_skipped"] == "--no-mismatch"
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"aspirations-read.sh"}))
    assert mod.main(["build"]) == 1
    with pytest.raises(SystemExit) as e:
        mod.main([])
    assert e.value.code == 2


def test_wrapper_and_skill_wiring():
    sh = SCRIPT_DIR / "priority-dashboard.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/priority-dashboard.py" "$@"' in sh.read_text()
    skill = (PROJECT_ROOT / ".claude" / "skills" / "priority-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "priority-dashboard.sh build" in skill
    assert "companion_scripts: [core/scripts/priority-dashboard.sh]" in skill


# --- LLM-reduction item 564: /sprint-planning Phase 1 step 2 reads the dashboard --------------

def test_ranked_goals_counts_the_select_rows_and_is_null_when_unread(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    assert mod.build()["ranked_goals"] == 4
    monkeypatch.setattr(mod, "_run", FakeStore(ranking=[]))
    assert mod.build()["ranked_goals"] == 0   # a read that ranked nothing is a measured zero
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"goal-selector.sh"}))
    res = mod.build()
    assert res["ranked_goals"] is None and res["failures"][0]["read"] == "goal-selector select"
    monkeypatch.setattr(mod, "_run", FakeStore(ranking={"not": "a list"}))
    assert mod.build()["ranked_goals"] is None


@pytest.mark.parametrize("script,label", [("aspirations-read.sh", "world aspirations"),
                                          ("agent-aspirations-read.sh", "agent aspirations")])
def test_a_failed_aspiration_read_withholds_the_mismatch_write(mod, monkeypatch, capsys, script, label):
    store = FakeStore(fail={script})
    monkeypatch.setattr(mod, "_run", store)
    res = mod.build()
    assert not any(c[0] == "priority-review-mismatch.sh" for c in store.calls)
    assert res["mismatch_skipped"] == ("an aspiration read failed: the detector purges every"
                                       " aspiration missing from its payload")
    assert [f["read"] for f in res["failures"]] == [label]
    assert "World Aspirations" in res["text"] and res["ranked_goals"] == 4   # still draws
    assert mod.main(["build"]) == 1
    capsys.readouterr()


def test_an_aspiration_read_that_is_not_a_list_withholds_it_too(mod, monkeypatch):
    store = FakeStore()
    orig = store.__call__

    def call(name, *argv, stdin=None):
        if name == "agent-aspirations-read.sh":
            store.calls.append((name, argv, stdin))
            return 0, "null", ""
        return orig(name, *argv, stdin=stdin)
    monkeypatch.setattr(mod, "_run", call)
    res = mod.build()
    assert res["mismatch_skipped"].startswith("an aspiration read failed")
    assert not any(c[0] == "priority-review-mismatch.sh" for c in store.calls)


def test_no_mismatch_still_wins_over_a_failed_read(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"aspirations-read.sh"}))
    assert mod.build(no_mismatch=True)["mismatch_skipped"] == "--no-mismatch"


def test_sprint_planning_step_2_calls_the_dashboard():
    skill = (PROJECT_ROOT / ".claude" / "skills" / "sprint-planning" / "SKILL.md").read_text(encoding="utf-8")
    step2 = skill[skill.index("2. Priority dashboard data"):skill.index("3. Snapshot for the ledger")]
    assert "Bash: priority-dashboard.sh build" in step2
    assert "Bash: priority-dashboard.sh build   # Bash timeout 600000" in step2   # the ranking can pass 120 s
    assert "`score` in\n     dash.world/dash.agent" in step2   # the table sorts by the score; the rows carry it
    assert "dash.failures" in step2 and "score-priority mismatch" in step2
    for old in ("goal-selector.sh select", "priority-review-mismatch.sh", "scored_goals"):
        assert old not in step2, old
    step4 = skill[skill.index("4. Flow ledger"):skill.index("--selector-scan <N>")]
    assert "dash.ranked_goals" in step4 and "scored_goals" not in step4
    calls = skill[skill.index("## Chaining"):]
    assert "`priority-dashboard.sh`" in calls and "priority-review-mismatch.sh" not in calls
