"""A goal that nobody gave a category keeps none: the selector does not guess one ().

The selector used to fill the gap with the best fuzzy match of the goal's title and text
among the tree nodes. Measured 2026-12-17 on 616 records whose author had chosen a tree node
as the label: the match named that label in 0 to 1 percent of cases, and 96 to 98 percent of
its picks fell on two nodes, the two with the most front-matter terms. The category keys the
retrieval before a pick and the lane pin, so a wrong one costs more than none.

Pattern mirrors test_goal_selector_starvation_boost.py: spec_from_file_location load of the
hyphen-named module, MIND_AGENT restored after the import, no subprocess, no daemon.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
_spec = importlib.util.spec_from_file_location("goal_selector_category", CORE_SCRIPTS / "goal-selector.py")
gs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gs)
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

# The title holds the key of an eligible tree node word for word: the strongest match there is.
GOAL = {"id": "g-1-1", "title": "Fix the retry-logic of the uploader", "priority": "HIGH",
        "description": "retry-logic gives up after one attempt"}


@pytest.fixture
def world_with_a_matching_node(tmp_path, monkeypatch):
    tree = tmp_path / "knowledge" / "tree"
    tree.mkdir(parents=True)
    (tree / "_tree.yaml").write_text(
        "nodes:\n  retry-logic:\n    summary: 'Retry logic of the uploader'\n"
        "    file: world/knowledge/tree/retry-logic.md\n    depth: 3\n    children: []\n",
        encoding="utf-8")
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)


@pytest.mark.parametrize("stored, tags", [(None, []), ("", []), ("uncategorized", []), (None, [""])])
def test_a_goal_without_a_category_is_not_given_a_tree_node(world_with_a_matching_node, stored, tags):
    assert gs._resolve_category({**GOAL, "category": stored}, {"tags": tags}) == "uncategorized"


def test_the_aspiration_tag_stands_in_when_there_is_one(world_with_a_matching_node):
    assert gs._resolve_category(GOAL, {"tags": ["uploads", "other"]}) == "uploads"


def test_a_stated_category_is_kept(world_with_a_matching_node):
    assert gs._resolve_category({**GOAL, "category": "uploads"}, {"tags": ["other"]}) == "uploads"


@pytest.mark.parametrize("category, last, coherent", [
    ("uploads", "uploads", 2.0),        # control: a shared category still earns the bonus
    ("uploads", "billing", 0),
    (None, "uncategorized", 0),         # two goals nobody labelled share no subject
    ("uncategorized", "uncategorized", 0),
])
def test_only_a_stated_category_earns_the_coherence_bonus(
        tmp_path, monkeypatch, category, last, coherent):
    monkeypatch.setattr(gs, "WORLD_DIR", tmp_path)
    gs._ACTIVE_DIRECTIVES = []
    cand = {"goal": {**GOAL, "category": category}, "aspiration": {"id": "asp-1"}, "source": "world"}
    scored = gs.score_goal(cand, {"last_goal_category": last}, [], [], epsilon=0.0, noise_scale=0.0)
    assert scored["raw"]["context_coherence"] == coherent
