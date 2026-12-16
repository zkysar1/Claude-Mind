#!/usr/bin/env python3
"""PORT named files from a LIVE worker ref onto HEAD without merging the ref (,
the occ294 half of the carrier drain; the sibling of the hold route in worker_ref_drain_hold.py).

A reducer sometimes needs ONE ref's copy of a few files while the ref's Body is still working:
merging the ref imports its whole chain, and `git checkout <ref> -- <path>` replaces HEAD's
whole file (guard-6624). The hand protocol (g-306-284 occurrence 294, rb-12650) was: carry
byte-identical blobs, prove HEAD had gained nothing on them, and prove by SIMULATION that the
carry strands none of the ref's other commits. This module is that protocol:

  1. every path must be a regular file at the SOURCE commit (the ref's tip, or --from <commit>
     on the ref), and HEAD's copy must be exactly the merge base's, or absent from both: HEAD has
     gained nothing on it since the ref forked, so the carry regresses nothing newer
  2. the post-carry tree is built in a throw-away index and committed on NO ref
  3. SIMULATION: `git merge-tree --write-tree` of the ref's tip onto HEAD, once as HEAD is and once
     with the carry applied. The carry is refused when it adds a conflict, and when the probe is
     not shown able to say no: one carried hunk is edited on top of the scratch commit and the
     same run must conflict on that file (the positive control)
  4. the carry is committed with HEAD as its ONLY parent, so the ref stays unmerged and live, and
     HEAD is fast-forwarded onto it
  5. assert what landed: one parent, each path equal to the source's blob, exactly those paths
     different from the pre-carry HEAD, and the ref's tip still merging as predicted

Everything before the fast-forward writes only unreferenced objects; the fast-forward is the one
move. The report is handed to `emit` as it is known, so it reaches the terminal before the commit.
On git 2.43.0 merge-tree ran the registered merge drivers and gave the real merge's tree (rb-6101,
amended 2026-10-05); a path under a driver that resolves every overlap (`merge=union`) can never
show the control conflicting, so it is refused `probe-blind`.
Rationale (WHY a separate module, why --from, what the simulation can and cannot see): core/config/rationale/worker-ref-port.md

CLI (used by worker-ref-consume.sh --port <ref> --wanted <path>...):
    port --repo R --ref REF --path P [--path P]... [--from COMMIT] [--audited-tip SHA] [--dry-run] [--json]
Exit: 0 landed, already carried or merged, or dry-run done | 3 REFUSED, nothing changed |
4 landed but an assertion failed (HEAD moved: read the message) | 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from worker_ref_drain import OID_RE, git, parse_merge_tree_z, rev_commit  # noqa: E402
from worker_ref_drain_hold import (RC_ASSERT, RC_LANDED, RC_REFUSED, SHA_RE, _cap, _git_in,  # noqa: E402
                                   _is_ancestor, build_held_tree, changed_paths, clean_path, ls_tree)

MARK = b"carry-sim control edit"
HUNK_RE = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)
FILE_MODES = ("100644", "100755")


def _refuse(code, text, **extra):
    res = {"verdict": "REFUSED", "code": code, "text": text, "paths": [], "lines": [], "failures": []}
    res.update(extra)
    return res


def _key(ent):
    """(mode, oid) of an ls_tree row (mode, type, oid), or None for a missing path."""
    return None if ent is None else (ent[0], ent[2])


def merge_base(repo, a, b):
    rc, out, _ = git(repo, "merge-base", a, b)
    sha = out.decode("ascii", "replace").strip()
    return sha if rc == 0 and OID_RE.match(sha) else None


def classify(repo, pre, base, src, paths):
    """One row per path -> (rows, "") or (None, why). state: `carry` (HEAD's copy is the merge
    base's, so the source's copy replaces or creates it), `same` (HEAD already has the source's
    copy), or a state that refuses: `absent-at-source`, `not-a-file`, `drift`."""
    seen = {}
    for name, rev in (("head", pre), ("base", base), ("src", src)):
        rows, why = ls_tree(repo, rev, *paths)
        if rows is None:
            return None, why
        seen[name] = rows
    out = []
    for p in paths:
        h, b, s = seen["head"].get(p), seen["base"].get(p), seen["src"].get(p)
        if s is None:
            state = "absent-at-source"
        elif s[1] != "blob" or s[0] not in FILE_MODES:
            state = "not-a-file"
        elif _key(h) == _key(s):
            state = "same"
        elif _key(h) == _key(b) and (h is None or h[1] == "blob"):
            state = "carry"
        else:
            state = "drift"
        out.append({"path": p, "state": state, "head": _key(h), "base": _key(b), "source": _key(s)})
    return out, ""


def path_line(r):
    if r["state"] == "same":
        what = "HEAD already has the source's copy: nothing to carry"
    elif r["head"] is None:
        what = "new file: HEAD has none, and neither had the merge base"
    else:
        what = "replaces HEAD's copy, which still equals the merge base's"
    return "  carry %s: %s" % (r["path"], what)


def merge_run(repo, a, b):
    rc, out, err = git(repo, "merge-tree", "--write-tree", "--name-only", "-z", a, b)
    status, tree, names = parse_merge_tree_z(rc, out)
    return {"status": status, "tree": tree, "conflicts": names, "rc": rc, "err": err}


def describe(run):
    if run["status"] == "error":
        return "no tree (rc %d)" % run["rc"]
    if run["status"] == "clean":
        return "clean, tree %s" % run["tree"][:12]
    return "CONFLICT in %s (rc %d)" % (_cap(run["conflicts"]) or "(no path named)", run["rc"])


def commit_tree(repo, tree, parent, msg):
    rc, out, err = git(repo, "commit-tree", tree, "-p", parent, "-m", msg)
    oid = out.decode("ascii", "replace").strip()
    return (oid, "") if rc == 0 and OID_RE.match(oid) else (None, err or "rc=%d" % rc)


def control_bytes(repo, base_oid, src_oid):
    """The source's file with ONE line edited inside a region changed since the merge base, so a
    commit holding it must conflict with a ref that changed the same region. None when the blob
    cannot be read. No base copy (a new file): any other content is an add/add conflict."""
    rc, raw, _ = git(repo, "cat-file", "blob", src_oid)
    if rc != 0:
        return None
    if base_oid is None:
        return raw.rstrip(b"\n") + b"\n" + MARK + b"\n"
    rc, diff, _ = git(repo, "diff", "-U0", "--no-color", "--no-ext-diff", base_oid, src_oid)
    m = HUNK_RE.search(diff) if rc in (0, 1) else None
    if not m:
        return raw + MARK  # a binary file has no hunk header: any other content still conflicts
    start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
    lines = raw.split(b"\n")
    if count > 0:
        lines[start - 1] = lines[start - 1] + b" " + MARK
    else:
        lines.insert(start, MARK)  # a pure deletion: put a line where the lines were removed
    return b"\n".join(lines)


def control_run(repo, mbt, tip, c1, new_tree, rows, skip, say):
    """The positive control: edit one carried hunk on top of the scratch commit `c1` and merge
    the ref's tip again -> {"path", "status", "conflicts"} or None when no file can take an edit."""
    for r in rows:
        if r["state"] != "carry" or r["path"] in skip:
            continue
        got, _ = ls_tree(repo, mbt, r["path"])
        base_oid = (got or {}).get(r["path"], (None, None, None))[2]
        if base_oid == r["source"][1]:
            continue  # the source did not change this file since the tip's merge base: no hunk
        blob = control_bytes(repo, base_oid, r["source"][1])
        if blob is None:
            continue
        rc, out, _ = _git_in(repo, ["hash-object", "-w", "--stdin"], blob)
        oid = out.decode("ascii", "replace").strip()
        if rc != 0 or not OID_RE.match(oid):
            continue
        tree, _ = build_held_tree(repo, new_tree, [(r["path"], r["source"][0], oid)])
        c2, _ = commit_tree(repo, tree, c1, "scratch: one carried hunk edited (positive control, on no ref)") if tree else (None, "")
        if c2 is None:
            continue
        run = merge_run(repo, c2, tip)
        return {"path": r["path"], "status": run["status"], "conflicts": run["conflicts"]}
    return None


