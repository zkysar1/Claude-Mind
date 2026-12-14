#!/usr/bin/env python3
"""PLAN a per-file 3-way carry of a LIVE worker ref's files onto a commit, for the files that
'worker-ref-consume.sh --port' refuses as drift (gap-554, g-391-151).

--port carries a file only while HEAD's copy is still the merge base's: a file HEAD has changed since the
ref forked would be overwritten (guard-6624), so it is refused. The hand protocol for that case (g-391-143,
g-391-145, g-391-153) found the merge base, merged each file three ways, checked the result for conflict
markers and that it parses, counted the test functions before and after, tested the landed tree, committed
it with the goal id in the subject and pushed through the throttle. This module is the mechanical part of
that, and it is READ-ONLY: it writes unreferenced git objects (blobs, one tree, scratch commits) and, with
--export, one new directory. It makes no commit and moves no ref, index entry or working-tree file.
Committing and pushing are the reducer's, by the commands this prints.

  1. every path is classified as --port does: carry (HEAD's copy is the merge base's: the source's copy as
     it is), same, or drift (HEAD gained changes: git merge-file of HEAD, base and source). An overlap is a
     CONFLICT, or APPENDED when the path is also named with --append and both sides only appended to the
     base's bytes: HEAD's copy plus the source's appended tail (git merge-file --union interleaves the lines two
     appended blocks share, which broke the first fixture's parse)
  2. each result is checked against its three inputs: no conflict marker the merge itself added; it parses
     by its suffix; the test functions add up (HEAD's plus the source's net change); no def is defined twice
     that neither input defined twice
  3. the carry tree is built on the base commit in a throw-away index
  4. --port's stranding simulation and its positive control run on that tree (worker_ref_port.simulate):
     git's own merge of the ref's tip onto it must give the tree it gives onto the base commit, which is
     also the cross-check of every merged blob against git's merge
  5. --export DIR writes the tree, agents/ left out, so the landed tree can be tested where no repo state
     moves

A queue ledger is never carried (the ref's copy is a stale snapshot: hold it, worker_ref_drain_hold), and a
path absent at the source, a non-file and a file HEAD deleted are refused. A carry lands the CONTENT under a
new sha: the ref's own commits stay unmerged and the ref stays live. The plan cannot see two edits that merge
cleanly and still break each other: the landed-tree test is that check.

CLI (used by worker-ref-carry-plan.sh):
    plan --repo R --ref REF --goal G --path P [--path P]... [--append P]... [--from COMMIT] [--onto REV]
         [--export DIR] [--json]
Exit: 0 plan ready | 4 tree built but a check raised a warning (read it) | 3 REFUSED, nothing built | 2 usage.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import PurePath

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from worker_ref_drain import OID_RE, git, rev_commit  # noqa: E402
from worker_ref_drain_hold import (QUEUE_RE, RC_REFUSED, _cap, _git_in, _is_ancestor,  # noqa: E402
                                   build_held_tree, changed_paths, clean_path)
from worker_ref_port import FILE_MODES, classify, merge_base, simulate  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv)

RC_OK, RC_WARN = 0, 4
GOAL_RE = re.compile(r"^g-\d+-\d+$")
MARKER_RE = re.compile(rb"^(?:<{7}|={7}|>{7})(?: .*)?\r?$", re.M)
EXPORT_SKIP = ("agents",)  # the per-agent stores: most of the tree's bytes, and not what a landed-tree test reads


def _refuse(code, text, **extra):
    res = {"verdict": "REFUSED", "code": code, "text": text, "paths": [], "lines": [], "warnings": []}
    res.update(extra)
    return res


def _read(repo, key):
    """The bytes of a (mode, oid) key; b"" for a missing path; None when the blob cannot be read."""
    if key is None:
        return b""
    rc, out, _ = git(repo, "cat-file", "blob", key[1])
    return out if rc == 0 else None


def merge_three(repo, head, base, src):
    """git merge-file -p of the HEAD, base and source copies -> (bytes, conflicts) or (None, why)."""
    raws = [_read(repo, k) for k in (head, base, src)]
    if any(r is None for r in raws):
        return None, "a blob could not be read"
    with tempfile.TemporaryDirectory(prefix="carry-plan-") as tmp:
        files = []
        for name, raw in zip(("head", "base", "source"), raws):
            files.append(os.path.join(tmp, name))
            with open(files[-1], "wb") as fh:
                fh.write(raw)
        rc, out, err = git(repo, "merge-file", "-p", "-L", "HEAD", "-L", "base", "-L", "source", *files)
    if rc < 0 or rc > 127:  # the exit value is the conflict count, capped at 127: more is a failure
        return None, err or "git merge-file rc=%d" % rc
    return out, rc


def append_only(head_raw, base_raw, src_raw):
    """HEAD's copy plus the source's appended tail, when both sides only ADDED whole lines after the base's last
    line; else None. For an append-only file (a test module) whose two appended blocks overlap at its end."""
    if base_raw and not base_raw.endswith(b"\n"):
        return None  # the base's last line is open: an appended block would continue it
    if not (head_raw.startswith(base_raw) and src_raw.startswith(base_raw)):
        return None
    tail = src_raw[len(base_raw):]
    return head_raw + (b"\n" if tail and head_raw and not head_raw.endswith(b"\n") else b"") + tail


def parse_state(path, raw):
    """Does raw parse the way the suffix says -> ("ok", "") | ("n/a", why) | ("fail", why)."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".py":
            ast.parse(raw)
        elif ext == ".json":
            json.loads(raw.decode("utf-8"))
        elif ext == ".jsonl":
            for line in raw.decode("utf-8").splitlines():
                if line.strip():
                    json.loads(line)
        elif ext in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError:
                return "n/a", "no yaml module"
            list(yaml.safe_load_all(raw))
        elif ext == ".sh":
            if not shutil.which(BASH):
                return "n/a", "no bash"
            with tempfile.TemporaryDirectory(prefix="carry-plan-") as tmp:
                f = os.path.join(tmp, "check.sh")
                with open(f, "wb") as fh:
                    fh.write(raw)
                p = subprocess.run([BASH, "-n", PurePath(f).as_posix()], stdin=subprocess.DEVNULL, capture_output=True)
            if p.returncode != 0:
                lines = p.stderr.decode("utf-8", "replace").strip().splitlines()
                return "fail", (lines[-1] if lines else "bash -n rc=%d" % p.returncode)[:160]
        else:
            return "n/a", ext or "no suffix"
    except Exception as e:  # each parser raises its own error type; any of them is a parse failure
        return "fail", (("%s: %s" % (type(e).__name__, e)).splitlines() or [type(e).__name__])[0][:160]
    return "ok", ""


