#!/usr/bin/env python3
"""Dependency-Cycle Check — walk the dependency GRAPH and report rings.

Walks TWO edge kinds:
  1. `blocked_by` edges (the original graph, built by `_dependency_graph.build_graph`)
  2. `verification.preconditions` edges — specifically `goal_completed_after`
     entries whose `goal_id` names another non-terminal goal

A ring that mixes both kinds is just as frozen as a pure `blocked_by` ring:
goal A waits for B (blocked_by), B waits for A (precondition) — neither can
advance. The founding mixed-edge incident (2026-11-02): g-326-1074 had
blocked_by=["g-374-1133"], while g-374-1133 had a `goal_completed_after`
precondition on g-326-1074 plus a matching `precondition_unmet:` defer. Each
edge was individually correct; together they formed a deadlock invisible to the
blocked_by-only walk.

Each edge in the output is labeled with its `kind` ("blocked_by" or
"precondition") so a reader knows which edge to break.

THE GAP THIS FILLS. Every existing check inspects a single EDGE, and a
dependency cycle is a property of the GRAPH, so a two-goal ring passes all of
them at once. Filed from ZDS-Mind by omni (2026-07-29) off a live incident:
X blocked_by Y and Y blocked_by X froze one aspiration at 71.8%, and each guard
waved it through for a different reason —
  * blocker_ref-presence sees a populated `blocked_by` and passes;
  * reason-less-blocked-check looks for an EMPTY block signal, these are full;
  * defer-recheck clears only when the cited dependency is COMPLETED, and here
    it is BLOCKED, which reads as a live dependency;
  * blocker-recheck re-probes CAPABILITY, not shape.
The selector then drops both goals from its candidate list AND from its own
blocked-work reporting, so the deadlock is invisible from every angle
simultaneously. The only escape is the 48h dependency fail-open, which releases
BOTH goals at once — handing a dependent back before its prerequisite — while
looking like an ordinary unblock. It was found only by dumping every blocked
goal beside its `blocked_by` and reading the list by hand.

WHY THIS IS A SEPARATE SWEEP rather than a field on
`blocked-signal-resolution-check.py`, which already loads exactly the records
needed: that sweep scans `status=blocked`, and guard-1690 names precisely that
filter as a DEAD ZONE — a goal set to `skipped` (or left `pending`) while
holding a live `blocked_by` is invisible to precheck 0.5b.11 and 0.5b.12. This
sweep therefore scans EVERY non-terminal goal regardless of status. Measured
2026-08-09 (bravo): 26 non-terminal goals carry edges, of which only a
minority are `status=blocked`, so folding the walk into the blocked-only sweep
would have inherited a filter that hides most of the population.

DETECTIVE, NOT CORRECTIVE — deliberately no `--apply`. Breaking a cycle means
choosing which edge is wrong, and that is a judgment about intent, not shape:
in the founding incident the goal made to wait opened its own description with
the words "PREREQUISITE for", so the correct edge was recoverable only by
reading the goals. An automated break would pick a victim arbitrarily and would
look like a normal unblock while doing it — the same failure mode as the 48h
fail-open this sweep exists to pre-empt.

POPULATION IS ALWAYS REPORTED, even at zero cycles. A bare `cycles: 0` is
indistinguishable from a sweep that scanned nothing, and that ambiguity is the
whole reason the founding incident stayed invisible (rb-245, guard-1922:
a condition whose signal is not durably readable retires itself silently, always
as a pass). `goals_scanned` / `edges_total` / `goals_with_edges` make a zero
falsifiable.

Guards honoured: guard-1890 (resolve ids against the ARCHIVE as well as the
active queues — otherwise a COMPLETED-then-ARCHIVED dependency is
indistinguishable from one that never existed, and the sweep reports a
false dangling edge), guard-383 (per-source read error is fatal in an N>=2
aggregator), guard-614 (structured JSON output), guard-365 (bash wrapper),
guard-547 (`norm_blocked_by` lives in the shared `_dependency_graph` module,
not hand-mirrored here).

Reference: g-115-3875, g-326-1074/g-374-1133. ZDS-side knowledge: guard-218,
rb-725.
"""

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from _dependency_graph import (  # noqa: E402
    TERMINAL_STATUSES,
    build_graph,
    find_cycles,
)
import _rt  # noqa: E402  canonical Python -> daemon client
import _lane_routing as _lr  # noqa: E402  shared breadcrumb + cooldown (item 329)

