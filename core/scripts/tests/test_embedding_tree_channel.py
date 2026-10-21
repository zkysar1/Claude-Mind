"""Unit tests for the tree-lane embedding channel ().

Covers retrieve._tree_doc_id_for / _tree_embedding_scores, the eligibility
hook in load_tree_nodes, and the emb-vs-TF-IDF bonus swap in
_score_weight_limit. Same importlib-against-scratch-world bootstrap as
test_embedding_blend.py; the tree is a per-test tmp _tree.yaml with real
(minimal) node .md files so build_concept_index walks something real.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")
_TMPDIR = tempfile.mkdtemp(prefix="embedding-tree-test-")
os.environ["MIND_WORLD"] = _TMPDIR
os.environ.pop("MIND_AGENT", None)

_RETRIEVE_PATH = CORE_SCRIPTS / "retrieve.py"
_spec = importlib.util.spec_from_file_location("retrieve_treech_mod", _RETRIEVE_PATH)
_retrieve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_retrieve)

if _ORIG_MIND_WORLD is None:
    os.environ.pop("MIND_WORLD", None)
else:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT

import _embedding_retrieval as er  # noqa: E402


def _cfg(tree_on):
    cfg = dict(_retrieve._DEFAULT_RETRIEVAL_CFG)
    cfg["embedding_tree_channel_enabled"] = tree_on
    return cfg


@pytest.fixture(autouse=True)
def _reset_cfg_cache():
    saved = _retrieve._RETRIEVAL_CFG_CACHE
    yield
    _retrieve._RETRIEVAL_CFG_CACHE = saved


# ── _tree_doc_id_for: the -trap join key ─────────────────────────────

def test_doc_id_from_posix_and_windows_paths():
    n1 = {"file": "world/knowledge/tree/system/loop/pacing.md"}
    n2 = {"file": "world\\knowledge\\tree\\system\\loop\\pacing.md"}
    assert _retrieve._tree_doc_id_for(n1) == "tree:system/loop/pacing"
    assert _retrieve._tree_doc_id_for(n2) == "tree:system/loop/pacing"


def test_doc_id_none_for_non_tree_or_missing_file():
    assert _retrieve._tree_doc_id_for({"file": "somewhere/else.md"}) is None
    assert _retrieve._tree_doc_id_for({}) is None
    assert _retrieve._tree_doc_id_for(None) is None


# ── _tree_embedding_scores ───────────────────────────────────────────────────

NODES = {
    "pacing": {"file": "world/knowledge/tree/system/loop/pacing.md",
               "summary": "loop pacing", "depth": 3},
    "colors": {"file": "world/knowledge/tree/art/colors.md",
               "summary": "palette", "depth": 2},
}


def test_scores_flag_off_never_calls_cosine(monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(False)

    def _boom(*a, **k):
        raise AssertionError("cosine_scores must not be called when flag off")

    monkeypatch.setattr(er, "cosine_scores", _boom)
    assert _retrieve._tree_embedding_scores(["q"], NODES) == {}


def test_scores_join_tree_ids_back_to_basenames(monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(True)
    raw = {"tree:system/loop/pacing": 0.9, "tree:art/colors": 0.2,
           "rb-123": 0.99}  # supplementary rows must be ignored by the join
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)
    out = _retrieve._tree_embedding_scores(["q"], NODES)
    assert out == {"pacing": pytest.approx(0.9), "colors": pytest.approx(0.2)}


def test_scores_degrade_to_empty_on_error(monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(True)

    def _boom(*a, **k):
        raise RuntimeError("index corrupt")

    monkeypatch.setattr(er, "cosine_scores", _boom)
    assert _retrieve._tree_embedding_scores(["q"], NODES) == {}


# ── load_tree_nodes end-to-end with a tmp tree ───────────────────────────────

@pytest.fixture()
def tmp_tree(tmp_path):
    """A real minimal tree: _tree.yaml + node .md files under
    <tmp>/knowledge/tree/, with retrieve's TREE_PATH pointed at it."""
    import yaml
    tree_root = tmp_path / "knowledge" / "tree"
    nodes = {
        "runner-leases": {
            "file": str(tree_root / "system" / "runner-leases.md"),
            "summary": "cross machine runner lease expiry semantics",
            "depth": 2, "confidence": 0.8,
        },
        "shutdown-steps": {
            "file": str(tree_root / "system" / "shutdown-steps.md"),
            "summary": "graceful shutdown sequencing steps",
            "depth": 2, "confidence": 0.8,
        },
    }
    for n in nodes.values():
        p = Path(n["file"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\n---\nbody\n", encoding="utf-8")
    tree_yaml = tmp_path / "_tree.yaml"
    tree_yaml.write_text(yaml.safe_dump({"nodes": nodes, "entity_index": {}}),
                         encoding="utf-8")
    saved = _retrieve.TREE_PATH
    _retrieve.TREE_PATH = tree_yaml
    yield nodes
    _retrieve.TREE_PATH = saved


QUERY = ["orchestrating graceful shutdown sequencing"]  # token-matches shutdown-steps only


def test_load_tree_nodes_flag_off_is_token_only(tmp_tree, monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(False)

    def _boom(*a, **k):
        raise AssertionError("must not be called")

    monkeypatch.setattr(er, "cosine_scores", _boom)
    results, channels = _retrieve.load_tree_nodes(QUERY, "medium", read_only=True)
    keys = {r["key"] for r in results}
    assert "shutdown-steps" in keys
    assert "runner-leases" not in keys  # zero token overlap, no semantic lane


def test_load_tree_nodes_embedding_channel_widens_and_ranks(tmp_tree, monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(True)
    raw = {"tree:system/runner-leases": 0.9, "tree:system/shutdown-steps": 0.5}
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)
    results, channels = _retrieve.load_tree_nodes(QUERY, "medium", read_only=True)
    by_key = {r["key"]: r for r in results}
    assert "runner-leases" in by_key, "semantic node must enter via embedding channel"
    assert by_key["runner-leases"]["match_channel"] == "embedding"
    assert "embedding" in channels


def test_load_tree_nodes_below_threshold_not_widened(tmp_tree, monkeypatch):
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(True)
    raw = {"tree:system/runner-leases": 0.10, "tree:system/shutdown-steps": 0.5}
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)
    results, _ = _retrieve.load_tree_nodes(QUERY, "medium", read_only=True)
    keys = {r["key"] for r in results}
    assert "runner-leases" not in keys


# ── tree-lane eligibility floor () ───────────────────────────────────
# The tree lane reads embedding_tree_min_cosine, falling back to the SHARED
# embedding_min_cosine when that key is absent. 0.33 is chosen to sit strictly
# between the two live values (tree 0.32, shared 0.35), so each test below can
# only pass under the floor it is asserting.

_BETWEEN_FLOORS = 0.33


def test_tree_lane_floor_overrides_shared(tmp_tree, monkeypatch):
    """A node under the shared floor but over the tree floor IS widened."""
    cfg = _cfg(True)
    cfg["embedding_min_cosine"] = 0.35
    cfg["embedding_tree_min_cosine"] = 0.32
    _retrieve._RETRIEVAL_CFG_CACHE = cfg
    raw = {"tree:system/runner-leases": _BETWEEN_FLOORS,
           "tree:system/shutdown-steps": 0.5}
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)
    results, _ = _retrieve.load_tree_nodes(QUERY, "medium", read_only=True)
    by_key = {r["key"]: r for r in results}
    assert "runner-leases" in by_key, (
        "cosine 0.33 clears the tree floor 0.32 and must be widened, even "
        "though it is below the shared 0.35")
    assert by_key["runner-leases"]["match_channel"] == "embedding"


def test_tree_lane_floor_falls_back_to_shared_when_absent(tmp_tree, monkeypatch):
    """THE REVERT PATH: delete the tree key -> prior shared-floor behaviour.

    _cfg() builds from _DEFAULT_RETRIEVAL_CFG, which deliberately does NOT
    carry embedding_tree_min_cosine, so this is the genuine key-absent case.
    """
    cfg = _cfg(True)
    cfg["embedding_min_cosine"] = 0.35
    cfg.pop("embedding_tree_min_cosine", None)
    _retrieve._RETRIEVAL_CFG_CACHE = cfg
    raw = {"tree:system/runner-leases": _BETWEEN_FLOORS,
           "tree:system/shutdown-steps": 0.5}
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)
    results, _ = _retrieve.load_tree_nodes(QUERY, "medium", read_only=True)
    keys = {r["key"] for r in results}
    assert "runner-leases" not in keys, (
        "with the tree key absent the lane must fall back to the shared 0.35, "
        "which 0.33 does not clear")


