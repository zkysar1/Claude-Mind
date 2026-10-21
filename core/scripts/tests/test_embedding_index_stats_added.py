"""test_embedding_index_stats_added.py — the un-embedded-node DETECTOR ( outcome 2).

THE GAP. A tree node written after the last index build is invisible to the
semantic channel until the next `--update` lands (guard-7002). `--stats` has
always compared the live corpus to the index's per-doc hashes, but it printed a
bare `added` count: the same number whether the gap was a guardrail or the node
you just wrote, and no test pinned that it fired at all. It now also reports
`added_by_type` and `added_tree_ids`.

Pinned here, every positive control paired with a negative one:

  1. a deliberately un-embedded tree node is reported BY ID and the index reads
     stale;
  2. a fully embedded corpus reads clean (the detector is not a constant "stale");
  3. tree nodes are told apart from other added docs, and the id list is sorted
     and capped;
  4. through the REAL `load_corpus` over a tmp tree, a node on disk reaches the
     detector by the id the query side joins on. A join that matches nothing
     leaves the detector blind to exactly what it exists to detect (the g-306-45
     trap), and cases 1-3 stub the corpus so they cannot see it.

Same bootstrap as test_embedding_model_drift.py: the builder (hyphenated
filename) via importlib against a scratch MIND_WORLD, env restored after import.
`--stats` only stat()s embeddings.npy, so no numpy is needed here.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")
_TMPDIR = tempfile.mkdtemp(prefix="embedding-stats-added-test-")
os.environ["MIND_WORLD"] = _TMPDIR
os.environ.pop("MIND_AGENT", None)

_bspec = importlib.util.spec_from_file_location(
    "embedding_index_build_stats_added_mod", CORE_SCRIPTS / "embedding-index-build.py")
_builder = importlib.util.module_from_spec(_bspec)
_bspec.loader.exec_module(_builder)

if _ORIG_MIND_WORLD is None:
    os.environ.pop("MIND_WORLD", None)
else:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT

MODEL = "all-MiniLM-L6-v2"


def _row(doc_id, doc_type, doc_hash="h"):
    """One corpus row, the shape load_corpus() returns."""
    return {"id": doc_id, "type": doc_type, "text": "t", "hash": doc_hash}


def _write_index(out, rows):
    out.mkdir(parents=True, exist_ok=True)
    (out / "embeddings.npy").write_bytes(b"\0" * 16)  # --stats only stat()s it
    meta = {"model": MODEL, "backend": "fastembed", "dim": 384, "count": len(rows),
            "docs": [{"id": r["id"], "type": r["type"], "hash": r["hash"]} for r in rows]}
    (out / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _stats(tmp_path, monkeypatch, capsys, indexed, live=None):
    """Run cmd_stats against an index holding `indexed`. `live` stubs
    load_corpus; None keeps the REAL one (case 4)."""
    out = tmp_path / "idx"
    assert tmp_path.resolve() in out.resolve().parents  # guard-7706: fixture stays under tmp_path
    _write_index(out, indexed)
    monkeypatch.setattr(_builder, "resolve_model_name", lambda *a, **k: MODEL)
    if live is not None:
        monkeypatch.setattr(_builder, "load_corpus", lambda *a, **k: live)
    import _embedding_model
    monkeypatch.setattr(_embedding_model, "load_encoder", lambda name: ("enc", "stub"))
    _builder.cmd_stats(out)
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_unembedded_tree_node_is_reported_by_id(tmp_path, monkeypatch, capsys):
    """POSITIVE CONTROL: the node written after the last build is named."""
    indexed = [_row("guard-1", "guardrail"), _row("tree:system/old-node", "tree")]
    live = indexed + [_row("tree:system/new-node", "tree")]
    rec = _stats(tmp_path, monkeypatch, capsys, indexed, live)
    assert rec["added"] == 1
    assert rec["added_by_type"] == {"tree": 1}
    assert rec["added_tree_ids"] == ["tree:system/new-node"]
    assert rec["stale"] is True


def test_fully_embedded_corpus_reads_clean(tmp_path, monkeypatch, capsys):
    """NEGATIVE CONTROL: nothing behind -> nothing reported, not stale."""
    indexed = [_row("guard-1", "guardrail"), _row("tree:system/old-node", "tree")]
    rec = _stats(tmp_path, monkeypatch, capsys, indexed, list(indexed))
    assert rec["added"] == 0
    assert rec["added_by_type"] == {}
    assert rec["added_tree_ids"] == []
    assert rec["stale"] is False


def test_tree_nodes_are_told_apart_from_other_added_docs(tmp_path, monkeypatch, capsys):
    """The point of the breakdown: a stale index with an rb and a guardrail
    behind must not read as 'a tree node is behind', and the tree id list must
    carry only tree ids."""
    indexed = [_row("tree:system/old-node", "tree")]
    live = indexed + [_row("rb-9", "rb"), _row("guard-9", "guardrail"),
                      _row("tree:system/a", "tree")]
    rec = _stats(tmp_path, monkeypatch, capsys, indexed, live)
    assert rec["added"] == 3
    assert rec["added_by_type"] == {"rb": 1, "guardrail": 1, "tree": 1}
    assert rec["added_tree_ids"] == ["tree:system/a"]


def test_other_added_docs_alone_name_no_tree_node(tmp_path, monkeypatch, capsys):
    """Negative twin of the above: stale, but no tree node is behind."""
    indexed = [_row("tree:system/old-node", "tree")]
    live = indexed + [_row("rb-9", "rb")]
    rec = _stats(tmp_path, monkeypatch, capsys, indexed, live)
    assert rec["stale"] is True
    assert rec["added_by_type"] == {"rb": 1}
    assert rec["added_tree_ids"] == []


def test_tree_id_list_is_sorted_and_capped(tmp_path, monkeypatch, capsys):
    """A box with no recent build would list thousands: 20 ids, sorted, while
    the TYPE COUNT stays exact."""
    live = [_row("tree:n/%02d" % i, "tree") for i in reversed(range(25))]
    rec = _stats(tmp_path, monkeypatch, capsys, [], live)
    assert rec["added_by_type"] == {"tree": 25}
    assert rec["added_tree_ids"] == ["tree:n/%02d" % i for i in range(20)]


def test_node_on_disk_reaches_the_detector_through_the_real_corpus(tmp_path, monkeypatch, capsys):
    """The  trap, for the detector: cases above stub load_corpus, so a
    corpus that never lists the node (tree_doc_id returning None, the file
    marker drifting) would leave the detector silent while a real node sits
    un-embedded. Here the node exists only as a file + a _tree.yaml entry."""
    import yaml
    R = _builder.R
    tree_root = tmp_path / "knowledge" / "tree"
    nodes = {}
    for key in ("acme-queue-depth", "acme-widget-sync-backlog"):
        f = tree_root / "system" / (key + ".md")
        assert tmp_path.resolve() in f.resolve().parents  # guard-7706
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("---\n---\nFirst paragraph of %s.\n" % key, encoding="utf-8")
        nodes[key] = {"file": str(f), "summary": "summary of " + key,
                      "depth": 2, "confidence": 0.8}
    tree_yaml = tmp_path / "_tree.yaml"
    assert tmp_path.resolve() in tree_yaml.resolve().parents
    tree_yaml.write_text(yaml.safe_dump({"nodes": nodes, "entity_index": {}}),
                         encoding="utf-8")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    # Patch the module object the BUILDER reads at call time (guard-7706).
    monkeypatch.setattr(R, "TREE_PATH", tree_yaml)
    for name in ("GUARD_PATH", "RB_PATH", "SIGS_PATH"):
        monkeypatch.setattr(R, name, empty)
    monkeypatch.setattr(R, "_build_framework_index", lambda: [])

    corpus = _builder.load_corpus()
    new_id = "tree:system/acme-widget-sync-backlog"
    assert {d["id"] for d in corpus} == {"tree:system/acme-queue-depth", new_id}, (
        "the real corpus must list both nodes under the id the query side joins on")

    # The index as of the last build holds every doc except the node written after it.
    indexed = [d for d in corpus if d["id"] != new_id]
    rec = _stats(tmp_path, monkeypatch, capsys, indexed)
    assert rec["added_tree_ids"] == [new_id]
    assert rec["added_by_type"] == {"tree": 1}
    assert rec["stale"] is True
