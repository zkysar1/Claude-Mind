#!/usr/bin/env python3
# tree-accuracy-sync.py — write the accuracy of each category's hypotheses onto its node.
#
# Fired by iteration-close.sh on deep outcomes (): as a step left to the
# reader it was skipped under context pressure ().
#
# Counts the resolved and archived hypotheses of each category, asks the category
# registry which node takes their accuracy (accuracy_node, else tree_node), and sets
# accuracy, sample_size and, from three hypotheses on, confidence there. Values that
# already match are left alone.
#
# A category without a node is reported, and nothing is written for it. The node used
# to be the best text match for the label. A text search always has a best match, so
# categories wrote their accuracy onto nodes about something else ().
# How to link a category: core/config/conventions/category-registry.md.
#
# capability_level is NOT written — it derives from confidence via
# _graduate_node_level during propagate/reconcile. See core/scripts/tree.py.

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import _paths  # noqa: E402
from _category_registry import Index, read, registry_path, resolve  # noqa: E402
from _fileops import locked_modify_yaml  # noqa: E402
from tree import read_tree, _tree_path, _load_competence_config, _graduate_node_level, _stamp_progression, _stamp_calibration, _propagate_in_memory  # noqa: E402
from pipeline import read_jsonl, LIVE_PATH, ARCHIVE_PATH  # noqa: E402
from tree_match import MEASURED_SAMPLE_FLOOR  # noqa: E402


def load_pipeline_records():
    """Collect resolved + archived records with a CONFIRMED/CORRECTED outcome.
    Reads pipeline files directly via pipeline.read_jsonl — avoids bash
    subprocess calls which hang on Windows due to cp1252/UTF-8 decoding
    quirks in the subprocess reader threads."""
    records = []
    # Resolved records live in LIVE_PATH (pipeline.jsonl), filtered by stage
    for r in read_jsonl(LIVE_PATH):
        if r.get("stage") == "resolved" and r.get("outcome") in ("CONFIRMED", "CORRECTED") and r.get("category"):
            records.append(r)
    # Archived records live in ARCHIVE_PATH
    for r in read_jsonl(ARCHIVE_PATH):
        if r.get("outcome") in ("CONFIRMED", "CORRECTED") and r.get("category"):
            records.append(r)
    return records


def group_by_category(records):
    """Return {category: {'confirmed': N, 'total': N}}."""
    groups = {}
    for r in records:
        cat = r["category"]
        g = groups.setdefault(cat, {"confirmed": 0, "total": 0})
        g["total"] += 1
        if r["outcome"] == "CONFIRMED":
            g["confirmed"] += 1
    return groups


def read_node_fields(node_key, nodes):
    """Return {'accuracy', 'sample_size', 'confidence'} from in-memory tree."""
    node = nodes.get(node_key)
    if not node:
        return None
    return {
        "accuracy": node.get("accuracy"),
        "sample_size": node.get("sample_size"),
        "confidence": node.get("confidence"),
    }


def compute_confidence(confirmed, total):
    """Laplace-smoothed accuracy: (confirmed + 1) / (total + 2).

    Keeps small samples from hitting 0.0/1.0 (e.g., 1/1 → 0.67 not 1.00).
    Matches Bayesian calibration pattern used elsewhere in the framework.
    """
    return round((confirmed + 1) / (total + 2), 3)


def close_enough(old, new, tol=0.01):
    """Idempotency check. Treat None as always-different."""
    if old is None or new is None:
        return old is None and new is None
    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return abs(float(old) - float(new)) < tol
    return old == new


