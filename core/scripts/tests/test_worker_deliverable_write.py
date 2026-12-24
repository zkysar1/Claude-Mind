""" -- the store-write boundary in worker_execute.py.

WHY THIS FILE EXISTS
Two Bodies of ONE agent executed the same recurring goal 21h apart and disagreed on
whether writing its declared deliverable was permitted: one declined the node write as
"encoding, reducer-only", the other performed it. Both closed green, so nothing failed
and nothing surfaced. The rule they disagreed about was a JUDGMENT ("is this learning
about the work, or the work itself?"). The ruling replaced it with a FIELD test: a write
whose target is NAMED in the goal's own verification.outcomes is the goal's deliverable
and a worker performs it; every other store write is encoding and stays reducer-only.

WHAT THIS SUITE PINS, AND WHY EACH HALF IS SEPARATE
The field test is deterministic code, so the cases that matter are the ones where a
judgment would have crept back in: names that merely CONTAIN the target, the same file
name in another directory, a glob remnant, a target outside the .md class, an unreadable
goal. Every one of them must resolve toward reducer-only (the fail-safe direction), and
the positive cases must resolve the other way, or the suite would pass over a test that
answers "reducer-only" to everything.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent      # core/scripts/
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(modname: str, filename: str):
    spec = importlib.util.spec_from_file_location(modname, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


we = _load("worker_execute", "worker_execute.py")

# A recurring measurement goal's outcomes: the node is named once as a comparison source
# and once as the thing to update, and the routine branch declares no write at all.
OUTCOMES = [
    "Probe data recorded for every metric and compared with the latest block in "
    "widget-latency-report.md",
    "If drift is material: widget-latency-report.md updated with a new Verified Values block",
    "If routine: lastAchievedAt advanced; no tree edit",
]
NODE = "world/knowledge/tree/area/widget-latency-report.md"


def _v(outcomes, target):
    return we.deliverable_write_verdict(outcomes, target)


# --------------------------- the field test: declared ---------------------------

def test_a_bare_name_in_the_outcomes_declares_the_target():
    v = _v(OUTCOMES, NODE)
    assert v.deliverable is True, v.reason
    # Every outcome that names the file is reported, so the Body reads how the goal
    # wants it written instead of stopping at the first mention (a comparison source).
    assert "verification.outcomes[0], [1]" in v.reason


@pytest.mark.parametrize("target", [
    "world/knowledge/tree/area/widget-latency-report.md",
    "/ext/Custom-Root/knowledge/tree/area/widget-latency-report.md",
    "widget-latency-report.md",
    "./knowledge/tree/area/widget-latency-report.md",
    "C:\\ext\\Custom-Root\\knowledge\\tree\\area\\widget-latency-report.md",
])
def test_the_form_of_the_target_path_does_not_matter_for_a_bare_name(target):
    assert _v(OUTCOMES, target).deliverable is True


@pytest.mark.parametrize("outcome, target", [
    # a path in the outcome must be a component-aligned suffix of the target path
    ("knowledge/tree/area/widget-notes.md updated",
     "/ext/Custom-Root/knowledge/tree/area/widget-notes.md"),
    # the virtual store prefix is dropped as well as kept: real roots carry other names
    ("world/knowledge/tree/area/widget-notes.md updated",
     "/ext/Custom-Root/knowledge/tree/area/widget-notes.md"),
    ("world/knowledge/tree/area/widget-notes.md updated",
     "world/knowledge/tree/area/widget-notes.md"),
    ("meta/strategies/widget-notes.md updated", "/ext/Meta-Root/strategies/widget-notes.md"),
    # the whole absolute path, as written
    ("/ext/Custom-Root/area/widget-notes.md updated", "/ext/Custom-Root/area/widget-notes.md"),
])
def test_a_path_in_an_outcome_declares_the_file_it_ends_at(outcome, target):
    assert _v([outcome], target).deliverable is True


@pytest.mark.parametrize("outcome", [
    "(widget-notes.md)",
    "`widget-notes.md`.",
    "widget-notes.md:12 corrected",
    "the widget-notes.md's table updated",
    "update widget-notes.md, then verify",
    "[notes](area/widget-notes.md)",
])
def test_punctuation_and_markup_around_a_name_are_ignored(outcome):
    assert _v([outcome], "world/knowledge/tree/area/widget-notes.md").deliverable is True


# --------------------------- the field test: NOT declared ---------------------------

def test_an_undeclared_target_is_reducer_only():
    """The fail-safe default. The goal's other outcomes do not make every file fair game."""
    v = _v(OUTCOMES, "world/knowledge/tree/area/some-other-node.md")
    assert v.deliverable is False
    assert "not named in any of the goal's 3" in v.reason
    assert "reducer-only" in v.reason


