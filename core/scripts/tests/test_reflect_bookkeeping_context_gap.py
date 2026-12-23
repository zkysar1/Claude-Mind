"""Pins for reflect-bookkeeping.py context-gap (reflect-on-outcome Step 7.7).

_tree.yaml is {"nodes": {<key>: {...}}} and tree.py writes no `id` or
`category` field on a node. The old tree lane matched a node only when it held
`category == <category>` AND an `id`, so on a tree tree.py wrote it found no
node and missed_tree_nodes was always []. The lane now matches with
tree_match._match_nodes, the strategies retrieve.sh uses for a category.
Step 7.7 calls the script instead of reading the whole tree index and the
active signatures into the model's context.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"
SKILL = SCRIPTS_DIR.parent.parent / ".claude" / "skills" / "reflect-on-outcome" / "SKILL.md"


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_context_gap", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_context_gap"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _import()

# The shape tree.py writes (cmd_add_child): keyed by node key, no id/category.
WRITER_TREE = {
    "nodes": {
        "root": {"file": "world/knowledge/tree/root.md", "depth": 0, "children": ["deploy-pipelines", "billing"]},
        "deploy-pipelines": {"file": "world/knowledge/tree/deploy-pipelines.md", "depth": 1,
                             "parent": "root", "children": ["deploy-rollbacks"],
                             "summary": "How deploys run"},
        "deploy-rollbacks": {"file": "world/knowledge/tree/deploy-pipelines/deploy-rollbacks.md",
                             "depth": 2, "parent": "deploy-pipelines", "children": []},
        "billing": {"file": "world/knowledge/tree/billing.md", "depth": 1, "parent": "root",
                    "children": [], "summary": "Invoices and plans"},
    },
    "entity_index": {"deploy-pipelines": {"tree_nodes": ["billing"]}},
}


def _world(tmp_path, tree=WRITER_TREE, sigs=None):
    tdir = tmp_path / "knowledge" / "tree"
    tdir.mkdir(parents=True)
    if tree is not None:
        (tdir / "_tree.yaml").write_text(yaml.safe_dump(tree), encoding="utf-8")
    if sigs is not None:
        (tmp_path / "pattern-signatures.jsonl").write_text(
            "".join(json.dumps(s) + "\n" for s in sigs), encoding="utf-8")
    return tmp_path


def _run(monkeypatch, capsys, world, category, nodes=(), sigs=(), outcome="CORRECTED"):
    monkeypatch.setattr(MOD, "WORLD_DIR", str(world))
    args = argparse.Namespace(hypothesis_category=category, consulted_nodes=json.dumps(list(nodes)),
                              consulted_signatures=json.dumps(list(sigs)), outcome=outcome)
    with pytest.raises(SystemExit) as exc:
        MOD.cmd_context_gap(args)
    assert exc.value.code == 0
    return json.loads(capsys.readouterr().out)


def test_writer_shaped_tree_yields_the_category_nodes(tmp_path, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, _world(tmp_path), "deploy-pipelines")
    assert out["tree_index_read"] is True
    assert set(out["missed_tree_nodes"]) == {"deploy-pipelines", "deploy-rollbacks", "billing"}
    assert out["missed_tree_node_channels"]["deploy-pipelines"] == "exact_key"
    assert out["missed_tree_node_channels"]["billing"] == "entity_index"
    assert out["encoding_bonus"] == 0.15
    assert out["learning_signal"] == "gap_contributed_to_corrected"


def test_the_old_walk_found_nothing_on_the_same_tree():
    # Positive control: the predicate the old lane used, run on the same tree.
    found = []

    def walk(node, cat):
        if not isinstance(node, dict):
            return
        if node.get("category") == cat and node.get("id"):
            found.append(node["id"])
        for v in node.values():
            if isinstance(v, dict):
                walk(v, cat)
    walk(WRITER_TREE, "deploy-pipelines")
    assert found == []


def test_consulted_nodes_are_not_gaps(tmp_path, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, _world(tmp_path), "deploy-pipelines",
               nodes=["deploy-pipelines", "deploy-rollbacks", "billing"], outcome="CONFIRMED")
    assert out["missed_tree_nodes"] == []
    assert out["encoding_bonus"] == 0.0
    assert out["learning_signal"] == "full_context_correlated_confirmed"


def test_a_category_field_still_counts(tmp_path, monkeypatch, capsys):
    tree = {"nodes": {"misc-notes": {"file": "x.md", "category": "fiscal-policy"}}}
    out = _run(monkeypatch, capsys, _world(tmp_path, tree=tree), "fiscal-policy")
    assert out["missed_tree_nodes"] == ["misc-notes"]
    assert out["missed_tree_node_channels"] == {"misc-notes": "category_field"}


def test_a_missing_tree_index_is_reported_not_read_as_full_context(tmp_path, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, _world(tmp_path, tree=None), "deploy-pipelines", outcome="CONFIRMED")
    assert out["tree_index_read"] is False
    assert out["missed_tree_nodes"] == []


def test_active_signatures_in_the_category_are_candidates(tmp_path, monkeypatch, capsys):
    sigs = [{"id": "sig-1", "status": "active", "conditions": {"category": "billing"}},
            {"id": "sig-2", "status": "retired", "conditions": {"category": "billing"}},
            {"id": "sig-3", "status": "active", "conditions": {"category": "other"}}]
    out = _run(monkeypatch, capsys, _world(tmp_path, sigs=sigs), "billing")
    assert out["missed_pattern_signatures"] == ["sig-1"]


def test_step_7_7_calls_the_script_and_loads_neither_store():
    # Step 7.7 lives in the hypothesis mode file the skill routes to.
    mode = SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-hypothesis-2.md"
    assert "core/config/reflect-modes/outcome-hypothesis-2.md" in SKILL.read_text(encoding="utf-8")
    text = mode.read_text(encoding="utf-8")
    step = text[text.index("## Step 7.7: Context Gap Analysis"):text.index("## Step 7.7d")]
    assert "reflect-bookkeeping.sh context-gap" in step
    assert "Bash: world-cat.sh knowledge/tree/_tree.yaml" not in step
    assert "Bash: pattern-signatures-read.sh --active" not in step
    assert "tree_index_read" in step
