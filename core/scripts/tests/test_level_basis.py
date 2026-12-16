"""test_level_basis.py -- what a tree node's level rests on, and an unknown
confidence in the match scorer and on the read paths (g-395-12).

Pinned here:

1. tree_match.level_basis reads a node as stored and answers with one word
   (measured, declared, inherited, unknown), or None for a node with no level.
2. The match scorer gives an unknown confidence no boost and gives every other
   value the number the formula it replaced gave, so the ranking is unchanged.
3. The read paths print what the index holds: retrieval no longer turns a
   missing confidence into 0, and the places that print one node carry the
   label without writing it back.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# A clean world for the tree_match import, the way test_provenance_confidence.py
# does it; the environment is put back straight after.
_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")
os.environ["MIND_WORLD"] = tempfile.mkdtemp(prefix="test-level-basis-")
os.environ.pop("MIND_AGENT", None)
try:
    import tree_match as tm  # noqa: E402
finally:
    if _ORIG_MIND_WORLD is not None:
        os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
    else:
        os.environ.pop("MIND_WORLD", None)
    if _ORIG_MIND_AGENT is not None:
        os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT

import knowledge_model_census as census  # noqa: E402

BASE = {"depth": 3, "capability_level": "CALIBRATE"}
CHANNEL = "substring"

LEVEL_CASES = [
    ({}, None),
    ({"confidence": 0.7}, None),
    ({"capability_level": ""}, None),
    ({"capability_level": "EXPLOIT"}, "inherited"),
    ({"capability_level": "EXPLOIT", "confidence": None}, "inherited"),
    ({"capability_level": "EXPLOIT", "accuracy": 0.9, "sample_size": 12}, "inherited"),
    ({"capability_level": "EXPLORE", "confidence": 0.30}, "declared"),
    ({"capability_level": "CALIBRATE", "confidence": 0.55}, "declared"),
    ({"capability_level": "REFERENCE"}, "declared"),
    ({"capability_level": "REFERENCE", "confidence": 0.4}, "declared"),
    ({"capability_level": "CALIBRATE", "confidence": 0.55, "accuracy": 0.5, "sample_size": 2}, "declared"),
    ({"capability_level": "CALIBRATE", "confidence": 0.55, "accuracy": 0.5, "sample_size": "many"}, "declared"),
    ({"capability_level": "CALIBRATE", "confidence": 0.55, "accuracy": 0.5, "sample_size": 3}, "measured"),
    ({"capability_level": "EXPLOIT", "confidence": 0.82, "accuracy": 0.82, "sample_size": 40}, "measured"),
    ({"capability_level": "EXPLOIT", "confidence": 0.82, "sample_size": 40}, "unknown"),
    ({"capability_level": "EXPLOIT", "confidence": 0.82}, "unknown"),
    ({"capability_level": "EXPLOIT", "confidence": 0.55}, "unknown"),
    ({"capability_level": "CALIBRATE", "confidence": 0.30}, "unknown"),
    ({"capability_level": "CALIBRATE", "confidence": "high"}, "unknown"),
]


@pytest.mark.parametrize("node, expected", LEVEL_CASES)
def test_level_basis_reads_the_node_as_stored(node, expected):
    before = json.dumps(node, sort_keys=True)
    assert tm.level_basis(node) == expected
    assert json.dumps(node, sort_keys=True) == before


@pytest.mark.parametrize("not_a_node", [None, "EXPLOIT", 3, ["capability_level"]])
def test_level_basis_of_something_that_is_not_a_node_is_none(not_a_node):
    assert tm.level_basis(not_a_node) is None


def _number_after(text, marker):
    """The integer written right after marker, read digit by digit."""
    start = text.index(marker) + len(marker)
    end = start
    while end < len(text) and text[end].isdigit():
        end += 1
    return int(text[start:end])


def test_the_measured_floor_is_the_sample_at_which_accuracy_sync_writes_confidence():
    text = (CORE_SCRIPTS / "tree-accuracy-sync.py").read_text(encoding="utf-8")
    assert _number_after(text, "apply_confidence_min=") == tm.MEASURED_SAMPLE_FLOOR
    assert _number_after(text, '"--confidence-min-sample", type=int, default=') == tm.MEASURED_SAMPLE_FLOOR


def test_the_census_and_the_read_path_agree_on_the_creation_pairs():
    # The census keeps its own copy on purpose: a ruler does not import the
    # constant it measures. This is what notices the two drifting apart.
    assert tuple(census.CREATION_PAIRS) == tuple(tm.CREATION_PAIRS)


@pytest.mark.parametrize(
    "value", [None, 0, 0.0, 0.2, 0.3, 0.55, 0.9, 1, "0.4", "", [], "abc", True, False])
def test_the_scorer_gives_every_confidence_the_number_the_old_formula_gave(value):
    node = dict(BASE, confidence=value)
    without = tm._compute_match_score("k", dict(BASE), CHANNEL)
    old_term = tm.safe_num(value or 0, 0.0, rid="k", field="confidence") * tm.CONFIDENCE_SCALE
    assert tm._compute_match_score("k", node, CHANNEL) == pytest.approx(without + old_term, abs=1e-12)


def test_an_unknown_confidence_earns_no_boost_and_ranks_below_any_known_one():
    absent = tm._compute_match_score("k", dict(BASE), CHANNEL)
    null = tm._compute_match_score("k", dict(BASE, confidence=None), CHANNEL)
    zero = tm._compute_match_score("k", dict(BASE, confidence=0.0), CHANNEL)
    low = tm._compute_match_score("k", dict(BASE, confidence=0.2), CHANNEL)
    high = tm._compute_match_score("k", dict(BASE, confidence=0.9), CHANNEL)
    assert absent == null == zero
    assert high > low > null


def test_retrieval_neither_prints_nor_scores_an_unknown_confidence_as_zero():
    emitted, computed, reads = census.emitter_sites(census.read_emitter_sources(REPO_ROOT))
    assert reads > 0, "the scan found no read of the confidence key: it measured nothing"
    assert emitted == []
    assert not [site for site in computed if "tree_match.py" in str(site)]


def test_the_places_that_print_a_node_carry_the_label():
    for rel, needle in (
        ("core/scripts/retrieve.py", '"level_basis": level_basis(node),'),
        ("core/scripts/tree.py", 'out["level_basis"] = level_basis(node)'),
        ("mind_api/src/world/tree_read.py", 'out["level_basis"] = level_basis(node)'),
    ):
        assert (REPO_ROOT / rel).read_text(encoding="utf-8").count(needle) == 1, rel


def test_tree_read_node_prints_the_label_and_stores_nothing(monkeypatch, tmp_path, capsys):
    # A private copy of tree.py, so no other test sees this one's world.
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    spec = importlib.util.spec_from_file_location("tree_for_level_basis", CORE_SCRIPTS / "tree.py")
    cli = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, cli)
    spec.loader.exec_module(cli)
    stored = {"nodes": {
        "copied": {"file": "world/knowledge/tree/a/copied.md", "capability_level": "EXPLOIT"},
        "seeded": {"file": "world/knowledge/tree/a/seeded.md", "capability_level": "CALIBRATE",
                   "confidence": 0.55},
        "counted": {"file": "world/knowledge/tree/a/counted.md", "capability_level": "EXPLOIT",
                    "confidence": 0.8, "accuracy": 0.8, "sample_size": 9},
    }}
    before = json.dumps(stored, sort_keys=True)
    monkeypatch.setattr(cli, "read_tree", lambda: stored)
    for key, expected in (("copied", "inherited"), ("seeded", "declared"), ("counted", "measured")):
        cli.cmd_read(argparse.Namespace(node=key))
        printed = json.loads(capsys.readouterr().out)
        assert printed["key"] == key
        assert printed["level_basis"] == expected
        assert printed.get("confidence") == stored["nodes"][key].get("confidence")
    assert json.dumps(stored, sort_keys=True) == before
