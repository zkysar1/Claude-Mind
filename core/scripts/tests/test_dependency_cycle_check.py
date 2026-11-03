"""Tests for _dependency_graph.py + dependency-cycle-check.py ().

A dependency cycle is a property of the GRAPH, and every pre-existing check
inspects one EDGE, so a ring passes all of them simultaneously. These tests pin
the four things that make the sweep trustworthy:

  1. the polymorphic `blocked_by` normalization (a bare STRING must not explode
     into one phantom id per character — the defect the shared normalizer was
     written for);
  2. the graph's source/target asymmetry (terminal SOURCES excluded so finished
     work cannot manufacture a phantom ring; terminal TARGETS retained because
     they are what BREAKS a chain);
  3. cycle detection itself, including the two shapes most likely to be waved
     through — the degenerate SELF-LOOP, and one ring reachable from several
     entry points, which must report as ONE deadlock rather than several;
  4. mixed-edge cycle detection — rings that combine `blocked_by` edges with
     `goal_completed_after` precondition edges, plus edge-kind labeling
     (g-326-1074/g-374-1133 incident, 2026-11-02).

`_dependency_graph` is a plain module name and imports directly; the sweep has
hyphens in its filename, so it needs the importlib shape used by
test_blocked_signal_resolution_check.py.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _dependency_graph import (  # noqa: E402
    build_graph,
    find_cycles,
    norm_blocked_by,
)

SWEEP = SCRIPTS / "dependency-cycle-check.py"


def _import_sweep():
    spec = importlib.util.spec_from_file_location("dependency_cycle_check", SWEEP)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dependency_cycle_check"] = mod
    spec.loader.exec_module(mod)
    return mod


def _idx(**kw):
    """{id: goal} from id=(status, blocked_by) pairs."""
    return {k: {"id": k, "status": v[0], "blocked_by": v[1]}
            for k, v in kw.items()}


# --- 1. normalization ------------------------------------------------------

def test_bare_string_does_not_explode_into_characters():
    # The founding defect: iterating the raw field turns a 9-char id into 9
    # phantom single-character ids, none of which resolve.
    assert norm_blocked_by("g-335-260") == ["g-335-260"]


def test_norm_handles_list_none_and_junk():
    assert norm_blocked_by(None) == []
    assert norm_blocked_by([]) == []
    assert norm_blocked_by("") == []
    assert norm_blocked_by("   ") == []
    assert norm_blocked_by(["a", "b"]) == ["a", "b"]
    # Non-str members are DROPPED, never coerced — an unexpected shape must not
    # become a confident wrong id.
    assert norm_blocked_by(["a", None, 3, "  ", {"x": 1}]) == ["a"]
    assert norm_blocked_by({"not": "a list"}) == []


def test_shared_normalizer_is_the_same_object_the_sibling_uses():
    """guard-547 SSOT: the sweep and blocked-signal-resolution-check must share
    ONE normalizer, or the copies drift (the measured harm guard-547 names)."""
    spec = importlib.util.spec_from_file_location(
        "bsrc_for_ssot", SCRIPTS / "blocked-signal-resolution-check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bsrc_for_ssot"] = mod
    spec.loader.exec_module(mod)
    assert mod._norm_blocked_by is norm_blocked_by


# --- 2. graph construction -------------------------------------------------

def test_terminal_sources_excluded_so_finished_work_makes_no_phantom_ring():
    edges, _ = build_graph(_idx(a=("completed", ["b"]), b=("completed", ["a"])))
    assert edges == {}
    assert find_cycles(edges) == []


def test_terminal_target_retained_and_breaks_the_chain():
    # b is completed: it stays in the index (so the edge is NOT dangling) but
    # contributes no outgoing edge, so there is no cycle.
    edges, dangling = build_graph(_idx(a=("pending", ["b"]), b=("completed", ["a"])))
    assert edges == {"a": ["b"]}
    assert dangling == []
    assert find_cycles(edges) == []


def test_dangling_edge_reported():
    _, dangling = build_graph(_idx(a=("pending", ["ghost"])))
    assert dangling == [("a", "ghost")]


def test_every_terminal_status_filters_the_source():
    for st in ("completed", "archived", "skipped", "expired", "resolved"):
        edges, _ = build_graph(_idx(a=(st, ["b"]), b=("pending", [])))
        assert edges == {}, f"status {st} should exclude the source"


def test_skipped_goal_with_live_edge_is_still_excluded_as_a_source():
    """guard-1690 names skipped-with-a-live-edge as a DEAD ZONE, but that is an
    argument for a different sweep to resurface it — not for this one to invent
    a ring out of work nobody is waiting on. Pinned so the intent is explicit
    rather than incidental."""
    edges, _ = build_graph(_idx(a=("skipped", ["b"]), b=("pending", ["a"])))
    assert "a" not in edges
    assert find_cycles(edges) == []


# --- 3. cycle detection ----------------------------------------------------

def test_self_loop_detected():
    # Cheapest form of the bug to write by hand; must never be filtered as
    # trivial.
    edges, _ = build_graph(_idx(a=("pending", "a")))
    assert find_cycles(edges) == [["a"]]


def test_two_goal_ring_the_founding_incident_shape():
    edges, _ = build_graph(_idx(x=("blocked", ["y"]), y=("blocked", ["x"])))
    assert find_cycles(edges) == [["x", "y"]]


def test_three_goal_ring():
    edges, _ = build_graph(_idx(a=("pending", ["b"]), b=("pending", ["c"]),
                                c=("pending", ["a"])))
    cycles = find_cycles(edges)
    assert len(cycles) == 1
    assert sorted(cycles[0]) == ["a", "b", "c"]


def test_dag_has_no_cycle():
    edges, _ = build_graph(_idx(a=("pending", ["b"]), b=("pending", ["c"]),
                                c=("pending", [])))
    assert find_cycles(edges) == []


def test_one_ring_reached_from_several_entries_reports_once():
    # z and w both lead into the a<->b ring. That is ONE deadlock; reporting it
    # three times would misstate severity to whoever reads the verdict.
    edges, _ = build_graph(_idx(z=("pending", ["a"]), w=("pending", ["a"]),
                                a=("pending", ["b"]), b=("pending", ["a"])))
    assert find_cycles(edges) == [["a", "b"]]


def test_two_independent_rings_both_reported():
    edges, _ = build_graph(_idx(a=("pending", ["b"]), b=("pending", ["a"]),
                                c=("pending", ["d"]), d=("pending", ["c"])))
    assert len(find_cycles(edges)) == 2


def test_deep_chain_does_not_raise_recursion_error():
    # Iterative walk on purpose: depth tracks chain length, and the sweep must
    # not die exactly when the graph is most degenerate.
    n = 3000
    idx = {str(i): {"id": str(i), "status": "pending", "blocked_by": [str(i + 1)]}
           for i in range(n)}
    idx[str(n)] = {"id": str(n), "status": "pending", "blocked_by": ["0"]}
    edges, _ = build_graph(idx)
    cycles = find_cycles(edges)
    assert len(cycles) == 1 and len(cycles[0]) == n + 1


def test_empty_graph_is_clean_not_crashing():
    edges, dangling = build_graph({})
    assert (edges, dangling) == ({}, [])
    assert find_cycles(edges) == []


# --- 4. the sweep's anti-vacuous-zero contract ------------------------------

def test_payload_reports_population_alongside_a_zero_verdict():
    """A bare `cycles_found: 0` is indistinguishable from a sweep that scanned
    nothing — the exact ambiguity that kept the founding incident invisible
    (rb-245 / guard-1922). These keys are what make a zero falsifiable, so they
    are pinned rather than left to convention."""
    mod = _import_sweep()
    src = SWEEP.read_text(encoding="utf-8")
    for key in ("goals_scanned", "goals_with_edges", "edges_total",
                "archive_degraded", "dangling_count", "verdict"):
        assert f'"{key}"' in src, f"payload must report {key} beside the verdict"
    # An empty population must NOT read as a clean bill of health.
    assert '"skipped-empty-population"' in src
    assert mod.SOURCES == ("world", "agent")


def test_sweep_has_no_apply_path():
    """Detective only. Breaking a cycle means choosing which edge is wrong, and
    that is a judgment about intent, not shape."""
    src = SWEEP.read_text(encoding="utf-8")
    # Test the MECHANISM (a registered argparse flag), not the substring: the
    # module docstring legitimately mentions `--apply` while explaining why
    # there is none, and a bare substring check fails on its own rationale.
    assert 'add_argument("--apply"' not in src
    assert "add_argument('--apply'" not in src


# --- 5. mixed-edge cycle detection (/) -----------------
# Import the sweep module for its _precondition_edges, _union_edges, and
# _build_edge_kinds helpers.
_sweep = _import_sweep()


def _goal_with_precon(goal_id, status, blocked_by=None, precon_goal_ids=None):
    """Build a goal dict with optional blocked_by and precondition edges."""
    g = {"id": goal_id, "status": status, "blocked_by": blocked_by}
    if precon_goal_ids:
        g["verification"] = {
            "preconditions": [
                {"type": "goal_completed_after", "id": f"pc-{tid}",
                 "goal_id": tid, "after_ref": "iso:2026-01-01T00:00:00"}
                for tid in precon_goal_ids
            ]
        }
    return g


def test_mixed_ring_detected_and_labeled_the_founding_incident():
    """The exact shape from the 2026-11-02 incident:  has
    blocked_by=["g-374-1133"], and g-374-1133 has a goal_completed_after
    precondition on g-326-1074. Each edge is individually correct; together
    they form a deadlock."""
    a = "g-326-1074"
    b = "g-374-1133"
    goal_index = {
        a: _goal_with_precon(a, "blocked", blocked_by=[b]),
        b: _goal_with_precon(b, "pending", precon_goal_ids=[a]),
    }

    blocked_edges, _ = build_graph(goal_index)
    precon_edges, _ = _sweep._precondition_edges(goal_index)
    union = _sweep._union_edges(blocked_edges, precon_edges)
    edge_kinds = _sweep._build_edge_kinds(blocked_edges, precon_edges)

    # The union graph has both edge kinds.
    assert a in union and b in union[a], "blocked_by edge a->b must be in union"
    assert b in union and a in union[b], "precondition edge b->a must be in union"

    # Cycle detection finds the ring.
    cycles = find_cycles(union)
    assert len(cycles) == 1
    assert sorted(cycles[0]) == sorted([a, b])

    # Edge kinds are labeled correctly.
    assert edge_kinds[(a, b)] == ["blocked_by"]
    assert edge_kinds[(b, a)] == ["precondition"]


def test_pure_blocked_by_ring_still_detected_and_all_edges_labeled_blocked_by():
    """A pure blocked_by ring (the original founding incident shape) must still
    work identically, with all edges labeled 'blocked_by'."""
    goal_index = {
        "x": {"id": "x", "status": "blocked", "blocked_by": ["y"]},
        "y": {"id": "y", "status": "blocked", "blocked_by": ["x"]},
    }

    blocked_edges, _ = build_graph(goal_index)
    precon_edges, _ = _sweep._precondition_edges(goal_index)
    union = _sweep._union_edges(blocked_edges, precon_edges)
    edge_kinds = _sweep._build_edge_kinds(blocked_edges, precon_edges)

    # Precondition edges contribute nothing.
    assert precon_edges == {}

    # The union is the same as the blocked_by graph.
    assert union == blocked_edges

    # Cycle still detected.
    cycles = find_cycles(union)
    assert len(cycles) == 1
    assert sorted(cycles[0]) == ["x", "y"]

    # All edges are blocked_by.
    assert edge_kinds[("x", "y")] == ["blocked_by"]
    assert edge_kinds[("y", "x")] == ["blocked_by"]


def test_precondition_naming_terminal_goal_adds_no_edge():
    """A precondition whose goal_id names a COMPLETED (terminal) goal creates
    no edge, because the dependency is already satisfied.  Unlike build_graph's
    blocked_by semantics (where terminal targets ARE retained as stale-signal
    indicators), a satisfied precondition is noise and is filtered out."""
    goal_index = {
        "a": _goal_with_precon("a", "pending", precon_goal_ids=["b"]),
        "b": {"id": "b", "status": "completed", "blocked_by": None},
    }

    precon_edges, precon_dangling = _sweep._precondition_edges(goal_index)

    # b is completed (terminal) — no precondition edge created.
    assert precon_edges == {}, "terminal target must not produce a precondition edge"
    assert precon_dangling == [], "b is in the index, not dangling"

    # No cycle either (trivially, since no edges).
    blocked_edges, _ = build_graph(goal_index)
    union = _sweep._union_edges(blocked_edges, precon_edges)
    cycles = find_cycles(union)
    assert cycles == []


def test_precondition_terminal_source_excluded():
    """A completed goal with preconditions should not contribute precondition
    edges (same logic as build_graph for blocked_by: terminal SOURCES are
    excluded because finished work cannot be waiting)."""
    goal_index = {
        "a": _goal_with_precon("a", "completed", precon_goal_ids=["b"]),
        "b": {"id": "b", "status": "pending", "blocked_by": None},
    }

    precon_edges, _ = _sweep._precondition_edges(goal_index)
    assert precon_edges == {}, "completed source must not emit precondition edges"


def test_precondition_naming_goal_outside_index_is_skipped_not_dangling():
    """A precondition naming a goal absent from the index adds no edge and no
    dangling row: on the live queues (2026-11-02) every such target was an
    archived goal in a store the sweep does not load, so reporting it was
    noise, and an absent goal cannot close a ring."""
    goal_index = {
        "a": _goal_with_precon("a", "pending", precon_goal_ids=["ghost"]),
    }

    edges, dangling = _sweep._precondition_edges(goal_index)
    assert edges == {}
    assert dangling == []


def test_non_goal_precondition_types_ignored():
    """Precondition types that do not reference goals (file_exists_after,
    command_succeeds, file_check, etc.) must produce no edges."""
    goal_index = {
        "a": {"id": "a", "status": "pending", "blocked_by": None,
               "verification": {"preconditions": [
                   {"type": "file_exists_after", "path": "world/foo.txt",
                    "after_ref": "iso:2026-01-01T00:00:00"},
                   {"type": "command_succeeds",
                    "command": "bash core/scripts/pipeline-read.sh --counts"},
                   {"type": "file_check", "path": "src/foo.py"},
                   {"type": "metric_threshold",
                    "command": "bash core/scripts/pipeline-read.sh --counts",
                    "extract": "json_length", "min": 1},
                   {"type": "after_time", "anchor": "2026-01-01T00:00:00",
                    "delay_seconds": 3600},
               ]}},
    }

    precon_edges, dangling = _sweep._precondition_edges(goal_index)
    assert precon_edges == {}
    assert dangling == []


def test_mixed_ring_edge_labels_in_cycle_detail():
    """The cycle detail's `edges` list labels each edge with its kind, so a
    reader knows which edge to break."""
    a = "g-001-01"
    b = "g-002-01"
    goal_index = {
        a: _goal_with_precon(a, "blocked", blocked_by=[b]),
        b: _goal_with_precon(b, "pending", precon_goal_ids=[a]),
    }

    blocked_edges, blocked_dangling = build_graph(goal_index)
    precon_edges, precon_dangling = _sweep._precondition_edges(goal_index)
    union = _sweep._union_edges(blocked_edges, precon_edges)
    edge_kinds = _sweep._build_edge_kinds(blocked_edges, precon_edges)
    all_dangling = ([(u, v, "blocked_by") for u, v in blocked_dangling]
                    + [(u, v, "precondition") for u, v in precon_dangling])
    cycles = find_cycles(union)

    assert len(cycles) == 1
    cyc = cycles[0]

    # Build edge list the same way main() does.
    cycle_edges = []
    for i in range(len(cyc)):
        src = cyc[i]
        tgt = cyc[(i + 1) % len(cyc)]
        k = edge_kinds.get((src, tgt), ["blocked_by"])
        cycle_edges.append({
            "from": src, "to": tgt,
            "kind": k[0] if len(k) == 1 else k,
        })

    # Both edge kinds present in the ring.
    kinds_in_ring = {e["kind"] for e in cycle_edges}
    assert "blocked_by" in kinds_in_ring
    assert "precondition" in kinds_in_ring
