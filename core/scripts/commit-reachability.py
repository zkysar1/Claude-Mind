#!/usr/bin/env python3
"""Commit-reachability triage — where does a cited commit ACTUALLY live?

Given a sha a goal/report cites as "landed", answer two questions in one pass:

  1. Is it reachable from the target ref (default origin/main)?
  2. If NOT, which ref namespace DOES contain it — and therefore what is the
     landing path?

WHY THIS EXISTS (gap-128, 3 encounters, all zeta 2026-08-11):
  g-115-3361  worker-ref hunk carry  — f21ded105 lived on
              refs/workers/alpha/7f7f3513, rescued into main as 824cf68aa
  g-326-133   unmerged PR            — 93fc5b1 sat on an OPEN mergeable PR
  g-115-5765  unmerged PR again      — plus a sign-off gate on the PR body

THE GAP THIS FILLS, AND WHAT IT DELIBERATELY DOES NOT DUPLICATE
(measured 2026-08-12, zeta, uname -r 6.8.0-137-generic):

  * `completed-not-committed-sweep.py` already implements remote-branch
    containment (tier 1) and unmerged-PR stranding (tier 2). It probes with
    `git branch -r --contains`, which enumerates refs/remotes/** ONLY, so it
    is STRUCTURALLY BLIND to refs/workers/**. Five such refs were live on
    origin at authoring time, including the two gap-128 names as stranded.
    That sweep is also a DETECTIVE over recently-completed goals; this is an
    on-demand probe for one sha at any time.
  * `/is-change-live` answers the DEPLOY-SURFACE question (is sha live on a
    running service / static deploy). Its own doc excludes repo-vs-main
    reachability. When you need "did it reach production", use that skill;
    when you need "where is it at all", use this one.

THE FAIL-SAFE DIRECTION IS THE WHOLE DESIGN (mirrors /is-change-live's
three-valued contract, which held under a real defect):
  A false STRANDED costs a redundant look — wasteful, safe.
  A false LANDED ENDS THE INVESTIGATION and lets a goal close on a claim that
  never landed (guard-3398), or sends an agent to spend a scarce resource
  against a build that cannot contain the fix (guard-3401).
  So NO unreadable signal may ever resolve to LANDED. Every probe that cannot
  run resolves to INCONCLUSIVE.

Read `verdict`, never the exit code. Exit 0 means THE PROBE RAN. A non-LANDED
verdict is deliberately not a non-zero exit — collapsing the verdicts into two
is how the distinction gets lost at the call site.

THE PEER-BOX LEG (opt-in, g-378-17820). A sha cited as "committed as 6eef376" and never
pushed lives in the clone of the box that made it. This clone cannot see that box, and
"not a commit object in this clone" reads exactly like "lost". --peer BOX=CLONE asks that
box, READ-ONLY, through the fleet reader boxlocal-read.sh (a fixed set of read modes, so no
string a caller passes can mutate a peer): a whole-file grep of CLONE/.git/logs/HEAD for the
sha and, per --peer-branch, a file read of the loose ref CLONE/.git/refs/heads/BRANCH. Peers
are asked ONLY when this clone lacks the object, and no existing caller passes --peer, so no
existing output changes shape.
  The reader's exit codes are the contract and the leg keeps them apart: rc 3 is UNREACHABLE
and says NOTHING about the artifact; rc 4 is "reached, and that FILE is not there" and
licenses no more than that. So no peer reading ever produces ABSENT (a box that was not asked
may hold the commit) or LANDED (this leg shows where a commit LIVES, not that it reached the
target ref). A peer that shows the sha makes the verdict STRANDED_PEER_BOX, naming the box,
the clone path and the reflog row (the committer identity is read past and never printed).
Every other outcome stays INCONCLUSIVE with each peer's reading attached under peer_box.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

# Verdicts, ordered most-to-least resolved.
LANDED = "LANDED"                          # ancestor of target ref — nothing to do
STRANDED_WORKER_REF = "STRANDED_WORKER_REF"  # only on refs/workers/** — hunk carry
STRANDED_REMOTE_BRANCH = "STRANDED_REMOTE_BRANCH"  # on a remote branch — PR merge
STRANDED_LOCAL_ONLY = "STRANDED_LOCAL_ONLY"  # exists locally, on no remote — push
STRANDED_PEER_BOX = "STRANDED_PEER_BOX"  # not in this clone; a peer box's clone holds it (--peer)
ABSENT = "ABSENT"                          # valid nowhere reachable — genuinely gone
INCONCLUSIVE = "INCONCLUSIVE"              # a probe could not run — NOT an answer

# The landing path each verdict implies. Deliberately imperative and short:
# the caller routes on this string, so vagueness here is a routing failure.
LANDING_PATH = {
    LANDED: "none — the commit is already reachable from the target ref",
    STRANDED_WORKER_REF: (
        "worker-ref hunk carry: read the diff off the worker ref and re-apply it "
        "onto a branch off the target ref, then land that. Do NOT cherry-pick the "
        "worker commit wholesale — worker refs carry unrelated co-resident work."
    ),
    STRANDED_REMOTE_BRANCH: (
        "branch/PR merge: find the PR for the containing branch and merge it. "
        "Resolve any sign-off gate named in the PR body against the GOVERNING "
        "record first (a named gate may have expired). Merge with --merge, never "
        "--squash/--rebase — downstream sweeps test SHA containment (guard-3465)."
    ),
    STRANDED_LOCAL_ONLY: (
        "push: the commit exists in this clone and on no remote ref at all. "
        "Push the containing branch before anything can consume it."
    ),
    STRANDED_PEER_BOX: (
        "peer-box carry: the commit exists in a clone on another fleet box and in no ref this "
        "clone can see. First look the FULL sha up on the remote, and fetch here and re-run: a "
        "pushed commit reads LANDED. Only when the remote has no such commit, push it FROM that "
        "box (this tool only reads), or read the diff there and re-apply it onto a branch off "
        "the target ref. Do NOT redo the work from the citation alone, and do not route it to "
        "this clone: the box named in reason is where it lives, and its author owes the push "
        "(guard-5523)."
    ),
    ABSENT: (
        "none available from here — the sha is reachable from no ref this clone "
        "can see. Re-fetch, or treat the citation as unverified (guard-3320: do "
        "NOT redo work on the strength of an unreachable sha)."
    ),
    INCONCLUSIVE: "unknown — a probe failed; fix the probe before routing",
}


def _git(repo: str, *args: str, timeout: int = 60):
    """Run a git command. Returns (rc, stdout, stderr) — never raises."""
    try:
        p = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True, text=True, timeout=timeout,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {timeout}s"
    except Exception as exc:  # pragma: no cover - defensive
        return -1, "", f"{type(exc).__name__}: {exc}"


def object_exists(repo: str, sha: str) -> bool:
    """True iff `sha` names a commit object in this clone."""
    rc, out, _ = _git(repo, "cat-file", "-t", sha)
    return rc == 0 and out == "commit"


def is_ancestor(repo: str, sha: str, ref: str):
    """Three-valued ancestry test.

    Returns True / False / None. The None is the entire point and is the
    single most-copied defect in this family (/is-change-live's Restricted
    Operations #2): `merge-base --is-ancestor` returns rc=1 for a genuine
    "not an ancestor" and rc=128 when an argument is not a known object.
    Code that tests only `rc != 0` reports an UNFETCHED sha as "not landed",
    which is a false negative pointing at the destructive direction once a
    caller inverts it. rc=128 is NOT an answer -> None -> INCONCLUSIVE.
    """
    rc, _, _ = _git(repo, "merge-base", "--is-ancestor", sha, ref)
    if rc == 0:
        return True
    if rc == 1:
        return False
    return None


def containing_refs(repo: str, sha: str, pattern: str):
    """Refs matching `pattern` from which `sha` is reachable.

    Uses `for-each-ref --contains`, NOT `branch -r --contains`. That choice is
    the reason this script exists: `branch -r` enumerates refs/remotes/** only,
    so refs/workers/** is invisible to it no matter how the pattern is written.
    """
    rc, out, _ = _git(
        repo, "for-each-ref", "--contains", sha, "--format=%(refname)", pattern
    )
    if rc != 0:
        return None  # unreadable -> caller must not treat as "no refs"
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def fetch_worker_refs(repo: str, remote: str, namespace: str):
    """Mirror remote worker refs locally so containment can be tested.

    Containment needs the ref TIP OBJECT present locally; `ls-remote` alone
    only proves the ref exists. Returns (ok, detail).
    """
    rc, _, err = _git(
        repo, "fetch", "--quiet", remote,
        f"+refs/{namespace}/*:refs/remotes/_reach_{namespace}/*",
        timeout=180,
    )
    return (rc == 0), (err or "")


# Peer-box leg readings (opt-in, see the module docstring). One word per reading, so a caller
# never parses prose to tell "the box said no" from "the box said nothing".
PEER_SEEN = "SEEN"                    # a reflog row names the sha as a HEAD position
PEER_NOT_IN_REFLOG = "NOT_IN_REFLOG"  # the whole reflog was searched; not a HEAD position in it
PEER_TIP_EQUALS = "TIP_EQUALS"        # the branch's loose ref IS the sha
PEER_TIP_DIFFERS = "TIP_DIFFERS"      # the branch moved on; says nothing about ancestry
PEER_UNREACHABLE = "UNREACHABLE"      # reader rc 3: says NOTHING about the artifact
PEER_FILE_ABSENT = "FILE_ABSENT"      # reader rc 4: reached, and THAT FILE is not there
PEER_ERROR = "ERROR"                  # the read could not run, or its output was unreadable

_SHA_CITE = re.compile(r"[0-9a-f]{7,40}")
_SHA_FULL = re.compile(r"[0-9a-f]{40}")
_BOX_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_BRANCH_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def parse_peer(spec: str):
    """BOX=CLONE -> (box, clone). Raises ValueError on anything else.

    CLONE must be an ABSOLUTE path on that box: the reader refuses a relative one, because
    its rc 4 against a path resolved from an unknown working directory would not mean absent.
    """
    box, sep, clone = (spec or "").partition("=")
    box, clone = box.strip(), clone.strip()
    if not sep or not _BOX_NAME.fullmatch(box) or not clone.startswith("/"):
        raise ValueError(f"--peer wants BOX=/absolute/clone/path, got {spec!r}")
    return box, (clone.rstrip("/") or "/")


def default_boxlocal_read():
    """$WORLD_PATH/scripts/boxlocal-read.sh when that file exists, else None.

    The world store is an external path; sourcing core/scripts/_paths.sh exports WORLD_PATH.
    """
    root = os.environ.get("WORLD_PATH", "")
    path = os.path.join(root, "scripts", "boxlocal-read.sh") if root else ""
    return path if path and os.path.isfile(path) else None


def _boxlocal(script: str, box: str, mode: str, path: str, pattern=None, lines=None,
              timeout: int = 90):
    """One read-only call of the fleet reader. Returns (rc, stdout, stderr); never raises.

    rc -1 = the call could not run at all. The reader's own codes are its contract:
    0 read, 2 usage, 3 UNREACHABLE (nothing about the artifact), 4 reached and absent.
    """
    args = ["--box", box, "--mode", mode, "--path", path]
    if pattern is not None:
        args += ["--pattern", pattern]
    if lines is not None:
        args += ["--lines", str(lines)]
    try:
        # guard-580: never a bare "bash" argv[0]. The import sits inside the try so a
        # missing helper reads as "the call could not run" (rc -1), never as a raise.
        from _runtime_bash import bash_cmd
        p = subprocess.run(bash_cmd(script, *args), capture_output=True, text=True,
                           errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout after {timeout}s"
    except Exception as exc:  # pragma: no cover - defensive
        return -1, "", f"{type(exc).__name__}: {exc}"


def _peer_read_failure(rc: int, err: str, what: str):
    """(status, detail) for a reader rc that is not a successful read; None when rc is 0."""
    if rc == 0:
        return None
    if rc == 3:
        return PEER_UNREACHABLE, (
            "reader rc 3: no route to the box, or the read failed after it was reached. "
            "Says NOTHING about whether the commit is there.")
    if rc == 4:
        return PEER_FILE_ABSENT, (
            f"reader rc 4: the box answered and {what} is not there (wrong clone path, a bare "
            "or linked-worktree clone, or a packed ref). That is the only absence this read "
            "licenses, and it is about that file, not about the commit.")
    return PEER_ERROR, (err or f"reader rc {rc}")[:200]


def parse_reflog_row(line: str):
    """One .git/logs/HEAD row -> {old, new, when, subject}, or None when it is not a row.

    Row shape: <old> <new> <ident> <epoch> <tz> TAB <subject>. The identity (a name and an
    address) is read past and never returned: a verdict is pasted into goal notes and board
    posts, and a committer's address does not belong in them.
    """
    head, _, subject = line.partition("\t")
    toks = head.split(" ")
    if (len(toks) < 5 or not _SHA_FULL.fullmatch(toks[0].lower())
            or not _SHA_FULL.fullmatch(toks[1].lower())):
        return None
    try:
        when = datetime.fromtimestamp(int(toks[-2]), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        when = ""
    return {"old": toks[0].lower(), "new": toks[1].lower(), "when": when,
            "subject": subject.strip()}


def read_peer_reflog(script: str, box: str, clone: str, sha: str, timeout: int,
                     max_rows: int = 20) -> dict:
    """Search a peer clone's HEAD reflog for sha: the WHOLE file, by a fixed-string grep run
    on the peer, never a window of its tail. Never raises."""
    path = f"{clone.rstrip('/')}/.git/logs/HEAD"
    rec = {"source": "reflog", "path": path}
    rc, out, err = _boxlocal(script, box, "grep", path, pattern=sha, lines=max_rows,
                             timeout=timeout)
    rec["rc"] = rc
    bad = _peer_read_failure(rc, err, "the reflog file")
    if bad:
        rec["status"], rec["detail"] = bad
        return rec
    first, _, rest = out.partition("\n")
    m = re.fullmatch(r"count=(\d+)", first.strip())
    if not m:
        rec["status"] = PEER_ERROR
        rec["detail"] = "unreadable reader output: no count= line"
        return rec
    rows = []
    for ln in rest.splitlines():
        row = parse_reflog_row(ln)
        if row is None:
            continue
        side = ("new" if row["new"].startswith(sha)
                else "old" if row["old"].startswith(sha) else None)
        if side:
            row["matched"] = side
            rows.append(row)
    rec["lines_mentioning"] = int(m.group(1))
    if rows:
        rec["status"] = PEER_SEEN
        rec["row"] = rows[0]
        rec["rows_shown"] = len(rows)
        return rec
    rec["status"] = PEER_NOT_IN_REFLOG
    mention = ("no row mentions the sha" if rec["lines_mentioning"] == 0 else
               f"{rec['lines_mentioning']} row(s) mention it in their text, none as a HEAD position")
    rec["detail"] = (f"the whole reflog was searched: {mention}. A reflog records HEAD moves "
                     "only: a commit that was fetched, made in another worktree or already "
                     "expired from it reads the same.")
    return rec


def read_peer_branch(script: str, box: str, clone: str, branch: str, sha: str,
                     timeout: int) -> dict:
    """Read one LOOSE branch ref on a peer clone and compare its tip with sha. Never raises."""
    path = f"{clone.rstrip('/')}/.git/refs/heads/{branch}"
    rec = {"source": "branch", "branch": branch, "path": path}
    rc, out, err = _boxlocal(script, box, "file", path, timeout=timeout)
    rec["rc"] = rc
    bad = _peer_read_failure(rc, err, "that ref file")
    if bad:
        rec["status"], rec["detail"] = bad
        return rec
    tip = out.strip().lower()
    if not _SHA_FULL.fullmatch(tip):
        rec["status"] = PEER_ERROR
        rec["detail"] = "the ref file does not hold a sha (a symbolic ref?)"
        return rec
    rec["tip"] = tip
    if tip.startswith(sha):
        rec["status"] = PEER_TIP_EQUALS
    else:
        rec["status"] = PEER_TIP_DIFFERS
        rec["detail"] = "the branch moved on; that says nothing about whether sha is behind it"
    return rec


def ask_peers(peers, sha: str, branches, script: str, timeout: int) -> list:
    """Ask each (box, clone) in order, one record per peer. Never raises."""
    asked = []
    for box, clone in peers:
        rec = {"box": box, "clone": clone,
               "reflog": read_peer_reflog(script, box, clone, sha, timeout),
               "branches": [read_peer_branch(script, box, clone, b, sha, timeout)
                            for b in branches]}
        rec["seen"] = (rec["reflog"]["status"] == PEER_SEEN
                       or any(b["status"] == PEER_TIP_EQUALS for b in rec["branches"]))
        asked.append(rec)
    return asked


def _apply_peer_leg(result: dict, sha: str, peers, branches, script, timeout: int) -> None:
    """Fold the peer readings into result, which holds the clone-lacks-the-object INCONCLUSIVE.

    Only a SEEN peer changes the verdict, and only to STRANDED_PEER_BOX. Nothing a peer says
    ever produces ABSENT (a box that was not asked may hold it) or LANDED (this leg shows where
    a commit LIVES, not that it reached the target ref).
    """
    cite = sha.strip().lower()
    if not _SHA_CITE.fullmatch(cite):
        result["peer_box"] = {"asked": [], "skipped": (
            "the cited value is not a 7 to 40 character hex sha, so there is nothing to "
            "search a peer reflog for")}
        return
    script = script or default_boxlocal_read()
    if not script or not os.path.isfile(script):
        result["peer_box"] = {"asked": [], "skipped": (
            "no reader script: pass --boxlocal-read PATH, or source core/scripts/_paths.sh "
            "first so WORLD_PATH names the world store holding scripts/boxlocal-read.sh")}
        result["reason"] += (" Peer boxes were requested but could not be asked: "
                             + result["peer_box"]["skipped"] + ".")
        return
    asked = ask_peers(peers, cite, branches, script, timeout)
    result["peer_box"] = {"asked": asked}
    seen = [a for a in asked if a["seen"]]
    if not seen:
        parts = []
        for a in asked:
            bits = [f"reflog {a['reflog']['status']}"]
            bits += [f"branch {b['branch']} {b['status']}" for b in a["branches"]]
            parts.append(f"{a['box']}: " + ", ".join(bits))
        result["reason"] += (
            " Peer boxes asked, read-only: " + "; ".join(parts) + ". None shows it, and none "
            "of that is ABSENT: an unreachable box says nothing, a reflog records HEAD moves "
            "only, and a box that was not asked may hold the commit.")
        return
    first = seen[0]
    rl = first["reflog"]
    if rl["status"] == PEER_SEEN:
        row = rl["row"]
        when = row["when"] or "an unreadable time"
        subject = row["subject"][:80]
        where = (f"its HEAD reflog ({rl['path']}) has the row {row['old'][:8]}..{row['new'][:8]} "
                 f"at {when}, subject '{subject}', matching on its {row['matched']} sha")
    else:
        tip = next(b for b in first["branches"] if b["status"] == PEER_TIP_EQUALS)
        where = f"its branch {tip['branch']} ({tip['path']}) is exactly that commit"
    more = len(seen) - 1
    extra = f" {more} more peer box(es) hold it too." if more else ""
    result["verdict"] = STRANDED_PEER_BOX
    result["landed"] = False
    result["reason"] = (
        f"{sha} is not a commit object in this clone, but box {first['box']} holds it, in the "
        f"clone at {first['clone']}: {where}.{extra} This clone cannot see that box, so the "
        "commit is on no ref here. That does NOT show it was never pushed: the remote may "
        "hold it (fetch and re-run: a pushed commit reads LANDED).")
    result["landing_path"] = LANDING_PATH[STRANDED_PEER_BOX]


def triage(repo: str, sha: str, target_ref: str = "origin/main",
           remote: str = "origin", worker_namespace: str = "workers",
           do_fetch: bool = True, peers=None, peer_branches=None,
           boxlocal_read=None, peer_timeout: int = 90) -> dict:
    """Classify where `sha` lives and what the landing path is."""
    result = {
        "sha": sha,
        "repo": repo,
        "target_ref": target_ref,
        "verdict": INCONCLUSIVE,
        "landed": None,
        "reason": "",
        "containing_refs": {},
        "fetch": {"attempted": do_fetch, "ok": None, "detail": ""},
    }

    rc, _, err = _git(repo, "rev-parse", "--git-dir")
    if rc != 0:
        result["reason"] = f"not a git repository: {err or repo}"
        return result

    if do_fetch:
        ok, detail = fetch_worker_refs(repo, remote, worker_namespace)
        result["fetch"]["ok"] = ok
        result["fetch"]["detail"] = detail
        # A failed worker-ref fetch is NOT fatal: the object may already be
        # present, and the target-ref test below is independent of it. But it
        # is recorded, because a STRANDED verdict reached without it may have
        # missed the namespace that actually contains the commit.

    if not object_exists(repo, sha):
        # Deliberately NOT "ABSENT". An object this clone has never fetched and
        # an object that exists nowhere are indistinguishable from here, and
        # only one of them is an answer.
        result["reason"] = (
            f"{sha} is not a commit object in this clone — fetch it and retry. "
            "Not reported as ABSENT: unfetched and nonexistent look identical "
            "from here, and only one is an answer."
        )
        if peers:
            _apply_peer_leg(result, sha, peers, peer_branches or [], boxlocal_read,
                            peer_timeout)
        return result

    anc = is_ancestor(repo, sha, target_ref)
    if anc is None:
        result["reason"] = (
            f"ancestry test against {target_ref} could not run (is the ref "
            "present in this clone?) — rc was neither 0 nor 1"
        )
        return result
    if anc is True:
        result["verdict"] = LANDED
        result["landed"] = True
        result["reason"] = f"{sha} is an ancestor of {target_ref}"
        result["landing_path"] = LANDING_PATH[LANDED]
        return result

    # Not an ancestor. Locate it. Order matters: worker refs are checked FIRST
    # because they are the namespace every neighbouring tool is blind to, and a
    # commit can legitimately sit in both (a worker ref whose tip was later
    # pushed to a branch) — the more specific landing path wins.
    worker = containing_refs(repo, sha, f"refs/remotes/_reach_{worker_namespace}/")
    local_worker = containing_refs(repo, sha, f"refs/{worker_namespace}/")
    remote_branches = containing_refs(repo, sha, "refs/remotes/")
    local_branches = containing_refs(repo, sha, "refs/heads/")

    if any(v is None for v in (worker, local_worker, remote_branches, local_branches)):
        result["reason"] = "one or more ref enumerations failed — cannot classify"
        return result

    # `refs/remotes/` is a superset that includes our mirrored worker namespace;
    # subtract it so a worker-only commit is never miscounted as branch-landed.
    mirror_prefix = f"refs/remotes/_reach_{worker_namespace}/"
    remote_branches = [r for r in remote_branches if not r.startswith(mirror_prefix)]

    all_worker = sorted(set(worker) | set(local_worker))
    result["containing_refs"] = {
        "worker": all_worker,
        "remote_branches": remote_branches,
        "local_branches": local_branches,
    }
    result["landed"] = False

    if all_worker:
        result["verdict"] = STRANDED_WORKER_REF
        result["reason"] = (
            f"not an ancestor of {target_ref}; reachable from {len(all_worker)} "
            f"worker ref(s): {', '.join(all_worker[:3])}"
            f"{' ...' if len(all_worker) > 3 else ''}. Neighbouring tools that "
            "probe with `git branch -r --contains` CANNOT see this."
        )
    elif remote_branches:
        result["verdict"] = STRANDED_REMOTE_BRANCH
        result["reason"] = (
            f"not an ancestor of {target_ref}; reachable from "
            f"{len(remote_branches)} remote branch(es): "
            f"{', '.join(remote_branches[:3])}"
            f"{' ...' if len(remote_branches) > 3 else ''}"
        )
    elif local_branches:
        result["verdict"] = STRANDED_LOCAL_ONLY
        result["reason"] = (
            f"not an ancestor of {target_ref}; reachable only from local "
            f"branch(es): {', '.join(local_branches[:3])} — never pushed"
        )
    else:
        result["verdict"] = ABSENT
        result["reason"] = (
            f"{sha} is a valid object but reachable from NO ref in this clone "
            "(dangling, or its only ref was deleted)"
        )

    result["landing_path"] = LANDING_PATH[result["verdict"]]
    return result


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Triage where a cited commit actually lives; classify its landing path."
    )
    ap.add_argument("--sha", required=True, help="the commit a goal/report cites as landed")
    ap.add_argument("--repo", default=".", help="path to the local clone (default: cwd)")
    ap.add_argument("--target-ref", default="origin/main",
                    help="the ref it is supposed to have reached (default: origin/main)")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--worker-namespace", default="workers",
                    help="ref namespace for worker refs, without refs/ (default: workers)")
    ap.add_argument("--no-fetch", action="store_true",
                    help="skip mirroring remote worker refs (offline / already fetched)")
    ap.add_argument("--peer", action="append", default=[], metavar="BOX=CLONE",
                    help="ask this fleet box, read-only, whether its clone at the ABSOLUTE path "
                         "CLONE holds the sha; asked only when this clone lacks the object; "
                         "repeatable")
    ap.add_argument("--peer-branch", action="append", default=[], metavar="BRANCH",
                    help="also read each peer's loose ref refs/heads/BRANCH; repeatable")
    ap.add_argument("--boxlocal-read", default=None, metavar="PATH",
                    help="the fleet reader script (default: $WORLD_PATH/scripts/boxlocal-read.sh)")
    ap.add_argument("--peer-timeout", type=int, default=90, metavar="SECONDS",
                    help="cap on each single peer read (default 90)")
    args = ap.parse_args()
    peers = []
    for spec in args.peer:
        try:
            peers.append(parse_peer(spec))
        except ValueError as exc:
            ap.error(str(exc))
    for b in args.peer_branch:
        if not _BRANCH_NAME.fullmatch(b) or ".." in b:
            ap.error(f"--peer-branch wants a plain branch name, got {b!r}")
    if args.peer_branch and not peers:
        ap.error("--peer-branch needs at least one --peer")
    if args.peer_timeout < 1:
        ap.error("--peer-timeout must be at least 1 second")

    out = triage(
        repo=args.repo, sha=args.sha, target_ref=args.target_ref,
        remote=args.remote, worker_namespace=args.worker_namespace,
        do_fetch=not args.no_fetch,
        peers=peers, peer_branches=args.peer_branch, boxlocal_read=args.boxlocal_read,
        peer_timeout=args.peer_timeout,
    )
    print(json.dumps(out))
    # Exit 0 whenever the probe RAN. See the module docstring: the verdict is
    # the output, and a non-LANDED verdict is not an error.
    return 0


if __name__ == "__main__":
    sys.exit(main())
