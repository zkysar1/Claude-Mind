"""tree-accuracy-sync: unbound sentinel, low-coverage advisory, ancestor propagation.

g-115-11611 (+ merged g-115-11654). Pins:
  - a category bound to UNBOUND is skipped (no node gets its accuracy) and the
    sentinel is still in the cache file after a persisting run;
  - a binding carried by ONE shared token of a multi-token category is reported
    in low_coverage_bindings (the cross-world-coordination case), a binding with
    full coverage is not;
  - apply_plan re-grades the changed leaf's ancestors (parent confidence equals
    the mean of its children) and a plan that changes nothing writes nothing.
"""
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
MODULE_PATH = SCRIPT_DIR / "tree-accuracy-sync.py"


def _load():
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    spec = importlib.util.spec_from_file_location("_tas_unbound_under_test", str(MODULE_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _returns(result):
    return lambda cat, nodes, ei, top=1, leaf_only=True: result


def _hit(key, summary=""):
    return {"key": key, "file": "", "depth": 1, "summary": summary, "node_type": "leaf"}


CATEGORY = "cross-world-coordination"
NODE = "cross-runtime-compaction"


def test_unbound_category_is_skipped_and_sentinel_survives(tmp_path, monkeypatch):
    m = _load()
    p = tmp_path / "b.json"
    p.write_text(json.dumps({CATEGORY: m.UNBOUND}), encoding="utf-8")
    monkeypatch.setattr(m, "BINDINGS_PATH", p)
    # If the resolver ignored the sentinel it would re-derive this node (control).
    monkeypatch.setattr(m, "find_nodes", _returns([_hit(NODE, "context compaction")]))
    tree = {"nodes": {NODE: {"summary": "context compaction"}}, "entity_index": {}}
    plan, summary = m.plan_updates({CATEGORY: {"confirmed": 1, "total": 1}}, tree,
                                   persist_bindings=True)
    assert plan == []
    assert summary["unbound_categories"] == [CATEGORY]
    assert CATEGORY not in summary["unresolved_categories"]
    assert json.loads(p.read_text(encoding="utf-8")) == {CATEGORY: m.UNBOUND}


def test_without_the_sentinel_the_same_category_rebinds(tmp_path, monkeypatch):
    # POSITIVE CONTROL for the test above: no sentinel -> the node is written.
    m = _load()
    p = tmp_path / "b.json"
    monkeypatch.setattr(m, "BINDINGS_PATH", p)
    monkeypatch.setattr(m, "find_nodes", _returns([_hit(NODE, "context compaction")]))
    tree = {"nodes": {NODE: {"summary": "context compaction"}}, "entity_index": {}}
    plan, _ = m.plan_updates({CATEGORY: {"confirmed": 1, "total": 1}}, tree,
                             persist_bindings=True)
    assert plan and plan[0][0] == NODE


def test_one_shared_token_of_three_is_low_coverage(tmp_path, monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "BINDINGS_PATH", tmp_path / "b.json")
    monkeypatch.setattr(m, "find_nodes", _returns([_hit(NODE, "context compaction")]))
    tree = {"nodes": {NODE: {"summary": "context compaction"}}, "entity_index": {}}
    _, summary = m.plan_updates({CATEGORY: {"confirmed": 1, "total": 1}}, tree,
                                persist_bindings=False)
    assert {"category": CATEGORY, "node_key": NODE} in summary["low_coverage_bindings"]
    assert CATEGORY not in summary["unresolved_categories"]  # advisory, not refused


def test_fully_covered_binding_is_not_low_coverage(tmp_path, monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "BINDINGS_PATH", tmp_path / "b.json")
    key = "cross-world-coordination-rules"
    monkeypatch.setattr(m, "find_nodes", _returns([_hit(key, "")]))
    tree = {"nodes": {key: {"summary": ""}}, "entity_index": {}}
    _, summary = m.plan_updates({CATEGORY: {"confirmed": 1, "total": 1}}, tree,
                                persist_bindings=False)
    assert summary["low_coverage_bindings"] == []


def test_short_key_refusal_is_unchanged():
    m = _load()
    assert m._is_short_key_substring_collision("memory-consolidation", "sol")
    assert not m._is_short_key_substring_collision("sol-metrics", "sol")


def _tree():
    return {"nodes": {
        "root": {"children": ["a", "b"], "confidence": 0.5, "capability_level": "EXPLORE"},
        "a": {"parent": "root", "confidence": 0.5, "capability_level": "EXPLORE"},
        "b": {"parent": "root", "confidence": 0.3, "capability_level": "EXPLORE"},
    }}


def test_apply_plan_regrades_the_parent(monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "_load_competence_config",
                        lambda: {"EXPLORE": 0.0, "CALIBRATE": 0.5, "EXPLOIT": 0.75})
    tree = _tree()
    assert tree["nodes"]["root"]["confidence"] != 0.8  # stale before
    m.apply_plan([("a", {"confidence": 0.9})], tree, dry_run=True)
    kids = [tree["nodes"][k]["confidence"] for k in ("a", "b")]
    assert tree["nodes"]["root"]["confidence"] == round(sum(kids) / len(kids), 4) == 0.6
    assert tree["nodes"]["root"].get("progression_updated_at")  # stamped for merge


def test_empty_plan_writes_nothing(monkeypatch):
    m = _load()
    wrote = []
    monkeypatch.setattr(m, "write_tree", lambda t: wrote.append(t))
    tree = _tree()
    before = json.dumps(tree, sort_keys=True)
    assert m.apply_plan([], tree, dry_run=False) is None
    assert wrote == [] and json.dumps(tree, sort_keys=True) == before


def test_two_token_category_is_not_low_coverage():
    # Floor pinned at three tokens: a two-token floor flagged 103 of 214 live bindings.
    m = _load()
    assert not m._is_low_coverage_binding("legal-compliance", "rules-compliance", "")
    assert m._is_low_coverage_binding(CATEGORY, NODE, "context compaction")


def test_interior_node_keeps_its_own_confidence_in_any_plan_order(monkeypatch):
    # fresh-eyes finding: propagation mid-loop let a sibling leaf overwrite a
    # confidence the sync wrote onto an interior-bound node (order-dependent).
    m = _load()
    monkeypatch.setattr(m, "_load_competence_config",
                        lambda: {"EXPLORE": 0.0, "CALIBRATE": 0.5, "EXPLOIT": 0.75})
    for plan in ([("root", {"confidence": 0.8}), ("a", {"confidence": 0.9})],
                 [("a", {"confidence": 0.9}), ("root", {"confidence": 0.8})]):
        tree = _tree()
        m.apply_plan(plan, tree, dry_run=True)
        assert tree["nodes"]["root"]["confidence"] == 0.8


def test_merge_keeps_the_unbound_sentinel_over_a_peer_pin():
    # fresh-eyes finding: canon-larger let a peer's node key beat "__none__".
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    import coordination_merge as cm
    a = json.dumps({"c": "__none__", "d": "x"}).encode()
    b = json.dumps({"c": "cross-runtime-compaction", "d": "y"}).encode()
    for l, r in ((a, b), (b, a)):
        out = json.loads(cm.merge_hypothesis_category_bindings(l, r))
        assert out["c"] == "__none__"
        assert out["d"] == "y"  # non-sentinel conflicts unchanged (canon-larger)