def test_tree_floor_key_absent_from_defaults():
    """Pins the reason the revert path works.

    embedding_tree_min_cosine MUST NOT be added to _DEFAULT_RETRIEVAL_CFG. The
    lookup is cfg.get(tree_key, cfg.get(shared_key)) against a dict that is
    defaults-merged-with-tree.yaml, so a default value would ALWAYS be found
    and the shared-floor fallback could never fire — silently breaking the
    documented "delete the config line to revert" path with no test failure
    anywhere else. Configure the value in core/config/tree.yaml only.

    This test is the one guard-1510 asks for by name: "Pin the absence with an
    explicit test asserting new_key not in DEFAULTS, so a later tidy-up that
    'completes' the defaults dict fails loudly." The omission is DELIBERATE --
    do not "fix" it by adding the key. Origin g-306-92; guard-1510 citation
    added by g-115-3258 so the guardrail is greppable from its own safety net.
    """
    assert "embedding_tree_min_cosine" not in _retrieve._DEFAULT_RETRIEVAL_CFG


# ── _score_weight_limit bonus swap ───────────────────────────────────────────

def test_scorer_uses_embedding_bonus_over_tfidf():
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(True)
    a = {"depth": 2, "confidence": 0.5, "summary": "alpha node"}
    b = {"depth": 2, "confidence": 0.5, "summary": "beta node"}
    matched = [("a", a), ("b", b)]
    channels = {"a": "substring", "b": "substring"}
    # Identical base signals; embedding cosine is the only differentiator.
    out = _retrieve._score_weight_limit(matched, channels, 10,
                                        query_text="q", all_nodes=None,
                                        emb_scores={"a": 0.1, "b": 0.9})
    assert [e[0] for e in out] == ["b", "a"]
    # And the bonus magnitude reflects the CONFIGURED embedding weight * cosine
    # (tree.yaml retrieval: embedding_cosine_bonus_weight, 2026-09-03 — the
    # real-embedding path no longer uses the TF-IDF COSINE_BONUS_WEIGHT; see
    # test_embedding_cosine_bonus_weight.py for the absent-key fallback).
    eff = {e[0]: e[4] for e in out}  # base score at index 4
    assert eff["b"] - eff["a"] == pytest.approx(
        _retrieve._DEFAULT_RETRIEVAL_CFG["embedding_cosine_bonus_weight"] * 0.8,
        abs=1e-6)


