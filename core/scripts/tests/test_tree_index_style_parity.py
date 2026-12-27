""": every writer of the knowledge-tree index emits ONE YAML style.

The index had two styles. The routine writers (tree.py's cmd_*, retrieve.py,
utilization-feedback, tree-front-matter-sync, the drift-check backfill, the
spool flush, the daemon's _write_tree_locked) all go through
`_fileops.locked_modify_yaml`: CSafeDumper, block style, default width. Two
writers did not: `tree.write_tree` (tree_archive, tree-accuracy-sync) and the
cross-box merge handler's `coordination_merge._dump_tree_yaml` emitted flow
style at width 200, the style `write_tree` had when the merge handler was
written. A file left in one style and then touched by a writer of the other is
restyled whole.

Measured 2026-10-20 on the live 1,830-node index (parsed read-only, rewritten
in a temp world): one routine last_updated bump changed 4 lines on a file left
by `locked_modify_yaml`, and 19,779 on a file left by `merge_tree` or by the real
`tree.write_tree`; `merge_tree(x, x)` changed 19,775 lines of a routine file whose
content it left identical.

These tests pin the invariant, not the incident. When a new code path writes the
index, add its serializer to `test_every_tree_index_serializer_emits_the_routine_style`.
"""
from __future__ import annotations

import copy
import difflib
import importlib.util
import sys
from datetime import date
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import yaml  # noqa: E402

import _fileops  # noqa: E402
import coordination_merge as cm  # noqa: E402


def _load(name: str, filename: str):
    """Import a hyphen-named script by path; it is not importable by name."""
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync = _load("tree_front_matter_sync_style_parity", "tree-front-matter-sync.py")
tree_mod = _load("tree_style_parity", "tree.py")

BUMP_DATE = "2099-01-01"  # never equal to a seeded date, so the bump always writes


def _make_doc(branches: int = 6, leaves_per_branch: int = 7) -> dict:
    """A tree-index document shaped like the live one: alphabetical node keys, leaf
    lists that a flow-style dump would inline, empty collections, nested maps, and
    summaries long enough to wrap that carry a colon and a hash (the g-115-1067 shape)."""
    long_summary = (
        "Widget service cold-start handshake regression brief covering the gap resolved "
        "via Option D: client_type dispatch in the batch collector; the earlier path was "
        "reverted as the wrong path forward # tagged as inferred-helpful, with a "
        "follow-up note and a unicode dash — kept as-is."
    )
    today = date.today().isoformat()
    nodes = {}
    branch_keys = ["branch-%02d" % b for b in range(branches)]
    nodes["root"] = {
        "article_count": 0, "capability_level": "CALIBRATE", "child_count": branches,
        "children": list(branch_keys), "confidence": 0.7, "depth": 0,
        "file": "world/knowledge/tree/root.md", "last_updated": "2026-10-01",
        "node_type": "interior", "parent": None, "retrieval_count": 0,
        "summary": long_summary,
    }
    for b, bkey in enumerate(branch_keys):
        leaves = ["%s-leaf-%02d" % (bkey, i) for i in range(leaves_per_branch)]
        nodes[bkey] = {
            "article_count": 1, "capability_level": "EXPLORE", "child_count": len(leaves),
            "children": leaves, "confidence": 0.5, "depth": 1,
            "file": "world/knowledge/tree/%s.md" % bkey, "last_updated": "2026-10-01",
            "node_type": "interior", "parent": "root", "retrieval_count": 2 + b,
            "summary": "Branch %d summary. %s" % (b, long_summary),
        }
        for leaf in leaves:
            nodes[leaf] = {
                "article_count": 0, "capability_level": "EXPLORE", "child_count": 0,
                "children": [], "confidence": 0.3, "depth": 2,
                "file": "world/knowledge/tree/%s/%s.md" % (bkey, leaf),
                "last_updated": "2026-10-01", "node_type": "leaf", "parent": bkey,
                "retrieval_count": 1, "summary": "Leaf %s: short summary." % leaf,
            }
    return {
        "cross_references": [],
        "entity_index": {},
        "last_updated": today,
        "maintenance": {"last_backlog_clear_at": "2026-04-24T17:24:04",
                        "last_maintain_at": "2026-10-20T03:38:12"},
        "nodes": nodes,
    }


def _routine_bytes(tmp_path: Path, doc: dict, name: str = "routine") -> bytes:
    """What the routine writers emit, produced by the real helper they all call."""
    p = tmp_path / ("%s-_tree.yaml" % name)
    _fileops.locked_modify_yaml(str(p), lambda _data: copy.deepcopy(doc))
    return p.read_bytes()


def _changed_lines(before: str, after: str) -> int:
    """Insertions + deletions, the figure `git diff --stat` reports."""
    n = 0
    for ln in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0):
        if ln.startswith(("+++", "---", "@@")):
            continue
        n += 1
    return n


@pytest.fixture
def index(tmp_path, monkeypatch):
    """A temp world's index path that sync and tree.py both resolve to."""
    root = tmp_path / "world"
    (root / "knowledge" / "tree").mkdir(parents=True)
    path = root / "knowledge" / "tree" / "_tree.yaml"
    monkeypatch.setattr(sync, "WORLD_DIR", root)
    # tree.py serves TREE_PATH lazily through a module __getattr__; a real attribute
    # shadows it, and deleting it restores the lazy lookup.
    tree_mod.TREE_PATH = str(path)
    try:
        yield path
    finally:
        del tree_mod.TREE_PATH


