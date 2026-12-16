"""test_provenance_confidence.py -- post-retirement contract for the M-5
node provenance tag (g-395-15, 2026-12-15).

The node provenance tag (DIRECT/INFERRED/SYNTHESIZED/HEARSAY) had no writer on
any surface and 0 of 3,055 tree nodes carried it (census dead_slots section,
positive control: 1,734 nodes with a confidence key), so the tag's weighting
machinery was RETIRED. Retirement keeps the measured-effective uniform 0.9
scale as ``tree_match.CONFIDENCE_SCALE`` so retrieval ranking is byte-identical
for the untagged fleet (measured over 153 node-key queries, top-10: 0 order
changes; re-valuing or removing the scale instead changed 78 of 153 orderings).

Covers:
  - the retired symbols are gone from tree_match (weight table, default, lookup)
  - CONFIDENCE_SCALE holds the retired effective multiplier (0.9)
  - _compute_match_score scales confidence by CONFIDENCE_SCALE and IGNORES any
    provenance field a node carries (a stale tag cannot move a score)
  - _sort_by_utility ignores provenance: equal-utility entries tie-break by
    created only (the old provenance middle key was a constant 0.9 — inert)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# Bootstrap a clean WORLD env for tree_match imports.
_ORIG_MIND_WORLD = os.environ.get("MIND_WORLD")
_ORIG_MIND_AGENT = os.environ.get("MIND_AGENT")

_TMPDIR = tempfile.mkdtemp(prefix="provenance-confidence-test-")
os.environ["MIND_WORLD"] = _TMPDIR
os.environ.pop("MIND_AGENT", None)

import tree_match  # noqa: E402

# Restore env so downstream tests inherit clean conftest defaults.
if _ORIG_MIND_WORLD is not None:
    os.environ["MIND_WORLD"] = _ORIG_MIND_WORLD
elif "MIND_WORLD" in os.environ:
    del os.environ["MIND_WORLD"]
if _ORIG_MIND_AGENT is not None:
    os.environ["MIND_AGENT"] = _ORIG_MIND_AGENT
elif "MIND_AGENT" in os.environ:
    del os.environ["MIND_AGENT"]


def _node(confidence=0.8, provenance=None, **extras):
    """Helper -- minimal node dict with confidence and optional provenance."""
    n = {"depth": 3, "children": [], "child_count": 0,
         "confidence": confidence, "retrieval_count": 0}
    if provenance is not None:
        n["provenance"] = provenance
    n.update(extras)
    return n


# ---------------------------------------------------------------------------
# The retired machinery is gone ()
# ---------------------------------------------------------------------------

def test_provenance_weight_table_is_gone():
    """The four-tag weight table was retired with the tag."""
    assert not hasattr(tree_match, "PROVENANCE_WEIGHTS")


def test_default_provenance_weight_is_gone():
    """The legacy default constant was retired with the tag."""
    assert not hasattr(tree_match, "DEFAULT_PROVENANCE_WEIGHT")


def test_provenance_weight_lookup_is_gone():
    """The per-node lookup function was retired with the tag."""
    assert not hasattr(tree_match, "_provenance_weight")


def test_confidence_scale_holds_the_retired_effective_multiplier():
    """CONFIDENCE_SCALE is 0.9: the uniform multiplier every untagged node
    actually received, kept so ranking is unchanged by the retirement."""
    assert tree_match.CONFIDENCE_SCALE == 0.9


# ---------------------------------------------------------------------------
# Confidence contribution via _compute_match_score
# ---------------------------------------------------------------------------

def test_confidence_scaled_by_constant():
    """Confidence contribution = confidence * CONFIDENCE_SCALE (0.9)."""
    node = _node(confidence=0.8)
    score = tree_match._compute_match_score("k", node, "substring")
    # channel(3.0) + depth(1.5) + confidence(0.8*0.9) + capability(0) + recency(0)
    expected = 3.0 + 1.5 + 0.8 * 0.9
    assert abs(score - expected) < 1e-9, f"expected {expected}, got {score}"


def test_a_stale_provenance_tag_cannot_move_a_score():
    """A node carrying a retired tag (DIRECT or HEARSAY) scores identically to
    an untagged node: the tag no longer modulates anything."""
    plain = _node(confidence=0.8)
    direct = _node(confidence=0.8, provenance="DIRECT")
    hearsay = _node(confidence=0.8, provenance="HEARSAY")
    score_plain = tree_match._compute_match_score("k", plain, "substring")
    score_direct = tree_match._compute_match_score("k", direct, "substring")
    score_hearsay = tree_match._compute_match_score("k", hearsay, "substring")
    assert abs(score_plain - score_direct) < 1e-9, (
        f"DIRECT tag moved the score: {score_plain} vs {score_direct}")
    assert abs(score_plain - score_hearsay) < 1e-9, (
        f"HEARSAY tag moved the score: {score_plain} vs {score_hearsay}")


def test_null_confidence_zero_regardless():
    """confidence=None (YAML null) -> confidence contribution = 0, with or
    without a stale tag."""
    for prov in ("DIRECT", "INFERRED", "SYNTHESIZED", "HEARSAY", None):
        node = _node(confidence=None)
        if prov is not None:
            node["provenance"] = prov
        score = tree_match._compute_match_score("k", node, "substring")
        # channel(3.0) + depth(1.5) + confidence(0) + capability(0) + recency(0)
        expected = 3.0 + 1.5 + 0 + 0 + 0
        assert abs(score - expected) < 1e-9, (
            f"prov={prov}: expected {expected}, got {score}"
        )


def test_zero_confidence_zero_regardless():
    """confidence=0.0 -> confidence contribution = 0 regardless of a tag."""
    node = _node(confidence=0.0, provenance="DIRECT")
    score = tree_match._compute_match_score("k", node, "substring")
    expected = 3.0 + 1.5 + 0 + 0 + 0
    assert abs(score - expected) < 1e-9


# ---------------------------------------------------------------------------
# _sort_by_utility: provenance is no longer a sort key
# ---------------------------------------------------------------------------

def _sort_with(entries):
    """Run _sort_by_utility under a clean WORLD env and return the ids."""
    _orig_world = os.environ.get("MIND_WORLD")
    _orig_agent = os.environ.get("MIND_AGENT")
    _tmpdir = tempfile.mkdtemp(prefix="prov-sort-test-")
    os.environ["MIND_WORLD"] = _tmpdir
    os.environ.pop("MIND_AGENT", None)
    try:
        import retrieve as _retrieve
        _retrieve._sort_by_utility(entries)
        return [e["id"] for e in entries]
    finally:
        if _orig_world is not None:
            os.environ["MIND_WORLD"] = _orig_world
        elif "MIND_WORLD" in os.environ:
            del os.environ["MIND_WORLD"]
        if _orig_agent is not None:
            os.environ["MIND_AGENT"] = _orig_agent
        elif "MIND_AGENT" in os.environ:
            del os.environ["MIND_AGENT"]


def test_sort_ignores_provenance_at_equal_utility_and_created():
    """The retired middle key was a constant 0.9 for every record (no store
    record carries a provenance key), so removing it is ordering-neutral:
    equal-utility, equal-created entries keep their input order regardless of
    any stale provenance field."""
    entry_hearsay = {
        "id": "rb-hearsay",
        "provenance": "HEARSAY",
        "utilization": {"utilization_score": 5},
        "created": "2026-01-01",
    }
    entry_direct = {
        "id": "rb-direct",
        "provenance": "DIRECT",
        "utilization": {"utilization_score": 5},
        "created": "2026-01-01",
    }
    assert _sort_with([entry_hearsay, entry_direct]) == ["rb-hearsay", "rb-direct"]


def test_sort_tie_breaks_by_created():
    """At equal utilization the newer record surfaces first (the only remaining
    tie-break after the provenance key's retirement)."""
    old = {"id": "rb-old", "utilization": {"utilization_score": 5},
           "created": "2026-01-01"}
    new = {"id": "rb-new", "utilization": {"utilization_score": 5},
           "created": "2026-06-01"}
    assert _sort_with([old, new]) == ["rb-new", "rb-old"]


def test_sort_score_still_dominates():
    """Higher utilization_score dominates any other field."""
    low_util = {"id": "rb-low", "provenance": "DIRECT",
                "utilization": {"utilization_score": 3},
                "created": "2026-01-01"}
    high_util = {"id": "rb-high", "provenance": "HEARSAY",
                 "utilization": {"utilization_score": 10},
                 "created": "2026-01-01"}
    assert _sort_with([low_util, high_util]) == ["rb-high", "rb-low"]


def _run_all():
    tests = [v for k, v in globals().items()
             if k.startswith("test_") and callable(v)]
    failures = []
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failures.append((t.__name__, str(e) or "<no message>"))
            print(f"FAIL {t.__name__}: {e}")
        except Exception as e:
            failures.append((t.__name__, f"{type(e).__name__}: {e}"))
            print(f"ERROR {t.__name__}: {e}")
    print(f"\n{len(tests) - len(failures)}/{len(tests)} passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(_run_all())