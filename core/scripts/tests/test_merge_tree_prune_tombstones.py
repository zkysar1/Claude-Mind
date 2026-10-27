"""merge_tree drops a node key that one side removed and the other never saw removed
(tree-conservation item 7, guard-1072). The key union alone restored every such key, so
`tree-update.sh --remove-child` did not stick on a multi-box world: 2 of the 5
PRUNE-logged keys were nodes again on 2026-10-23. Every test merges in both orders.
"""
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import coordination_merge as cm  # noqa: E402


def _doc(nodes, rows=(), last_updated="2026-09-20"):
    """A _tree.yaml: nodes {key: (parent, last_updated) or a node dict}; rows are
    growth-log dicts, or (key, day) pairs that stand for PRUNE rows."""
    return cm._dump_tree_yaml({
        "last_updated": last_updated,
        "tree_growth_log": [r if isinstance(r, dict) else
                            {"op": "PRUNE", "node": r[0], "children": [], "date": r[1],
                             "reason": "removed from p"} for r in rows],
        "nodes": {k: (v if isinstance(v, dict) else
                      {"parent": v[0], "last_updated": v[1], "summary": k})
                  for k, v in nodes.items()},
    })


def _merge(a, b):
    ab, ba = cm.merge_tree(a, b), cm.merge_tree(b, a)
    assert ab == ba                                    # commutative, byte for byte
    return yaml.safe_load(ab.decode("utf-8"))


BASE = {"root": (None, "2026-09-01"), "p": ("root", "2026-09-01")}
REMOVED = _doc(BASE, rows=[("k", "2026-09-17")])


def test_a_removal_the_holder_never_saw_stays_removed():
    # 2026-09-17: removed on one box, back from a peer's same-day copy within minutes
    stale = _doc({**BASE, "k": ("p", "2026-09-17")})
    m = _merge(REMOVED, stale)
    assert "k" not in m["nodes"] and m["nodes"]["p"]["children"] == []
    assert [(e["op"], e["node"]) for e in m["tree_growth_log"]] == [("PRUNE", "k")]
    assert cm._tree_structural_integrity(m["nodes"]) == []


def test_a_key_re_added_after_its_removal_stays():
    re_added = _doc({**BASE, "k": ("p", "2026-09-17")}, rows=[("k", "2026-09-17")])
    assert "k" in _merge(REMOVED, re_added)["nodes"]


def test_a_node_edited_after_the_removal_day_keeps_the_edit():
    # an offline box edited its copy, or minted the key again, after the removal (rb-3748)
    edited = _doc({**BASE, "k": ("p", "2026-09-18")})
    assert "k" in _merge(REMOVED, edited)["nodes"]


@pytest.mark.parametrize("stamp", [
    {"amended_fields": {"summary": "2026-09-20T10:15:00"}},     # tree-update --set
    {"progression_updated_at": "2026-09-20"},                   # a confidence edit
    {"calibration_updated_at": "2026-09-20"},                   # an accuracy edit
])
def test_an_edit_that_leaves_last_updated_alone_still_keeps_the_key(stamp):
    # : these edits never bump last_updated, so it alone reads them as stale
    edited = _doc({**BASE, "k": {"parent": "p", "last_updated": "2026-09-10", "summary": "k",
                                 **stamp}})
    assert "k" in _merge(REMOVED, edited)["nodes"]


@pytest.mark.parametrize("row", [
    {"op": "REPARENT", "node": "k", "children": [], "date": "2026-09-20", "reason": "reparent -> p"},
    {"op": "DECOMPOSE", "node": "p", "children": ["k"], "date": "2026-09-20", "reason": "split"},
])
def test_a_log_row_of_the_holders_naming_the_key_after_the_removal_keeps_it(row):
    # a reparent stamps nothing on the node: its growth-log row is the only trace
    holder = _doc({**BASE, "k": ("p", "2026-09-10")}, rows=[row])
    assert "k" in _merge(REMOVED, holder)["nodes"]


def test_only_a_prune_row_removes_a_key():
    rows = [{"op": "REPARENT", "node": "k", "children": [], "date": "2026-09-20", "reason": "x"},
            {"op": "DECOMPOSE", "node": "k", "children": ["k"], "date": "2026-09-20", "reason": "x"}]
    assert "k" in _merge(_doc(BASE, rows=rows), _doc({**BASE, "k": ("p", "2026-09-10")}))["nodes"]


