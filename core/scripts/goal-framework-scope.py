#!/usr/bin/env python3
"""goal-framework-scope -- which framework files did ONE goal touch? (sq-018 step 1)

The sq-018 Verify-Learning Maintenance Spark asks whether a goal's work suggests a new
/verify-learning check. Step 1 scopes that question to the framework files THIS goal
touched. The scope used to be about 100 lines of bash and commentary inside
aspirations-spark/SKILL.md that every deep goal re-read; the same logic lives here.

    bash core/scripts/goal-framework-scope.sh <goal-id> [--started-at ISO] [--json]

Text output: the framework files, one per line, then annotation lines. EMPTY stdout
means the goal touched no framework file, and sq-018 skips. Exit 0 on any answer
(empty included), 2 on usage or when nothing here can answer (no git work tree and no
--started-at) -- a scope that cannot be computed is never reported as an empty scope.

Branch (a), the goal's OWN commits. iteration-commit.sh stamps every subject as
`type(goal-id): title`, so git history IS the per-goal commit ledger (the same
resolution post-state-update-gate.sh uses). `diff-tree` on a merge emits nothing by
design, so a merge cannot leak a partner's files in.
  - SUBJECT-ONLY MATCH (g-115-5406). `git log --grep` matches the whole message, and
    the verify-learning check-naming convention routinely quotes `(<goal-id>):` in a
    body (measured: a different goal's commit matched on body line 12 and contributed
    a framework file). The --grep stays as a cheap superset prefilter; each hit is
    re-tested against its SUBJECT, so only a true subject hit survives.
  - NO `--since`: it is a traversal cutoff, not a filter -- one old-dated tip silently
    empties the result, and empty takes the wrong branch (guard-4539). The 48h window
    is applied to the committer time of each listed commit instead.
  - RECURRING GOALS match more than one commit: the id is reused every cycle, so the
    48h window spans several runs. On a SHARED recurring goal those runs can be other
    agents' closes (g-115-1538; g-001-07 surfaced a partner's `.claude/rules/self.md`
    while this iteration edited no framework file). The bound is single-GOAL, not
    single-agent. So every matched commit is printed with its author and date
    (`SHA <sha12> <author> <date>`), the discriminator the skill used to ask for by
    hand: a framework file whose commit is not this iteration's is declined.

Branch (b), no commit yet. Legitimate: guard-1320 fires the spark inline after verify,
before state-update runs iteration-commit. The working tree vs HEAD (plus untracked
files) is this goal's scope PLUS whatever a previous goal left uncommitted, and the two
are not separable by path or by author (g-115-4157). mtime separates them: a framework
file whose mtime is not newer than the goal's `started_at` is printed as
`PRIOR-GOAL (mtime < <stamp>) -- this goal did NOT touch it: <file>`. PARTITION, DO
NOT FILTER: dropping those files would turn a loud over-fire into a silent skip (the
guard-2001 failure direction), so every file is still reported and the prior ones are
labelled.

Branch (c), no work tree (a box without git, or an installed copy). With --started-at,
the framework files WRITTEN since then, by the same mtime rule: one agent works there.

Never scope on a reflog-relative range (guard-2001): after a merge it reports a
partner's files, before this goal's commit the previous goal's.

The framework set is core/scripts, core/config, mind_api/src, .claude/skills,
.claude/rules and .claude/settings.json, capped at 20 files (`truncated` says so).
world/ and meta/ are NOT covered and no git command can cover them: they are external,
gitignored paths (rb-5942 has the falsified alternatives).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import subprocess
import sys
import time

FRAMEWORK_RE = re.compile(
    r"^(core/(scripts|config)|mind_api/src|\.claude/(skills|rules)|\.claude/settings\.json)")
FRAMEWORK_ROOTS = ("core/scripts", "core/config", "mind_api/src", ".claude")
WINDOW_SECONDS = 172800  # 48h
LOG_LIMIT = 50
CAP = 20


class ScopeError(Exception):
    pass


def _git(repo, *args):
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    except FileNotFoundError:  # no git on this box
        return 127, ""
    return p.returncode, p.stdout


def parse_started_at(text):
    """ISO stamp -> epoch seconds. A naive stamp is UTC (the framework's posture)."""
    s = text.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = _dt.datetime.fromisoformat(s)
    except ValueError as exc:
        raise ScopeError(f"--started-at is not an ISO timestamp: {text!r}") from exc
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.timestamp()


def goal_commits(repo, goal_id, now):
    """Commits whose SUBJECT carries `(<goal-id>):`, committed in the last 48h."""
    needle = f"({goal_id}):"
    rc, out = _git(repo, "log", "--fixed-strings", "--grep", needle,
                   "--format=%ct%x09%H%x09%an%x09%aI%x09%s", "-n", str(LOG_LIMIT))
    if rc != 0:
        return []
    cutoff = now - WINDOW_SECONDS
    commits = []
    for line in out.splitlines():
        parts = line.split("\t", 4)
        if len(parts) != 5:
            continue
        ct, sha, author, date, subject = parts
        try:
            if int(ct) < cutoff:
                continue
        except ValueError:
            continue
        if needle not in subject:
            continue
        _, files = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha)
        commits.append({"sha": sha, "author": author, "date": date, "subject": subject,
                        "files": [f for f in files.splitlines() if f]})
    return commits


