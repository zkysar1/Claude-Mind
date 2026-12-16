#!/usr/bin/env python3
"""The HOLD route of the carrier drain: land a worker carrier tip with the agent-queue
ledgers held at HEAD (g-306-506, unit (b)).

A worker Body's carrier ref carries its own copy of every agent-queue ledger
(`agents/<agent>/aspirations.jsonl`: one JSONL line per aspiration, every goal of that
aspiration inside it). The copy is a snapshot from the day the Body forked, so a CLEAN
merge of the ref can apply a stale rewrite of live queue state with no conflict, and the
by-record ledger audit can still read CLEARS (g-306-284 occurrence 365: a tip's merge
result swapped two goal ids in the reducer's queue). The hand protocol lands such a tip by
a route that keeps every queue ledger at HEAD's blob. This module is that route:

  1. merge-tree the tip onto HEAD (refused on a conflict, a bad ref or a dirty index)
  2. take the merge result tree and put every held path back at HEAD's blob
  3. commit that tree with parents HEAD and the tip (so the tip is reachable and
     `--retire` works later) and fast-forward HEAD onto it
  4. assert what landed: the parents, the tip's ancestry, each held path equal to its
     pre-merge blob, and no other path different from a plain merge

The held set is every `agents/*/aspirations.jsonl` tracked at HEAD, plus any path named
with --hold-path (tracked at HEAD as a file). A held path whose merge-result blob differs
from HEAD's is compared by RECORD: aspirations by id, and inside each aspiration its goals
by (id, alloc_nonce), so an id reused for a different goal is named as such instead of
reading as a change. The comparison is a report of what the merge would have done and was
held back; it never decides, and an unreadable ledger is still held.

Everything before the fast-forward writes only unreferenced objects (trees, one commit);
the fast-forward is the one move, and git refuses it when it would overwrite an
uncommitted change. A held path is never touched in the working tree, so a dirty queue
ledger does not block the merge the way it blocks a plain `--merge`.

The per-path report is printed BEFORE the commit (run_hold hands each line to `emit` as
soon as the report is built, so a human reading the terminal sees what is about to be
held back while HEAD has not moved yet), and it is printed on a refusal too.

--wanted P (repeatable) names the files the landing may change (exact paths, not
directories). With it, the tree that would be committed is compared with HEAD, and any
path that differs and is not wanted refuses the landing (`outside-wanted`) with nothing
changed. Without it nothing is restricted, as before. A path both held and wanted is
refused (`wanted-is-held`): the pin would win, and the operator would believe the tip's
copy had landed. A wanted path the landing leaves unchanged is reported, not refused; the
check that matters is the other direction, so a mistyped wanted path can never let a
change through.
Rationale (WHY plumbing, why queue ledgers, what is not handled): core/config/rationale/worker-ref-drain-hold-route.md

CLI (used by worker-ref-consume.sh --merge <ref> --hold):
    hold --repo R --ref REF [--audited-tip SHA] [--hold-path P]... [--wanted P]... [--dry-run] [--json]
Exit: 0 landed, already merged, or dry-run done | 3 REFUSED, nothing changed |
4 landed but an assertion failed (HEAD moved: read the message) | 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from worker_ref_drain import OID_RE, git, parse_merge_tree_z, rev_commit  # noqa: E402

# The agent-queue ledgers: one aspirations line carries every goal of the aspiration.
QUEUE_RE = re.compile(r"^agents/[^/]+/aspirations\.jsonl$")
SHA_RE = re.compile(r"^[0-9a-f]{12,64}$")
LIST_CAP = 8
RC_LANDED, RC_REFUSED, RC_ASSERT = 0, 3, 4


def _canon(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _git_in(repo, args, data, env=None):
    p = subprocess.run(["git", "-C", repo, *args], input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=env)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


# ---------------------------------------------------------------- the by-record report

def parse_rows(raw):
    """JSONL bytes -> list of values. A line that does not parse raises ValueError naming it."""
    rows = []
    for n, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line.decode("utf-8")))
        except (UnicodeDecodeError, ValueError) as e:
            raise ValueError("line %d does not parse (%s)" % (n, e))
    return rows


def _by_id(items):
    """{id: item}, or None when an item has no string id or an id repeats: unkeyable."""
    out = {}
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str) or it["id"] in out:
            return None
        out[it["id"]] = it
    return out


def _field_diff(h, m):
    return sorted(k for k in (set(h) | set(m)) if _canon(h.get(k)) != _canon(m.get(k)))


def diff_goals(hg, mg):
    """Goals of one aspiration, head vs merged. A goal is (id, alloc_nonce): the same id
    with another nonce is a DIFFERENT goal that reused the id, never a change. None when
    a side cannot be keyed by id."""
    hmap, mmap = _by_id(hg), _by_id(mg)
    if hmap is None or mmap is None:
        return None
    reuse, changed = [], []
    for gid in sorted(set(hmap) & set(mmap)):
        h, m = hmap[gid], mmap[gid]
        if h.get("alloc_nonce") != m.get("alloc_nonce"):
            reuse.append({"id": gid, "head_nonce": h.get("alloc_nonce"), "merged_nonce": m.get("alloc_nonce")})
        elif _canon(h) != _canon(m):
            changed.append({"id": gid, "fields": _field_diff(h, m)})
    added, dropped = sorted(set(mmap) - set(hmap)), sorted(set(hmap) - set(mmap))
    order_only = not (added or dropped or reuse or changed) and [g["id"] for g in hg] != [g["id"] for g in mg]
    return {"added": added, "dropped": dropped, "reuse": reuse, "changed": changed, "order_only": order_only}


def diff_record(h, m):
    """One aspiration record, head vs merged: its differing fields, and its goals by key."""
    fields = [k for k in _field_diff(h, m) if k != "goals"]
    goals = None
    if _canon(h.get("goals")) != _canon(m.get("goals")):
        if isinstance(h.get("goals"), list) and isinstance(m.get("goals"), list):
            goals = diff_goals(h["goals"], m["goals"])
        if goals is None:
            fields = sorted(fields + ["goals"])
    return {"fields": fields, "goals": goals}


def _order_only(d):
    return not d["fields"] and d["goals"] is not None and d["goals"]["order_only"]


def compare_ledgers(head_raw, merged_raw):
    """HEAD's ledger blob against the merge result's, by record. status is one of
    equal | order-only | differs | unreadable. Rows with no unique string id fall back to
    a multiset of canonical lines (keyed False): the report then counts lines only."""
    try:
        hrows, mrows = parse_rows(head_raw), parse_rows(merged_raw)
    except ValueError as e:
        return {"status": "unreadable", "reason": str(e)}
    res = {"status": "equal", "keyed": True, "head_records": len(hrows), "merged_records": len(mrows),
           "added": [], "dropped": [], "changed": []}
    hmap, mmap = _by_id(hrows), _by_id(mrows)
    if hmap is None or mmap is None:
        hc, mc = Counter(_canon(r) for r in hrows), Counter(_canon(r) for r in mrows)
        res.update(keyed=False, lines_added=sum((mc - hc).values()), lines_dropped=sum((hc - mc).values()))
        if res["lines_added"] or res["lines_dropped"]:
            res["status"] = "differs"
        elif [_canon(r) for r in hrows] != [_canon(r) for r in mrows]:
            res["status"] = "order-only"
        return res
    res["added"], res["dropped"] = sorted(set(mmap) - set(hmap)), sorted(set(hmap) - set(mmap))
    for rid in sorted(set(hmap) & set(mmap)):
        if _canon(hmap[rid]) != _canon(mmap[rid]):
            d = diff_record(hmap[rid], mmap[rid])
            d["id"] = rid
            res["changed"].append(d)
    if res["added"] or res["dropped"] or any(not _order_only(d) for d in res["changed"]):
        res["status"] = "differs"
    elif res["changed"] or [r["id"] for r in hrows] != [r["id"] for r in mrows]:
        res["status"] = "order-only"
    return res


def _cap(items):
    shown = ", ".join(items[:LIST_CAP])
    return shown + (" (+%d more)" % (len(items) - LIST_CAP) if len(items) > LIST_CAP else "")


def render_report(res):
    """One line saying what the held path's merge result would have done to the ledger."""
    st = res["status"]
    if st == "unreadable":
        return "UNREADABLE (%s): held without a per-record report" % res["reason"]
    if st == "equal":
        return "no record differs (the blobs differ in bytes only)"
    if st == "order-only":
        return "order only: every record and goal is equal, their sequence differs"
    if not res["keyed"]:
        return "rows carry no unique id, so no per-record report: lines +%d -%d" % (
            res["lines_added"], res["lines_dropped"])
    bits = ["records +%d -%d ~%d" % (len(res["added"]), len(res["dropped"]), len(res["changed"]))]
    gadd = gdrop = gchg = 0
    reuse, fields = [], []
    for d in res["changed"]:
        g = d["goals"]
        if g is not None:
            gadd, gdrop, gchg = gadd + len(g["added"]), gdrop + len(g["dropped"]), gchg + len(g["changed"])
            reuse += ["%s (nonce %s -> %s)" % (r["id"], r["head_nonce"], r["merged_nonce"]) for r in g["reuse"]]
        if d["fields"]:
            fields.append("%s: %s" % (d["id"], ",".join(d["fields"])))
    bits.append("goals +%d -%d ~%d" % (gadd, gdrop, gchg))
    if reuse:
        bits.append("ID REUSED for a different goal: " + _cap(reuse))
    if fields:
        bits.append("record fields " + _cap(fields))
    if res["added"]:
        bits.append("records added " + _cap(res["added"]))
    if res["dropped"]:
        bits.append("records dropped " + _cap(res["dropped"]))
    return "; ".join(bits)