def test_the_reducer_only_advice_names_where_a_released_goals_content_goes():
    """An encoding_capture for a goal that is never completed is not routed (guard-100016),
    so a Body that releases must be told to put the content on the goal record instead."""
    v = _v(OUTCOMES, "world/knowledge/tree/area/some-other-node.md")
    assert "progress_note" in v.reason
    assert "never completed is not routed" in v.reason


@pytest.mark.parametrize("outcome, target", [
    # same file name, different directory: a path in the outcome pins the directory
    ("knowledge/tree/area/widget-notes.md updated",
     "/ext/Custom-Root/knowledge/tree/other/widget-notes.md"),
    # a suffix that is not component-aligned is another directory's file
    ("tree/area/widget-notes.md updated", "/ext/Custom-Root/mytree/area/widget-notes.md"),
    # a name that merely CONTAINS the target, or extends it
    ("my-widget-notes.md updated", "world/knowledge/tree/area/widget-notes.md"),
    ("widget-notes.md.bak restored", "world/knowledge/tree/area/widget-notes.md"),
    ("widget-notes.mdx rewritten", "world/knowledge/tree/area/widget-notes.md"),
    ("widget-notes updated", "world/knowledge/tree/area/widget-notes.md"),
    # case is significant on the stores this governs
    ("Widget-Notes.md updated", "world/knowledge/tree/area/widget-notes.md"),
    # a root-level file is declared by its bare name: a prefixed form cannot be matched
    # against an external root with another name, and the failure direction is reducer-only
    ("world/widget-notes.md updated", "/ext/Custom-Root/widget-notes.md"),
    # `..` cannot smuggle a match: the target collapses to world/widget-notes.md
    ("conventions/widget-notes.md updated", "world/conventions/../widget-notes.md"),
])
def test_names_that_do_not_name_the_target_leave_it_reducer_only(outcome, target):
    assert _v([outcome], target).deliverable is False


def test_a_glob_remnant_cannot_declare_a_file_called_dot_md():
    """`all *.md files` tokenizes to `.md`, which is the remnant of a glob, not a name."""
    v = _v(["every file matching *.md reviewed"], "world/.md")
    assert v.deliverable is False


@pytest.mark.parametrize("target", [
    "world/knowledge/tree/area/widget-notes.md.bak",
    "world/knowledge/tree/area/widget-notes",
])
def test_a_non_file_or_wrong_suffix_target_is_reducer_only(target):
    """A target that is not a store file (an extension-less path, a .bak) is not a
    deliverable whatever the outcomes name."""
    named_everything = [f"{Path(target).name} updated", f"{target} updated"] + OUTCOMES
    v = _v(named_everything, target)
    assert v.deliverable is False


@pytest.mark.parametrize("target", [
    "world/pipeline.jsonl",
    "world/reasoning-bank.jsonl",
    "agents/alpha/session/working-memory.yaml",
    "world/knowledge/tree/_tree.yaml",
])
def test_a_named_non_md_store_target_is_a_deliverable(target):
    """: the blanket-reducer-only-for-non-.md gate contradicted the selector's
    own policy and measured fleet practice. A non-.md store file NAMED in the outcomes is
    the goal's deliverable, judged the same field test as a .md file."""
    named_everything = [f"{Path(target).name} updated", f"{target} updated"] + OUTCOMES
    v = _v(named_everything, target)
    assert v.deliverable is True
    assert "named in verification.outcomes" in v.reason


