"""work-alignment.py coverage and check's sprint_scope (LLM-reduction item 393).

Strategic-scan S3b had the model pull priorities out of self.md and match them
against active work by eye, and select's ambition check counted sprint-scope
aspirations from a compact it no longer loads. `coverage` reports the priorities
the active work of both queues does and does not word-match; `check` adds
`sprint_scope: {count, ids}` with select's rule. Both are facts and counts
(checklist AY1.8): which uncovered priority is real, and what a count means,
stay with the model. Pins: an unreadable self.md or queue read makes coverage
exit 2 with an error and never a list; a failed queue read leaves check's AY1.3
output and exit code alone and sets sprint_scope to an error with no count;
queues are read through the compact reader only (an injected runner here, so no
daemon is reached).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent.parent
SCRIPT = SCRIPTS / "work-alignment.py"

SELF = """---
name: test
---
# Self

1. **Log analysis across every layer**
2. **Deploy pipeline hardening**
"""


@pytest.fixture()
def wa(monkeypatch, tmp_path):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("work_alignment_coverage_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    self_md = tmp_path / "self.md"
    self_md.write_text(SELF, encoding="utf-8")
    monkeypatch.setattr(mod, "SELF_PATH", self_md)
    return mod


def runner(world, agent=(), calls=None):
    """Injected reader: world/agent are the compact lists each reader prints."""
    def run(cmd):
        if calls is not None:
            calls.append(cmd)
        joined = " ".join(str(c) for c in cmd)
        data = agent if "agent-aspirations-read.sh" in joined else world
        return 0, json.dumps(list(data)), ""
    return run


def asp(aid, title, scope=None, goals=(), **kw):
    rec = {"id": aid, "status": "active", "title": title, "goals": list(goals)}
    if scope is not None:
        rec["scope"] = scope
    rec.update(kw)
    return rec


def coverage(wa, capsys, run):
    wa.cmd_coverage(argparse.Namespace(), run=run)
    return json.loads(capsys.readouterr().out)


def exits_2(capsys, fn):
    with pytest.raises(SystemExit) as e:
        fn()
    assert e.value.code == 2
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"error"}, "an unreadable input prints the error and nothing else"
    return out["error"]


# ------------------------------------------------------------------ coverage

def test_one_uncovered_numbered_priority_is_returned(wa, capsys):
    out = coverage(wa, capsys, runner([asp("asp-1", "Log analysis for every layer")]))
    assert out["uncovered_priorities"] == ["Deploy pipeline hardening"]
    assert out["uncovered_count"] == 1
    assert out["covered_by"] == {"Log analysis across every layer": "world:asp-1"}
    assert out["self_priorities"][:2] == ["Log analysis across every layer", "Deploy pipeline hardening"]


def test_all_covered_reports_an_empty_list_and_no_verdict(wa, capsys):
    world = [asp("asp-1", "Log analysis for every layer")]
    agent = [asp("asp-4", "Misc", goals=[{"id": "g-4-01", "title": "Harden the deploy pipeline"}])]
    out = coverage(wa, capsys, runner(world, agent))
    assert out["uncovered_priorities"] == [] and out["uncovered_count"] == 0
    assert out["covered_by"]["Deploy pipeline hardening"] == "agent:asp-4"
    assert out["active_aspiration_count"] == 2
    # What the model judges a priority against: every active title, by the ids covered_by uses.
    assert out["active_titles"] == {"world:asp-1": "Log analysis for every layer", "agent:asp-4": "Misc"}
    # AY1.8: facts only -- no signal, severity or boolean decision field.
    assert not {"signal", "severity", "should_plan"} & set(out)
    assert not any(isinstance(v, bool) for v in out.values())


def test_motivation_and_goal_categories_stand_in_for_the_missing_description(wa, capsys):
    world = [asp("asp-1", "Unrelated", motivation="log analysis everywhere"),
             asp("asp-2", "Other", goals=[{"id": "g-2-01", "title": "x", "category": "deploy-pipeline"}])]
    out = coverage(wa, capsys, runner(world))
    assert out["uncovered_priorities"] == []
    assert out["covered_by"] == {"Log analysis across every layer": "world:asp-1",
                                 "Deploy pipeline hardening": "world:asp-2"}


CATCH_ALL = [{"id": "g-1-%02d" % i, "title": t} for i, t in enumerate(
    ("Read the deploy notes", "Sort the pipeline list", "Try a harder hardening test",
     "Log one line", "Write the analysis", "Fix a layer", "Go across the bridge"))]


def test_a_catch_all_aspiration_covers_nothing_by_adding_its_goals_up(wa, capsys):
    """Joined into one text, hundreds of goal titles hold half the words of any priority: on the
    live queues one such aspiration "covered" priorities nobody had written."""
    out = coverage(wa, capsys, runner([asp("asp-1", "Upkeep", motivation="keep the lights on",
                                           goals=CATCH_ALL)]))
    assert out["uncovered_priorities"] == ["Log analysis across every layer", "Deploy pipeline hardening"]
    # Control: one goal whose own title holds the words does cover it.
    out = coverage(wa, capsys, runner([asp("asp-1", "Upkeep", goals=CATCH_ALL + [
        {"id": "g-1-90", "title": "Harden the deploy pipeline"}])]))
    assert out["uncovered_priorities"] == ["Log analysis across every layer"]


@pytest.mark.parametrize("status, covered", [
    ("pending", True), ("in-progress", True), ("blocked", True), ("completed", False),
    ("skipped", False), ("expired", False), ("superseded", False), ("decomposed", False),
    ("candidate", False)])
def test_only_open_goals_are_active_work(wa, capsys, status, covered):
    goal = {"id": "g-1-01", "title": "Harden the deploy pipeline", "status": status}
    out = coverage(wa, capsys, runner([asp("asp-1", "Upkeep", goals=[goal])]))
    assert ("Deploy pipeline hardening" in out["covered_by"]) is covered


def test_a_match_needs_half_of_the_telling_words_as_whole_words(wa):
    texts = wa.coverage_texts(asp("asp-1", "The deploy of all the things"))
    assert wa.priority_words("Teach the orchestra to sail") == ["teach", "orchestra", "sail"]
    assert wa.priority_words("What I Do") == ["what"], "nothing but common words: they stand"
    assert wa.text_covers(["deploy", "pipeline"], texts) is True  # one of two
    assert wa.text_covers(["deploy", "pipeline", "hardening"], texts) is False  # one of three
    assert wa.text_covers(["ploy"], texts) is False, "part of a word is no match"
    assert wa.text_covers([], texts) is False


def test_both_queues_are_read_through_the_compact_reader(wa, capsys):
    calls = []
    coverage(wa, capsys, runner([], [], calls))
    joined = [" ".join(str(c) for c in cmd) for cmd in calls]
    assert len(joined) == 2
    assert "core/scripts/aspirations-read.sh --active-compact" in joined[0]
    assert "core/scripts/agent-aspirations-read.sh --active-compact" in joined[1]


def test_missing_self_md_exits_2(wa, capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "SELF_PATH", tmp_path / "absent.md")
    assert "unreadable" in exits_2(capsys, lambda: wa.cmd_coverage(argparse.Namespace(), run=runner([])))


@pytest.mark.parametrize("text", ["", "---\nname: x\n---\n\n", "---\nname: x\n---\nprose with no structure\n"])
def test_empty_or_shapeless_self_md_exits_2(wa, capsys, text):
    wa.SELF_PATH.write_text(text, encoding="utf-8")
    exits_2(capsys, lambda: wa.cmd_coverage(argparse.Namespace(), run=runner([])))


def test_no_bound_agent_exits_2(wa, capsys, monkeypatch):
    monkeypatch.setattr(wa, "SELF_PATH", None)
    exits_2(capsys, lambda: wa.cmd_coverage(argparse.Namespace(), run=runner([])))


def _failing(kind):
    def run(cmd):
        joined = " ".join(str(c) for c in cmd)
        if "agent-aspirations-read.sh" not in joined:
            return 0, "[]", ""
        if kind == "rc":
            return 1, "", "daemon down"
        if kind == "raise":
            raise OSError("no bash")
        return 0, {"not-json": "{", "dict": '{"aspirations": []}'}[kind], ""
    return run


@pytest.mark.parametrize("kind", ["rc", "raise", "not-json", "dict"])
def test_a_failed_queue_read_exits_2_for_coverage(wa, capsys, kind):
    err = exits_2(capsys, lambda: wa.cmd_coverage(argparse.Namespace(), run=_failing(kind)))
    assert err.startswith("agent queue read")


# ------------------------------------------------------------------ check's sprint_scope

def test_three_sprint_aspirations_count_three(wa):
    queued = [("world", asp("asp-1", "a", "sprint")), ("world", asp("asp-2", "b", "sprint")),
              ("agent", asp("asp-3", "c", "sprint")), ("world", asp("asp-4", "d", "project"))]
    assert wa.sprint_scope(queued) == {"count": 3, "ids": ["world:asp-1", "world:asp-2", "agent:asp-3"]}


def test_null_scope_counts_only_at_four_goals_or_fewer(wa):
    five = [{"id": "g-%d" % i} for i in range(5)]
    four = five[:4]
    queued = [("world", asp("asp-5", "five goals", None, five)),
              ("world", asp("asp-6", "four goals", None, four)),
              ("world", asp("asp-7", "no goals"))]
    assert wa.sprint_scope(queued) == {"count": 2, "ids": ["world:asp-6", "world:asp-7"]}


AY13_FIELDS = ("self_priorities", "covered_priorities", "uncovered_priorities", "hours_since_novel_goal",
               "recurring_ratio", "active_aspiration_count", "goal_category_distribution", "config_thresholds")


def _check(wa, monkeypatch, tmp_path, run):
    world = tmp_path / "aspirations.jsonl"
    world.write_text("", encoding="utf-8")
    monkeypatch.setattr(wa, "ASP_PATH", world)
    monkeypatch.setattr(wa, "ASP_ARCHIVE_PATH", tmp_path / "aspirations-archive.jsonl")
    import _fresh_read
    monkeypatch.setattr(_fresh_read, "refresh_for_read", lambda *a, **k: None)
    wa.cmd_check(argparse.Namespace(ranked_goals=None, recurring=None), run=run)


def test_check_reports_sprint_scope_over_both_queues(wa, capsys, monkeypatch, tmp_path):
    run = runner([asp("asp-1", "a", "sprint"), asp("asp-2", "b", "project")],
                 [asp("asp-3", "c", "sprint"), asp("asp-4", "d", "sprint")])
    _check(wa, monkeypatch, tmp_path, run)
    out = json.loads(capsys.readouterr().out)
    assert out["sprint_scope"] == {"count": 3, "ids": ["world:asp-1", "agent:asp-3", "agent:asp-4"]}
    # AY1.3: the existing fields are all still there; the new key is additive.
    for key in AY13_FIELDS:
        assert key in out


@pytest.mark.parametrize("kind", ["rc", "raise", "not-json", "dict"])
def test_check_keeps_its_output_on_a_failed_queue_read_and_never_counts(wa, capsys, monkeypatch, tmp_path, kind):
    _check(wa, monkeypatch, tmp_path, _failing(kind))  # returns: no SystemExit, exit code unchanged
    out = json.loads(capsys.readouterr().out)
    for key in AY13_FIELDS:
        assert key in out, key
    assert set(out["sprint_scope"]) == {"error"} and out["sprint_scope"]["error"].startswith("agent queue read")


# ------------------------------------------------------------------ consumer pins

def test_skills_read_the_scripts_facts():
    scan = (REPO / ".claude/skills/aspirations-strategic-scan/SKILL.md").read_text(encoding="utf-8")
    # S3c's by-hand body moved to core/config/strategic-scan-world-fallback.md (item 418),
    # so S3b now runs to the end of Phase S3.
    s3b = scan[scan.index("# S3b: Self priority coverage"):scan.index("## Phase S4")]
    assert "work-alignment.sh coverage" in s3b and "uncovered_priorities" in s3b
    # The word match is a hint: the model judges every priority, not the leftovers alone.
    assert "for p in self_priorities if you judge no active_titles entry" in s3b
    assert "a hint, not a verdict" in s3b
    assert "Read agents/<agent>/self.md" not in s3b
    select = (REPO / ".claude/skills/aspirations-select/SKILL.md").read_text(encoding="utf-8")
    amb = select[select.index("# Ambition check"):select.index("### No-Goals Path")]
    assert "sprint_scope.count" in amb and "on its error count by hand" in amb and "small_count" not in amb


def test_one_stored_non_text_value_does_not_stop_the_priority_check(wa):
    aspirations = [{"id": "asp-1", "title": None, "description": {"value": "x"},
                    "goals": [{"id": "g-1-1", "title": None},
                              {"id": "g-1-2", "title": {"value": "nested"}},
                              {"id": "g-1-3", "title": "Deploy pipeline hardening pass"}]}]
    assert wa.match_priority("Deploy pipeline hardening", aspirations) is True
    assert wa.match_priority("Customer billing exports", aspirations) is False