SOURCES = ("world", "agent")


def _tolerant_decode(label, raw):
    """guard-383 contract: empty -> None, raw_decode recovery, fatal on a
    JSONDecodeError or a non dict-or-list body."""
    return _rt.tolerant_decode_aggregate(f"dependency-cycle-check: {label}", raw)


def _iter_goals(data, source, archived):
    for asp in (data.get("aspirations") if isinstance(data, dict) else data) or []:
        for g in asp.get("goals", []) or []:
            g["_source"] = source
            g["_aspiration_id"] = asp.get("id")
            g["_archived"] = archived
            yield g


def _read_active(source):
    """Active goals for one source. guard-383: a read error here is FATAL.

    A silent `return []` in an N>=2 source aggregator writes a
    complete-looking lie into the merged graph — and for THIS sweep the lie is
    specifically "no cycles", because a missing source cannot contribute edges.
    The single fail-open boundary is the shell wrapper, never here.
    """
    try:
        out = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        print(f"[dependency-cycle-check] {source} read failed: {e.body or e}",
              file=sys.stderr)
        sys.exit(1)
    data = _tolerant_decode(source, out)
    return [] if data is None else list(_iter_goals(data, source, False))


def _read_archived(source):
    """Goals inside ARCHIVED aspirations for one source (guard-1890).

    DEGRADES, never fatal — and the asymmetry with `_read_active` above is
    deliberate. Losing the archive falls back to exactly the pre-guard-1890
    behaviour (an archived referent reads as dangling), which is a
    false-positive direction: noisy but visible. Losing an ACTIVE source
    removes edges and silently manufactures a clean verdict. Degradation is
    reported in the payload as `archive_degraded` so a dangling-edge list is
    never read as authoritative when the archive was unavailable.
    """
    try:
        out = _rt.aspirations_read(source=source, archive=True)
    except _rt.RtError as e:
        print(f"[dependency-cycle-check] {source} archive read failed "
              f"(degrading): {e.body or e}", file=sys.stderr)
        return None
    data = _tolerant_decode(f"{source} archive", out)
    # An EMPTY archive is a valid state (fresh world), NOT a failure — flipping
    # `archive_degraded` there would make every clean world look degraded.
    return [] if data is None else list(_iter_goals(data, source, True))


# --- precondition edge extraction ------------------------------------------

# Precondition types whose `goal_id` field creates a dependency edge.
# Currently only `goal_completed_after` (see core/config/conventions/
# preconditions.md). Other types (file_exists_after, command_succeeds,
# file_check, metric_threshold, after_time) do not reference goals.
_GOAL_PRECONDITION_TYPES = frozenset(("goal_completed_after",))


def _precondition_edges(goal_index, terminal_statuses=TERMINAL_STATUSES):
    """Extract edges from verification.preconditions that reference goals.

    For every non-terminal goal A, if A has a precondition of a type in
    _GOAL_PRECONDITION_TYPES whose `goal_id` names a non-terminal goal B
    present in the index, add edge A -> B.

    Terminal sources are excluded (same logic as build_graph: finished work
    cannot be waiting).  Terminal TARGETS are also excluded — unlike
    build_graph's blocked_by semantics, where a terminal target is kept
    because a stale blocked_by is a signal worth reporting.  A
    `goal_completed_after` precondition on a completed goal is already
    SATISFIED; there is no dependency to track, and adding the edge would be
    noise.  This difference is intentional and does not affect cycle
    detection (a terminal target has no outgoing edges, so it can never
    participate in a ring).

    A target ABSENT from the index is skipped, not reported as dangling.
    Measured 2026-11-02 on the live queues: 20 of 20 such targets were
    archived goals held in a store this sweep does not load, so a dangling
    report here was pure noise, and a goal outside the index cannot sit on a
    ring of indexed goals anyway.

    Returns (edges, dangling) in the same shape as build_graph:
      edges   = {goal_id: [target_id, ...]}
      dangling = []  (always empty; kept so callers unpack one shape)
    """
    edges = {}
    dangling = []
    for gid, goal in goal_index.items():
        if (goal.get("status") or "") in terminal_statuses:
            continue
        verification = goal.get("verification")
        if not isinstance(verification, dict):
            continue
        preconditions = verification.get("preconditions")
        if not isinstance(preconditions, list):
            continue
        targets = []
        for pc in preconditions:
            if not isinstance(pc, dict):
                continue
            if pc.get("type") not in _GOAL_PRECONDITION_TYPES:
                continue
            target = pc.get("goal_id")
            if not isinstance(target, str) or not target.strip():
                continue
            target = target.strip()
            if target not in goal_index:
                # Outside the index (usually archived): see docstring.
                continue
            elif (goal_index[target].get("status") or "") in terminal_statuses:
                # Target is terminal — precondition already satisfied, no edge.
                continue
            else:
                targets.append(target)
        if targets:
            edges[gid] = targets
    return edges, dangling