def simulate(repo, pre, mbt, tip, new_tree, rows, say):
    """The stranding simulation and its positive control -> (sim, None) or (sim, (code, text))."""
    sim = {"baseline": None, "carried": None, "control": None, "verdict": None}
    c1, why = commit_tree(repo, new_tree, pre, "scratch: HEAD with the carry applied (on no ref)")
    if c1 is None:
        return sim, ("simulation-failed", "could not make the scratch commit (%s)" % why)
    base_run, with_run = merge_run(repo, pre, tip), merge_run(repo, c1, tip)
    sim["baseline"], sim["carried"] = base_run, with_run
    say("  simulation: the ref's tip onto HEAD: %s; with the carry applied: %s" % (describe(base_run), describe(with_run)))
    bad = next((r for r in (base_run, with_run) if r["status"] == "error"), None)
    if bad:
        return sim, ("simulation-failed", "git merge-tree gave no tree (%s)" % (bad["err"] or "rc=%d" % bad["rc"]))
    added = sorted(set(with_run["conflicts"]) - set(base_run["conflicts"]))
    if added:
        sim["verdict"] = "STRANDS"
        return sim, ("strands", "carrying these files makes the ref's tip conflict with HEAD in %d more path(s): %s. The "
                     "ref's later commits touch the carried hunks (rb-12650): carry from its tip, or wait until its Body "
                     "has finished" % (len(added), _cap(added)))
    if base_run["status"] == "clean" and with_run["status"] == "clean" and base_run["tree"] != with_run["tree"]:
        sim["verdict"] = "TREE DIFFERS"
        return sim, ("tree-differs", "the ref's tip merges to tree %s with the carry and %s without it, both clean: the "
                     "carry changes what that merge would produce, so it is not proven a no-op" % (
                         with_run["tree"][:12], base_run["tree"][:12]))
    ctl = control_run(repo, mbt, tip, c1, new_tree, rows, set(base_run["conflicts"]), say)
    sim["control"] = ctl
    if ctl is None:
        say("  control: no carried file has a hunk to edit")
    else:
        say("  control: one hunk of %s edited on top of the scratch commit: %s" % (
            ctl["path"], "CONFLICT in " + _cap(ctl["conflicts"]) if ctl["status"] == "conflict" else "clean"))
    if ctl is None or ctl["status"] != "conflict" or ctl["path"] not in ctl["conflicts"]:
        sim["verdict"] = "PROBE BLIND"
        return sim, ("probe-blind", "the control did not conflict, so this simulation has not been shown able to say no and "
                     "its yes proves nothing (rb-12650): nothing was committed")
    sim["verdict"] = "NO NEW STRANDING"
    return sim, None