def py_shape(raw):
    """(test functions, {(scope, name): times defined in that scope}) of a Python source, or None when it does
    not parse. Tests are what pytest collects: test* functions at module level and in classes."""
    try:
        tree = ast.parse(raw)
    except (SyntaxError, ValueError):
        return None
    defs, tests, stack = Counter(), 0, [("", tree)]
    while stack:
        scope, node = stack.pop()
        for child in node.body:
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defs[(scope, child.name)] += 1
                if isinstance(child, ast.ClassDef):
                    stack.append((scope + "." + child.name, child))
                elif child.name.startswith("test"):
                    tests += 1
    return tests, defs


def check_result(path, raw, head_raw, base_raw, src_raw):
    """A merged (or carried) result against its three inputs -> {markers, parse, tests, dupes, fail, warn}.
    fail refuses the plan; warn is a judgment point the plan hands to its reader."""
    res = {"markers": 0, "parse": "n/a", "tests": None, "dupes": [], "fail": [], "warn": []}
    count = lambda r: len(MARKER_RE.findall(r))  # noqa: E731
    res["markers"] = count(raw) - max(0, count(head_raw) + count(src_raw) - count(base_raw))
    if res["markers"] > 0:
        res["fail"].append("markers: the merge added %d conflict-marker line(s)" % res["markers"])
    kind, why = parse_state(path, raw)
    res["parse"] = "FAIL: " + why if kind == "fail" else kind
    if kind == "fail":
        # a file whose HEAD or base copy already fails to parse is no news: a warning, not a refusal
        old_ok = all(parse_state(path, r)[0] != "fail" for r in (head_raw, base_raw) if r)
        (res["fail"] if old_ok else res["warn"]).append("parse: %s%s" % (
            why, "" if old_ok else " (HEAD's or the base's copy does not parse either)"))
    if path.endswith(".py"):
        shapes = [py_shape(r) for r in (raw, head_raw, base_raw, src_raw)]
        if all(shapes):
            (tr, dr), (th, dh), (tb, _), (ts, ds) = shapes
            res["tests"] = {"head": th, "base": tb, "source": ts, "result": tr}
            if tr != th + ts - tb:
                res["warn"].append("tests: the result has %d, HEAD's %d plus the source's net %+d would be %d" % (
                    tr, th, ts - tb, th + ts - tb))
            res["dupes"] = sorted("%s.%s" % k if k[0] else k[1] for k, n in dr.items() if n > max(dh[k], ds[k]))
            if res["dupes"]:
                res["warn"].append("duplicate-defs: defined twice by the merge, the first is shadowed: %s" % _cap(res["dupes"]))
    return res


