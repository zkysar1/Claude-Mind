#!/usr/bin/env python3
"""Tree _tree.yaml `last_updated` index / front-matter drift check + backfill.

g-115-1683 (promotes the g-115-1612 read-only audit prototype — a zeta
session temp scratch script, gitignored — to a framework script). The node .md
front-matter `last_updated` is the single source of truth (g-001-67). The
_tree.yaml per-node index `last_updated` can drift from it in two directions:

  - index-AHEAD (index newer than node fm): over-reports freshness -- the
    DANGEROUS direction (a staleness-reconciliation sweep trusting the index
    skips a node whose content is actually stale). Historical root cause was the
    cmd_set / batch-set metadata auto-bump, REMOVED in g-115-1683 (it stamped
    node last_updated=today on any non-date field, bypassing the .md fm).
  - index-STALE (node fm newer than index): under-reports (node looks stale when
    fresh). A one-time 2026-05-10 backfill-tree-node-fields.py artifact
    (anchored 2026-01-01, never read the node fm).

Modes:
  --audit (default): READ-ONLY. Classify synced / index_ahead / index_stale and
    print a JSON summary. `--exit-on-ahead` makes it exit 2 when index_ahead > 0
    so an asp-115 Layer-D recurring goal can detect ongoing drift and file an
    Investigate. `--full` additionally emits the COMPLETE index_ahead[]/
    index_stale[] lists (every {key, idx, fm}) instead of only the capped
    samples, so a hypothesis resolution_method can evaluate every entry
    against the full set, not a sample (g-115-1820).
  --apply: BACKFILL. For every index-STALE node set the index last_updated =
    that node's .md fm last_updated (a forward write; durable), atomically via
    locked_modify_yaml(TREE_PATH) (guard-366 / g-115-417 -- a single locked
    read-modify-write, NOT a read_tree/write_tree split). The .md fm reads
    happen INSIDE the modifier so the whole operation is consistent under the
    lock.

    index-AHEAD nodes are REPORTED, never written (g-115-5509): last_updated
    is a NEWER-wins merge field (coordination_merge._TREE_NEWER_FIELDS), so a
    backward index write cannot survive the next peer merge (rb-7277,
    guard-3209) -- and on a stale read-through mirror it can PERSIST and
    overwrite a correct index (bravo, 2026-09-30, progress_note marker
    bravo-cc05-drift-apply-mirror-20260930). Each such node is skipped with a
    loud per-node line naming the merge class and the evidence trail.

Re-homed rows (g-115-15306): a node whose index entry was re-homed and then given
an explicit `last_updated` of that day reads index-AHEAD for good -- its front
matter did not move, and the backward repair cannot land (above). The re-home
leaves two records the framework itself writes: a REPARENT row in
`tree_growth_log` (tree.py cmd_reparent and the daemon reparent op) and, for a
`set <key> file <path>` repoint, an `amended_fields.file` stamp. An index_ahead
row whose index date IS the date of one of those records is classed
`index_ahead_rehomed` and carries `rehome_evidence`. It is still reported (count,
capped sample, and with --full the whole list) but is NOT counted in `index_ahead`
or `desynced` and does not trip --exit-on-ahead, so a settled re-home stops
re-firing the recurring lane while NEW drift (an ahead row nothing recorded) still
does. This is a classification, not a repair: the index date keeps over-reporting
the node body's age to retrieval's recency bonus and the staleness scan
(guard-6455) until the body is next edited. The evidence is a same-node, same-day
coincidence and not proof of cause; it is re-derived from the tree on every run, so
a row falls back to `index_ahead` the day its record is gone. NO lane or sweep reads
`index_ahead_rehomed`: a re-homed row is visible only in this output. --apply
reports every ahead row, re-homed or not.
"""
import argparse
import json
import sys
from pathlib import Path

from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import WORLD_DIR
from _fileops import locked_modify_yaml

TREE_PATH = str(WORLD_DIR / "knowledge" / "tree" / "_tree.yaml")

# : the front-matter date reader is shared with the add-child
# registration paths (tree.py, tree_write.py), so this audit reads a node's date
# exactly as the writer that registers the node does.
from _tree_fm_date import fm_last_updated as _fm_last_updated  # noqa: E402


def _md_path_for(node_file):
    """Resolve a node's virtual `file` (world/knowledge/...) to an abs path."""
    rel = node_file[len("world/"):] if node_file.startswith("world/") else node_file
    return WORLD_DIR / rel