def _union_edges(blocked_edges, precon_edges):
    """Merge two edge dicts into one, deduplicating targets per source."""
    union = {}
    for src, targets in blocked_edges.items():
        union[src] = list(targets)
    for src, targets in precon_edges.items():
        if src in union:
            existing = set(union[src])
            for t in targets:
                if t not in existing:
                    union[src].append(t)
                    existing.add(t)
        else:
            union[src] = list(targets)
    return union


def _build_edge_kinds(blocked_edges, precon_edges):
    """Build a (source, target) -> kind map for edge labeling.

    When both a blocked_by and a precondition edge exist for the same pair,
    both kinds are recorded (a list).
    """
    kinds = {}
    for src, targets in blocked_edges.items():
        for tgt in targets:
            kinds[(src, tgt)] = ["blocked_by"]
    for src, targets in precon_edges.items():
        for tgt in targets:
            key = (src, tgt)
            if key in kinds:
                if "precondition" not in kinds[key]:
                    kinds[key].append("precondition")
            else:
                kinds[key] = ["precondition"]
    return kinds


def _describe(hit, lane):
    if hit.get("ring"):
        what = "is in dependency cycle %s -> %s" % (" -> ".join(hit["ring"]), hit["ring"][0])
    else:
        what = "depends on %s, absent from live AND archived queues" % hit.get("missing_target")
    return ("Dependency-cycle sweep (0.5b.16): [%s] %s — routing to lane %s. Resolve "
            "by reading the goals, not by breaking the cheapest edge. Detective-only: "
            "no goal was mutated. %s" % (hit.get("goal_id"), what, lane, hit.get("title") or ""))