def worktree_files(repo):
    _, changed = _git(repo, "diff", "--name-only", "HEAD")
    _, untracked = _git(repo, "ls-files", "--others", "--exclude-standard")
    return [f for f in (changed + "\n" + untracked).splitlines() if f]


def written_since(repo, started_at):
    cutoff = parse_started_at(started_at)
    out = []
    for top in FRAMEWORK_ROOTS:
        for d, dirs, names in os.walk(os.path.join(repo, top)):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            paths = [os.path.join(d, n) for n in names]
            out += [os.path.relpath(p, repo).replace(os.sep, "/")
                    for p in paths if os.lstat(p).st_mtime > cutoff]
    return out


def framework_only(paths):
    fw = sorted({p for p in paths if FRAMEWORK_RE.match(p)})
    return fw[:CAP], len(fw) > CAP


def compute(repo, goal_id, started_at=None, now=None):
    rc, top = _git(repo, "rev-parse", "--show-toplevel")
    if rc != 0:
        if (os.path.exists(os.path.join(repo, ".git")) or started_at is None
                or not os.path.isdir(os.path.join(repo, FRAMEWORK_ROOTS[0]))):
            raise ScopeError(f"not a git work tree: {repo}")
        fw, truncated = framework_only(written_since(repo, started_at))
        return {"goal_id": goal_id, "branch": "mtime", "framework_files": fw,
                "truncated": truncated, "commits": [], "started_at": started_at,
                "prior_goal": []}
    root = top.strip() or repo
    now = time.time() if now is None else now
    commits = goal_commits(root, goal_id, now)
    if commits:
        branch = "commits"
        fw, truncated = framework_only(f for c in commits for f in c["files"])
        prior = []
        stamp = None
    else:
        branch = "worktree"
        fw, truncated = framework_only(worktree_files(root))
        stamp = started_at
        prior = []
        if started_at is not None:
            cutoff = parse_started_at(started_at)
            for f in fw:
                path = os.path.join(root, f)
                # `find -newermt` semantics: NEWER than the stamp = this goal touched it.
                if os.path.exists(path) and os.path.getmtime(path) <= cutoff:
                    prior.append(f)
    for c in commits:
        c["framework_files"] = [f for f in c["files"] if f in fw]
    return {"goal_id": goal_id, "branch": branch, "framework_files": fw,
            "truncated": truncated, "commits": commits, "started_at": stamp,
            "prior_goal": prior}


def render_text(res):
    if not res["framework_files"]:
        return ""
    lines = list(res["framework_files"])
    if res["truncated"]:
        lines.append(f"TRUNCATED: more than {CAP} framework files; only the first {CAP} are listed")
    for c in res["commits"]:
        if c["framework_files"]:
            lines.append(f"SHA {c['sha'][:12]} {c['author']} {c['date']} -- "
                         + ", ".join(c["framework_files"]))
    for f in res["prior_goal"]:
        lines.append(f"PRIOR-GOAL (mtime < {res['started_at']}) -- this goal did NOT touch it: {f}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("goal_id")
    ap.add_argument("--started-at", help="the goal record's started_at (labels prior-goal files)")
    ap.add_argument("--repo", default=os.getcwd())
    ap.add_argument("--now", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = compute(a.repo, a.goal_id, a.started_at, a.now)
    except ScopeError as exc:
        print(f"goal-framework-scope: {exc}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        sys.stdout.write(render_text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
