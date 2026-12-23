"""A tree_nodes entry from retrieve.load_tree_nodes carries the index's
last_updated.

The drift checks in respond Step 5.5 and aspirations-execute Phase 4.05 compare
a fresh retrieval with an earlier one and tell the reader to check last_updated
on the tree nodes. load_tree_nodes never put that field on an entry, so both
checks read every node as untouched (measured 2026-12-19, g-378-19337: 0 of 15
entries carried it). These pin the field: the index value as a string when the node has
one (an unquoted YAML date included, since the endpoint writes the result with a
plain json.dumps), and null when it has none.

Same importlib-against-scratch-world bootstrap as test_tree_retrieval_spool_lane.py.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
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
_TMPDIR = tempfile.mkdtemp(prefix="tree-last-updated-test-")
os.environ["MIND_WORLD"] = _TMPDIR
os.environ.pop("MIND_AGENT", None)

_spec = importlib.util.spec_from_file_location(
    "retrieve_last_updated_mod", CORE_SCRIPTS / "retrieve.py")
_retrieve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_retrieve)

if _ORIG_MIND_WORLD is None:
    os.environ.pop("MIND_WORLD", None)
else:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT

QUERY = ["graceful shutdown sequencing"]
QUOTED = "shutdown-steps"     # last_updated stored as a quoted string
UNQUOTED = "shutdown-order"   # stored unquoted: YAML loads it as a date
UNDATED = "shutdown-drain"    # no last_updated at all


@pytest.fixture(autouse=True)
def _no_embedding_channel():
    """The box's embedding index must not decide what a hermetic test sees."""
    cfg = dict(_retrieve._DEFAULT_RETRIEVAL_CFG)
    cfg["embedding_tree_channel_enabled"] = False
    saved = _retrieve._RETRIEVAL_CFG_CACHE
    _retrieve._RETRIEVAL_CFG_CACHE = cfg
    yield
    _retrieve._RETRIEVAL_CFG_CACHE = saved


@pytest.fixture()
def tree(tmp_path):
    """A minimal index plus node files; TREE_PATH points at it."""
    tree_root = tmp_path / "knowledge" / "tree"

    def node(key, summary, **extra):
        return {"file": str(tree_root / "system" / (key + ".md")),
                "summary": summary, "depth": 2, "confidence": 0.8, **extra}

    nodes = {
        QUOTED: node(QUOTED, "graceful shutdown sequencing steps",
                     last_updated="2026-12-18"),
        UNQUOTED: node(UNQUOTED, "graceful shutdown sequencing order",
                       last_updated=datetime.date(2026, 12, 17)),
        UNDATED: node(UNDATED, "graceful shutdown sequencing drain"),
    }
    for n in nodes.values():
        p = Path(n["file"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\n---\nbody\n", encoding="utf-8")
    idx = tmp_path / "idx.yaml"
    idx.write_text(yaml.safe_dump({"nodes": nodes, "entity_index": {}}),
                   encoding="utf-8")
    saved = _retrieve.TREE_PATH
    _retrieve.TREE_PATH = idx
    yield idx
    _retrieve.TREE_PATH = saved


def _entries():
    results, _channels = _retrieve.load_tree_nodes(QUERY, "medium",
                                                   read_only=True)
    by_key = {r["key"]: r for r in results}
    assert {QUOTED, UNQUOTED, UNDATED} <= set(by_key), "the query must match all three"
    return by_key


def test_entry_carries_the_index_last_updated(tree):
    assert _entries()[QUOTED]["last_updated"] == "2026-12-18"


def test_unquoted_index_date_comes_back_as_a_string_json_can_write(tree):
    entry = _entries()[UNQUOTED]
    assert entry["last_updated"] == "2026-12-17"
    json.dumps(entry)  # the endpoint's own call: a datetime.date raises here


def test_undated_node_reads_null_not_absent(tree):
    entry = _entries()[UNDATED]
    assert "last_updated" in entry and entry["last_updated"] is None