@pytest.mark.parametrize("target", [
    "world/pipeline.jsonl",
    "world/reasoning-bank.jsonl",
    "agents/alpha/session/working-memory.yaml",
    "world/knowledge/tree/_tree.yaml",
])
def test_an_unnamed_non_md_store_target_stays_reducer_only(target):
    """: a non-.md store file NOT named in the outcomes is still encoding and
    stays reducer-only — the failure direction is a worker declining a write the reducer
    recovers, never a worker writing a store nobody scoped it to touch."""
    unnamed = ["Some other outcome", "and another thing"] + OUTCOMES
    v = _v(unnamed, target)
    assert v.deliverable is False
    assert "not named in any of the goal" in v.reason


@pytest.mark.parametrize("outcomes", [None, "widget-latency-report.md updated", {},
                                      [], [1, None, {"x": "widget-latency-report.md"}]])
def test_a_bad_value_reads_as_nothing_declared(outcomes):
    assert _v(outcomes, NODE).deliverable is False


@pytest.mark.parametrize("target", [None, "", "   ", "."])
def test_no_target_is_reducer_only_and_says_so(target):
    v = _v(OUTCOMES, target)
    assert v.deliverable is False
    assert "no target" in v.reason



# --------------------------- repository files () ---------------------------

@pytest.mark.parametrize("target", [
    "core/scripts/widget_census.py",
    "core/scripts/tests/test_widget_census.py",
    ".claude/skills/widget-skill/SKILL.md",
    "core/config/conventions/widget-protocol.md",
    "mind_api/src/widget_endpoint.py",
    "CLAUDE.md",
    "world/scripts/widget_census.py",
    "world/scripts/widget-check.sh",
    "world/audit-reports/g-900-01/scripts/probe.py",
    "widget-service/src/app/page.tsx",
    "/srv/product/widget-service/src/widget.ts",
    str(we.PROJECT_ROOT / "core" / "scripts" / "widget_census.py"),
    "C:\\ext\\acme-service\\src\\Widget.java",
])
def test_a_repository_file_is_the_goals_work_whatever_the_outcomes_name(target):
    """A Body asking about a code file got reducer-only and released whole code goals with
    --reason-kind role, each hidden from every worker for 24 h (g-378-17707)."""
    for outcomes in ([], OUTCOMES, None):
        v = _v(outcomes, target)
        assert v.deliverable is True, (target, outcomes, v.reason)
        assert "g-378-17707" in v.reason


@pytest.mark.parametrize("target", [
    "world/conventions/widget-monitors.yaml",
    "world/readings/widget-flow.json",
    "agents/alpha/temp/widget_probe.py",
    "meta/scripts/widget_tuner.py",
])
def test_a_store_file_with_a_code_like_name_takes_the_field_test(target):
    """: a non-.md store file whose name looks code-like still takes the
    field test — NAMED in the outcomes it is a deliverable, judged by name not by class."""
    v = _v(OUTCOMES + [f"{target} updated"], target)
    assert v.deliverable is True
    assert "named in verification.outcomes" in v.reason


@pytest.mark.parametrize("target", [
    "/ext/Custom-Root/pipeline.jsonl",
    "/ext/checkout/agents/widget-agent/session/working-memory.yaml",
    "/ext/Custom-Root/knowledge/tree/area/widget-notes.md",
    "core/../world/knowledge/tree/area/widget-notes.md",
])
def test_a_store_file_is_not_admitted_by_where_it_sits_or_how_its_path_is_spelled(target):
    """A world root may sit at any path and a ".." can climb out of a framework prefix, so
    neither the root nor the spelling admits a store file: it stays on the field test."""
    v = _v(["the widget behaves"], target)
    assert v.deliverable is False, v.reason
    assert "about this one write, never the goal" in v.reason


@pytest.mark.parametrize("target", [
    ".claude/settings.local.json",
    "core/scripts/settings-structural-validator.py",
    "core/scripts/settings-structural-validator.sh",
    str(we.PROJECT_ROOT / ".claude" / "settings.local.json"),
])
def test_a_constitutional_anchor_is_refused_with_its_own_reason(target):
    """No Body edits an anchor, so the refusal must not send a Body to release the goal."""
    v = _v(OUTCOMES + [f"{target} updated"], target)
    assert v.deliverable is False
    assert "constitutional anchor" in v.reason
    assert "--reason-kind role" not in v.reason


