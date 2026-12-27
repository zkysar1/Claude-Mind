#!/usr/bin/env python3
"""Read-only drain PLAN and LANDING CHECK for worker carrier tips ().

`worker-ref-consume.sh --drain` is the one-invocation form of the g-306-284
carrier drain. This module is its first slice, the PLAN: it measures every
outstanding TIP the way the hand protocol does and says what a drain would do,
in order, and where it would stop for a reader's judgment. It changes nothing:
no merge, no push, no retire, no ref, index or working-tree write. (git itself
writes unreferenced objects: the merge-tree result trees and one throw-away
preview commit per planned tip.) The plan also names the tree to VERIFY (the
chained preview of the tips it cleared) and which tips it refused, and the
LANDING CHECK (`landed`) is the tail of the hand protocol: after the real merges
it proves the code that would deploy is the code that was verified.

Input is the `--json` report of worker-ref-consume.sh. TIP selection, carry
state, supersession and the per-ref counts stay with that instrument and are
re-derived nowhere here. What the report does not carry is measured here,
against the merge each tip would actually be part of:

  * the merge-tree preview, CHAINED: a tip is previewed against the tree that
    merging the earlier planned tips would leave, not against HEAD, because two
    tips that touch one file can conflict only after the first has merged
  * the changed paths of that preview, the framework paths among them, and the
    paths on the daemon code surface (mind-api-code-changed.sh's own pathspec)
  * the by-record audit (carrier_merge_audit.py) of every changed *.jsonl path
    that deletes lines
  * overlap between the changed paths and this tree's uncommitted files
  * base freshness (HEAD against origin/main), a pin of the worker-ref store for
    a later terminating re-read, and the refs already reachable from origin/main,
    each with what the retire gate says (worker_ref_retire_gate.py: tip clock and
    heartbeat carrier, the same gate --retire asks when a Body's row is absent)

Verdicts, one per tip. Every applicable reason is listed; the strongest decides:

  STOP                a judgment point, or a read that did not complete: a
                      conflict, a failed preview, dirty overlap, a ledger audit
                      that is not CLEARS (UNMEASURED included), an unfinished
                      framework change (a commit titled "wip", g-378-20032)
  CARRY               merging is not wanted as it stands: the preview changes no
                      path (already at HEAD by another route), or re-adds an
                      ignored path
  MERGE-VERIFY-FIRST  merges cleanly, but a changed path is on the daemon code
                      surface (or could not be classified): verify the merged
                      tree before the merge commit deploys it
  MERGE               merges cleanly and nothing above applies

A read that failed is never a clean read. rc 1 from merge-tree is trusted as
"conflict" only when stdout opens with a tree id: a bad ref also exits 1, with
nothing on stdout. The plan assumes STOP and CARRY tips stay unmerged.

The landing check reads a SAVED plan (`plan --save FILE`) after the merges and
says one of: LANDED AS PLANNED (every cleared tip is an ancestor of HEAD, no
refused tip was merged, and every path outside agents/ equals the tested tree),
NOT AS PLANNED (one of those is false), or UNMEASURED (a read did not complete,
or the plan file is not usable). agents/ is left out of the comparison on
purpose: the reducer's own churn commits and any ledger it held at HEAD differ
from the preview legitimately.
Rationale (WHY a chained read-only plan): core/config/rationale/worker-ref-drain-plan.md

CLI (used by worker-ref-consume.sh --drain):
    plan --repo R --refs-json FILE|- --audit-py PATH [--json] [--tested-tree T] [--save FILE]
    landed --repo R --plan FILE [--tested-tree T] [--json]
    merge-rows --plan FILE
`plan` exits 0 whenever a plan was produced, 2 when the report does not parse or
`--save` failed. `landed` exits 0 LANDED AS PLANNED, 1 NOT AS PLANNED, 2 UNMEASURED.
`merge-rows` lists the tips a saved plan cleared, in plan order, one `ref<TAB>tip<TAB>verdict` line each, for
`worker-ref-consume.sh --drain --merge --plan`, which does the merging; it reads the plan file and nothing else,
and exits 2 when the file is not a usable plan.
Any other exception exits 4 (FAULT_RC) with its traceback: 1 and 2 are verdicts here, and an
uncaught exception would exit 1, which `landed` reads as NOT AS PLANNED. A usage error exits 4
too, with the usage and a `drain FAULT: UsageError` line: argparse's own 2 is UNMEASURED here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SURFACE_SH = os.path.join(HERE, "mind-api-code-changed.sh")
# The same framework predicate worker-ref-consume.sh counts with.
FRAMEWORK_RE = re.compile(r"^(core/|\.claude/|CLAUDE\.md|mind_api/src/|mind_api/tests/)")
OID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
# jsonl paths audited per tip: the bound worker-ref-consume.sh's own audit uses.
AUDIT_CAP = 6
RANK = {"MERGE": 0, "MERGE-VERIFY-FIRST": 1, "CARRY": 2, "STOP": 3}
# Subtrees whose OIDs the landing check prints beside its verdict: the evidence line the hand
# protocol cites ( occ365). The GATE is wider: every path outside agents/ must equal
# the tested tree, so a late tip that adds only a docs file reads as differing (re-verify is the
# safe direction), never as missed.
CODE_PATHS = ("core", ".claude", "mind_api", "CLAUDE.md", "conftest.py", "pytest.ini")
LAND_RANK = {"LANDED AS PLANNED": 0, "UNMEASURED": 1, "NOT AS PLANNED": 2}
LAND_RC = {"LANDED AS PLANNED": 0, "NOT AS PLANNED": 1, "UNMEASURED": 2}
FAULT_RC = 4   # a fault is never a verdict: 0, 1 and 2 each carry a meaning in this CLI
_IDENT ={"GIT_AUTHOR_NAME": "drain-plan", "GIT_AUTHOR_EMAIL": "drain-plan@localhost",
          "GIT_COMMITTER_NAME": "drain-plan", "GIT_COMMITTER_EMAIL": "drain-plan@localhost"}


def _run(argv, env=None):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, env=env)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace").strip()


def git(repo, *args, env=None):
    return _run(["git", "-C", repo, *args], env=env)


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def rev_commit(repo, name):
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", name + "^{commit}")
    sha = out.decode("ascii", "replace").strip()
    return sha if rc == 0 and OID_RE.match(sha) else None


def count_range(repo, rng):
    rc, out, _ = git(repo, "rev-list", "--count", rng)
    text = out.decode("ascii", "replace").strip()
    return int(text) if rc == 0 and text.isdigit() else None


def parse_merge_tree_z(rc, out):
    """Classify one `git merge-tree --write-tree --name-only -z` run.

    -> (status, tree_oid, conflicted_paths) with status clean | conflict | error.
    Measured on git 2.43: clean is `<oid>\\0`; a conflict is
    `<oid>\\0<name>\\0...\\0\\0<messages>` with rc 1; a bad ref exits 1 with
    NOTHING on stdout; unrelated histories exit 128. So the tree id on stdout,
    not the rc alone, is what licenses calling a run clean or conflicted.
    """
    fields = out.split(b"\0")
    oid = fields[0].decode("ascii", "replace")
    if not OID_RE.match(oid):
        return "error", None, []
    names = []
    for field in fields[1:]:
        if not field:
            break
        names.append(field.decode("utf-8", "replace"))
    if rc == 0 and not names:
        return "clean", oid, []
    if rc == 1:
        # Status over parse: rc 1 with no parsed name is still a conflicted merge.
        return "conflict", oid, names
    return "error", None, []


def parse_numstat_z(out):
    """`git diff --numstat -z --no-renames` -> [(added|None, deleted|None, path)].

    None is a binary row (`-\\t-\\tpath`): unmeasured, never zero."""
    rows = []
    for rec in out.split(b"\0"):
        if not rec:
            continue
        parts = rec.split(b"\t", 2)
        if len(parts) != 3:
            raise ValueError("numstat record without three fields: %r" % rec[:60])
        a, d, p = (x.decode("utf-8", "replace") for x in parts)
        rows.append((int(a) if a.isdigit() else None, int(d) if d.isdigit() else None, p))
    return rows


def dirty_paths(repo):
    """Uncommitted paths of this tree -> (set, "") or (None, why): unreadable is not clean."""
    rc, out, err = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if rc != 0:
        return None, err or "git status rc=%d" % rc
    recs = out.split(b"\0")
    paths, i = set(), 0
    while i < len(recs):
        rec = recs[i]
        i += 1
        if len(rec) < 4:
            continue
        paths.add(rec[3:].decode("utf-8", "replace"))
        if rec[:2].find(b"R") >= 0 or rec[:2].find(b"C") >= 0:
            i += 1  # rename/copy: the origin path is the next record
    return paths, ""


def surface_specs():
    """The daemon-surface pathspec, from the detector that owns it -> (list, "") or (None, why)."""
    try:
        from _runtime_bash import bash_cmd
        rc, out, err = _run(list(bash_cmd(SURFACE_SH, "--print-pathspec")))
    except Exception as e:  # noqa: BLE001 - unreadable is UNMEASURED, never an empty list
        return None, "%s: %s" % (type(e).__name__, e)
    specs = [x.strip() for x in out.decode("utf-8", "replace").splitlines() if x.strip()]
    if rc != 0 or not specs:
        # An EMPTY spec list would make `git diff -- ` match every path.
        return None, err or "mind-api-code-changed.sh --print-pathspec returned no entries"
    return specs, ""


def run_audit(repo, audit_py, base, tip, tree, path):
    cmd = [sys.executable, audit_py, "--repo", repo, "--path", path,
           "--pre", base, "--tip", tip, "--merged", tree, "--json"]
    rc, out, err = _run(cmd)
    try:
        rep = json.loads(out.decode("utf-8", "replace"))
        verdict = rep["verdict"]
    except (ValueError, KeyError, TypeError):
        return {"path": path, "verdict": "UNMEASURED",
                "reasons": ["audit helper rc=%d gave no verdict%s" % (rc, (": " + err[:80]) if err else "")]}
    if verdict not in ("CLEARS", "NOT CLEARED", "UNMEASURED"):
        return {"path": path, "verdict": "UNMEASURED", "reasons": ["unknown verdict %r" % (verdict,)]}
    return {"path": path, "verdict": verdict, "reasons": list(rep.get("reasons") or [])}


def audit_ledgers(repo, audit_py, base, tip, tree, rows):
    """By-record audit of each changed *.jsonl path that deletes lines (a path
    deleting none cannot have lost or altered a record). Paths past the cap are
    reported UNMEASURED, so a skipped audit can never read as a clear one."""
    paths = [p for _, d, p in rows if p.endswith(".jsonl") and d]
    out = [run_audit(repo, audit_py, base, tip, tree, p) for p in paths[:AUDIT_CAP]]
    if len(paths) > AUDIT_CAP:
        out.append({"path": "(%d more *.jsonl path(s))" % (len(paths) - AUDIT_CAP),
                    "verdict": "UNMEASURED", "reasons": ["not audited: cap %d per tip" % AUDIT_CAP]})
    return out


def measure_tip(repo, base, tip, specs, audit_py):
    """Preview merging `tip` into `base` (HEAD, or the preview commit of the
    earlier planned tips). Never raises on a git failure: it lands in `error`."""
    m = {"status": "error", "error": "", "tree": None, "conflicts": [], "paths": [],
         "added": 0, "deleted": 0, "binary": 0, "framework": 0, "fw_deleting": 0,
         "surface": [], "ledger": [], "wip": []}
    rc, out, err = git(repo, "merge-tree", "--write-tree", "--name-only", "-z", base, tip)
    status, tree, conflicts = parse_merge_tree_z(rc, out)
    if status == "error":
        m["error"] = err or "merge-tree rc=%d with no tree id on stdout" % rc
        return m
    m.update(status=status, tree=tree, conflicts=conflicts)
    if status == "conflict":
        return m  # the result tree embeds conflict markers: counts over it would mislead
    rc, out, err = git(repo, "diff", "--numstat", "-z", "--no-renames", base, tree)
    try:
        if rc != 0:
            raise ValueError("git diff --numstat rc=%d: %s" % (rc, err))
        rows = parse_numstat_z(out)
    except ValueError as e:
        m.update(status="error", error=str(e))
        return m
    m["paths"] = [p for _, _, p in rows]
    m["added"] = sum(a for a, _, _ in rows if a is not None)
    m["deleted"] = sum(d for _, d, _ in rows if d is not None)
    m["binary"] = sum(1 for a, _, _ in rows if a is None)
    fw = [(d, p) for _, d, p in rows if FRAMEWORK_RE.match(p)]
    m["framework"] = len(fw)
    m["fw_deleting"] = sum(1 for d, _ in fw if d)
    if specs is None:
        m["surface"] = None
    else:
        rc, out, _ = git(repo, "diff", "--name-only", "-z", "--no-renames", base, tree, "--", *specs)
        m["surface"] = [x.decode("utf-8", "replace") for x in out.split(b"\0") if x] if rc == 0 else None
    m["ledger"] = audit_ledgers(repo, audit_py, base, tip, tree, rows)
    try:
        from wip_commit_gate import unfinished
        m["wip"] = ["%s (%s)" % (sha[:10], paths[0]) for sha, _, paths in unfinished(repo, tip, [base])]
    except Exception:  # noqa: BLE001 - unread is a STOP in decide(), never a crash of the whole plan
        m["wip"] = None
    return m


def _names(items, cap=3):
    shown = ", ".join(items[:cap])
    return shown + (" (+%d more)" % (len(items) - cap) if len(items) > cap else "")


def decide(m, retrack, overlap, surface_why="", chain_err=""):
    """Pure verdict for one measured tip -> (verdict, reasons).

    retrack: the --check report's merge_retrack_real (-1 = UNMEASURED).
    overlap: sorted dirty paths this merge changes, or None when `git status` failed.
    Reasons are [{"code", "verdict", "text"}]; the strongest verdict decides."""
    reasons = []

    def add(code, verdict, text):
        reasons.append({"code": code, "verdict": verdict, "text": text})

    if chain_err:
        add("chain-broken", "STOP", "the preview chain is broken (%s): this preview is against HEAD "
            "only and may miss a conflict with the earlier planned tips" % chain_err)
    if m["status"] == "error":
        add("preview-failed", "STOP", "merge-tree preview failed (UNMEASURED, not a conflict): %s" % m["error"])
    elif m["status"] == "conflict":
        n = len(m["conflicts"])
        add("conflict", "STOP", "merge conflicts in %d path(s): %s; resolve by hand (--merge stops "
            "mid-merge) or carry" % (n, _names(m["conflicts"]) if n else "not listed by git"))
    else:
        if not m["paths"]:
            add("phantom", "CARRY", "the merge changes no path: the content is already at HEAD by "
                "another route. Do not merge; retirability is decided by the live row and ancestry "
                "(guard-3660)")
        if retrack > 0:
            add("retrack", "CARRY", "the merge re-adds %d ignored path(s) HEAD does not track "
                "(RE-TRACK, see --check): default disposition CARRY" % retrack)
        elif retrack < 0 and m["paths"]:
            add("retrack-unmeasured", "STOP", "the re-track check is UNMEASURED in the --check "
                "report: not read as clean")
        if overlap is None:
            add("dirty-unmeasured", "STOP", "uncommitted files could not be listed: overlap with "
                "this merge is UNMEASURED")
        elif overlap:
            add("dirty-overlap", "STOP", "the merge changes %d uncommitted file(s): %s; commit your "
                "own churn with explicit pathspecs (step 0) and re-plan" % (len(overlap), _names(overlap)))
        for rep in m["ledger"]:
            if rep["verdict"] != "CLEARS":
                add("ledger", "STOP", "ledger audit %s: %s (%s)" % (
                    rep["path"], rep["verdict"], "; ".join(rep["reasons"]) or "no reason given"))
        if m["wip"] is None:
            add("wip-unmeasured", "STOP", "the commits of this tip could not be read for unfinished changes")
        elif m["wip"]:
            add("wip", "STOP", "%d unfinished framework change(s), a commit titled wip: %s; its own Body takes it out "
                "(wip_commit_gate.py --take-out), and a push of main that holds it is refused" % (
                    len(m["wip"]), _names(m["wip"])))
        if m["surface"] is None:
            add("surface-unmeasured", "MERGE-VERIFY-FIRST", "daemon-surface classification is "
                "UNMEASURED (%s): verify the merged tree first" % (surface_why or "git diff failed"))
        elif m["surface"]:
            add("surface", "MERGE-VERIFY-FIRST", "the merge changes %d daemon-surface path(s): %s; "
                "verify the merged tree before the merge commit deploys it" % (
                    len(m["surface"]), _names(m["surface"])))
    verdict = max((r["verdict"] for r in reasons), key=RANK.get, default="MERGE")
    return verdict, reasons


def preview_commit(repo, tree, base, tip):
    """An unreferenced commit standing in for the merge, so the next tip is
    previewed against what the real merge would leave (its own parents)."""
    env = dict(os.environ, **_IDENT)
    rc, out, err = git(repo, "commit-tree", tree, "-p", base, "-p", tip,
                       "-m", "drain-plan preview (no ref points here)", env=env)
    sha = out.decode("ascii", "replace").strip()
    return (sha, "") if rc == 0 and OID_RE.match(sha) else (None, err or "git commit-tree rc=%d" % rc)


CHORE_RE = re.compile(r"^chore(?:\([^)]*\))?!?:")
LEDGER_RE = re.compile(r"^agents/.+\.jsonl$")
QUEUE_RE = re.compile(r"^agents/[^/]+/aspirations\.jsonl$")
PREFIX_CAP = 40


def tip_commits(repo, base, tip):
    """Non-merge commits of base..tip, newest first, as [(sha, is_goal)]; None on a git failure.
    A chore commit (`chore(...):` subject) is housekeeping, never a landing point of its own."""
    rc, out, _ = git(repo, "log", "--no-merges", "--format=%H%x09%s", "%s..%s" % (base, tip))
    if rc != 0:
        return None
    rows = []
    for line in out.decode("utf-8", "replace").splitlines():
        sha, _, subj = line.partition("\t")
        if OID_RE.match(sha):
            rows.append((sha, not CHORE_RE.match(subj)))
    return rows


def prefix_row(repo, t, base, specs, specs_why, dirty, audit_py, cap=PREFIX_CAP):
    """For a tip that STOPs on conflict, dirty-overlap or a wip commit: walk its goal commits newest
    first, one merge-tree each, to the first that merges clean, brings no wip commit AND (once ledger
    paths are held) overlaps no uncommitted file. READ-ONLY. Past `cap` candidates the row is UNMEASURED, never skipped.
    A merge at a sha brings its ancestry, so the row counts the chores below the prefix too."""
    row = {"ref": t["ref"], "tip": t["tip"], "prefix": None, "status": "none", "cap": cap,
           "walked": 0, "goals": 0, "chores": 0, "paths_outside_agents": [], "ledger_paths": [],
           "hold_paths": [], "verdict": None, "reasons": [], "ready": ""}
    commits = tip_commits(repo, base, t["tip"])
    if commits is None:
        row.update(status="UNMEASURED", why="git log of the tip failed")
        return row
    goal_shas = [s for s, is_goal in commits if is_goal]
    for sha in goal_shas[:cap]:
        row["walked"] += 1
        rc, out, _ = git(repo, "merge-tree", "--write-tree", "--name-only", "-z", base, sha)
        status, _tree, _conf = parse_merge_tree_z(rc, out)
        if status != "clean":
            continue
        m = measure_tip(repo, base, sha, specs, audit_py)
        if m["status"] != "clean" or m["wip"] != []:
            continue
        ledgers = sorted(p for p in m["paths"] if LEDGER_RE.match(p))
        held = {p for p in ledgers}
        overlap = None if dirty is None else sorted((set(m["paths"]) & dirty) - held)
        if overlap:
            continue  # an uncommitted non-ledger file: a shorter prefix may clear it
        verdict, reasons = decide(m, t["retrack"], overlap, specs_why)
        hold_paths = [p for p in ledgers if not QUEUE_RE.match(p)]
        ready = "bash core/scripts/worker-ref-consume.sh --merge %s --tip %s" % (t["ref"], sha)
        if ledgers:
            ready += " --hold" + "".join(" --hold-path %s" % p for p in hold_paths)
        n = [is_goal for s, is_goal in (tip_commits(repo, base, sha) or [])]
        row.update(prefix=sha, status="found", goals=sum(n), chores=len(n) - sum(n),
                   paths_outside_agents=sorted(p for p in m["paths"] if not p.startswith("agents/")),
                   ledger_paths=ledgers, hold_paths=hold_paths, verdict=verdict,
                   reasons=reasons, ready=ready)
        return row
    if len(goal_shas) > cap:
        row.update(status="UNMEASURED", why="no clean prefix in the newest %d of %d goal commits" % (cap, len(goal_shas)))
    return row


def pin_of(repo):
    """The worker-ref store as one digest: a later terminating re-read compares it."""
    rc, out, err = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/workers/")
    if rc != 0:
        return {"refs": None, "digest": None, "error": err or "for-each-ref rc=%d" % rc}
    lines = sorted(x for x in out.decode("utf-8", "replace").splitlines() if x)
    return {"refs": len(lines), "digest": hashlib.sha256("\n".join(lines).encode()).hexdigest()[:12]}


def base_state(repo, now):
    om = rev_commit(repo, "refs/remotes/origin/main")
    b = {"origin_main": om, "behind": None, "ahead": None, "fetched_min_ago": None, "fresh": None}
    if om:
        b["behind"] = count_range(repo, "HEAD..refs/remotes/origin/main")
        b["ahead"] = count_range(repo, "refs/remotes/origin/main..HEAD")
    if b["behind"] is not None:
        b["fresh"] = b["behind"] == 0
    rc, out, _ = git(repo, "rev-parse", "--git-path", "FETCH_HEAD")
    if rc == 0:
        p = out.decode("utf-8", "replace").strip()
        try:
            b["fetched_min_ago"] = int((now - os.path.getmtime(p if os.path.isabs(p) else os.path.join(repo, p))) // 60)
        except OSError:
            pass
    return b


def _is_ancestor(repo, sha, ref):
    rc, _, _ = git(repo, "merge-base", "--is-ancestor", sha, ref)
    return True if rc == 0 else (False if rc == 1 else None)


def _tip_ct(repo, sha):
    rc, out, _ = git(repo, "log", "-1", "--format=%ct", sha)
    text = out.decode("ascii", "replace").strip()
    return int(text) if rc == 0 and text.isdigit() else None


def partition(repo, refs_doc):
    """Split the report's rows -> (tips, held, unreadable, others). A row is a TIP
    exactly when the report says so: commits ahead, not this body, not superseded."""
    tips, held, unreadable, others = [], [], [], []
    for r in refs_doc.get("refs") or []:
        ref, tip = str(r.get("ref") or ""), str(r.get("tip_sha") or "")
        if not ref.startswith("refs/workers/") or not OID_RE.match(tip):
            unreadable.append({"ref": ref, "tip": tip, "why": "ref name or tip id is not usable"})
            continue
        if _int(r.get("unreadable"), 0):
            unreadable.append({"ref": ref, "tip": tip, "why": "the --check report could not read it"})
            continue
        row = {"ref": ref, "tip": tip, "commits_ahead": _int(r.get("commits_ahead"), 0),
               "age_h": _int(r.get("oldest_unlanded_age_h"), 0), "goal_ids": str(r.get("goal_ids") or ""),
               "retrack": _int(r.get("merge_retrack_real"), -1), "is_self": bool(_int(r.get("is_self"), 0))}
        if row["commits_ahead"] > 0 and not row["is_self"] and not r.get("superseded_by"):
            if r.get("carry") == "held":
                held.append({"ref": ref, "tip": tip, "owner_goal": str(r.get("carry_owner_goal") or "")})
            else:
                row["tip_ct"] = _tip_ct(repo, tip)
                tips.append(row)
        else:
            others.append(row)
    tips.sort(key=lambda t: (t["tip_ct"] is None, t["tip_ct"] or 0, t["ref"]))
    return tips, held, unreadable, others


def _split_z(out):
    return [x.decode("utf-8", "replace") for x in out.split(b"\0") if x]


def resolve_tree(repo, name):
    """A tree id for `name` (a tree id, or a commit whose tree is meant) -> oid or None."""
    if str(name).startswith("-"):
        return None  # an option, not a revision: never handed to rev-parse
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", str(name) + "^{tree}")
    oid = out.decode("ascii", "replace").strip()
    return oid if rc == 0 and OID_RE.match(oid) else None


def _oid_at(repo, rev, name):
    rc, out, _ = git(repo, "rev-parse", "--verify", "-q", "%s:%s" % (rev, name))
    oid = out.decode("ascii", "replace").strip()
    return oid if rc == 0 and OID_RE.match(oid) else None


def code_check(repo, tested, against):
    """Everything OUTSIDE agents/ of `against` (a rev or a tree id) against the tested tree.

    -> {"status": equal|differs|error, "non_agents": [...], "agents": [...], "subtrees": [...], "error"}.
    A diff that failed is `error`, never `equal`: an empty list from a failed run is not a clean read."""
    res = {"status": "error", "error": "", "non_agents": [], "agents": [], "subtrees": []}
    rc, out, err = git(repo, "diff", "--name-only", "-z", "--no-renames", tested, against,
                       "--", ".", ":(exclude)agents")
    if rc != 0:
        res["error"] = err or "git diff rc=%d" % rc
        return res
    res["non_agents"] = _split_z(out)
    rc, out, err = git(repo, "diff", "--name-only", "-z", "--no-renames", tested, against, "--", "agents")
    if rc != 0:
        res["error"] = err or "git diff (agents) rc=%d" % rc
        return res
    res["agents"] = _split_z(out)
    res["subtrees"] = [{"path": p, "against": _oid_at(repo, against, p), "tested": _oid_at(repo, tested, p)}
                       for p in CODE_PATHS]
    res["status"] = "differs" if res["non_agents"] else "equal"
    return res


_CLEARED = ("MERGE", "MERGE-VERIFY-FIRST")


def planned_block(plan):
    """What the plan cleared, what it refused, and the tree to verify: the landing check's input.

    `tree` is the preview of the LAST cleared tip. Previews are chained, so it is the cumulative
    result of merging every cleared tip in plan order onto `pre`."""
    cleared = [t for t in plan["tips"] if t["verdict"] in _CLEARED]
    refused = [{"ref": t["ref"], "tip": t["tip"], "verdict": t["verdict"]}
               for t in plan["tips"] if t["verdict"] not in _CLEARED]
    refused += [{"ref": h["ref"], "tip": h["tip"], "verdict": "HELD"} for h in plan["held"]]
    return {"pre": plan["head"],
            "merge": [{"ref": t["ref"], "tip": t["tip"], "verdict": t["verdict"]} for t in cleared],
            "refused": refused,
            "tree": cleared[-1]["preview"]["tree"] if cleared else None,
            "verify_first": any(t["verdict"] == "MERGE-VERIFY-FIRST" for t in cleared)}


def admission_of(repo, tested_arg, planned_tree):
    """Is the tree this plan would merge the tree somebody already verified? A tip that arrives
    between a verification and the merges rides on that verification when it changes no path
    outside agents/, and is verified again when it does (g-306-284 it508)."""
    a = {"given": tested_arg, "tested": resolve_tree(repo, tested_arg), "status": "error", "paths": [], "error": ""}
    if a["tested"] is None:
        a["error"] = "%r does not resolve to a tree" % (tested_arg,)
    elif planned_tree is None:
        a["status"] = "n/a"
    else:
        cc = code_check(repo, a["tested"], planned_tree)
        a.update(status=cc["status"], paths=cc["non_agents"], error=cc["error"])
    return a


def _default_retire_gate(repo, ref, now):
    """What `--retire`'s independent-signal gate says about this ref, read WITHOUT the origin
    reads: --retire re-reads those inside its own call (guard-5952) and stays the authority.
    A gate that cannot run reads CARRY, never RETIRE."""
    try:
        import worker_ref_retire_gate as rg
        parts = ref.split("/")
        res = rg.gate(repo, ref, parts[-2], parts[-1], now=now, check_remote=False)
        return {"verdict": res["verdict"], "code": res["code"], "line": rg.line_of(res)}
    except BaseException as e:  # noqa: BLE001 - SystemExit from a CLI-shaped helper included
        return {"verdict": "CARRY", "code": "gate-error", "line": "CARRY gate-error: " + type(e).__name__}


def build_plan(repo, refs_doc, audit_py, now=None, retire_gate=None, tested_tree=None):
    now = time.time() if now is None else now
    head = rev_commit(repo, "HEAD")
    tips, held, unreadable, others = partition(repo, refs_doc)
    plan = {"head": head, "base": base_state(repo, now), "pin": pin_of(repo), "tips": [],
            "held": held, "unreadable": unreadable, "retire_candidates": [], "warnings": [],
            "prefixes": []}
    specs, specs_why = surface_specs()
    dirty, dirty_why = dirty_paths(repo)
    if dirty is None:
        plan["warnings"].append("uncommitted files could not be listed (%s)" % dirty_why)
    om = plan["base"]["origin_main"]
    stale = plan["base"]["fresh"] is False
    base_rev, chain_err, chained = "HEAD", "", []
    for t in tips:
        m = measure_tip(repo, base_rev, t["tip"], specs, audit_py)
        overlap = None if dirty is None else sorted(set(m["paths"]) & dirty)
        verdict, reasons = decide(m, t["retrack"], overlap, specs_why, chain_err)
        shared = sorted({p for _, ps in chained for p in ps} & set(m["paths"]))
        t.update(verdict=verdict, reasons=reasons, preview=m, shared=shared,
                 landed_upstream=bool(stale and om and _is_ancestor(repo, t["tip"], om)))
        plan["tips"].append(t)
        if verdict == "STOP" and {r["code"] for r in reasons} & {"conflict", "dirty-overlap", "wip"}:
            plan["prefixes"].append(prefix_row(repo, t, base_rev, specs, specs_why, dirty, audit_py))
        if verdict in ("MERGE", "MERGE-VERIFY-FIRST"):
            sha, why = preview_commit(repo, m["tree"], base_rev, t["tip"])
            if sha:
                base_rev = sha
                chained.append((t["ref"], set(m["paths"])))
            else:
                chain_err = "no preview commit for %s: %s" % (t["ref"], why)
    if om:
        ask = retire_gate or _default_retire_gate
        for r in tips + others:
            if not r["is_self"] and _is_ancestor(repo, r["tip"], om):
                ct = _tip_ct(repo, r["tip"])
                plan["retire_candidates"].append({
                    "ref": r["ref"], "tip": r["tip"],
                    "tip_age_min": None if ct is None else max(0, int((now - ct) // 60)),
                    "gate": ask(repo, r["ref"], now)})
    plan["head_end"] = rev_commit(repo, "HEAD")
    plan["head_moved"] = plan["head_end"] != head
    plan["planned"] = planned_block(plan)
    if tested_tree is not None:
        plan["admission"] = admission_of(repo, tested_tree, plan["planned"]["tree"])
    counts = {v: 0 for v in RANK}
    for t in plan["tips"]:
        counts[t["verdict"]] += 1
    plan["summary"] = dict(counts, tips=len(plan["tips"]), held=len(held), unreadable=len(unreadable),
                           retire_candidates=len(plan["retire_candidates"]))
    return plan


def render(plan):
    b, s, pin = plan["base"], plan["summary"], plan["pin"]
    out = ["drain plan (READ-ONLY: nothing is merged, pushed or retired). HEAD %s, origin/main %s, "
           "behind=%s ahead=%s%s" % ((plan["head"] or "unresolved")[:12], (b["origin_main"] or "unresolved")[:12],
                                     b["behind"], b["ahead"],
                                     "" if b["fetched_min_ago"] is None else ", last fetch %d min ago" % b["fetched_min_ago"])]
    if b["fresh"] is False:
        out.append("  WARN STALE BASE: HEAD is %d commit(s) behind origin/main, so a tip's payload can read "
                   "larger than it is (guard-6051). Run `bash core/scripts/iteration-push.sh --no-push` and "
                   "re-plan before acting on this." % b["behind"])
    elif b["fresh"] is None:
        out.append("  WARN base freshness is UNMEASURED (origin/main does not resolve or could not be counted): "
                   "do not read this plan as current.")
    if plan["head_moved"]:
        out.append("  WARN HEAD moved from %s to %s while planning: re-run." % (
            (plan["head"] or "?")[:12], (plan["head_end"] or "?")[:12]))
    for w in plan["warnings"]:
        out.append("  WARN " + w)
    if not plan["tips"]:
        out.append("no outstanding TIP to plan.")
    else:
        out.append("tips in merge order (oldest tip first; each preview is chained onto the earlier MERGE tips):")
    for i, t in enumerate(plan["tips"], 1):
        m = t["preview"]
        out.append("  %d. %-18s %s  tip=%s  age=%dh%s" % (i, t["verdict"], t["ref"], t["tip"][:12], t["age_h"],
                                                         "  (already on origin/main: pull first)" if t["landed_upstream"] else ""))
        if m["status"] == "clean":
            ledger = "none" if not m["ledger"] else ", ".join("%s %s" % (r["verdict"], r["path"]) for r in m["ledger"])
            surface = "UNMEASURED" if m["surface"] is None else str(len(m["surface"]))
            out.append("       changes %d path(s) +%d/-%d lines; framework=%d (%d deleting lines); "
                       "daemon-surface=%s; ledger: %s" % (len(m["paths"]), m["added"], m["deleted"],
                                                          m["framework"], m["fw_deleting"], surface, ledger))
        if t["shared"]:
            out.append("       shares %d path(s) with an earlier planned tip (previewed chained): %s" % (
                len(t["shared"]), _names(t["shared"])))
        if t["goal_ids"]:
            out.append("       carries work naming: %s" % t["goal_ids"])
        for r in t["reasons"]:
            out.append("       - %s: %s" % (r["code"], r["text"]))
    for pr in plan["prefixes"]:
        if pr["status"] == "found":
            out.append("  prefix %s: %s lands clean at %s (%d goal commit(s), %d chore(s)); verdict %s; "
                       "outside agents/: %s; ledgers: %s\n       ready: %s" % (
                           pr["ref"], "its newest clean goal commit", pr["prefix"][:12], pr["goals"], pr["chores"],
                           pr["verdict"], _names(pr["paths_outside_agents"]) if pr["paths_outside_agents"] else "none",
                           _names(pr["ledger_paths"]) if pr["ledger_paths"] else "none", pr["ready"]))
        elif pr["status"] == "UNMEASURED":
            out.append("  prefix %s: UNMEASURED (%s; walked %d, cap %d)" % (pr["ref"], pr.get("why", "?"), pr["walked"], pr["cap"]))
        else:
            out.append("  prefix %s: no goal commit of the tip merges clean (walked %d)" % (pr["ref"], pr["walked"]))
    for h in plan["held"]:
        out.append("held on their exact tip (not previewed): %s tip=%s owner=%s" % (h["ref"], h["tip"][:12], h["owner_goal"] or "-"))
    for u in plan["unreadable"]:
        out.append("UNREADABLE (not planned): %s (%s)" % (u["ref"] or "?", u["why"]))
    if plan["retire_candidates"]:
        out.append("retire candidates (tip reachable from origin/main). gate = --retire's independent-signal gate "
                   "(tip clock + heartbeat carrier) read without the origin reads; --retire re-reads everything "
                   "inside its own call and is the authority, and an absent in_flight row alone is no licence "
                   "(guard-3660):")
        for c in plan["retire_candidates"]:
            out.append("  %s tip=%s age=%s gate: %s" % (
                c["ref"], c["tip"][:12], "?" if c["tip_age_min"] is None else "%dmin" % c["tip_age_min"],
                c["gate"]["line"]))
    pl = plan["planned"]
    if pl["merge"]:
        out.append("planned merge: %d tip(s) in plan order, chained preview tree %s%s" % (
            len(pl["merge"]), pl["tree"],
            "; verify THIS tree before the first merge (a tip reads MERGE-VERIFY-FIRST)" if pl["verify_first"] else ""))
    adm = plan.get("admission")
    if adm:
        if adm["status"] == "equal":
            out.append("tested-tree check: the planned tree has the SAME content outside agents/ as the tested tree %s: "
                       "the planned tips ride on that verification" % adm["tested"][:12])
        elif adm["status"] == "differs":
            out.append("tested-tree check: the planned tree DIFFERS from the tested tree %s in %d path(s) outside agents/ "
                       "(%s): verify the planned tree again before the first merge" % (
                           adm["tested"][:12], len(adm["paths"]), _names(adm["paths"])))
        elif adm["status"] == "n/a":
            out.append("tested-tree check: no tip is planned, so there is nothing to compare with the tested tree")
        else:
            out.append("tested-tree check: UNMEASURED (%s): do not treat the planned tips as verified" % adm["error"])
    if plan.get("saved_to"):
        out.append("plan saved: %s (merge with --drain --merge --plan that file; after the merges: --drain --landed "
                   "--plan that file)" % plan["saved_to"])
    ready = sum(1 for c in plan["retire_candidates"] if c["gate"]["verdict"] == "RETIRE")
    out.append("drain plan: %d tip(s): MERGE=%d MERGE-VERIFY-FIRST=%d CARRY=%d STOP=%d | held=%d unreadable=%d | "
               "retire-candidates=%d (gate RETIRE=%d) | base fresh=%s behind=%s ahead=%s | pin refs=%s sha256:%s | HEAD %s" % (
                   s["tips"], s["MERGE"], s["MERGE-VERIFY-FIRST"], s["CARRY"], s["STOP"], s["held"],
                   s["unreadable"], s["retire_candidates"], ready,
                   {True: "yes", False: "NO", None: "UNMEASURED"}[b["fresh"]], b["behind"], b["ahead"],
                   pin["refs"], pin["digest"], (plan["head"] or "unresolved")[:12]))
    return out


def _row_ok(r):
    return (isinstance(r, dict) and str(r.get("ref") or "").startswith("refs/workers/")
            and bool(OID_RE.match(str(r.get("tip") or ""))))


def _planned_usable(pl):
    """Is `pl` a saved plan's `planned` block, as the landing check and the merge step both need it?"""
    return bool(isinstance(pl, dict) and OID_RE.match(str(pl.get("pre") or "")) and isinstance(pl.get("merge"), list)
                and isinstance(pl.get("refused"), list) and all(_row_ok(r) for r in pl["merge"] + pl["refused"]))


