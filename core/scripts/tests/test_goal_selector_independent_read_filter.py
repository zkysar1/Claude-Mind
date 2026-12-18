"""test_goal_selector_independent_read_filter.py --  ranking-time
independent-read exclusion.

The independent-read claim gate (gates.independent_read) refuses an agent named
in a goal's ``not_by``, and alpha on a read carrying the marker tag. Before this
change the selector never asked that question, so an excluded reader was ranked
the goal, picked it, and was refused only at claim (or, before the gate knew the
suffix tag, not at all: g-391-253). collect_candidates now drops exactly the
goals the claim gate would refuse for the CALLING agent, and collect_blocked
classifies the same goals not_my_lane -- the exact inverse, so a goal is a
candidate XOR blocked, never both and never neither (guard-1698).

Coverage:
  * the fixture's gate verdicts, asserted first (guard-2421);
  * the excluded agent's candidates omit the goal; every other agent keeps it;
  * the text FLAG is not a refusal: a read whose prose names the agent stays a
    candidate, exactly as the claim lets it through;
  * collect_blocked is the exact inverse, with a synthesized blocker_ref;
  * the filter writes no gate-firing records (positive control: a plain
    evaluate() does).
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

import gates.independent_read as ir  # noqa: E402  (first, so goal-selector reuses THIS module object)

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _goal(gid, title, **extra):
    g = {"id": gid, "title": title, "status": "pending",
         "participants": ["agent"], "category": "ops", "priority": "MEDIUM"}
    g.update(extra)
    return g


G_NOT_BY = _goal("g-not-by", "Review: PR 77", not_by=["bravo"])
G_TAGGED = _goal("g-tagged", "Delta read of the reader",
                 tags=["use-reader-independent-read"])
G_TEXT = _goal("g-text", "Review: PR 78",
               description="An independent read, not by bravo.")
G_PLAIN = _goal("g-plain", "Tidy the widget notes")
ALL_GOALS = [G_NOT_BY, G_TAGGED, G_TEXT, G_PLAIN]
ALL_IDS = {g["id"] for g in ALL_GOALS}


def _asps(goals):
    return [{"id": "asp-test", "status": "active", "goals": goals}]


def _ids(candidates):
    return {c["goal"]["id"] for c in candidates}


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    """A tmp world with no lane-pin registry, no runner capabilities, and the
    gate's telemetry pointed nowhere."""
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: set())
    monkeypatch.setattr(ir, "_gate_log", lambda *a, **k: None)
    gs._LANE_PINNED_OUT.clear()
    gs._LANE_IN.clear()
    yield tmp_path
    gs._LANE_PINNED_OUT.clear()
    gs._LANE_IN.clear()


def test_fixture_verdicts_are_as_designed():
    def verdict(agent, goal):
        return ir.evaluate(agent, goal, telemetry=False)
    assert verdict("bravo", G_NOT_BY)["verdict"] == "not-by"
    assert verdict("alpha", G_NOT_BY)["would_block"] is False
    assert verdict("alpha", G_TAGGED)["verdict"] == "out-of-independence"
    assert verdict("bravo", G_TAGGED)["would_block"] is False
    text = verdict("bravo", G_TEXT)
    assert text["would_block"] is False and text["verdict"] == "text-names-agent"
    for agent in ("alpha", "bravo", "zeta"):
        assert verdict(agent, G_PLAIN)["verdict"] == "no-tag"


@pytest.mark.parametrize("agent,dropped", [
    ("bravo", {"g-not-by"}),
    ("alpha", {"g-tagged"}),
    ("zeta", set()),
])
def test_only_the_excluded_agent_loses_the_goal(monkeypatch, agent, dropped):
    monkeypatch.setattr(gs, "AGENT_NAME", agent)
    cands = gs.collect_candidates(_asps(ALL_GOALS), source="world")
    assert _ids(cands) == ALL_IDS - dropped, (agent, _ids(cands))


def test_text_flag_is_not_a_refusal(monkeypatch):
    """bravo is named in G_TEXT's prose but not in a not_by: the claim lets bravo
    through with a warning, so the ranking must keep the goal for bravo too."""
    monkeypatch.setattr(gs, "AGENT_NAME", "bravo")
    assert "g-text" in _ids(gs.collect_candidates(_asps([G_TEXT]), source="world"))
    assert gs.collect_blocked(_asps([G_TEXT])) == []


@pytest.mark.parametrize("agent,blocked_id,verdict", [
    ("bravo", "g-not-by", "not-by"),
    ("alpha", "g-tagged", "out-of-independence"),
])
def test_blocked_view_is_the_exact_inverse(monkeypatch, agent, blocked_id, verdict):
    monkeypatch.setattr(gs, "AGENT_NAME", agent)
    cand_ids = _ids(gs.collect_candidates(_asps(ALL_GOALS), source="world"))
    blocked = gs.collect_blocked(_asps(ALL_GOALS))
    blocked_ids = {b["goal_id"] for b in blocked}
    assert blocked_ids == {blocked_id}, blocked
    assert cand_ids & blocked_ids == set()
    assert cand_ids | blocked_ids == ALL_IDS

    entry = blocked[0]
    assert entry["block_reason"] == "not_my_lane", entry
    detail = entry["block_detail"]
    assert "Independent read" in detail and agent in detail and verdict in detail, detail
    ref = entry["blocker_ref"]
    assert isinstance(ref, dict) and ref["type"] == "resource", ref
    assert ref["external_id"].startswith("independent-read:"), ref


def test_blocked_view_is_empty_for_an_agent_nobody_excludes(monkeypatch):
    monkeypatch.setattr(gs, "AGENT_NAME", "zeta")
    assert gs.collect_blocked(_asps(ALL_GOALS)) == []


def test_ranking_filter_writes_no_gate_firings(monkeypatch):
    logged = []
    monkeypatch.setattr(ir, "_gate_log",
                        lambda gate_id, decision, **kw: logged.append(decision))
    # positive control: the recorder is wired, and a plain evaluate() logs.
    ir.evaluate("bravo", G_NOT_BY)
    assert logged == ["block"], logged
    logged.clear()

    monkeypatch.setattr(gs, "AGENT_NAME", "bravo")
    gs.collect_candidates(_asps(ALL_GOALS), source="world")
    gs.collect_blocked(_asps(ALL_GOALS))
    assert logged == [], "the ranking-time filter must write no firing records"