# ---------------------------------------------------------------- the route

def clean_path(p):
    """A repo-relative POSIX path, or None (empty, absolute, or leaving the repo)."""
    if not p:
        return None
    q = posixpath.normpath(p.replace("\\", "/"))
    return None if q.startswith("/") or q == "." or q.split("/")[0] == ".." else q


def ls_tree(repo, commit, *specs, recursive=False):
    """{path: (mode, type, oid)} for `commit`, or (None, why): unreadable is not empty."""
    args = ["ls-tree", "-z"] + (["-r"] if recursive else []) + [commit, "--", *specs]
    rc, out, err = git(repo, *args)
    if rc != 0:
        return None, err or "git ls-tree rc=%d" % rc
    rows = {}
    for rec in out.split(b"\0"):
        if not rec:
            continue
        meta, _, path = rec.partition(b"\t")
        parts = meta.split(b" ")
        if len(parts) != 3:
            return None, "unparsable ls-tree record %r" % rec[:60]
        rows[path.decode("utf-8", "replace")] = tuple(x.decode("ascii", "replace") for x in parts)
    return rows, ""


def _refuse(code, text, **extra):
    res = {"verdict": "REFUSED", "code": code, "text": text, "held": [], "failures": []}
    res.update(extra)
    return res


def _is_ancestor(repo, a, b):
    rc, _, _ = git(repo, "merge-base", "--is-ancestor", a, b)
    return True if rc == 0 else False if rc == 1 else None