def _classify(nodes, reparent_dates=None):
    """Pure classification over an in-memory nodes dict.

    ISO YYYY-MM-DD strings compare lexicographically == chronologically, so
    `idx > fm` is a valid date comparison after the [:10] normalization.

    An ahead row dated by a recorded re-home goes to `index_ahead_rehomed` (with
    its `rehome_evidence`), not `index_ahead`. `reparent_dates` is {node key:
    {YYYY-MM-DD}} of the tree's REPARENT growth-log rows; None means no re-home is
    on record, so every ahead row stays in `index_ahead`.
    """
    reparent_dates = reparent_dates or {}
    index_ahead, index_ahead_rehomed = [], []
    index_stale, synced, nullfile = [], 0, 0
    errs = {}
    for key, node in nodes.items():
        if not isinstance(node, dict):
            continue
        vf = node.get("file")
        if not vf:
            nullfile += 1
            continue
        idx = node.get("last_updated")
        idx = str(idx)[:10] if idx is not None else None
        fm, err = _fm_last_updated(_md_path_for(vf))
        if err:
            errs[err] = errs.get(err, 0) + 1
            continue
        if idx is None:
            errs["index_no_last_updated"] = errs.get("index_no_last_updated", 0) + 1
            continue
        if idx == fm:
            synced += 1
        elif idx > fm:
            row = {"key": key, "idx": idx, "fm": fm}
            # A re-home is evidenced by a record DATED idx: a REPARENT growth-log
            # row for this node, or an amended_fields.file stamp (a `set file`
            # repoint). A record on any other day explains nothing.
            stamps = node.get("amended_fields")
            stamp = stamps.get("file") if isinstance(stamps, dict) else None
            if idx in reparent_dates.get(key, ()):
                row["rehome_evidence"] = "REPARENT row dated " + idx
            elif stamp and str(stamp)[:10] == idx:
                row["rehome_evidence"] = "amended_fields.file stamped " + str(stamp)
            if "rehome_evidence" in row:
                index_ahead_rehomed.append(row)
            else:
                index_ahead.append(row)
        else:
            index_stale.append({"key": key, "idx": idx, "fm": fm})
    return {
        "total_nodes": len(nodes),
        "null_file": nullfile,
        "synced": synced,
        "index_ahead": index_ahead,
        "index_ahead_rehomed": index_ahead_rehomed,
        "index_stale": index_stale,
        "errors": errs,
    }


def cmd_audit(exit_on_ahead, full=False):
    data = yaml.safe_load(Path(TREE_PATH).read_text(encoding="utf-8")) or {}
    nodes = data.get("nodes") or {}
    # {node key: {date}} of the REPARENT rows tree.py cmd_reparent and the daemon
    # reparent op append to `tree_growth_log` (): the framework's own
    # record that a node's index entry was re-homed that day ().
    reparent_dates = {}
    for row in data.get("tree_growth_log") or []:
        if (isinstance(row, dict) and row.get("op") == "REPARENT"
                and row.get("node") and row.get("date")):
            reparent_dates.setdefault(str(row["node"]), set()).add(str(row["date"])[:10])
    r = _classify(nodes, reparent_dates)
    ahead_n, stale_n = len(r["index_ahead"]), len(r["index_stale"])
    rehomed_n = len(r["index_ahead_rehomed"])
    summary = {
        "mode": "audit",
        "tree_path": TREE_PATH,
        "total_nodes": r["total_nodes"],
        "null_file": r["null_file"],
        "synced": r["synced"],
        "desynced": ahead_n + stale_n,
        "index_ahead": ahead_n,
        "index_ahead_rehomed": rehomed_n,
        "index_stale": stale_n,
        "errors": r["errors"],
        "sample_index_ahead": sorted(r["index_ahead"], key=lambda x: x["fm"])[:8],
        "sample_index_ahead_rehomed": sorted(r["index_ahead_rehomed"], key=lambda x: x["fm"])[:8],
        "sample_index_stale": sorted(r["index_stale"], key=lambda x: x["idx"])[:8],
    }
    if full:
        # : emit the COMPLETE lists (not just the capped [:8] samples)
        # so a hypothesis resolution_method can evaluate every entry against the
        # full set. The full sets are already computed by _classify; this only
        # changes what is serialized at output.
        summary["index_ahead_full"] = sorted(r["index_ahead"], key=lambda x: x["fm"])
        summary["index_ahead_rehomed_full"] = sorted(r["index_ahead_rehomed"], key=lambda x: x["fm"])
        summary["index_stale_full"] = sorted(r["index_stale"], key=lambda x: x["idx"])
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    # index_ahead is the dangerous direction (over-reports freshness); a
    # recurring Layer-D goal greps this exit code to file an Investigate. Re-homed
    # rows (index_ahead_rehomed) are explained and do not trip it ().
    if exit_on_ahead and ahead_n > 0:
        return 2
    return 0