def plan_row(repo, row, append):
    """One classified path -> {path, state, verdict, detail, result: (mode, oid) or None, checks, fail, warn}."""
    p, head, base, src = row["path"], row["head"], row["base"], row["source"]
    out = {"path": p, "state": row["state"], "verdict": None, "detail": "", "result": None, "source": src,
           "checks": None, "fail": [], "warn": []}

    def done(verdict, detail, result=None):
        out.update(verdict=verdict, detail=detail, result=result)
        return out

    def refuse(code, why):
        out["fail"].append("%s: %s" % (code, why))
        return done("REFUSED", "%s: %s" % (code, why))

    if QUEUE_RE.match(p):
        return refuse("queue-ledger", "a queue ledger is held at HEAD, never carried: the ref's copy is a stale snapshot")
    if row["state"] == "absent-at-source":
        return refuse("absent-at-source", "not in the source commit (a deletion is not carried, and a typo reads the same)")
    if row["state"] == "not-a-file":
        return refuse("not-a-file", "not a regular file at the source commit")
    if row["state"] == "same":
        return done("SAME", "HEAD already has the source's copy")
    if row["state"] == "drift" and src == base:
        return done("SOURCE-UNCHANGED", "the ref never changed it since it forked: HEAD's copy stands")
    if head is not None and head[0] not in FILE_MODES:
        return refuse("head-not-a-file", "HEAD's entry is not a regular file")
    head_raw, base_raw, src_raw = (_read(repo, k) for k in (head, base, src))
    if None in (head_raw, base_raw, src_raw):
        return refuse("unreadable", "a blob could not be read")
    if row["state"] == "carry":
        raw, result = src_raw, src
        verdict, detail = "CARRY", "HEAD's copy is the merge base's: the source's copy as it is"
    else:
        if head is None:
            return refuse("deleted-at-head", "HEAD deleted it after the ref forked and the ref changed it: resolve by hand")
        raw, n = merge_three(repo, head, base, src)
        if raw is None:
            return refuse("merge-failed", n)
        verdict, detail = "MERGED", "HEAD gained changes the ref lacks: clean 3-way merge"
        if n:
            if p not in append:
                return refuse("conflict", "%d overlap(s) between HEAD's changes and the ref's: resolve by hand, or name "
                              "it --append when both sides only appended to it" % n)
            raw = append_only(head_raw, base_raw, src_raw) if base is not None else None
            if raw is None:
                return refuse("not-append-only", "--append needs the path to exist at the merge base and both sides to have "
                              "only added whole lines after its last line: resolve by hand")
            verdict, detail = "APPENDED", "both sides appended: HEAD's copy plus the source's %d appended byte(s)" % (
                len(src_raw) - len(base_raw))
        elif p in append:
            detail += " (--append was not needed)"
        rc, oid, err = _git_in(repo, ["hash-object", "-w", "--stdin"], raw)
        oid = oid.decode("ascii", "replace").strip()
        if rc != 0 or not OID_RE.match(oid):
            return refuse("blob-write-failed", err or "git hash-object rc=%d" % rc)
        result = (src[0] if base is None or src[0] != base[0] else head[0], oid)
        if result == head:
            return done("SAME", "the merge result equals HEAD's copy: HEAD already has the ref's changes")
    out["checks"] = check_result(p, raw, head_raw, base_raw, src_raw)
    out["fail"] += out["checks"]["fail"]
    out["warn"] += out["checks"]["warn"]
    return done(verdict, detail, result)