def plan_updates(groups, index, tree, min_sample_size=1, apply_confidence_min=5):
    """Find the node of each category and build the update plan.
    Returns (plan, summary). Plan is a list of (node_key, {field: new_value}).
    index holds the category registry. A category that it gives no node for is in
    summary["unresolved_categories"] with the reason, and changes nothing.
    """
    nodes = tree.get("nodes", {})
    summary = {
        "categories_scanned": len(groups),
        "categories_without_node": 0,
        "nodes_resolved": 0,
        "nodes_updated": 0,
        "nodes_unchanged": 0,
        "updates": [],
        "unresolved_categories": {},
    }

    # One node may be the target for multiple categories — aggregate first.
    node_data = {}  # node_key → {'confirmed', 'total', 'categories':[...]}
    for category, counts in groups.items():
        if counts["total"] < min_sample_size:
            continue
        found = resolve(index, category, nodes)
        if found["accuracy_node"] is None:
            summary["unresolved_categories"][category] = found["reason"]
            continue
        agg = node_data.setdefault(found["accuracy_node"], {"confirmed": 0, "total": 0, "categories": []})
        agg["confirmed"] += counts["confirmed"]
        agg["total"] += counts["total"]
        agg["categories"].append(category)

    summary["categories_without_node"] = len(summary["unresolved_categories"])
    summary["nodes_resolved"] = len(node_data)

    #  evidence floor: a category whose own sample is below the floor
    # pools its counts into the nearest registry parent whose accuracy node is
    # at the floor. The pooled figure is labelled in the summary.
    below_floor = {cat: counts for cat, counts in groups.items()
                   if counts["total"] < apply_confidence_min}
    summary["below_floor"] = len(below_floor)
    pooled = []
    for category, counts in sorted(below_floor.items()):
        found = resolve(index, category, nodes)
        if found["answer"] != "node" or found["accuracy_node"] is None:
            continue
        own_node = found["accuracy_node"]
        # Walk up the registry parent chain looking for a node at the floor.
        parent = index.parent(index.find(category)[0]) if index.find(category)[0] else None
        walked, hops = set(), 0
        while parent is not None and parent["id"] not in walked and hops < 10:
            walked.add(parent["id"])
            pfound = resolve(index, parent["label"], nodes)
            if pfound["accuracy_node"] is not None and pfound["accuracy_node"] != own_node:
                key = pfound["accuracy_node"]
                # Check the parent's PLANNED sample_size (from node_data), not on-disk.
                parent_agg = node_data.get(key)
                planned_total = parent_agg["total"] if parent_agg else 0
                if planned_total >= apply_confidence_min:
                    agg = node_data.setdefault(key, {"confirmed": 0, "total": 0, "categories": []})
                    agg["confirmed"] += counts["confirmed"]
                    agg["total"] += counts["total"]
                    agg["categories"].append(category)
                    pooled.append({"node_key": key, "from_category": category,
                                   "pooled_total": counts["total"]})
                    break
            parent = index.parent(parent)
            hops += 1
    summary["pooled"] = pooled

    plan = []
    for node_key, agg in sorted(node_data.items()):
        accuracy = round(agg["confirmed"] / agg["total"], 3) if agg["total"] > 0 else None
        sample_size = agg["total"]
        current = read_node_fields(node_key, nodes) or {}

        mutations = {}
        if not close_enough(current.get("accuracy"), accuracy):
            mutations["accuracy"] = accuracy
        if not close_enough(current.get("sample_size"), sample_size):
            mutations["sample_size"] = sample_size

        confidence_update = None
        if sample_size >= apply_confidence_min:
            confidence_update = compute_confidence(agg["confirmed"], agg["total"])
            if not close_enough(current.get("confidence"), confidence_update):
                mutations["confidence"] = confidence_update

        if mutations:
            plan.append((node_key, mutations))
            summary["nodes_updated"] += 1
            summary["updates"].append({
                "node_key": node_key,
                "categories": agg["categories"],
                "confirmed": agg["confirmed"],
                "total": agg["total"],
                "accuracy": accuracy,
                "sample_size": sample_size,
                "confidence_written": confidence_update,
                "prior": current,
            })
        else:
            summary["nodes_unchanged"] += 1

    return plan, summary