def check_landed(repo, pre, tip, commit, new_tree, rows, base_run):
    """Read-only assertions on what is at HEAD now -> list of failures (empty = all hold)."""
    bad = []
    head = rev_commit(repo, "HEAD")
    if head != commit:
        bad.append("HEAD is %s, not the commit this run made (%s)" % ((head or "unresolved")[:12], commit[:12]))
    rc1, p1, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^1")
    rc2, _, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^2")
    if rc1 != 0 or p1.decode().strip() != pre:
        bad.append("the parent of HEAD is not the pre-carry HEAD %s" % pre[:12])
    if rc2 == 0:
        bad.append("HEAD has a second parent: a carry must not merge the ref")
    carried = sorted(r["path"] for r in rows if r["state"] == "carry")
    got, why = ls_tree(repo, "HEAD", *carried)
    for r in rows:
        if r["state"] == "carry" and (got is None or _key(got.get(r["path"])) != r["source"]):
            bad.append("%s is not the source's copy at HEAD" % r["path"])
    moved, why = changed_paths(repo, pre, "HEAD")
    if moved != carried:
        bad.append("HEAD differs from the pre-carry HEAD in %s, not exactly the carried files" % (why or _cap(moved) or "no path"))
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", "HEAD^{tree}")
    if rc != 0 or out.decode().strip() != new_tree:
        bad.append("HEAD's tree is not the tree built for the carry %s" % new_tree[:12])
    after = merge_run(repo, "HEAD", tip)
    same_tree = base_run["status"] != "clean" or after["tree"] == base_run["tree"]
    if after["status"] == "error" or set(after["conflicts"]) - set(base_run["conflicts"]) or not same_tree:
        bad.append("the ref's tip no longer merges into HEAD as predicted: %s" % describe(after) if after["status"] != "error"
                   else "could not re-run merge-tree for the ref's tip")
    return bad