def row_line(r):
    line = "  %s: %s" % (r["path"], r["verdict"]) + (" (%s)" % r["detail"] if r["detail"] else "")
    c = r["checks"]
    if c:
        bits = ["markers " + ("ok" if c["markers"] <= 0 else "ADDED %d" % c["markers"]), "parse " + c["parse"]]
        t = c["tests"]
        if t and any(t.values()):
            bits.append("tests HEAD %d, source %+d, result %d" % (t["head"], t["source"] - t["base"], t["result"]))
        line += " | " + " | ".join(bits)
    if r["fail"] and r["verdict"] != "REFUSED":
        line += " | FAILED " + "; ".join(r["fail"])
    return line


def export_tree(repo, tree, dest):
    """git archive of tree, minus the top-level entries in EXPORT_SKIP, extracted into dest (new or empty)
    -> (top-level entries written, "") or (None, why)."""
    rc, out, err = git(repo, "ls-tree", "--name-only", "-z", tree)
    if rc != 0:
        return None, err or "git ls-tree rc=%d" % rc
    names = [n.decode("utf-8", "replace") for n in out.split(b"\0") if n]
    keep = [n for n in names if n not in EXPORT_SKIP]
    os.makedirs(dest, exist_ok=True)
    proc = subprocess.Popen(["git", "-C", repo, "archive", "--format=tar", tree, "--", *keep],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            try:
                tf.extractall(dest, filter="data")
            except TypeError:  # a Python without extraction filters
                tf.extractall(dest)
    except (tarfile.TarError, OSError) as e:
        proc.kill()
        return None, "extract: %s" % e
    err = proc.stderr.read().decode("utf-8", "replace").strip()
    if proc.wait() != 0:
        return None, "git archive: %s" % (err or "failed")
    return len(keep), ""


def next_steps(res, ref, onto, names, onto_is_head):
    q = shlex.quote
    subject = "Carry %d file(s) from worker ref %s (%s)" % (len(names), ref, res["goal"])
    body = "Source %s, tip %s, merge base %s. Files: %s. The ref is NOT merged: its commits stay on it and it stays live." % (
        res["source"][:12], res["tip"][:12], res["merge_base"][:12], ", ".join(names))
    out = ["next (the reducer only: a worker never commits to or pushes main):"]
    if res["export"]:
        out.append("  1. test the landed tree where no repo state moves, and read the VERDICT line, never pipe the runner: "
                   "(cd %s && bash core/scripts/run-scoped-suite.sh --changed %s > scoped.log 2>&1; echo rc=$?)" % (
                       q(res["export"]["dir"]), " ".join(q(n) for n in names)))
    else:
        out.append("  1. test the landed tree: run this again with --export <a new directory>, then the scoped suite inside it")
    out.append("  2. commit the tree on %s, then add your attribution line to the message: C=$(git commit-tree %s -p %s -m %s -m %s)" % (
        res["pre"][:12], res["tree"], res["pre"], q(subject), q(body)))
    if onto_is_head:
        out.append("  3. git diff --cached --name-only must print nothing (a staged file blocks the fast-forward, guard-6171), "
                   "then: git merge --ff-only \"$C\"")
    else:
        out.append("  3. %s is not HEAD: advance the branch that names %s to \"$C\" by hand, never with a force" % (onto, res["pre"][:12]))
    out.append("  4. push through the throttle: bash core/scripts/iteration-push.sh --min-commits 1 --fetch-interval-min 1")
    out.append("  5. the carry changes what a SIBLING ref sharing a file merges to: read the plan after it: "
               "bash core/scripts/worker-ref-consume.sh --drain")
    return out


def run_plan(repo, ref, paths, goal, appends=(), source=None, onto="HEAD", export=None):
    """Plan the carry, or say why not. Never raises on a git failure: it lands in a REFUSED result."""
    if not GOAL_RE.match(goal or ""):
        return _refuse("goal-invalid", "--goal must be a goal id like g-123-45: the commit subject carries it")
    tip = rev_commit(repo, ref)
    if tip is None:
        return _refuse("ref-unresolved", "%s does not resolve to a commit in this repository (fetch the ref first)" % ref)
    src = tip
    if source:
        src = rev_commit(repo, source)
        if src is None:
            return _refuse("from-unresolved", "--from %s does not resolve to a commit in this repository" % source, tip=tip)
        if _is_ancestor(repo, src, tip) is not True:
            return _refuse("from-not-on-ref", "--from %s is not the tip of %s or one of its ancestors" % (source, ref), tip=tip)
    if not paths:
        return _refuse("paths-required", "name at least one file to carry", tip=tip)
    wanted, append = set(), set()
    for raw, into in [(x, wanted) for x in paths] + [(x, append) for x in appends]:
        p = clean_path(raw)
        if p is None:
            return _refuse("path-invalid", "%r is not a path inside the repository" % raw, tip=tip)
        into.add(p)
    if append - wanted:
        return _refuse("append-not-named", "--append %s is not also named with --path" % _cap(sorted(append - wanted)), tip=tip)
    wanted = sorted(wanted)
    if export and os.path.exists(export) and (not os.path.isdir(export) or os.listdir(export)):
        return _refuse("export-dir-not-empty", "%s exists and is not an empty directory: nothing is overwritten" % export, tip=tip)
    pre = rev_commit(repo, onto)
    if pre is None:
        return _refuse("onto-unresolved", "--onto %s does not resolve to a commit in this repository" % onto, tip=tip)
    anc = _is_ancestor(repo, tip, pre)
    if anc is None:
        return _refuse("ancestry-unreadable", "could not tell whether %s is already in %s" % (tip[:12], onto), pre=pre, tip=tip)
    if anc:
        return {"verdict": "ALREADY MERGED", "pre": pre, "tip": tip, "paths": [], "lines": [], "warnings": [],
                "text": "the tip %s is already an ancestor of %s: nothing to carry" % (tip[:12], pre[:12])}
    base, mbt = merge_base(repo, pre, src), merge_base(repo, pre, tip)
    if base is None or mbt is None:
        return _refuse("no-merge-base", "%s and %s share no history" % (onto, ref), pre=pre, tip=tip)
    rows, why = classify(repo, pre, base, src, wanted)
    if rows is None:
        return _refuse("paths-unreadable", why, pre=pre, tip=tip)
    results = [plan_row(repo, r, append) for r in rows]
    lines = ["carry plan: %d path(s) from %s (tip %s, source %s) onto %s (merge base %s)" % (
        len(results), ref, tip[:12], src[:12], pre[:12], base[:12])]
    for r in results:
        lines.append(row_line(r))
        lines.extend("    WARNING %s" % w for w in r["warn"])
    extra = dict(pre=pre, tip=tip, source=src, merge_base=base, goal=goal, paths=results, lines=lines)
    failed = ["%s: %s" % (r["path"], f) for r in results for f in r["fail"]]
    if failed:
        return _refuse("path-refused", "; ".join(failed), **extra)
    changes = [r for r in results if r["result"] is not None]
    if not changes:
        return dict(extra, verdict="NOTHING TO CARRY", warnings=[],
                    text="every named path is already at HEAD's copy or unchanged at the source")
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", pre + "^{tree}")
    pre_tree = out.decode("ascii", "replace").strip()
    entries = [(r["path"], r["result"][0], r["result"][1]) for r in changes]
    new_tree, why = build_held_tree(repo, pre_tree, entries) if rc == 0 else (None, "rev-parse %s^{tree} failed" % pre[:12])
    if new_tree is None:
        return _refuse("carry-tree-failed", why, **extra)
    names = sorted(r["path"] for r in changes)
    moved, why = changed_paths(repo, pre, new_tree)
    if moved != names:
        return _refuse("delta-wrong", "the carry tree differs from %s in %s, not exactly the carried files (%s): nothing was "
                       "built" % (pre[:12], why or _cap(moved) or "no path", _cap(names)), **extra)
    # The control edits the first hunk of the blob it is given, so it is given the REF's blob: the first changed
    # region of a merged blob can be HEAD's own, which the ref never touched, and no edit there can conflict.
    sim_rows = [{"path": r["path"], "state": "carry", "source": r["source"]} for r in changes]
    sim, refusal = simulate(repo, pre, mbt, tip, new_tree, sim_rows, lines.append)
    base_run = sim.get("baseline")
    if (refusal and refusal[0] == "probe-blind" and sim.get("control") is None and base_run
            and base_run["status"] == "conflict" and all(n in base_run["conflicts"] for n in names)):
        # no carried file could take a control edit because every one already conflicts at baseline: that
        # conflict is the probe saying no on each of them, which is what the control exists to show
        refusal, sim["verdict"] = None, "NO NEW STRANDING"
        lines.append("  control: every carried path already conflicts in git's merge of the ref's tip onto %s, so the probe "
                     "has said no on each of them" % pre[:12])
    if refusal:
        return _refuse(refusal[0], refusal[1], simulation=sim, **extra)
    exported = None
    if export:
        n, why = export_tree(repo, new_tree, export)
        if n is None:
            return _refuse("export-failed", why, tree=new_tree, **extra)
        exported = {"dir": export, "top_level_entries": n, "left_out": list(EXPORT_SKIP)}
    warnings = ["%s: %s" % (r["path"], w) for r in results for w in r["warn"]]
    res = dict(extra, verdict="READY WITH WARNINGS" if warnings else "READY", tree=new_tree, simulation=sim,
               export=exported, warnings=warnings, text="")
    res["next"] = next_steps(res, ref, onto, names, rev_commit(repo, "HEAD") == pre)
    return res


def render(res):
    out = list(res.get("lines", []))
    v = res["verdict"]
    if v == "REFUSED":
        out.append("carry plan REFUSED (%s): %s. Nothing was built." % (res["code"], res["text"]))
    elif v in ("ALREADY MERGED", "NOTHING TO CARRY"):
        out.append("carry plan: %s | %s" % (v, res["text"]))
    else:
        out.append("carry plan: %s | %d file(s) onto %s | tree %s built: nothing committed, no ref moved%s" % (
            v, sum(1 for r in res["paths"] if r["result"] is not None), res["pre"][:12], res["tree"][:12],
            " | exported to %s" % res["export"]["dir"] if res["export"] else ""))
        out.extend(res["next"])
    return out


def exit_code(res):
    return {"REFUSED": RC_REFUSED, "READY WITH WARNINGS": RC_WARN}.get(res["verdict"], RC_OK)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--path", action="append", default=[])
    p.add_argument("--append", action="append", default=[])
    p.add_argument("--from", dest="source")
    p.add_argument("--onto", default="HEAD")
    p.add_argument("--export")
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = run_plan(args.repo, args.ref, args.path, args.goal, appends=args.append, source=args.source,
                   onto=args.onto, export=args.export)
    print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render(res)))
    return exit_code(res)


if __name__ == "__main__":
    sys.exit(main())
