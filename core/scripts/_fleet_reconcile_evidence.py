#!/usr/bin/env python3
"""_fleet_reconcile_evidence.py — per-file evidence for a PAUSED fleet merge.

Called by `fleet-reconcile-preflight.sh --evidence` (reconcile-fleet-fork
Phases 2.3 and 3). It replaces the 3-4 git calls per conflicted file the model
made by hand (three-way base diffs, the attribution log, the provenance probe)
with one JSON object covering every unmerged path. Choosing and writing each
resolution stays with the model.

READ-ONLY: no checkout, merge, add, stash, fetch or index write. Every git
call runs with GIT_OPTIONAL_LOCKS=0 (no opportunistic index refresh) and only
reads: rev-parse, ls-files -u, merge-base, log, rev-list, diff between
commits, ls-tree.

Never an empty list that reads as "no conflicts": a repository git cannot read
exits 1, and a repository with no merge in progress exits 3, each with an error
object on stdout and one line on stderr. A per-file field git could not compute
is null (`upstream_has_path` is "unknown") and named in `errors`.

The upstream side is MERGE_HEAD, the commit actually being merged.
`upstream_has_path` uses `git ls-tree`, not `git cat-file -e`: cat-file exits
128 for a missing path AND for a git fatal, so it cannot tell "absent" from
"could not read" (the rb-7517 false-zero); ls-tree exits 0 with no output for
a missing path and non-zero on a fatal.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

COMMITS_SHOWN = 20
STATUS_BY_STAGES = {
    (1, 2, 3): "UU", (2, 3): "AA", (1, 3): "DU", (1, 2): "UD",
    (2,): "AU", (3,): "UA", (1,): "DD",
}


class GitError(Exception):
    def __init__(self, args, rc, err):
        super().__init__(f"git {' '.join(args)} exited {rc}: {err.strip()[:300]}")
        self.rc = rc


def _git_env():
    env = dict(os.environ)
    env.update(GIT_OPTIONAL_LOCKS="0", MSYS_NO_PATHCONV="1", LC_ALL="C",
               GIT_TERMINAL_PROMPT="0")
    return env


def git(repo, *args):
    """Run a read-only git command; raise GitError on a non-zero exit."""
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                       env=_git_env())
    if p.returncode != 0:
        raise GitError(args, p.returncode, p.stderr.decode("utf-8", "replace"))
    return p.stdout.decode("utf-8", "replace")


def is_test_path(path):
    parts = path.split("/")
    base = parts[-1]
    return (any(d in ("tests", "test") for d in parts[:-1])
            or base.startswith("test_") or base.endswith("_test.py"))


def unmerged_paths(repo):
    """{path: sorted stages} from the index's unmerged entries (-z safe)."""
    stages = {}
    for rec in git(repo, "ls-files", "-u", "-z").split("\0"):
        if not rec:
            continue
        meta, path = rec.split("\t", 1)
        stages.setdefault(path, set()).add(int(meta.split()[2]))
    return {p: tuple(sorted(s)) for p, s in sorted(stages.items())}


def commits(repo, rng, path):
    """Newest-first commits in rng touching path, with each commit's file count."""
    out = git(repo, "log", f"-n{COMMITS_SHOWN}", "--format=%x1e%h%x1f%s",
              "--name-only", "--full-diff", "--diff-merges=first-parent",
              "--no-renames", rng, "--", path)
    rows = []
    for block in out.split("\x1e")[1:]:
        head, _, files = block.partition("\n")
        sha, _, subject = head.partition("\x1f")
        rows.append({"sha": sha, "subject": subject,
                     "files_touched": len([f for f in files.splitlines() if f.strip()])})
    return rows


def diffstat(repo, base, side, path):
    out = git(repo, "diff", "--numstat", "--no-renames", base, side, "--", path)
    added = deleted = 0
    binary = False
    for line in out.splitlines():
        a, d, _ = line.split("\t", 2)
        if a == "-":
            binary = True
        else:
            added += int(a)
            deleted += int(d)
    return {"added": added, "deleted": deleted, "binary": binary,
            "changed": bool(out.strip())}