def main():
    ap = argparse.ArgumentParser(
        description="Detect dependency cycles in the dependency graph "
                    "(blocked_by + precondition edges) across "
                    "the world and agent queues (detective only).")
    ap.add_argument("--output", choices=["json", "human"], default="json")
    ap.add_argument("--exit-on-cycles", action="store_true",
                    help="exit 1 when any cycle is found (for gates/CI); "
                         "default exits 0 so a precheck sweep never blocks "
                         "the loop on a detection")
    _lr.add_arguments(ap)
    args = ap.parse_args()

    goal_index = {}
    archive_degraded = False
    for source in SOURCES:
        for g in _read_active(source):
            if g.get("id"):
                goal_index[g["id"]] = g
        arch = _read_archived(source)
        if arch is None:
            archive_degraded = True
            continue
        for g in arch:
            # Live records win: an aspiration can be mid-archive, so the
            # archive copy may be a stale snapshot of a goal that is also live.
            if g.get("id") and g["id"] not in goal_index:
                goal_index[g["id"]] = g

    blocked_edges, blocked_dangling = build_graph(goal_index)
    precon_edges, precon_dangling = _precondition_edges(goal_index)
    edges = _union_edges(blocked_edges, precon_edges)
    edge_kinds = _build_edge_kinds(blocked_edges, precon_edges)
    all_dangling = ([(u, v, "blocked_by") for u, v in blocked_dangling]
                    + [(u, v, "precondition") for u, v in precon_dangling])
    cycles = find_cycles(edges)

    detail = []
    for cyc in cycles:
        # Build edge list: cyc[0]->cyc[1], ..., cyc[-1]->cyc[0]
        cycle_edges = []
        for i in range(len(cyc)):
            src = cyc[i]
            tgt = cyc[(i + 1) % len(cyc)]
            k = edge_kinds.get((src, tgt), ["blocked_by"])
            cycle_edges.append({
                "from": src, "to": tgt,
                "kind": k[0] if len(k) == 1 else k,
            })
        detail.append({
            "length": len(cyc),
            "self_loop": len(cyc) == 1,
            "goals": [{
                "goal_id": gid,
                "status": (goal_index.get(gid) or {}).get("status"),
                "aspiration_id": (goal_index.get(gid) or {}).get("_aspiration_id"),
                "source": (goal_index.get(gid) or {}).get("_source"),
                "title": ((goal_index.get(gid) or {}).get("title") or "")[:90],
                "blocked_by": (goal_index.get(gid) or {}).get("blocked_by"),
                "intended_agent": (goal_index.get(gid) or {}).get("intended_agent"),
                "claimed_by": (goal_index.get(gid) or {}).get("claimed_by"),
            } for gid in cyc],
            "edges": cycle_edges,
        })

    payload = {
        # POPULATION FIRST — a zero verdict is only meaningful beside what was
        # actually scanned (see the module docstring).
        "goals_scanned": len(goal_index),
        "goals_with_edges": len(edges),
        "edges_total": sum(len(v) for v in edges.values()),
        "sources": list(SOURCES),
        "archive_degraded": archive_degraded,
        "cycles_found": len(cycles),
        "cycles": detail,
        "dangling_edges": [{"goal_id": u, "missing_target": v, "kind": k}
                           for u, v, k in all_dangling],
        "dangling_count": len(all_dangling),
        "verdict": ("cycles-detected" if cycles else
                    "clean" if goal_index else "skipped-empty-population"),
    }

    if args.post_routing:
        # One breadcrumb per goal another agent owns, never an edge edit: which
        # edge is wrong is a judgment about intent (guard-1007 family).
        hits = [{**g, "ring": [x["goal_id"] for x in d["goals"]]}
                for d in detail for g in d["goals"]]
        hits += [{"goal_id": d["goal_id"], "missing_target": d["missing_target"],
                  "intended_agent": (goal_index.get(d["goal_id"]) or {}).get("intended_agent"),
                  "claimed_by": (goal_index.get(d["goal_id"]) or {}).get("claimed_by")}
                 for d in payload["dangling_edges"]]
        payload.update(_lr.route_hits(
            hits, lane="dependency-cycle", owner_of=_lr.owner_of_goal,
            describe=_describe, cooldown_hours=args.cooldown_hours, post=True,
            board_log_path=args.board_routing_log, no_board=args.no_board,
            who="dependency-cycle-check"))

    if args.output == "json":
        print(json.dumps(payload, indent=2))
    else:
        print(f"[dependency-cycle-check] scanned {payload['goals_scanned']} goals, "
              f"{payload['goals_with_edges']} carry edges "
              f"({payload['edges_total']} edges) -> "
              f"{payload['cycles_found']} cycle(s), "
              f"{payload['dangling_count']} dangling"
              + (" [ARCHIVE DEGRADED]" if archive_degraded else ""))
        for d in detail:
            ring_kind = "SELF-LOOP" if d["self_loop"] else f"{d['length']}-goal ring"
            edge_kinds_in_ring = set()
            for e in d.get("edges", []):
                k = e["kind"]
                if isinstance(k, list):
                    edge_kinds_in_ring.update(k)
                else:
                    edge_kinds_in_ring.add(k)
            mixed = " [MIXED]" if len(edge_kinds_in_ring) > 1 else ""
            print(f"  {ring_kind}{mixed}: " + " -> ".join(
                g["goal_id"] for g in d["goals"]) + f" -> {d['goals'][0]['goal_id']}")
            for e in d.get("edges", []):
                k = e["kind"] if isinstance(e["kind"], str) else "+".join(e["kind"])
                print(f"      {e['from']} -[{k}]-> {e['to']}")
            for g in d["goals"]:
                print(f"      {g['goal_id']} [{g['status']}] {g['title']}")
        for d in payload["dangling_edges"]:
            print(f"  DANGLING ({d.get('kind', 'blocked_by')}): "
                  f"{d['goal_id']} -> {d['missing_target']} "
                  f"(absent from live AND archived queues)")
        if args.post_routing:
            print(f"  {_lr.summary(payload)}")

    return 1 if (cycles and args.exit_on_cycles) else 0


if __name__ == "__main__":
    sys.exit(main())