def test_absolute_store_paths_are_store_files_not_outside_files(monkeypatch):
    monkeypatch.setattr(we, "WORLD_DIR", Path("/srv/mind-data/world"))
    monkeypatch.setattr(we, "META_DIR", Path("/srv/mind-data/meta"))
    node = "/srv/mind-data/world/knowledge/tree/area/widget-latency-report.md"
    assert _v(OUTCOMES, "/srv/mind-data/world/widget-ledger.jsonl").deliverable is False
    assert _v(OUTCOMES, "/srv/mind-data/meta/widget-strategy.yaml").deliverable is False
    assert _v([], node).deliverable is False
    assert _v(OUTCOMES, node).deliverable is True
    assert _v([], "/srv/mind-data/world/scripts/widget_census.py").deliverable is True
    state = we.PROJECT_ROOT / "agents" / "alpha" / "temp" / "widget-state.yaml"
    assert _v(OUTCOMES, str(state)).deliverable is False

# --------------------------- the reader ---------------------------

def _fake_query(tmp_path, body):
    script = tmp_path / "fake-aspirations-query.sh"
    script.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def _records_script(tmp_path, records, args_file=None):
    record_args = f"echo \"$*\" > '{args_file}'\n" if args_file else ""
    return _fake_query(tmp_path, record_args + f"cat <<'EOF'\n{json.dumps(records)}\nEOF\n")


def test_goal_outcomes_asks_the_store_by_id_and_returns_the_outcomes(tmp_path, monkeypatch):
    args_file = tmp_path / "args"
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(
        tmp_path, [{"id": "g-900-01", "source": "world",
                    "verification": {"outcomes": OUTCOMES}}], args_file))
    assert we.goal_outcomes("g-900-01") == (OUTCOMES, None)
    assert args_file.read_text(encoding="utf-8").split() == [
        "--goal-field", "id", "g-900-01", "--full"]


@pytest.mark.parametrize("record", [
    {"id": "g-900-01", "source": "world"},
    {"id": "g-900-01", "source": "world", "verification": None},
    {"id": "g-900-01", "source": "world", "verification": {"checks": []}},
    {"id": "g-900-01", "source": "world", "verification": {"outcomes": "not a list"}},
])
def test_a_goal_that_declares_no_outcomes_is_an_answer_not_a_failure(
        tmp_path, monkeypatch, record):
    """Nothing declared is a readable fact (-> reducer-only), distinct from no answer."""
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(tmp_path, [record]))
    assert we.goal_outcomes("g-900-01") == ([], None)


@pytest.mark.parametrize("body", [
    "echo 'daemon unreachable' >&2; exit 1\n",
    "echo 'not json'\n",
    "echo '{\"id\": \"g-900-01\"}'\n",
    "echo '[]'\n",
])
def test_no_usable_answer_is_None_with_a_reason(tmp_path, monkeypatch, body):
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _fake_query(tmp_path, body))
    outcomes, why = we.goal_outcomes("g-900-01")
    assert outcomes is None
    assert "g-900-01" in why


def test_one_id_in_both_queues_needs_a_source_to_be_read(tmp_path, monkeypatch):
    world = {"id": "g-900-01", "source": "world", "verification": {"outcomes": ["a.md edited"]}}
    agent = {"id": "g-900-01", "source": "agent", "verification": {"outcomes": ["b.md edited"]}}
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(tmp_path, [world, agent]))
    outcomes, why = we.goal_outcomes("g-900-01")
    assert outcomes is None and "pass --source" in why
    assert we.goal_outcomes("g-900-01", "agent") == (["b.md edited"], None)
    assert we.goal_outcomes("g-900-01", "world") == (["a.md edited"], None)


_POINTER = {"id": "g-900-01", "source": "world", "status": "superseded",
            "verification": {"outcomes": ["old.md edited"]}}
_LIVE = {"id": "g-900-01", "source": "world", "status": "in-progress",
         "verification": {"outcomes": ["live.md edited"]}}


@pytest.mark.parametrize("records", [[_POINTER, _LIVE], [_LIVE, _POINTER]],
                         ids=["pointer-first", "live-first"])
