"""retrieve reads the tree index through the storage backend, so a mirror that
does not hold _tree.yaml yet still returns the nodes the store has.

load_tree_nodes and _detect_coverage_gap returned early on TREE_PATH.exists(), so
on a box whose mirror had never pulled the index they reported an empty tree, with
no warning, beside full reasoning-bank and guardrail lists (measured 2026-12-22,
g-378-19687: six retrievals, tree_nodes 0 in each). read_yaml materializes the
file first and returns {} for one that is missing everywhere, so it needs no check
in front of it.

The daemon half (/v1/retrieve reads the index through yaml_cache) is pinned in
mind_api/tests/test_runtime_retrieve.py. Same importlib-against-scratch-world
bootstrap as test_retrieve_tree_nodes_last_updated.py.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")
os.environ["MIND_WORLD"] = tempfile.mkdtemp(prefix="cold-mirror-tree-test-")
os.environ.pop("MIND_AGENT", None)

_spec = importlib.util.spec_from_file_location(
    "retrieve_cold_mirror_mod", CORE_SCRIPTS / "retrieve.py")
_retrieve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_retrieve)

if _ORIG_MIND_WORLD is None:
    os.environ.pop("MIND_WORLD", None)
else:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT

QUERY = ["graceful shutdown sequencing"]
NODES = {
    key: {"file": "world/knowledge/tree/system/%s.md" % key,
          "summary": "graceful shutdown sequencing " + key,
          "depth": 2, "confidence": 0.8}
    for key in ("shutdown-steps", "shutdown-order", "shutdown-drain")
}


class _ColdMirror:
    """A backend whose store holds the index and whose mirror does not."""

    def __init__(self, real, index):
        self._real, self._index = real, index

    def ensure_local(self, path):
        if Path(path) == self._index and not self._index.exists():
            self._index.parent.mkdir(parents=True, exist_ok=True)
            self._index.write_text(
                yaml.safe_dump({"nodes": NODES, "entity_index": {}}),
                encoding="utf-8")
        return self._real.ensure_local(path)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def index(tmp_path, monkeypatch):
    """TREE_PATH names an index that is absent locally. The box's embedding
    index must not decide what a hermetic test sees."""
    path = tmp_path / "knowledge" / "tree" / "_tree.yaml"
    cfg = dict(_retrieve._DEFAULT_RETRIEVAL_CFG)
    cfg["embedding_tree_channel_enabled"] = False
    monkeypatch.setattr(_retrieve, "_RETRIEVAL_CFG_CACHE", cfg)
    monkeypatch.setattr(_retrieve, "TREE_PATH", path)
    return path


@pytest.fixture()
def cold_mirror(index, monkeypatch):
    backend = _ColdMirror(_retrieve.get_backend(), index)
    monkeypatch.setattr(_retrieve, "get_backend", lambda: backend)


def test_nodes_come_back_when_only_the_store_has_the_index(cold_mirror):
    results, _channels = _retrieve.load_tree_nodes(QUERY, "medium",
                                                   read_only=True)
    assert set(NODES) <= {r["key"] for r in results}


def test_coverage_gap_reads_an_index_only_the_store_has(cold_mirror):
    gap = _retrieve._detect_coverage_gap(QUERY)
    assert gap is not None and gap["populated_node_count"] == len(NODES)


def test_an_index_missing_everywhere_reads_as_no_nodes(index):
    assert _retrieve.load_tree_nodes(QUERY, "medium", read_only=True) == ([], set())
    assert _retrieve._detect_coverage_gap(QUERY) is None