def test_scorer_without_emb_scores_unchanged_shape():
    _retrieve._RETRIEVAL_CFG_CACHE = _cfg(False)
    a = {"depth": 2, "confidence": 0.5, "summary": "alpha node"}
    out = _retrieve._score_weight_limit([("a", a)], {"a": "substring"}, 10)
    assert len(out) == 1 and out[0][0] == "a"


# ── a node added AFTER the last index build, queried by its exact key ────────
#  outcome 3. Three component pins each guard one stage of this path:
# the unindexed-floor imputation (test_retrieve_reach.py), the exact-key slot
# reservation (test_retrieve_exact_key_reserved_slots.py) and the exact_key
# channel (tree_match). They run in isolation over synthetic scores; this pins
# the PROPERTY through load_tree_nodes -- the function behind retrieve.sh's
# tree_nodes lane -- so the joins between the stages are covered too.
#
# Measured on the live 1,821-node tree (2026-10-19): 60 random nodes masked out
# of a scratch copy of the index, each queried by its literal key, shallow page
# of 15 -> 60/60 returned with the shipped config, 44/60 with
# exact_key_reserved_slots=0. The crowd below reproduces that split: rivals
# whose real cosine an unindexed node, scored at the floor, cannot outscore.

NEW_KEY = "acme-widget-sync-backlog"
CROWD = 40