def apply_plan(plan, tree):
    """Apply mutations to the in-memory tree; the caller writes it. Also regrades
    capability_level for nodes whose confidence changed (matches behavior
    of tree-update --batch + propagate)."""
    if not plan:
        return
    nodes = tree.get("nodes", {})
    competence = _load_competence_config()
    capability_changes = []

    for node_key, mutations in plan:
        node = nodes.get(node_key)
        if not node:
            continue
        confidence_changed = "confidence" in mutations
        # DELIBERATELY a separate flag, not folded into confidence_changed
        # (guard-3116: do not mirror a neighbour's guard by analogy — ask what
        # question each field answers). confidence_changed additionally gates
        # _graduate_node_level; an accuracy-only edit must stamp WITHOUT
        # regrading capability_level, which is a confidence-derived axis.
        accuracy_changed = "accuracy" in mutations
        for field, value in mutations.items():
            node[field] = value
        # Stamps come AFTER the mutation loop and in the SAME pass (guard-3358:
        # write the group first and its selector key last — a group written
        # without its selector is indistinguishable from never having been
        # written once any merge runs, which is precisely the  defect).
        if accuracy_changed:
            _stamp_calibration(node)  # : durable under own-cloud merge
        if confidence_changed:
            _stamp_progression(node)  # : durable under own-cloud merge
            old_level, new_level = _graduate_node_level(node, competence)
            if old_level is not None:
                capability_changes.append({
                    "key": node_key,
                    "old_level": old_level,
                    "new_level": new_level,
                    "confidence": node.get("confidence"),
                })

    # : the module header promises tree-update --batch + propagate, so
    # the ancestors' stored confidence must follow the leaf. Done AFTER every
    # mutation is written, and a node the sync itself wrote a confidence onto
    # (an accuracy node is often an interior node) keeps that value: propagating
    # mid-loop let a later sibling leaf overwrite it, depending on plan order.
    own_confidence = {k: m["confidence"] for k, m in plan
                      if "confidence" in m and k in nodes}
    for node_key in sorted(own_confidence):
        ancestors, anc_changes = _propagate_in_memory(nodes, node_key, competence)
        for anc in ancestors:
            if anc["key"] in own_confidence:
                nodes[anc["key"]]["confidence"] = own_confidence[anc["key"]]
            elif anc["old_confidence"] != anc["new_confidence"]:
                _stamp_progression(nodes[anc["key"]])
        capability_changes.extend(
            c for c in anc_changes
            if c["key"] != node_key and c["key"] not in own_confidence)

    return capability_changes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sync hypothesis-category accuracy into tree nodes.")
    ap.add_argument("--dry-run", action="store_true", help="Print planned operations without writing.")
    ap.add_argument("--min-sample", type=int, default=1, help="Minimum records per category to consider (default 1).")
    ap.add_argument("--confidence-min-sample", type=int, default=5,
                    help="Minimum sample_size to write confidence (default 5, the g-395-14 evidence "
                         "floor; test_level_basis.py pins it to tree_match.MEASURED_SAMPLE_FLOOR).")
    ap.add_argument("--quiet", action="store_true", help="Suppress summary output unless updates occurred.")
    args = ap.parse_args(argv)

    records = load_pipeline_records()
    if not records:
        if not args.quiet:
            print("[tree-accuracy-sync] no resolved/archived records with outcome+category — skipping")
        return 0

    groups = group_by_category(records)
    summary = {}
    try:
        rows, registry = read(registry_path(_paths.WORLD_DIR))
        index = Index(rows)

        def sync(tree):
            """Plan the updates for this copy of the tree index and make them in it."""
            plan, found = plan_updates(groups, index, tree, min_sample_size=args.min_sample,
                                       apply_confidence_min=args.confidence_min_sample)
            found["capability_changes"] = apply_plan(plan, tree) or []
            summary.clear()
            summary.update(found)
            return tree

        sync(read_tree())
        if summary["nodes_updated"] and not args.dry_run:
            # Planned again on the copy that is read under the lock: writing the copy
            # above would undo whatever was written to the index since it was read.
            locked_modify_yaml(_tree_path(), sync, skip_if_unchanged=True)
    except Exception as e:
        print(f"[tree-accuracy-sync] ERROR: {e}", file=sys.stderr)
        return 1

    if args.quiet and not rows:
        print("[tree-accuracy-sync] the category registry has no categories, so no accuracy was written. "
              "See core/config/conventions/category-registry.md")
        return 0
    if args.quiet:
        if summary["nodes_updated"] == 0:
            return 0
        del summary["unresolved_categories"]  # the count stays

    applied = summary["nodes_updated"] > 0 and not args.dry_run
    print(json.dumps({**summary, "registry": registry, "batch_applied": applied}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