def _blob(repo, oid):
    rc, out, _ = git(repo, "cat-file", "blob", oid)
    return out if rc == 0 else None


def held_set(repo, pre, extra_paths):
    """-> ({path: (mode, oid)}, "") or (None, why): the queue ledgers tracked at `pre`, plus
    each extra path (a regular file tracked at `pre`). An extra path that is not one is
    a refusal, never a silent skip: a typo'd path would otherwise hold nothing and say so."""
    rows, why = ls_tree(repo, pre, "agents", recursive=True)
    if rows is None:
        return None, why
    held = {p: (v[0], v[2]) for p, v in rows.items() if QUEUE_RE.match(p)}
    for raw in extra_paths:
        p = clean_path(raw)
        if p is None:
            return None, "--hold-path %r is not a path inside the repository" % raw
        got, why = ls_tree(repo, pre, p)
        if got is None:
            return None, why
        ent = got.get(p)
        if not ent or ent[0] not in ("100644", "100755"):
            return None, "--hold-path %s is not a regular file tracked at HEAD, so there is no HEAD blob to hold it at" % p
        held[p] = (ent[0], ent[2])
    return held, ""


def build_held_tree(repo, merged_tree, entries):
    """The merge result tree with each (path, mode, oid) of `entries` set -> (tree, "") or
    (None, why). A throw-away index file, so neither the real index nor the work tree moves."""
    tmp = tempfile.mkdtemp(prefix="drain-hold-")
    try:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        rc, _, err = git(repo, "read-tree", merged_tree, env=env)
        if rc != 0:
            return None, "read-tree: " + (err or "rc=%d" % rc)
        data = b"".join(("%s %s\t%s" % (m, o, p)).encode("utf-8") + b"\0" for p, m, o in entries)
        rc, _, err = _git_in(repo, ["update-index", "-z", "--index-info"], data, env=env)
        if rc != 0:
            return None, "update-index: " + (err or "rc=%d" % rc)
        rc, out, err = git(repo, "write-tree", env=env)
        tree = out.decode("ascii", "replace").strip()
        if rc != 0 or not OID_RE.match(tree):
            return None, "write-tree: " + (err or "rc=%d" % rc)
        return tree, ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def changed_paths(repo, a, b):
    rc, out, err = git(repo, "diff", "--name-only", "-z", "--no-renames", a, b)
    if rc != 0:
        return None, err or "git diff rc=%d" % rc
    return sorted(x.decode("utf-8", "replace") for x in out.split(b"\0") if x), ""