def merge_rows(doc):
    """The tips `worker-ref-consume.sh --drain --merge --plan` merges -> (rows, why).

    `rows` is what the plan cleared (MERGE and MERGE-VERIFY-FIRST), in plan order, each {"ref", "tip", "verdict"};
    `why` is empty when the plan is usable and otherwise says what makes it unusable. A plan that recorded HEAD moving
    while it planned is refused the way the landing check reads it: its HEAD and its tree are not one snapshot, so
    what it cleared was not measured against one base. Reads the saved document only."""
    pl = doc.get("planned") if isinstance(doc, dict) else None
    if not _planned_usable(pl):
        return [], "the plan file has no usable 'planned' block (save one with --drain --save FILE)"
    if doc.get("head_moved"):
        return [], ("the plan recorded HEAD moving while it planned, so its HEAD and its tree are not one snapshot: "
                    "re-plan")
    return list(pl["merge"]), ""


def landed(repo, doc, tested_override=None):
    """The landing check -> a dict whose `verdict` is LANDED AS PLANNED, NOT AS PLANNED or UNMEASURED.

    Read-only. Three things must hold, each read from git and none taken from the caller's account
    of what was done: every tip the plan cleared is an ancestor of HEAD; no tip the plan refused
    was merged (one origin/main also holds arrived by a pull, which is not the reducer's act); and
    every path outside agents/ equals the tested tree, so the code that would deploy is the code
    that was verified. A read that failed is UNMEASURED, never a pass."""
    reasons = []

    def add(code, verdict, text):
        reasons.append({"code": code, "verdict": verdict, "text": text})

    pl = doc.get("planned") if isinstance(doc, dict) else None
    res = {"verdict": "UNMEASURED", "reasons": reasons, "head": rev_commit(repo, "HEAD"), "pre": None,
           "tested": None, "merge_total": 0, "merge_landed": 0, "refused_total": 0, "refused_merged": [],
           "code": None}
    if not _planned_usable(pl):
        add("plan-unusable", "UNMEASURED", "the plan file has no usable 'planned' block (save one with "
            "--drain --save FILE): nothing was compared")
        return res
    head = res["head"]
    res.update(pre=pl["pre"], merge_total=len(pl["merge"]), refused_total=len(pl["refused"]))
    if doc.get("head_moved"):
        add("plan-head-moved", "UNMEASURED", "the plan recorded HEAD moving while it planned, so its HEAD and its "
            "tree are not one snapshot: re-plan")
    if head is None:
        add("head-unresolved", "UNMEASURED", "HEAD does not resolve in this repository")
    else:
        pre_anc = _is_ancestor(repo, pl["pre"], head)
        if pre_anc is False:
            add("pre-not-ancestor", "NOT AS PLANNED", "the plan's HEAD %s is not an ancestor of HEAD now (%s): HEAD was "
                "reset or moved onto another line since the plan" % (pl["pre"][:12], head[:12]))
        elif pre_anc is None:
            add("pre-unreadable", "UNMEASURED", "could not tell whether the plan's HEAD %s is an ancestor of HEAD"
                % pl["pre"][:12])
        for r in pl["merge"]:
            a = _is_ancestor(repo, r["tip"], head)
            if a is True:
                res["merge_landed"] += 1
            elif a is False:
                add("tip-not-landed", "NOT AS PLANNED", "planned tip %s (%s) is not an ancestor of HEAD: it was not "
                    "merged. Merge it, or re-plan if you chose to carry it" % (r["ref"], r["tip"][:12]))
            else:
                add("tip-unreadable", "UNMEASURED", "could not tell whether planned tip %s (%s) is an ancestor of HEAD"
                    % (r["ref"], r["tip"][:12]))
        for r in pl["refused"]:
            a = _is_ancestor(repo, r["tip"], head)
            if a is None:
                add("refused-unreadable", "UNMEASURED", "could not tell whether refused tip %s (%s) is an ancestor of "
                    "HEAD" % (r["ref"], r["tip"][:12]))
            elif a and _is_ancestor(repo, r["tip"], "refs/remotes/origin/main") is not True:
                res["refused_merged"].append(r["ref"])
                add("refused-tip-merged", "NOT AS PLANNED", "the plan refused %s (%s, %s) and it is now an ancestor of "
                    "HEAD that origin/main does not hold: it was merged against the plan. Read what it brought before "
                    "the push" % (r["ref"], r["verdict"], r["tip"][:12]))
    given = tested_override or pl.get("tree")
    if given:
        res["tested"] = resolve_tree(repo, given)
        if res["tested"] is None:
            add("tested-unresolved", "UNMEASURED", "the tested tree %r does not resolve in this repository (a plan's "
                "tree is an unreferenced object: re-plan if it was collected)" % (given,))
    elif pl["merge"]:
        add("no-tested-tree", "UNMEASURED", "the plan cleared tips but names no tree to compare")
    if res["tested"] and head:
        cc = res["code"] = code_check(repo, res["tested"], head)
        if cc["status"] == "differs":
            add("code-differs", "NOT AS PLANNED", "%d path(s) outside agents/ differ from the tested tree %s: %s. The "
                "code that would deploy is not the code that was verified: verify again, or account for the "
                "difference, before the push" % (len(cc["non_agents"]), res["tested"][:12], _names(cc["non_agents"])))
        elif cc["status"] == "error":
            add("code-unmeasured", "UNMEASURED", "the comparison with the tested tree failed (%s)" % cc["error"])
    res["verdict"] = max((r["verdict"] for r in reasons), key=LAND_RANK.get, default="LANDED AS PLANNED")
    return res


