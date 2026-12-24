#!/usr/bin/env python3
"""The MERGE-side row-loss guard ( outcome 2; more than one merge base: ).

A hold-route landing can keep main's blob for an append-only agent ledger and leave the
carrier's appended rows off main (measured 2026-12-14: landing eebcfbe4c3 left 103 rows
in 6 ledgers out, no count, no warning). At the source box's NEXT merge of main, those
rows are in local but absent from the merged result: the virtual base of the two merge
bases contains them, so their absence reads as a deletion and git reports 0 conflicts.
This guard counts exactly that shape BEFORE the merge commit lands, and refuses above zero.

Count, per append-only agent ledger path: rows that are
  - in local (HEAD's blob), AND
  - absent from the merged result tree (the merge-tree output), AND
  - not deleted by the side being merged in: in NO merge base, or in only some of them and
    removed by no non-merge commit in head..upstream.
A count above zero stops the merge with the files and counts named.

Why both halves of the last test (g-378-19772): `git merge-base` names one of several bases,
so a count against it refused a row the other side had deleted when another base held it,
and missed the incident when the base it named was the carrier tip (measured on that
checkout's next merge, dba18dd9d7: 103 rows against base 6aa7289b, 0 against the carrier tip
9fec9f924b). "Lost only when no base holds it" would count 0 there, so a row some bases hold
is settled by history: a hold-route landing is a MERGE commit, and no non-merge commit of the
incoming side removed the rows it left out.

Not a loss: a row with a copy left in the merged result (a union folds twins into one), and a
record the merge holds as a newer version (same `id`, or a journal record with every goal and
event this side had).

Limit: a non-merge commit of the incoming side that removes rows counts as a deletion,
whatever removed them (a truncating writer too), as it does when there is one base.

Scope is the append-only agent ledgers under agents/ that .gitattributes routes through a
merge driver (merge=union or merge=ayoai-ledger). A path with no merge driver is not
append-only in the sense the incident is about, so it is not counted.

Usage:
  row-loss-guard.py --repo R --head H --merged-tree T (--upstream U | --base B ...) [--json]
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


def _identity(row):
    """What names a record across its versions: its `id`, or (journal_file, session) for a
    journal record, which has no `id` and is rewritten in place at every close of its session."""
    if row.get("id") is not None:
        return row["id"]
    if row.get("journal_file") and row.get("session") is not None:
        return row["journal_file"], row["session"]
    return None


def _records_by_identity(rows_by_canon):
    """{identity: [records]} of a `_rows_by_canon` result. A merge driver that unions two sides
    REWRITES a record (the collision merge re-expresses both goals under one row and re-ids
    the displaced one), so the rewritten row is absent from the merged result as a
    canonical line even though nothing was lost. Its identity survives the rewrite."""
    out = {}
    for c in rows_by_canon:
        row = json.loads(c)
        who = _identity(row) if isinstance(row, dict) else None
        if who is not None:
            out.setdefault(who, []).append(row)
    return out


def _rewritten(row, merged_records):
    """True when the merged result holds this record in another version. An `id` that survives
    is enough. A journal record must also keep every list entry this one has, because an older
    version left on main by a hold-route landing carries the same name with goals missing."""
    if not isinstance(row, dict):
        return False
    versions = merged_records.get(_identity(row), ())
    if row.get("id") is not None:
        return bool(versions)
    return any(all(e in (v.get(k) or []) for k, val in row.items() if isinstance(val, list)
                   for e in val) for v in versions)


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


def _merge_bases(repo, head, upstream):
    """(bases, "") -- every merge base, none when the histories share nothing -- or (None, why)."""
    rc, out, err = _git(repo, "merge-base", "--all", head, upstream)
    if rc == 1:
        return [], ""
    if rc != 0:
        return None, "merge-base --all: " + (err or "rc=%d" % rc)
    return out.decode("ascii", "replace").split(), ""


def _version_rows(repo, oid, cache):
    """`_rows_by_canon` of a blob, read once per oid. No oid (a path a side does not have),
    or the all-zero id a raw diff prints for one, holds no rows."""
    if not oid or not oid.strip("0"):
        return {}
    if oid not in cache:
        cache[oid] = _rows_by_canon(repo, oid)
    return cache[oid]


def _removed_rows(repo, head, upstream, path, wanted, cache):
    """The rows of `wanted` that a NON-MERGE commit in head..upstream removed from `path`.
    Merge commits are not read: a hold-route landing is one, and it leaves out rows nobody
    deleted (g-378-19772). A version that cannot be read shows nothing."""
    rc, out, _ = _git(repo, "-c", "log.follow=false", "log", "--no-merges", "--full-history",
                      "--no-renames", "--no-textconv", "--no-ext-diff", "--raw", "--numstat",
                      "--no-abbrev", "--format=%x01", "%s..%s" % (head, upstream), "--", path)
    found = set()
    if rc != 0:
        return found
    for commit in out.split(b"\x01"):
        lines = commit.splitlines()
        # A commit that deletes no line removes no row, so its versions are not read: a ledger
        # is megabytes and most commits to it only append (in the incident replay, two
        # changelogs of 8 and 10 MB had 37 and 29 commits and none deleted a line).
        deleted = [x.split(b"\t")[1] for x in lines if not x.startswith(b":") and x.count(b"\t") >= 2]
        if deleted and all(d == b"0" for d in deleted):
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 5 or not parts[0].startswith(b":"):
                continue
            old = _version_rows(repo, parts[2].decode("ascii", "replace"), cache)
            new = _version_rows(repo, parts[3].decode("ascii", "replace"), cache)
            if old is not None and new is not None:
                found.update(c for c in wanted if old.get(c, 0) > new.get(c, 0))
        if found == wanted:
            break
    return found


def count_row_loss(repo, head, merged_tree, bases=None, upstream=None):
    """-> ([{path, count}], "") or (None, why). Counts rows in local, absent from the merged
    result and not deleted by the side merged in, over append-only ledgers. `bases` are the
    merge bases of head and upstream (found from `upstream` when not given); `upstream` also
    supplies the history that can show a deletion."""
    bases = [bases] if isinstance(bases, str) else list(bases or [])
    if not bases:
        if not upstream:
            return None, "no merge base and no upstream to find one from"
        bases, why = _merge_bases(repo, head, upstream)
        if bases is None:
            return None, why
        if not bases:
            return [], ""  # no common history: nothing to compare against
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
    cache = {}
    losses = []
    for p, local_oid in _tree_blobs(out):
        if not APPEND_ONLY_RE.match(p):
            continue
        # The merged result's blob for this path (None when the merge deletes it).
        merged_oid = merged_blobs.get(p)
        if merged_oid == local_oid:
            continue
        local_rows = _version_rows(repo, local_oid, cache)
        if local_rows is None:
            continue  # unreadable local blob: not counted, same as the hold route
        merged_rows = _version_rows(repo, merged_oid, cache)
        if merged_rows is None:
            continue  # unreadable: not counted, like an unreadable local blob
        # Rows with no copy left in the merged result. With none, no base is read.
        missing = [(c, cnt) for c, cnt in local_rows.items() if not merged_rows.get(c)]
        if not missing:
            continue
        # Each merge base's blob for this path (a base that lacks the path holds no rows).
        base_rows = [_version_rows(repo, _ls_tree(repo, b, p), cache) for b in bases]
        if None in base_rows:
            continue
        merged_records = _records_by_identity(merged_rows)
        # A row the merge result dropped is a loss only when the side merged in did not delete
        # it. A row every base holds may be dropped (a store-regression scan's displacement, a
        # rotation): that is the incoming side's deletion, and refusing it would wedge every
        # push-race recovery. `lost` rows are in no base. `disputed` rows are in some bases
        # only, so history decides them ().
        lost, disputed = {}, {}
        for c, cnt in missing:
            held = [min(cnt, b.get(c, 0)) for b in base_rows]
            in_none, in_some = cnt - max(held), max(held) - min(held)
            if in_none + in_some == 0 or _rewritten(json.loads(c), merged_records):
                continue  # every base had them all, or the merge holds a newer version
            if in_none:
                lost[c] = in_none
            if in_some:
                disputed[c] = in_some
        if disputed and upstream:
            for c in _removed_rows(repo, head, upstream, p, set(disputed), cache):
                del disputed[c]
        n = sum(lost.values()) + sum(disputed.values())
        if n > 0:
            losses.append({"path": p, "count": n})
    return losses, ""


def main():
    ap = argparse.ArgumentParser(description="merge-side row-loss guard (g-378-18698)")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--head", required=True, help="local HEAD commit (the side holding the rows)")
    ap.add_argument("--merged-tree", required=True, help="the merge result tree (merge-tree output)")
    ap.add_argument("--upstream", help="the commit being merged in")
    ap.add_argument("--base", action="append",
                    help="a merge base of head and upstream; repeatable (default: every one found for --upstream)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if not args.upstream and not args.base:
        ap.error("give --upstream (or --base)")
    losses, why = count_row_loss(args.repo, args.head, args.merged_tree, args.base, args.upstream)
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