def check_landed(repo, pre, tip, commit, held_tree, merged_tree, held_paths):
    """Read-only assertions on what is at HEAD now -> list of failures (empty = all hold)."""
    bad = []
    head = rev_commit(repo, "HEAD")
    if head != commit:
        bad.append("HEAD is %s, not the commit this run made (%s)" % ((head or "unresolved")[:12], commit[:12]))
    rc1, p1, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^1")
    rc2, p2, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^2")
    rc3, _, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^3")
    if rc1 != 0 or p1.decode().strip() != pre:
        bad.append("first parent of HEAD is not the pre-merge HEAD %s" % pre[:12])
    if rc2 != 0 or p2.decode().strip() != tip:
        bad.append("second parent of HEAD is not the tip %s" % tip[:12])
    if rc3 == 0:
        bad.append("HEAD has more than two parents")
    if _is_ancestor(repo, tip, "HEAD") is not True:
        bad.append("the tip %s is not an ancestor of HEAD" % tip[:12])
    for p in held_paths:
        rc_a, o_a, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD:" + p)
        rc_b, o_b, _ = git(repo, "rev-parse", "--verify", "-q", pre + ":" + p)
        if rc_a != 0 or rc_b != 0 or o_a != o_b:
            bad.append("held path %s is not at its pre-merge blob" % p)
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^{tree}")
    if rc != 0 or out.decode().strip() != held_tree:
        bad.append("HEAD's tree is not the held tree %s" % held_tree[:12])
    extra, why = changed_paths(repo, merged_tree, "HEAD")
    if extra is None:
        bad.append("could not compare HEAD with the plain merge result (%s)" % why)
    else:
        outside = [p for p in extra if p not in held_paths]
        if outside:
            bad.append("%d path(s) outside the held set differ from a plain merge: %s" % (len(outside), _cap(outside)))
    return bad


def held_lines(held):
    return ["  held %s: %s" % (r["path"], r["report"]) for r in held]


def wanted_lines(rows):
    out = []
    for r in rows:
        if not r["changed"]:
            what = "unchanged: the landing leaves HEAD's copy as it is"
        elif r["matches_tip"]:
            what = "the result is the tip's copy, byte for byte"
        else:
            what = "the result BLENDS the tip's edits with HEAD's own: it is not the tip's copy"
        out.append("  wanted %s: %s" % (r["path"], what))
    return out


def wanted_rows(repo, tip, held_tree, wanted, moved):
    """-> (rows, "") or (None, why): for each wanted path, whether the landing changes it and,
    when it does, whether the result is the tip's copy (same mode and blob) or a blend."""
    changed = sorted(p for p in wanted if p in moved)
    ours, theirs = {}, {}
    if changed:
        ours, why = ls_tree(repo, held_tree, *changed)
        if ours is None:
            return None, why
        theirs, why = ls_tree(repo, tip, *changed)
        if theirs is None:
            return None, why
    rows = []
    for p in sorted(wanted):
        if p not in moved:
            rows.append({"path": p, "changed": False, "matches_tip": None})
            continue
        o, t = ours.get(p), theirs.get(p)
        same = (o is None and t is None) or (o is not None and t is not None and o[0] == t[0] and o[2] == t[2])
        rows.append({"path": p, "changed": True, "matches_tip": same})
    return rows, ""