def render_landed(res):
    cc = res["code"]
    measured = cc is not None and cc["status"] != "error"
    out = ["drain landing check (READ-ONLY): HEAD %s, plan HEAD %s, tested tree %s" % (
        (res["head"] or "unresolved")[:12], (res["pre"] or "unresolved")[:12], (res["tested"] or "none")[:12])]
    for r in res["reasons"]:
        out.append("  - %s: %s" % (r["code"], r["text"]))
    out.append("drain landed: %s | planned tips merged %d/%d | refused tips merged %d/%d | paths outside agents/ "
               "differing from the tested tree: %s | subtrees %s | agents paths differing: %s | HEAD %s" % (
                   res["verdict"], res["merge_landed"], res["merge_total"], len(res["refused_merged"]),
                   res["refused_total"], len(cc["non_agents"]) if measured else "not compared",
                   " ".join("%s=%s" % (s["path"], "EQUAL" if s["against"] == s["tested"] else "DIFFER")
                            for s in cc["subtrees"]) if measured else "not compared",
                   len(cc["agents"]) if measured else "not compared", (res["head"] or "unresolved")[:12]))
    return out


def _save_json(doc, path):
    """Write `doc` atomically (a temp file beside it, then os.replace) -> "" or why it failed."""
    tmp = "%s.tmp-%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, sort_keys=True) + "\n")
        os.replace(tmp, path)
        return ""
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return str(e)