def run_port(repo, ref, paths, audited_tip=None, source=None, dry_run=False, emit=None):
    """Carry `paths` from `ref` onto HEAD, or say why not. Never raises on a git failure: it
    lands in a REFUSED result with nothing changed."""
    tip = rev_commit(repo, ref)
    if tip is None:
        return _refuse("ref-unresolved", "%s does not resolve to a commit in this repository" % ref)
    if audited_tip:
        want = audited_tip.lower()
        if not SHA_RE.match(want):
            return _refuse("audited-tip-invalid", "--tip must be at least 12 hex characters: the tip you audited")
        if not tip.startswith(want):
            return _refuse("tip-moved", "%s is at %s, not the audited %s: the ref moved since you audited it. Re-run "
                           "--check, audit THIS tip, then carry from it" % (ref, tip[:12], want[:12]), tip=tip)
    src = tip
    if source:
        src = rev_commit(repo, source)
        if src is None:
            return _refuse("from-unresolved", "--from %s does not resolve to a commit in this repository" % source, tip=tip)
        if _is_ancestor(repo, src, tip) is not True:
            return _refuse("from-not-on-ref", "--from %s is not the tip of %s or one of its ancestors" % (source, ref), tip=tip)
    if not paths:
        return _refuse("paths-required", "name at least one file to carry", tip=tip)
    wanted = set()
    for raw in paths:
        p = clean_path(raw)
        if p is None:
            return _refuse("path-invalid", "%r is not a path inside the repository" % raw, tip=tip)
        wanted.add(p)
    wanted = sorted(wanted)
    pre = rev_commit(repo, "HEAD")
    if pre is None:
        return _refuse("head-unresolved", "HEAD does not resolve in this repository", tip=tip)
    rc, out, err = git(repo, "diff", "--cached", "--name-only", "-z")
    if rc != 0:
        return _refuse("index-unreadable", "could not read the index (%s)" % (err or "rc=%d" % rc), pre=pre, tip=tip)
    staged = [x.decode("utf-8", "replace") for x in out.split(b"\0") if x]
    if staged:
        return _refuse("index-not-empty", "%d path(s) are staged: %s. A staged file blocks the fast-forward (guard-6171). "
                       "Unstage with `git reset -- <path>` (index only, the file stays on disk); never checkout or stash it"
                       % (len(staged), _cap(staged)), pre=pre, tip=tip)
    anc = _is_ancestor(repo, tip, pre)
    if anc is None:
        return _refuse("ancestry-unreadable", "could not tell whether %s is already in HEAD" % tip[:12], pre=pre, tip=tip)
    if anc:
        return {"verdict": "ALREADY MERGED", "pre": pre, "tip": tip, "head": pre, "paths": [], "lines": [], "failures": [],
                "text": "the tip %s is already an ancestor of HEAD: nothing to carry" % tip[:12]}
    base = merge_base(repo, pre, src)
    mbt = merge_base(repo, pre, tip)
    if base is None or mbt is None:
        return _refuse("no-merge-base", "HEAD and %s share no history" % ref, pre=pre, tip=tip)
    rows, why = classify(repo, pre, base, src, wanted)
    if rows is None:
        return _refuse("paths-unreadable", why, pre=pre, tip=tip)
    for state, code, text in (
            ("absent-at-source", "absent-at-source", "not in the source commit (a deletion is not carried, and a typo reads the same)"),
            ("not-a-file", "not-a-file", "not a regular file at the source commit"),
            ("drift", "drift", "HEAD's copy differs from the merge base's, so HEAD gained or lost content on it since the "
                               "ref forked and the carry would overwrite it (guard-6624); carry by hand, plan the per-file carry read-only "
                               "with worker-ref-carry-plan.sh, or leave it")):
        hit = [r["path"] for r in rows if r["state"] == state]
        if hit:
            return _refuse(code, "%s: %s" % (_cap(hit), text), pre=pre, tip=tip, paths=rows)
    carried = [r for r in rows if r["state"] == "carry"]
    lines = []

    def say(line):
        lines.append(line)
        if emit:
            emit(line)

    for r in rows:
        say(path_line(r))
    if not carried:
        return {"verdict": "ALREADY CARRIED", "pre": pre, "tip": tip, "head": pre, "paths": rows, "lines": lines,
                "failures": [], "emitted": bool(emit), "text": "HEAD already has the source's copy of every named file"}
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", pre + "^{tree}")
    pre_tree = out.decode("ascii", "replace").strip()
    new_tree, why = build_held_tree(repo, pre_tree, [(r["path"], r["source"][0], r["source"][1]) for r in carried]) \
        if rc == 0 else (None, "rev-parse HEAD^{tree} failed")
    extra = dict(pre=pre, tip=tip, source=src, merge_base=base, paths=rows, lines=lines, emitted=bool(emit))
    if new_tree is None:
        return _refuse("carry-tree-failed", why, **extra)
    moved, why = changed_paths(repo, pre, new_tree)
    names = sorted(r["path"] for r in carried)
    if moved != names:
        return _refuse("delta-wrong", "the carry tree differs from HEAD in %s, not exactly the carried files (%s): nothing "
                       "was committed" % (why or _cap(moved) or "no path", _cap(names)), **extra)
    sim, refusal = simulate(repo, pre, mbt, tip, new_tree, rows, say)
    if refusal:
        return _refuse(refusal[0], refusal[1], simulation=sim, **extra)
    done = dict(extra, new_tree=new_tree, simulation=sim, failures=[])
    if dry_run:
        return dict(done, verdict="WOULD LAND", head=pre,
                    text="dry run: the tree is built, no commit was made and HEAD did not move")
    rc, out, _ = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out.decode("utf-8", "replace").strip() if rc == 0 else "HEAD"
    # The source's subject is in the message: a stored vcs_commits_since predicate greps the message alone, so a goal id
    # that only the source's subject names would never match this commit ().
    rc, out, _ = git(repo, "log", "-1", "--format=%s", src)
    subject = " ".join(out.decode("utf-8", "replace").split()) if rc == 0 else ""
    msg = ("Carry %d file(s) from worker ref %s (source %s, tip %s) into %s\n\n%s\n\nFiles: %s\n\nThe ref is NOT merged: its "
           "other commits stay on it and the ref stays live. Checked before this commit: HEAD's copies equalled the merge "
           "base's, and a merge-tree of the ref's tip onto this commit adds no conflict (rb-12650). Landed by "
           "worker-ref-consume.sh --port (g-115-13759).\n" % (
               len(carried), ref, src[:12], tip[:12], branch, ("Source: %s %s" % (src[:12], subject)).rstrip(),
               ", ".join(names)))
    commit, why = commit_tree(repo, new_tree, pre, msg)
    if commit is None:
        return _refuse("commit-tree-failed", "commit-tree gave no commit (%s)" % why, **done)
    rc, out, err = git(repo, "merge", "--ff-only", commit)
    if rc != 0:
        tail = " | ".join((out.decode("utf-8", "replace") + "\n" + err).strip().splitlines()[-3:])
        return _refuse("ff-refused", "git refused the fast-forward, so nothing moved (%s). Usually an uncommitted change "
                       "would be overwritten: commit your OWN churn with explicit pathspecs, never discard it, and re-run in "
                       "the SAME shell call" % tail, **done)
    failures = check_landed(repo, pre, tip, commit, new_tree, rows, sim["baseline"])
    head = rev_commit(repo, "HEAD") or commit
    return dict(done, verdict="ASSERT FAILED" if failures else "LANDED", commit=commit, head=head, failures=failures, text="")