def cmd_apply():
    captured = {
        "backfilled": 0,
        "details": [],
        "skipped_errors": {},
        # : index_ahead rows are REPORTED, never written (see the
        # module docstring for the merge-class reason).
        "index_ahead_not_written": [],
    }

    def _backfill(data):
        if not isinstance(data, dict) or "nodes" not in data:
            print("Invalid tree file: missing 'nodes' key", file=sys.stderr)
            sys.exit(1)
        nodes = data["nodes"]
        for key, node in nodes.items():
            if not isinstance(node, dict):
                continue
            vf = node.get("file")
            if not vf:
                continue
            idx = node.get("last_updated")
            idx = str(idx)[:10] if idx is not None else None
            fm, err = _fm_last_updated(_md_path_for(vf))
            if err or fm is None:
                if err:
                    captured["skipped_errors"][err] = \
                        captured["skipped_errors"].get(err, 0) + 1
                continue
            if idx == fm:
                continue
            if idx < fm:
                # index-STALE: node .md fm is the single source of truth
                # (); the write moves the index FORWARD, which is the
                # durable direction (NEWER-wins merge keeps the higher value).
                node["last_updated"] = fm
                captured["backfilled"] += 1
                if len(captured["details"]) < 12:
                    captured["details"].append({"key": key, "from": idx, "to": fm})
            else:
                # index-AHEAD (): the write would move the index
                # BACKWARD, and last_updated is a NEWER-wins merge field
                # (coordination_merge._TREE_NEWER_FIELDS): a peer holding the
                # higher value restores it on the next merge, so the write
                # cannot survive (rb-7277, guard-3209) -- and on a stale
                # read-through mirror it can persist and CORRUPT a correct
                # index (bravo, 2026-09-30). Fail visibly, not silently:
                # report the row, change nothing.
                entry = {"key": key, "idx": idx, "fm": fm}
                captured["index_ahead_not_written"].append(entry)
                if len(captured["index_ahead_not_written"]) <= 8:
                    print(
                        f"index_ahead NOT WRITTEN: {key} (index {idx} > fm {fm}) -- "
                        f"last_updated merges NEWER-wins "
                        f"(coordination_merge._TREE_NEWER_FIELDS), a backward "
                        f"write cannot survive a peer merge (rb-7277, guard-3209) "
                        f"and can persist on a stale mirror "
                        f"(g-115-5509); reconcile the node .md fm instead",
                        file=sys.stderr)
        # Intentionally do NOT touch data["last_updated"] (the tree-file write
        # timestamp): this backfill corrects per-node fields only (scope).
        return data

    # guard-366 / : single locked read-modify-write, no split.
    # : a run with nothing drifted writes nothing (no new index version).
    # A run whose ONLY drift is index_ahead now changes nothing either, so it
    # writes nothing (skip_if_unchanged) -- the loud stderr lines above are
    # the record.
    locked_modify_yaml(TREE_PATH, _backfill, skip_if_unchanged=True)
    print(json.dumps({
        "mode": "apply",
        "tree_path": TREE_PATH,
        "backfilled": captured["backfilled"],
        "skipped_errors": captured["skipped_errors"],
        "sample": captured["details"],
        # Full, not capped: the caller (recurring sweep) must see EVERY row it
        # must reconcile separately, not a sample.
        "index_ahead_not_written": captured["index_ahead_not_written"],
    }, indent=2, ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="Tree _tree.yaml last_updated index/front-matter drift "
                    "check (read-only) + backfill (--apply).")
    ap.add_argument("--apply", action="store_true",
                    help="Backfill index last_updated from node .md fm "
                         "(atomic, locked). Default is read-only audit.")
    ap.add_argument("--exit-on-ahead", action="store_true",
                    help="(audit mode) exit 2 when index_ahead > 0 (rows no recorded "
                         "re-home explains; index_ahead_rehomed does not count), for "
                         "recurring-goal drift detection.")
    ap.add_argument("--full", action="store_true",
                    help="(audit mode) emit the COMPLETE index_ahead[]/"
                         "index_stale[] lists (every {key, idx, fm}), plus "
                         "index_ahead_rehomed_full[], not just the capped samples "
                         "-- to evaluate a hypothesis against the full set "
                         "(g-115-1820).")
    args = ap.parse_args()
    if args.apply:
        sys.exit(cmd_apply())
    sys.exit(cmd_audit(args.exit_on_ahead, args.full))


if __name__ == "__main__":
    main()