def write_receipt(plan, root, now=None):
    """Keep a saved plan where a later reader can find it ( slice 3): <root>/<UTC stamp>/plan.json
    plus summary.txt (each tip's verdict, reasons and dirty paths, then the prefix rows). -> (dir, "") or ("", why)."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now))
    d = os.path.join(root, stamp)
    try:
        os.makedirs(d, exist_ok=False)
    except OSError as e:
        return "", str(e)
    lines = ["carrier drain plan receipt %s (HEAD %s)" % (stamp, (plan.get("head") or "unresolved")[:12])]
    for t in plan["tips"]:
        lines.append("%s %s tip=%s" % (t["verdict"], t["ref"], t["tip"][:12]))
        for r in t["reasons"]:
            lines.append("  - %s [%s]: %s" % (r["code"], r["verdict"], r["text"]))
    rendered = render(plan)
    lines += [l for l in rendered if l.lstrip().startswith("prefix ")] + [rendered[-1]]
    err = _save_json(plan, os.path.join(d, "plan.json"))
    if not err:
        try:
            with open(os.path.join(d, "summary.txt"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            err = str(e)
    return (d, "") if not err else ("", err)


def main(argv=None):
    try:
        return _main(argv)
    except Exception as e:  # noqa: BLE001 - a crash must not exit 1; SystemExit (a usage error) is not an Exception
        traceback.print_exc()
        print("drain FAULT: %s: %s; no verdict was reached, so exit %d is a fault and never a verdict"
              % (type(e).__name__, e, FAULT_RC), file=sys.stderr)
        return FAULT_RC


class _DrainParser(argparse.ArgumentParser):
    """A usage error exits FAULT_RC, not argparse's 2: `landed` reads 2 as UNMEASURED, `plan` as a refusal.

    error() is the one hook argparse calls for every usage error and --help never reaches it, so --help
    still exits 0. add_subparsers builds each sub-parser with the class of its parent: all three are covered.
    """

    def error(self, message):
        self.print_usage(sys.stderr)
        print("drain FAULT: UsageError: %s: %s; no verdict was reached, so exit %d is a fault and never a verdict"
              % (self.prog, message, FAULT_RC), file=sys.stderr)
        raise SystemExit(FAULT_RC)


def _main(argv):
    ap = _DrainParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--repo", required=True)
    p.add_argument("--refs-json", required=True)
    p.add_argument("--audit-py", required=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--tested-tree")
    p.add_argument("--save")
    p.add_argument("--receipt-root")
    lp = sub.add_parser("landed")
    lp.add_argument("--repo", required=True)
    lp.add_argument("--plan", required=True)
    lp.add_argument("--tested-tree")
    lp.add_argument("--json", action="store_true")
    mp = sub.add_parser("merge-rows")
    mp.add_argument("--plan", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "landed":
        try:
            saved = json.loads(open(args.plan, "rb").read().decode("utf-8"))
        except (OSError, ValueError) as e:
            print("drain landed REFUSED: the plan file did not parse (%s); nothing was compared" % e, file=sys.stderr)
            return 2
        res = landed(args.repo, saved, args.tested_tree)
        print(json.dumps(res, sort_keys=True) if args.json else "\n".join(render_landed(res)))
        return LAND_RC[res["verdict"]]
    if args.cmd == "merge-rows":
        try:
            saved = json.loads(open(args.plan, "rb").read().decode("utf-8"))
        except (OSError, ValueError) as e:
            print("drain merge REFUSED: the plan file did not parse (%s); nothing was merged" % e, file=sys.stderr)
            return 2
        rows, why = merge_rows(saved)
        if why:
            print("drain merge REFUSED: %s; nothing was merged" % why, file=sys.stderr)
            return 2
        for r in rows:
            print("%s\t%s\t%s" % (r["ref"], r["tip"], r.get("verdict") or ""))
        return 0
    try:
        raw = sys.stdin.buffer.read() if args.refs_json == "-" else open(args.refs_json, "rb").read()
        doc = json.loads(raw.decode("utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("refs"), list):
            raise ValueError("no refs list")
    except (OSError, ValueError) as e:
        print("drain plan REFUSED: the --json report did not parse (%s); nothing was planned" % e, file=sys.stderr)
        return 2
    plan = build_plan(args.repo, doc, args.audit_py, tested_tree=args.tested_tree)
    save_err = _save_json(plan, args.save) if args.save else ""
    if args.save and not save_err:
        plan["saved_to"] = os.path.abspath(args.save)
        if args.receipt_root:
            rdir, rerr = write_receipt(plan, args.receipt_root)
            if rerr:
                print("drain plan receipt NOT KEPT under %s (%s): the saved plan itself is fine" % (args.receipt_root, rerr),
                      file=sys.stderr)
            else:
                print("drain plan receipt kept: %s" % rdir, file=sys.stderr)
    print(json.dumps(plan, sort_keys=True) if args.json else "\n".join(render(plan)))
    if save_err:
        print("drain plan NOT SAVED to %s (%s): the landing check has nothing to read" % (args.save, save_err),
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