def render(res):
    out = [] if res.get("emitted") else list(res.get("lines", []))
    v = res["verdict"]
    if v == "REFUSED":
        out.append("port REFUSED (%s): %s. Nothing was changed." % (res["code"], res["text"]))
    elif v in ("ALREADY MERGED", "ALREADY CARRIED"):
        out.append("port: %s | %s" % (v, res["text"]))
    elif v == "WOULD LAND":
        out.append("port: WOULD LAND %d file(s) from tip %s on HEAD %s | %s" % (
            sum(1 for r in res["paths"] if r["state"] == "carry"), res["tip"][:12], res["pre"][:12], res["text"]))
    else:
        for f in res["failures"]:
            out.append("  ASSERTION FAILED: " + f)
        out.append("port: %s | carried %d file(s) from tip %s | HEAD %s -> %s | the ref stays unmerged%s" % (
            v, sum(1 for r in res["paths"] if r["state"] == "carry"), res["tip"][:12], res["pre"][:12], res["head"][:12],
            " | HEAD MOVED but an assertion failed: read the lines above before pushing" if res["failures"] else ""))
    return out


def exit_code(res):
    return {"REFUSED": RC_REFUSED, "ASSERT FAILED": RC_ASSERT}.get(res["verdict"], RC_LANDED)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("port")
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--path", action="append", default=[])
    p.add_argument("--from", dest="source")
    p.add_argument("--audited-tip")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = run_port(args.repo, args.ref, args.path, audited_tip=args.audited_tip, source=args.source,
                   dry_run=args.dry_run, emit=None if args.json else lambda line: print(line, flush=True))
    print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render(res)))
    return exit_code(res)


if __name__ == "__main__":
    sys.exit(main())
