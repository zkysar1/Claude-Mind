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
            return (self.add_rc, json.dumps({"id": "g-001-90", "status": "candidate"}),
                    "a check it passed; " * 20 + "the file holds it already" if self.add_rc else "WARN: parked as a candidate\n")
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


@pytest.mark.parametrize("text", [
    "the reader in core/scripts/%s.py takes the stub a moved goal left behind for the goal itself",
    "the flaky test is core/scripts/tests/test_%s_of_the_goal_store.py"])
def test_two_findings_about_two_files_get_two_titles(text):
    """The duplication gate refuses a second goal with the same title. compose_title drops the names
    in a text, and a cut at the end of a word drops a long name whole."""
    titles = {pgf.build_goal("investigate", text % name, trigger="g-1")["title"] for name in ("groom", "picker")}
    assert len(titles) == 2
    for title in titles:
        assert 60 < len(title) <= pgf.TITLE_MAX and title.startswith("Investigate: the ")


@pytest.mark.parametrize("text,kept", [
    ("t", "t"), ("g-115-20 a.py", "g-115-20 a.py"), ("x" * 200, "x" * 74), ("x" * 73 + " y", "x" * 73)])
def test_a_title_is_the_text_up_to_the_limit(text, kept):
    assert pgf.build_goal("idea", text, trigger="g-1")["title"] == "Idea: " + kept


def test_the_title_limit_is_the_standards():
    from _yaml_load import safe_load
    standard = Path(pgf.__file__).parents[1] / "config" / "goal-titles.yaml"
    assert pgf.TITLE_MAX == safe_load(standard.read_text(encoding="utf-8"))["max_chars"]


def test_a_label_already_in_the_text_is_not_written_twice():
    goal = pgf.build_goal("idea", "Idea: IDEA:  drop the old pages", trigger="g-1")
    assert goal["title"] == "Idea: drop the old pages"
    assert goal["origin_signal"] == "idea:g-1-drop-the-old-pages"
    with pytest.raises(ValueError):
        pgf.build_goal("idea", "Idea:", trigger="g-1")


def test_the_filer_is_told_that_the_goal_was_parked(capsys):
    res = pgf.file_primitive("idea", "asp-001", "cache the board read", run=Runner(), trigger="g-1")
    assert res["filed"] and res["status"] == "candidate"
    assert capsys.readouterr().err == "WARN: parked as a candidate\n"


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


def test_failed_write_raises_and_shows_the_whole_reason(capsys):
    """2026-12-27: the error is cut at 200 characters, and the check that refused an idea stood behind them."""
    with pytest.raises(RuntimeError):
        pgf.file_primitive("idea", "asp-001", "t", run=Runner(add_rc=2), trigger="g-1")
    assert capsys.readouterr().err.endswith("the file holds it already")


def test_main_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(pgf, "_run", Runner(matches={"--title-contains": [{"id": "g-9-1"}]}))
    rc = pgf.main(["idea", "--asp", "asp-1", "--text", "t", "--trigger", "g-1", "--dedup-title", "t"])
    assert rc == 3 and json.loads(capsys.readouterr().out)["filed"] is False
