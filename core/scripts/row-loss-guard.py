#!/usr/bin/env python3
"""The MERGE-side row-loss guard ( outcome 2).

A hold-route landing can keep main's blob for an append-only agent ledger and leave the
carrier's appended rows off main (measured 2026-12-14: landing eebcfbe4c3 left 103 rows
in 6 ledgers out, no count, no warning). At the source box's NEXT merge of main, those
rows are in local and in the last common origin head but absent from the merged result —
the virtual base of the two merge bases contains them, so their absence reads as a
deletion and git reports 0 conflicts. This guard counts exactly that shape BEFORE the
merge commit lands, and refuses above zero.

Count, per append-only agent ledger path: rows that are
  - in local (HEAD's blob), AND
  - absent from the merged result tree (the merge-tree output), AND
  - absent from the last common origin head (merge-base of HEAD and upstream).
A count above zero stops the merge with the files and counts named.

Scope is the append-only agent ledgers under agents/ that .gitattributes routes through a
merge driver (merge=union or merge=ayoai-ledger). A path with no merge driver is not
append-only in the sense the incident is about, so it is not counted.

Usage:
  row-loss-guard.py --repo R --head H --merged-tree T --base B [--json]
Exit: 0 = no counted loss; 3 = a counted loss (paths and counts on stdout); 4 = unreadable.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from worker_ref_drain_hold import _blob, parse_rows, _canon  # noqa: E402

# The append-only agent ledgers .gitattributes routes through a merge driver.
# merge=union: skill-invocations, skill-reloads, health/*.jsonl. merge=ayoai-ledger: the RMW ledgers
# that are append-only in the incident's sense (experience, changelog, journal,
# aspirations, and their archives/meta). A path outside this set is not counted.
APPEND_ONLY_RE = re.compile(
    r"^agents/[^/]+/(?:aspirations\.jsonl|aspirations-meta\.json|experience\.jsonl"
    r"|experience-archive\.jsonl|experience-meta\.json|changelog\.jsonl|journal\.jsonl"
    r"|skill-invocations\.jsonl|skill-reloads\.jsonl|health/[^/]+\.jsonl)$")


def _git(repo, *args):
    import subprocess
    p = subprocess.run(["git", "-C", repo, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


def _rows_by_canon(repo, rev_oid):
    """{canonical_line: count} for a blob, or None when the blob cannot be read/parsed."""
    raw = _blob(repo, rev_oid)
    if raw is None:
        return None
    try:
        rows = parse_rows(raw)
    except ValueError:
        return None
    out = {}
    for r in rows:
        c = _canon(r)
        out[c] = out.get(c, 0) + 1
    return out


def _ids_by_row(repo, rev_oid):
    """The set of record `id` values in a blob, or None when unreadable. A merge driver
    that unions two sides REWRITES a record (the collision merge re-expresses both goals
    under one row and re-ids the displaced one), so the rewritten row is absent from the
    merged result as a canonical line even though nothing was lost. The record's `id` is
    the identity that survives the rewrite: an id present in the merged result means the
    row was rewritten, not dropped."""
    raw = _blob(repo, rev_oid)
    if raw is None:
        return None
    try:
        rows = parse_rows(raw)
    except ValueError:
        return None
    return {r.get("id") for r in rows if isinstance(r, dict) and r.get("id") is not None}


def _ls_tree(repo, rev, path):
    """(mode, oid) for `path` at `rev`, or None when absent/unreadable."""
    rc, out, _ = _git(repo, "ls-tree", rev, "--", path)
    if rc != 0 or not out.strip():
        return None
    rec = out.split(b"\n")[0]
    parts = rec.split(b"\t")
    if len(parts) != 2:
        return None
    meta = parts[0].split(b" ")
    if len(meta) != 3:
        return None
    return meta[2].decode("ascii", "replace")


def _tree_blobs(out):
    """(path, oid) for each entry of an `ls-tree -r -z` listing."""
    for rec in out.split(b"\0"):
        meta, _, path = rec.partition(b"\t")
        parts = meta.split(b" ")
        if len(parts) == 3:
            yield path.decode("utf-8", "replace"), parts[2].decode("ascii", "replace")


def count_row_loss(repo, head, merged_tree, base):
    """-> ([{path, count}], "") or (None, why). Counts rows in local, absent from the
    merged result, absent from the last common origin head, over append-only ledgers."""
    rc, out, err = _git(repo, "ls-tree", "-r", "-z", head, "--", "agents")
    if rc != 0:
        return None, "ls-tree HEAD agents: " + (err or "rc=%d" % rc)
    # The merged result's blobs, listed once. A ledger the merge leaves as HEAD has it can
    # lose no row, so it is never read: reading every ledger took 6,031 git processes and
    # 39.5 s for a merge that changed a handful (1,010 ledgers, measured ).
    rc, merged_out, err = _git(repo, "ls-tree", "-r", "-z", merged_tree, "--", "agents")
    if rc != 0:
        return None, "ls-tree merged agents: " + (err or "rc=%d" % rc)
    merged_blobs = dict(_tree_blobs(merged_out))
    losses = []
    for p, local_oid in _tree_blobs(out):
        if not APPEND_ONLY_RE.match(p):
            continue
        # The merged result's blob for this path (None when the merge deletes it).
        merged_oid = merged_blobs.get(p)
        if merged_oid == local_oid:
            continue
        # The last common origin head's blob (None when the base lacks the path).
        base_oid = _ls_tree(repo, base, p)
        local_rows = _rows_by_canon(repo, local_oid)
        if local_rows is None:
            continue  # unreadable local blob: not counted, same as the hold route
        merged_rows = _rows_by_canon(repo, merged_oid) if merged_oid else {}
        base_rows = _rows_by_canon(repo, base_oid) if base_oid else {}
        # Record ids present in the merged result: a driver that unions two sides REWRITES
        # a record (the collision merge re-expresses both goals under one row and re-ids
        # the displaced one), so the rewritten row is absent from the merged result as a
        # canonical line even though nothing was lost. Its id surviving in the merged
        # result is the proof it was rewritten, not dropped (, measured on the
        #  collision fixture).
        merged_ids = _ids_by_row(repo, merged_oid) if merged_oid else set()
        if merged_ids is None:
            merged_ids = set()
        # Rows in local, absent from merged AND absent from base.
        #
        # The AND is the counting rule ( outcome 2): a row is a loss only when
        # the merge result dropped it AND the last common origin head never had it. A row
        # the base already lacks is NOT this merge's doing — it arrived in local HEAD after
        # the base (or was never merged), and refusing it would wedge every push-race
        # recovery where a partner's ledger rewrite (e.g. a store-regression scan's
        # displacement) legitimately replaces base rows in the merged result. The measured
        # 2026-12-14 incident rows are absent from BOTH, so the AND still catches them.
        n = 0
        for c, cnt in local_rows.items():
            if merged_rows.get(c, 0) >= cnt or base_rows.get(c, 0) >= cnt:
                continue  # present in merged OR base: not a loss
            try:
                rid = json.loads(c).get("id")
            except ValueError:
                rid = None
            if rid is not None and rid in merged_ids:
                continue  # the driver rewrote this record: its id survives in the merge
            n += cnt
        if n > 0:
            losses.append({"path": p, "count": n})
    return losses, ""


def main():
    ap = argparse.ArgumentParser(description="merge-side row-loss guard (g-378-18698)")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--head", required=True, help="local HEAD commit (the side holding the rows)")
    ap.add_argument("--merged-tree", required=True, help="the merge result tree (merge-tree output)")
    ap.add_argument("--base", required=True, help="last common origin head (merge-base with upstream)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    losses, why = count_row_loss(args.repo, args.head, args.merged_tree, args.base)
    if losses is None:
        print("row-loss-guard: unreadable: %s" % why, file=sys.stderr)
        return 4
    total = sum(x["count"] for x in losses)
    if total > 0:
        if args.json:
            print(json.dumps({"losses": losses, "total": total}))
        else:
            print("row-loss-guard: the merge would drop %d row(s) from append-only ledger(s):" % total)
            for x in losses:
                print("  %s: %d row(s)" % (x["path"], x["count"]))
        return 3
    if args.json:
        print(json.dumps({"losses": [], "total": 0}))
    return 0


if __name__ == "__main__":
    sys.exit(main())