def _write_with_write_tree(index: Path, doc: dict) -> None:
    index.write_text("nodes: {}\n", encoding="utf-8")

    def _all_of_it(tree):
        tree.clear()
        tree.update(copy.deepcopy(doc))

    tree_mod.write_tree(_all_of_it)


def _write_with_merge_dump(index: Path, doc: dict) -> None:
    index.write_bytes(cm._dump_tree_yaml(copy.deepcopy(doc)))


# --- the invariant ---------------------------------------------------------------


def test_every_tree_index_serializer_emits_the_routine_style(tmp_path, index):
    doc = _make_doc()
    expected = _routine_bytes(tmp_path, doc)

    # Positive control: the reference is block style, so a flow-style dump of the
    # same document is a different byte string and this comparison can fail.
    flow = yaml.dump(copy.deepcopy(doc), default_flow_style=None, sort_keys=False,
                     allow_unicode=True, width=200).encode("utf-8")
    assert flow != expected
    # `children: []` (a leaf's empty list) is a prefix match for `children: [`, so
    # look for a NON-empty inline list.
    assert b"children: [branch-00" in flow and b"children: [branch-00" not in expected

    assert cm._dump_tree_yaml(copy.deepcopy(doc)) == expected, \
        "coordination_merge._dump_tree_yaml (the merge handler) restyles the index"

    _write_with_write_tree(index, doc)
    assert index.read_bytes() == expected, "tree.write_tree restyles the index"

    # merge_tree sorts keys and rebuilds structure, so compare its STYLE only: its
    # output must equal the routine dump of its own parsed result.
    merged = cm.merge_tree(expected, expected)
    reparsed = yaml.load(merged, Loader=yaml.CSafeLoader)
    assert merged == _routine_bytes(tmp_path, reparsed, name="merged"), \
        "cm.merge_tree emits a style the routine writers do not"


def test_colon_and_hash_summaries_round_trip_through_both_serializers(tmp_path, index):
    # : a long plain scalar holding ': ' or ' #' must not wrap into a
    # shape the next read mis-parses. The serializers changed here are the ones the
    # incident came from, so the round trip is asserted on each of them directly.
    doc = _make_doc()
    colon_hash = doc["nodes"]["root"]["summary"]
    assert ": " in colon_hash and " #" in colon_hash and len(colon_hash) > 190

    from_merge = yaml.safe_load(cm._dump_tree_yaml(copy.deepcopy(doc)))
    assert from_merge["nodes"]["root"]["summary"] == colon_hash

    _write_with_write_tree(index, doc)
    from_write_tree = yaml.safe_load(index.read_text(encoding="utf-8"))
    assert from_write_tree["nodes"]["root"]["summary"] == colon_hash


def test_merge_of_an_old_code_flow_style_file_converges_to_the_routine_style(tmp_path):
    # Rollout window: a box still on the old code leaves the index in flow style, and
    # this box's merge handler reads it. YAML parsing is style-blind, so the merge must
    # land in the routine style whichever side the old file arrives on.
    doc = _make_doc()
    routine = _routine_bytes(tmp_path, doc)
    old_flow = yaml.dump(copy.deepcopy(doc), default_flow_style=None, sort_keys=False,
                         allow_unicode=True, width=200).encode("utf-8")
    assert old_flow != routine

    one_way = cm.merge_tree(old_flow, routine)
    other_way = cm.merge_tree(routine, old_flow)

    assert one_way == other_way
    assert one_way == _routine_bytes(tmp_path, yaml.load(one_way, Loader=yaml.CSafeLoader),
                                     name="converged")


# --- the acceptance check from the goal -----------------------------------------


@pytest.mark.parametrize("writer", [_write_with_merge_dump, _write_with_write_tree],
                         ids=["merge-handler", "write_tree"])
def test_routine_bump_after_a_foreign_writer_changes_only_its_own_lines(index, writer):
    doc = _make_doc()
    writer(index, doc)
    before = index.read_text(encoding="utf-8")

    assert sync._bump_tree_yaml_last_updated("branch-03-leaf-02", BUMP_DATE) is True

    after = index.read_text(encoding="utf-8")
    assert after != before
    # The node's last_updated and the file-level last_updated: two lines each way.
    assert _changed_lines(before, after) == 4
    assert yaml.safe_load(after)["nodes"]["branch-03-leaf-02"]["last_updated"] == BUMP_DATE


def test_the_old_flow_style_start_is_what_made_a_bump_restyle_the_file(index):
    # Positive control for the check above, built from explicit parameters in the
    # test (not from code under test): the style the two writers used to emit.
    doc = _make_doc()
    index.write_text(yaml.dump(doc, default_flow_style=None, sort_keys=False,
                               allow_unicode=True, width=200), encoding="utf-8")
    before = index.read_text(encoding="utf-8")

    assert sync._bump_tree_yaml_last_updated("branch-03-leaf-02", BUMP_DATE) is True

    assert _changed_lines(before, index.read_text(encoding="utf-8")) > 100
