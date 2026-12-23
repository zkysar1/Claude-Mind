"""Tests for primitive-goal-file.py (cognitive primitives, respond Step 7). Injected runner."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pgf", HERE.parent / "primitive-goal-file.py")
pgf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pgf)


class Runner:
    def __init__(self, matches=None, add_rc=0, query_rc=0):
        self.matches, self.add_rc, self.query_rc, self.calls = matches or {}, add_rc, query_rc, []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "aspirations-query.sh":
            return self.query_rc, json.dumps(self.matches.get(args[0], [])), ""
        if script == "aspirations-add-goal.sh":
            return self.add_rc, json.dumps({"id": "g-001-90"}), "refused"
        return 0, "committed abc123", ""

    def filed(self):
        return [json.loads(c[2]) for c in self.calls if c[0] == "aspirations-add-goal.sh"]


def test_investigate_shape_and_origin_tag():
    r = Runner()
    res = pgf.file_primitive("investigate", "asp-001", "retry counter resets after compaction",
                             source="agent", run=r, trigger="g-115-20", context="seen twice", category="loop")
    assert res["filed"] and res["goal_id"] == "g-001-90"
    goal = r.filed()[0]
    assert goal["title"] == "Investigate: retry counter resets after compaction"
    assert goal["status"] == "pending" and goal["priority"] == "MEDIUM" and goal["skill"] is None
    assert goal["participants"] == ["agent"] and goal["blocked_by"] == [] and goal["category"] == "loop"
    assert goal["description"] == "Observed during g-115-20: retry counter resets after compaction\n\nContext: seen twice"
    assert goal["verification"] == {"outcomes": ["Root cause understood and documented"], "checks": []}
    assert goal["origin_signal"] == "investigate:g-115-20-retry-counter-resets-aft"
    assert r.calls[0][1] == ("--source", "agent", "asp-001")


def test_idea_from_user_response_uses_user_directive():
    r = Runner()
    pgf.file_primitive("idea", "asp-002", "cache the board read", run=r, user=True, context="fewer calls")
    goal = r.filed()[0]
    assert goal["origin_signal"] == "user_directive"
    assert goal["description"] == "Idea from user response: cache the board read\n\nExpected benefit: fewer calls"
    assert goal["verification"]["outcomes"][0].startswith("Idea evaluated")
    assert r.calls[0][1] == ("asp-002",)


def test_title_text_is_cut_to_50():
    goal = pgf.build_goal("idea", "x" * 80, trigger="g-1")
    assert goal["title"] == "Idea: " + "x" * 50


def test_dedup_match_files_nothing():
    r = Runner(matches={"--description-contains": [{"id": "g-9-1", "title": "Investigate: retry", "status": "pending"}]})
    res = pgf.file_primitive("investigate", "asp-001", "retry resets", run=r, trigger="g-1",
                             title_tokens="retry reset", description_tokens="counter compaction")
    assert not res["filed"] and res["dedup"]["matches"] == [{"goal_id": "g-9-1", "title": "Investigate: retry", "status": "pending"}]
    assert len(res["dedup"]["queries"]) == 2 and r.filed() == []


def test_dedup_query_failure_fails_closed():
    with pytest.raises(RuntimeError):
        pgf.file_primitive("idea", "asp-001", "t", run=Runner(query_rc=1), trigger="g-1", title_tokens="t")


def test_maintain_is_completed_dedup_exempt_and_commits():
    r = Runner(matches={"--title-contains": [{"id": "g-9-1"}]})
    res = pgf.file_primitive("maintain", "asp-001", "stop false auto-clear", run=r, trigger="g-115-3",
                             context="the clear fired on a live goal", fix="guarded the clear",
                             lesson="guard-12", title_tokens="auto-clear", commit=True,
                             now="2026-12-19T10:00:00")
    goal = r.filed()[0]
    assert res["filed"] and res["dedup"] is None
    assert goal["status"] == "completed" and goal["started"] == goal["completed_date"] == "2026-12-19T10:00:00"
    assert goal["category"] == "framework-maintenance"
    assert goal["description"] == ("Inline framework correction during g-115-3: the clear fired on a live goal"
                                   "\n\nFix applied: guarded the clear\n\nLesson encoded: guard-12")
    assert goal["origin_signal"] == "maintain:g-115-3-stop-false-auto-clear"
    commit = [c for c in r.calls if c[0] == "iteration-commit.sh"][0]
    assert commit[1][:6] == ("--goal-id", "g-001-90", "--title", "Maintain: stop false auto-clear", "--outcome", "deep")
    assert res["commit"]["rc"] == 0


@pytest.mark.parametrize("kind,kw", [
    ("maintain", {"trigger": "g-1"}),                       # no fix / lesson
    ("maintain", {"user": True, "fix": "f", "lesson": "l"}),  # maintain cites a trigger
    ("idea", {}),                                           # neither trigger nor user
])
def test_bad_arguments_are_refused(kind, kw):
    with pytest.raises(ValueError):
        pgf.build_goal(kind, "text", **kw)


def test_failed_write_raises():
    with pytest.raises(RuntimeError):
        pgf.file_primitive("idea", "asp-001", "t", run=Runner(add_rc=2), trigger="g-1")


def test_main_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(pgf, "_run", Runner(matches={"--title-contains": [{"id": "g-9-1"}]}))
    rc = pgf.main(["idea", "--asp", "asp-1", "--text", "t", "--trigger", "g-1", "--dedup-title", "t"])
    assert rc == 3 and json.loads(capsys.readouterr().out)["filed"] is False