def run_hold(repo, ref, audited_tip=None, extra_paths=(), dry_run=False, wanted=None, emit=None,
             allow_loses_records=False):
    """Land `ref` with its queue ledgers held, or say why not. Never raises on a git
    failure: it lands in a REFUSED result with nothing changed. `wanted` (None = no
    restriction) is the set of files the landing may change; `emit(line)` is called with the
    per-path report lines before any commit is made. `allow_loses_records` goes on when the
    caller has read the count and decided the carrier's added rows may stay off (the
    2026-12-14 landing route, g-378-18698 outcome 1)."""
    tip = rev_commit(repo, ref)
    if tip is None:
        return _refuse("ref-unresolved", "%s does not resolve to a commit in this repository" % ref)
    if audited_tip:
        want = audited_tip.lower()
        if not SHA_RE.match(want):
            return _refuse("audited-tip-invalid", "--tip must be at least 12 hex characters: the tip you audited")
        if not tip.startswith(want):
            return _refuse("tip-moved", "%s is at %s, not the audited %s: the ref moved since you audited it. "
                           "Re-run --check, audit THIS tip, then merge it" % (ref, tip[:12], want[:12]), tip=tip)
    pre = rev_commit(repo, "HEAD")
    if pre is None:
        return _refuse("head-unresolved", "HEAD does not resolve in this repository", tip=tip)
    rc, out, err = git(repo, "diff", "--cached", "--name-only", "-z")
    if rc != 0:
        return _refuse("index-unreadable", "could not read the index (%s)" % (err or "rc=%d" % rc), pre=pre, tip=tip)
    staged = [x.decode("utf-8", "replace") for x in out.split(b"\0") if x]
    if staged:
        return _refuse("index-not-empty", "%d path(s) are staged: %s. A staged file blocks the merge even when neither "
                       "side has it (guard-6171). Unstage with `git reset -- <path>` (index only, the file stays on "
                       "disk); never checkout or stash it" % (len(staged), _cap(staged)), pre=pre, tip=tip)
    anc = _is_ancestor(repo, tip, pre)
    if anc is None:
        return _refuse("ancestry-unreadable", "could not tell whether %s is already in HEAD" % tip[:12], pre=pre, tip=tip)
    if anc:
        return {"verdict": "ALREADY MERGED", "pre": pre, "tip": tip, "head": pre, "held": [], "failures": [],
                "text": "the tip %s is already an ancestor of HEAD: nothing to merge" % tip[:12]}
    rc, out, err = git(repo, "merge-tree", "--write-tree", "--name-only", "-z", pre, tip)
    status, merged, conflicts = parse_merge_tree_z(rc, out)
    if status == "conflict":
        return _refuse("merge-conflict", "the merge conflicts in %d path(s): %s. The hold route does not resolve "
                       "conflicts, even in a held path: resolve by hand with a plain --merge" % (
                           len(conflicts), _cap(conflicts) or "(none named)"), pre=pre, tip=tip)
    if status != "clean":
        return _refuse("merge-tree-error", "merge-tree gave no tree (%s)" % (err or "rc=%d" % rc), pre=pre, tip=tip)
    held, why = held_set(repo, pre, extra_paths)
    if held is None:
        return _refuse("held-set-unreadable", why, pre=pre, tip=tip)
    wanted_set = None
    if wanted is not None:
        wanted_set = set()
        for raw in wanted:
            p = clean_path(raw)
            if p is None:
                return _refuse("wanted-invalid", "--wanted %r is not a path inside the repository" % raw, pre=pre, tip=tip)
            wanted_set.add(p)
        both = sorted(wanted_set & set(held))
        if both:
            return _refuse("wanted-is-held", "%s is held at HEAD's blob (a queue ledger or a --hold-path), so the tip's "
                           "copy cannot land and the path cannot be a wanted change: drop it from --wanted" % _cap(both),
                           pre=pre, tip=tip)
    merged_rows, why = ls_tree(repo, merged, *sorted(held)) if held else ({}, "")
    if merged_rows is None:
        return _refuse("merge-tree-unreadable", why, pre=pre, tip=tip)
    entries, report = [], []
    for p in sorted(held):
        mode, oid = held[p]
        got = merged_rows.get(p)
        row = {"path": p, "head_blob": oid, "merged_blob": got[2] if got else None, "loses_records": 0}
        if got and got[2] == oid and got[0] == mode:
            row.update(differs=False, report="the merge result already equals HEAD's blob: nothing held back")
        else:
            row["differs"] = True
            entries.append((p, mode, oid))
            if got is None:
                row["report"] = "the merge result DELETES this path: held at HEAD's blob"
            elif got[2] == oid:
                row["report"] = "the merge result changes only the file mode (%s -> %s): held at HEAD's mode" % (mode, got[0])
            else:
                head_raw, merged_raw = _blob(repo, oid), _blob(repo, got[2])
                if head_raw is None or merged_raw is None:
                    row["report"] = "UNREADABLE (a blob could not be read): held without a per-record report"
                    # A ledger that cannot be parsed cannot be COUNTED either: the loss is
                    # unknown, not zero (). None, never 0.
                    row["loses_records"] = None
                else:
                    cmp_ = compare_ledgers(head_raw, merged_raw)
                    row["compare"] = cmp_
                    row["report"] = render_report(cmp_)
                    # The records the merge result holds and HEAD's blob does not are the
                    # carrier's rows: holding this path at HEAD's blob leaves them off main
                    # ( outcome 1 — the 2026-12-14 landing left 103 rows out
                    # with no count and no warning).
                    row["loses_records"] = (len(cmp_["added"]) if cmp_.get("keyed")
                                            else cmp_.get("lines_added", 0))
        report.append(row)
    if emit:
        for line in held_lines(report):
            emit(line)
    seen = bool(emit)
    # REFUSE above a counted loss unless told to go on ( outcome 1): the hold
    # route exists to keep a stale snapshot OUT, but a carrier that APPENDED rows has work
    # on the held side too, and the 2026-12-14 incident showed the silent exclusion is the
    # defect. The count is the union's size on the carrier side: land it with a plain
    # --merge (the declared merge driver computes the union) or pass --allow-loses-records.
    # A known-zero count is NOT a loss (a stale rewrite that adds no record lands), and an
    # unreadable blob is not counted either — it cannot be shown to leave a row out, so it
    # is held and reported UNREADABLE, never refused on an unknown count. None is "unknown",
    # which is not a proven positive loss: skip it, the same as 0.
    lost = [(r["path"], r["loses_records"]) for r in report
            if r.get("differs") and (r.get("loses_records") or 0) > 0]
    if lost and not allow_loses_records:
        total = sum(n for _, n in lost)
        names = ", ".join("%s (%d row(s))" % (p, n) for p, n in lost)
        return _refuse("held-path-loses-records",
                       "the hold route would leave %d carrier record(s) off main in %d held ledger(s): %s. "
                       "Holding a path at HEAD's blob excludes every record the merge result added — the "
                       "carrier's appended rows. Land the union with a plain --merge (the declared merge "
                       "driver computes it), or re-run with --allow-loses-records to hold anyway."
                       % (total, len(lost), names),
                       pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen,
                       lost_records=[{"path": p, "count": n} for p, n in lost])
    held_tree, why = build_held_tree(repo, merged, entries)
    if held_tree is None:
        return _refuse("held-tree-failed", why, pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen)
    moved, why = changed_paths(repo, merged, held_tree)
    held_names = {e[0] for e in entries}
    if moved is None or [p for p in moved if p not in held_names]:
        return _refuse("held-tree-wrong", "the held tree differs from the plain merge result outside the held set "
                       "(%s): nothing was committed" % (why or _cap([p for p in moved if p not in held_names])),
                       pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen)
    rows = []
    if wanted_set is not None:
        from_head, why = changed_paths(repo, pre, held_tree)
        if from_head is None:
            return _refuse("wanted-unverifiable", "could not compare the tree to commit with HEAD (%s): nothing was "
                           "committed" % why, pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen)
        outside = [p for p in from_head if p not in wanted_set]
        if outside:
            return _refuse("outside-wanted", "the landing would change %d path(s) that are not in --wanted: %s. Add the "
                           "ones that belong, or leave the tip unmerged" % (len(outside), _cap(outside)),
                           pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen)
        rows, why = wanted_rows(repo, tip, held_tree, wanted_set, set(from_head))
        if rows is None:
            return _refuse("wanted-unverifiable", "could not read the wanted paths (%s): nothing was committed" % why,
                           pre=pre, tip=tip, merged_tree=merged, held=report, emitted=seen)
        if emit:
            for line in wanted_lines(rows):
                emit(line)
    base = {"pre": pre, "tip": tip, "merged_tree": merged, "held_tree": held_tree, "held": report, "failures": [],
            "wanted": rows, "emitted": seen}
    if dry_run:
        return dict(base, verdict="WOULD LAND", head=pre,
                    text="dry run: the tree is built, no commit was made and HEAD did not move")
    rc, out, _ = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out.decode("utf-8", "replace").strip() if rc == 0 else "HEAD"
    names = ", ".join(sorted(held_names)) or "none differed from the merge result"
    msg = ("Merge worker carrier ref %s (tip %s) into %s\n\nAgent-queue ledgers held at HEAD: %s\n\n"
           "A carrier's copy of a queue ledger is a snapshot from the day its Body forked: merging it can apply a "
           "stale rewrite of live queue state with no conflict (guard-6539, rb-12157). Landed by "
           "worker-ref-consume.sh --merge --hold (g-306-506 unit b).\n" % (ref, tip[:12], branch, names))
    rc, out, err = git(repo, "commit-tree", held_tree, "-p", pre, "-p", tip, "-m", msg)
    commit = out.decode("ascii", "replace").strip()
    if rc != 0 or not OID_RE.match(commit):
        return _refuse("commit-tree-failed", "commit-tree gave no commit (%s)" % (err or "rc=%d" % rc), **base)
    rc, out, err = git(repo, "merge", "--ff-only", commit)
    if rc != 0:
        tail = " | ".join((out.decode("utf-8", "replace") + "\n" + err).strip().splitlines()[-3:])
        return _refuse("ff-refused", "git refused the fast-forward, so nothing moved (%s). Usually an uncommitted "
                       "change would be overwritten: commit your OWN churn with explicit pathspecs, never discard it, "
                       "and re-run in the SAME shell call" % tail, **base)
    failures = check_landed(repo, pre, tip, commit, held_tree, merged, sorted(held_names))
    head = rev_commit(repo, "HEAD") or commit
    return dict(base, verdict="ASSERT FAILED" if failures else "LANDED", commit=commit, head=head,
                failures=failures, text="")