def test_a_key_no_prune_row_names_is_a_fresh_add():
    assert "n" in _merge(_doc(BASE), _doc({**BASE, "n": ("p", "2026-09-01")}))["nodes"]


def test_a_side_that_only_lacks_keys_drops_nothing():
    # a stub or truncated copy is not a deletion (guard-7566): only PRUNE rows remove
    full = {**BASE, **{f"n{i}": ("p", "2026-09-01") for i in range(10)}}
    assert set(_merge(_doc({"root": (None, "2026-09-01")}), _doc(full))["nodes"]) == set(full)


def test_a_key_held_by_both_sides_is_never_dropped():
    # every box holds the retained RETIRED key and its PRUNE row today: nothing drops
    both = {**BASE, "k": ("p", "2026-09-17")}
    assert "k" in _merge(_doc(both, rows=[("k", "2026-09-17")]), _doc(both))["nodes"]


def test_a_removed_key_a_kept_node_hangs_from_stays():
    # a child added under it on the other box: the orphan gate's rule
    with_child = _doc({**BASE, "k": ("p", "2026-09-17"), "c": ("k", "2026-09-17")})
    m = _merge(REMOVED, with_child)
    assert {"k", "c"} <= set(m["nodes"]) and m["nodes"]["k"]["children"] == ["c"]
    assert cm._tree_structural_integrity(m["nodes"]) == []


def test_every_ancestor_of_a_kept_node_stays():
    removed = _doc(BASE, rows=[("k1", "2026-09-17"), ("k2", "2026-09-17")])
    stale = _doc({**BASE, "k1": ("p", "2026-09-10"), "k2": ("k1", "2026-09-10"),
                  "c": ("k2", "2026-09-10")})
    m = _merge(removed, stale)
    assert {"k1", "k2", "c"} <= set(m["nodes"])
    assert cm._tree_structural_integrity(m["nodes"]) == []


@pytest.mark.parametrize("newer_parent, kept", [("p", False), ("k", True)])
def test_the_merged_parent_decides_the_hold_up(newer_parent, kept):
    # the two copies of c disagree on its parent; the merge keeps the newer one's
    older_parent = "k" if newer_parent == "p" else "p"
    a = _doc({**BASE, "c": (newer_parent, "2026-09-11")}, rows=[("k", "2026-09-17")])
    b = _doc({**BASE, "k": ("p", "2026-09-10"), "c": (older_parent, "2026-09-10")})
    m = _merge(a, b)
    assert m["nodes"]["c"]["parent"] == newer_parent and ("k" in m["nodes"]) is kept
    assert cm._tree_structural_integrity(m["nodes"]) == []


def test_a_removed_subtree_goes_whole():
    removed = _doc(BASE, rows=[("c", "2026-09-17"), ("k", "2026-09-17")])
    stale = _doc({**BASE, "k": ("p", "2026-09-16"), "c": ("k", "2026-09-16")})
    m = _merge(removed, stale)
    assert not {"k", "c"} & set(m["nodes"])
    assert cm._tree_structural_integrity(m["nodes"]) == []


@pytest.mark.parametrize("day", [True, "20260917", "TBD", "2026-9-17", ["2026-09-17"]])
def test_a_prune_row_without_an_iso_day_drops_nothing(day):
    rows = [{"op": "PRUNE", "node": "k", "children": [], "date": day, "reason": "x"}]
    assert "k" in _merge(_doc(BASE, rows=rows), _doc({**BASE, "k": ("p", "2026-09-10")}))["nodes"]


@pytest.mark.parametrize("last_updated", [None, "soon", 0])
def test_a_holder_whose_last_updated_is_not_an_iso_day_keeps_the_key(last_updated):
    holder = _doc({**BASE, "k": {"parent": "p", "last_updated": last_updated, "summary": "k"}})
    assert "k" in _merge(REMOVED, holder)["nodes"]


def test_the_merge_is_a_fixpoint():
    removed = _doc(BASE, rows=[("k", "2026-09-17")], last_updated="2026-09-17")
    stale = _doc({**BASE, "k": ("p", "2026-09-17")}, last_updated="2026-09-16")
    m = cm.merge_tree(removed, stale)
    assert cm.merge_tree(m, stale) == m and cm.merge_tree(removed, m) == m