@pytest.fixture()
def crowded_tree(tmp_path, monkeypatch):
    """CROWD indexed rivals plus one node written after the last build."""
    import yaml
    # A box-specific live index must not decide model drift for this test.
    monkeypatch.setenv(er._INDEX_DIR_ENV, str(tmp_path / "index"))
    er.clear_caches()
    tree_root = tmp_path / "knowledge" / "tree"
    nodes = {}
    for i in range(CROWD):
        key = "rival-ledger-%02d" % i
        nodes[key] = {"file": str(tree_root / "system" / (key + ".md")),
                      "summary": "semantic neighbour %02d" % i,
                      "depth": 2, "confidence": 0.8}
    nodes[NEW_KEY] = {"file": str(tree_root / "system" / (NEW_KEY + ".md")),
                      "summary": "node written after the last index build",
                      "depth": 2, "confidence": 0.8}
    for n in nodes.values():
        p = Path(n["file"])
        assert tmp_path.resolve() in p.resolve().parents  # guard-7706
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\n---\nbody\n", encoding="utf-8")
    tree_yaml = tmp_path / "_tree.yaml"
    tree_yaml.write_text(yaml.safe_dump({"nodes": nodes, "entity_index": {}}),
                         encoding="utf-8")
    saved = _retrieve.TREE_PATH
    _retrieve.TREE_PATH = tree_yaml
    yield nodes
    _retrieve.TREE_PATH = saved
    er.clear_caches()


def _index_as_of_last_build(monkeypatch, nodes, cosine=0.9):
    """The persisted index as it stood at the last build: a real cosine for
    every node that existed then, i.e. everything except NEW_KEY."""
    raw = {_retrieve._tree_doc_id_for(n): cosine
           for k, n in nodes.items() if k != NEW_KEY}
    monkeypatch.setattr(er, "cosine_scores", lambda q, **k: raw)


def _query(key):
    results, _ = _retrieve.load_tree_nodes([key], "shallow", read_only=True)
    return results


def _shipped_cfg():
    """tree.yaml's retrieval block over the code defaults, as a process loads it."""
    _retrieve._RETRIEVAL_CFG_CACHE = None
    cfg = dict(_retrieve._load_retrieval_config())
    # The scenario is "an index exists and lacks the node": hold the lane on.
    cfg["embedding_tree_channel_enabled"] = True
    return cfg


def test_new_node_queried_by_its_exact_key_is_returned_as_shipped(crowded_tree, monkeypatch):
    """THE PROPERTY, under the SHIPPED tree.yaml retrieval config: a node added
    after the last index build and queried by its literal key is on the page,
    on the exact_key channel, with the page full of indexed rivals it cannot
    outscore."""
    _retrieve._RETRIEVAL_CFG_CACHE = _shipped_cfg()
    _index_as_of_last_build(monkeypatch, crowded_tree)
    results = _query(NEW_KEY)
    keys = [r["key"] for r in results]
    assert len(keys) == _retrieve.DEPTH_LIMITS["shallow"], (
        "the page must be full, or being on it proves nothing about the cut")
    assert NEW_KEY in keys
    entry = next(r for r in results if r["key"] == NEW_KEY)
    assert entry["match_channel"] == "exact_key"


@pytest.mark.parametrize("slots,returned", [(0, False), (2, True)])
def test_the_reservation_decides_the_outcome_in_this_crowd(
        crowded_tree, monkeypatch, slots, returned):
    """Complementary-mutation pair (guard-2435) on a HERMETIC config: the same
    crowd with the reservation off drops the node, on keeps it. Without the OFF
    half, the as-shipped test above could pass on a crowd too easy to lose
    anything."""
    cfg = dict(_retrieve._DEFAULT_RETRIEVAL_CFG)
    cfg.update({"embedding_tree_channel_enabled": True,
                "embedding_tree_min_cosine": 0.32,
                "embedding_cosine_bonus_weight": 12.0,
                "exact_key_reserved_slots": slots})
    _retrieve._RETRIEVAL_CFG_CACHE = cfg
    _index_as_of_last_build(monkeypatch, crowded_tree)
    keys = {r["key"] for r in _query(NEW_KEY)}
    assert (NEW_KEY in keys) is returned, (
        "exact_key_reserved_slots=%d: the unindexed exact-key node should be %s"
        % (slots, "on the page" if returned else "dropped (the defect this crowd reproduces)"))


def test_indexed_node_queried_by_its_exact_key_ranks_first_in_the_same_crowd(
        crowded_tree, monkeypatch):
    """Positive control for the crowd: an INDEXED node asked for by its own key
    leads the page, so the unindexed node's fate above is down to its index
    state and not to the shape of the crowd."""
    _retrieve._RETRIEVAL_CFG_CACHE = _shipped_cfg()
    _index_as_of_last_build(monkeypatch, crowded_tree)
    results = _query("rival-ledger-07")
    assert results[0]["key"] == "rival-ledger-07"