def test_a_rehomed_goal_is_read_from_its_live_copy(tmp_path, monkeypatch, records):
    """A same-id rehome leaves a superseded pointer beside the live copy (the pointer comes
    first in the store); the live copy decides, with or without --source."""
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(tmp_path, records))
    assert we.goal_outcomes("g-900-01") == (["live.md edited"], None)
    assert we.goal_outcomes("g-900-01", "world") == (["live.md edited"], None)


def test_a_rehomed_goal_without_one_live_copy_is_not_read_as_one(tmp_path, monkeypatch):
    other = dict(_LIVE, verification={"outcomes": ["other.md edited"]})
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(tmp_path, [_POINTER, _LIVE, other]))
    outcomes, why = we.goal_outcomes("g-900-01")
    assert outcomes is None and "2 records" in why
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", _records_script(tmp_path, [_POINTER]))
    assert we.goal_outcomes("g-900-01") == (["old.md edited"], None)


# --------------------------- the CLI ---------------------------

def _run(capsys, monkeypatch, outcomes, why=None, *argv):
    monkeypatch.setattr(we, "goal_outcomes", lambda goal_id, source=None: (outcomes, why))
    rc = we._main(["deliverable-write", *argv])
    out, err = capsys.readouterr()
    return rc, out.strip(), err


def test_cli_declared_write_prints_deliverable_and_exits_0(capsys, monkeypatch):
    rc, out, err = _run(capsys, monkeypatch, OUTCOMES, None,
                        "--goal", "g-900-01", "--target", NODE)
    assert (rc, out) == (0, "deliverable")
    assert "verification.outcomes[0], [1]" in err


def test_cli_undeclared_write_prints_reducer_only_and_exits_1(capsys, monkeypatch):
    rc, out, err = _run(capsys, monkeypatch, OUTCOMES, None, "--goal", "g-900-01",
                        "--target", "world/knowledge/tree/area/some-other-node.md")
    assert (rc, out) == (1, "reducer-only")
    assert "undeclared" in err


def test_cli_a_repository_file_is_answered_without_reading_the_goal(capsys, monkeypatch):
    def _no_read(goal_id, source=None):
        raise AssertionError("the goal was read for a repository file")
    monkeypatch.setattr(we, "goal_outcomes", _no_read)
    rc = we._main(["deliverable-write", "--goal", "g-900-01",
                   "--target", "core/scripts/widget_census.py"])
    out, err = capsys.readouterr()
    assert (rc, out.strip()) == (0, "deliverable")
    assert "g-378-17707" in err


def test_cli_an_unreadable_goal_is_reducer_only_for_now_and_never_a_permit(capsys, monkeypatch):
    """Fail CLOSED, the opposite of claim-role-recheck: unreadable declares nothing."""
    rc, out, err = _run(capsys, monkeypatch, None, "the store is down",
                        "--goal", "g-900-01", "--target", NODE)
    assert (rc, out) == (3, "unreadable")
    assert "the store is down" in err and "reducer-only for now" in err


def test_cli_a_malformed_goal_id_is_a_usage_error_and_reads_nothing(capsys, monkeypatch):
    called = []
    monkeypatch.setattr(we, "goal_outcomes", lambda *a, **k: called.append(a) or (OUTCOMES, None))
    rc = we._main(["deliverable-write", "--goal", "widget", "--target", NODE])
    out, err = capsys.readouterr()
    assert (rc, out, called) == (2, "", [])
    assert "usage error" in err


def test_cli_passes_the_source_through_to_the_reader(capsys, monkeypatch):
    seen = []
    monkeypatch.setattr(we, "goal_outcomes",
                        lambda goal_id, source=None: seen.append((goal_id, source)) or (OUTCOMES, None))
    assert we._main(["deliverable-write", "--goal", "g-900-01", "--source", "agent",
                     "--target", NODE]) == 0
    capsys.readouterr()
    assert seen == [("g-900-01", "agent")]


# --------------------------- the table row ---------------------------