def has_path(repo, rev, path):
    return bool(git(repo, "ls-tree", rev, "--", path).strip())


def evidence_for(repo, path, stages, base, merge_head, anchors, errors):
    entry = {"path": path, "status": STATUS_BY_STAGES.get(stages, "??"),
             "anchor": path in anchors, "is_test": is_test_path(path)}

    def field(name, fn, failed=None):
        try:
            entry[name] = fn()
        except GitError as e:
            entry[name] = failed
            errors.append({"path": path, "field": name, "rc": e.rc, "error": str(e)})

    field("local_commits", lambda: commits(repo, f"{base}..HEAD", path))
    field("local_commits_total", lambda: int(git(
        repo, "rev-list", "--count", f"{base}..HEAD", "--", path)))
    field("upstream_commits", lambda: commits(repo, f"{base}..{merge_head}", path))
    field("upstream_commits_total", lambda: int(git(
        repo, "rev-list", "--count", f"{base}..{merge_head}", "--", path)))
    field("local_diffstat", lambda: diffstat(repo, base, "HEAD", path))
    field("upstream_diffstat", lambda: diffstat(repo, base, merge_head, path))
    field("upstream_has_path", lambda: has_path(repo, merge_head, path), "unknown")
    return entry


def fail(code, message, **extra):
    print(json.dumps({"error": message, **extra}, indent=1))
    print(f"fleet-reconcile-preflight --evidence: {message}", file=sys.stderr)
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--branch", default="main")
    ap.add_argument("--anchors", default="", help="space-separated anchor paths")
    a = ap.parse_args(argv)
    repo, anchors = a.repo, set(a.anchors.split())
    try:
        git(repo, "rev-parse", "--git-dir")
        head = git(repo, "rev-parse", "--verify", "HEAD").strip()
        mh_file = os.path.join(repo, git(repo, "rev-parse", "--git-path",
                                         "MERGE_HEAD").strip())
    except (GitError, OSError) as e:
        return fail(1, f"cannot read the repository at {repo}: {e}")
    try:
        with open(mh_file, encoding="utf-8") as f:
            heads = [l.strip() for l in f if l.strip()]
    except FileNotFoundError:
        return fail(3, "no merge in progress (no MERGE_HEAD): --evidence reads the "
                    "unmerged paths of a merge paused on conflicts; before the merge, "
                    "read the plain preflight's conflict_preview", merge_in_progress=False)
    except OSError as e:
        return fail(1, f"cannot read {mh_file}: {e}")
    if len(heads) != 1:
        return fail(3, f"MERGE_HEAD names {len(heads)} heads; --evidence reads a "
                    "two-parent merge only", merge_in_progress=True)
    merge_head = heads[0]
    try:
        base = git(repo, "merge-base", "HEAD", merge_head).strip()
        unmerged = unmerged_paths(repo)
    except GitError as e:
        return fail(1, f"cannot read the paused merge: {e}", merge_in_progress=True)
    try:
        upstream_sha = git(repo, "rev-parse", "--verify", "-q",
                           f"origin/{a.branch}^{{commit}}").strip()
    except GitError:
        upstream_sha = None
    errors = []
    conflicts = [evidence_for(repo, p, s, base, merge_head, anchors, errors)
                 for p, s in unmerged.items()]
    print(json.dumps({
        "merge_in_progress": True, "head": head, "merge_head": merge_head,
        "merge_base": base,
        "merge_head_is_origin": (upstream_sha == merge_head) if upstream_sha else None,
        "unresolved_count": len(conflicts), "conflicts": conflicts, "errors": errors,
    }, indent=1))
    if not conflicts:
        print("fleet-reconcile-preflight --evidence: merge in progress, every "
              "conflicted path already resolved (staged)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