def render(res):
    out = []
    if not res.get("emitted"):
        out += held_lines(res.get("held", [])) + wanted_lines(res.get("wanted", []))
    if res["verdict"] == "REFUSED":
        out.append("drain hold REFUSED (%s): %s. Nothing was changed." % (res["code"], res["text"]))
    elif res["verdict"] == "ALREADY MERGED":
        out.append("drain hold: ALREADY MERGED | %s" % res["text"])
    elif res["verdict"] == "WOULD LAND":
        out.append("drain hold: WOULD LAND tip %s on HEAD %s | held %d of %d queue/hold path(s) | %s" % (
            res["tip"][:12], res["pre"][:12], sum(1 for r in res["held"] if r["differs"]), len(res["held"]), res["text"]))
    else:
        for f in res["failures"]:
            out.append("  ASSERTION FAILED: " + f)
        out.append("drain hold: %s | tip %s | HEAD %s -> %s | held %d of %d queue/hold path(s)%s" % (
            res["verdict"], res["tip"][:12], res["pre"][:12], res["head"][:12],
            sum(1 for r in res["held"] if r["differs"]), len(res["held"]),
            " | HEAD MOVED but an assertion failed: read the lines above before pushing" if res["failures"] else ""))
    return out


def exit_code(res):
    return {"REFUSED": RC_REFUSED, "ASSERT FAILED": RC_ASSERT}.get(res["verdict"], RC_LANDED)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("hold")
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--audited-tip")
    p.add_argument("--hold-path", action="append", default=[])
    p.add_argument("--wanted", action="append", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-loses-records", action="store_true",
                   help="land even when a held ledger's merge result holds carrier records the hold "
                        "would leave off main (the count is still reported; g-378-18698 outcome 1)")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = run_hold(args.repo, args.ref, audited_tip=args.audited_tip, extra_paths=args.hold_path,
                   dry_run=args.dry_run, wanted=args.wanted,
                   allow_loses_records=args.allow_loses_records,
                   emit=None if args.json else lambda line: print(line, flush=True))
    print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render(res)))
    return exit_code(res)


if __name__ == "__main__":
    sys.exit(main())