def test_the_boundary_has_an_explicit_lifecycle_row_that_states_the_field_test():
    """Outcome 1-3 of : an explicit row, implementing the FIELD test, with the
    undeclared default reducer-only. The row is declared AND built, so it is not pending."""
    assert "goal-deliverable-write" in we.CANONICAL_LIFECYCLE_STAGES
    row = we.LIFECYCLE_DISPOSITIONS["goal-deliverable-write"]
    assert row.kind == we.WORKER_ONLY
    assert row.pending_goal is None
    assert "deliverable-write" in row.target
    for phrase in ("verification.outcomes", "FIELD test", "reducer-only", "Undeclared"):
        assert phrase in row.why, f"the row no longer says {phrase!r}"
    assert we.lifecycle_gaps() == []


# --------------------------- the claim-time reasons ---------------------------

def test_the_judgment_phrased_claim_time_reasons_point_at_the_field_test():
    """Both reasons told a Body to release a goal 'if the work ENCODES to the tree', which
    is the judgment the two Bodies split on. They must name the field test beside it."""
    skill_less = we.skill_eligibility(None)
    assert "ENCODES" in skill_less.reason          # the instruction itself is unchanged
    assert "NOT EVALUATED" in skill_less.reason
    assert "deliverable-write" in skill_less.reason
    promoted = we.goal_eligibility(None, None, source="agent", agent="widget-agent",
                                   claim_probe=lambda agent: (True, "stand-in"))
    assert "SOURCE-GATE AFFIRMATIVE" in promoted.reason
    # The promoted reason embeds the skill-less text above, so assert on the sentence that
    # only the SOURCE-GATE site adds: the bare token would pass without that site's edit.
    assert "the outcomes NAME is a deliverable, not encoding" in promoted.reason


# --------------------------- the worker-loop wording (outcome 4) ---------------------------

SKILL = PROJECT_ROOT / ".claude" / "skills" / "worker-loop" / "SKILL.md"


def _skill_text():
    return SKILL.read_text(encoding="utf-8")


def test_phase_2_9_asks_the_field_test_before_it_says_release():
    """The role judgment read 'ENCODES to tree -> REDUCER-ONLY -> release it', so a Body
    that stopped at the release command never reached a carve-out written below it. The
    field test has to come first, as a condition on the release."""
    text = _skill_text()
    start = text.index("# Phase 2.9")
    region = text[start:text.index("# Phase 2.95", start)]
    assert "deliverable-write" in region
    assert region.index("deliverable-write") < region.index("aspirations-release.sh")


@pytest.mark.parametrize("target", [
    "world/reasoning-bank.jsonl",                          # the non-.md refusal
    "world/knowledge/tree/area/some-other-node.md",        # the undeclared-.md refusal
])
def test_a_refusal_says_it_judges_one_write_and_not_the_goal(target):
    """A Body read 'reducer-only' as a verdict on the GOAL and released three product-code
    goals with --reason-kind role in 34 minutes (2026-11-21), each then hidden from every
    worker for 24 h. Both refusals must say the verdict is about the one write."""
    v = _v(OUTCOMES, target)
    assert v.deliverable is False
    assert "about this one write, never the goal" in v.reason
    assert "--reason-kind role --role-act store-write only when this write is the goal's whole work" in v.reason


def test_a_declared_write_does_not_carry_the_refusal_sentence():
    assert "never the goal" not in _v(OUTCOMES, NODE).reason


def test_phase_2_9_releases_the_goal_only_when_the_write_is_its_work():
    """The release under the field test read 'Anything else is the reducer's: release it
    unstarted', so a refused incidental write released the whole goal. The release must
    sit under the branch where the goal has no other work."""
    text = _skill_text()
    assert "Anything else is the reducer's" not in text
    start = text.index("# Phase 2.9")
    region = text[start:text.index("# Phase 2.95", start)]
    check = region.index("deliverable-write")
    skip, none = region.index("skip that ONE write", check), region.index("if the goal has no other", check)
    release = region.index("--reason-kind role", check)
    assert skip < none < release


def test_the_capture_lane_prohibition_names_its_own_scope():
    """'Do NOT create the rb/guardrail/tree artifact here' left 'here' to the reader and
    two Bodies read it two ways. The header now names Phases 3.5-3.66 as the scope and
    sends a goal-named write to Phase 2.9."""
    text = _skill_text()
    assert "artifact here" not in text
    start = text.index("# CAPTURE LANES")
    header = text[start:text.index("# Phase 3.5", start)]
    assert "(3.5-3.66)" in header
    assert "Phase 2.9" in header
