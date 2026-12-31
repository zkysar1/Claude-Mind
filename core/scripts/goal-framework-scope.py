#!/usr/bin/env python3
"""goal-framework-scope -- which framework files did ONE goal touch? (sq-018 step 1)

The sq-018 Verify-Learning Maintenance Spark asks whether a goal's work suggests a new
/verify-learning check. Step 1 scopes that question to the framework files THIS goal
touched. The scope used to be about 100 lines of bash and commentary inside
aspirations-spark/SKILL.md that every deep goal re-read; the same logic lives here.

    bash core/scripts/goal-framework-scope.sh <goal-id> [--started-at ISO] [--json]
    bash core/scripts/goal-framework-scope.sh --session [--sid SID] [--json]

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

SESSION MODE (--session; /encode-session Lane 5.1). One call for a chat session's scope,
which used to be `git status --short`, a by-eye filter to the framework set,
session-binding-read.sh and `tree-edit-since.py --list`. It prints the working tree's
framework files (diff vs HEAD plus untracked, through the same set and cap) or
`FRAMEWORK: none`; then this session's tree nodes, one `TREE <path>` line each, or
`TREE: none`; then a SCOPE line. Each git read's rc is checked here (the goal mode does
not): a failed read prints `FRAMEWORK: UNREADABLE (<why>)` and exits 2, never an empty
list. The tree half reads this session's start from its binding (sid from --sid or
$MIND_SID) and lists through tree-edit-since.py with MIND_SID set to that sid. No sid
or no start prints `TREE: BLIND (<why>)`; a call that fails, times out or does not end
the way tree-edit-since.py documents prints `TREE: UNREADABLE (<why>)`. That script
exits 1 for "none" and for a refusal alike, so rc 1 reads as none only when its stderr
holds nothing but its foreign-session note. BLIND and UNREADABLE are never none
(guard-1947). Two measured facts keep world/ and meta/ out: `git -C "$WORLD_PATH"
status` resolves to the parent repo, which ignores that path, and returns 0 lines at
rc 0, a false clean (2026-08-02); and only 6 of 66 conventions carry any front matter,
so no authorship filter exists for them (g-115-3392). Why: rationale/encode-session.md.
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
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TREE_TIMEOUT = 300
SESSION_SCOPE = ("SCOPE: tracked framework files and this session's tree nodes; conventions and"
                 " other world/ and meta/ files are not covered")


class ScopeError(Exception):
    pass


def _git(repo, *args):
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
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
        # -z: unquoted names, as in worktree_files.
        _, files = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha)
        commits.append({"sha": sha, "author": author, "date": date, "subject": subject,
                        "files": [f for f in files.split("\0") if f]})
    return commits


def worktree_files(repo, strict=False):
    # --no-renames: a rename lists both names, so a framework file moved out still shows.
    # -z: names come unquoted (git quotes a non-ASCII name, which FRAMEWORK_RE then misses).
    rc, changed = _git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD")
    if strict and rc != 0:
        raise ScopeError(f"git diff --name-only HEAD failed (rc {rc})")
    rc, untracked = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    if strict and rc != 0:
        raise ScopeError(f"git ls-files --others failed (rc {rc})")
    return [f for f in (changed + "\0" + untracked).split("\0") if f]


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


def _child(run, argv, cwd, env=None, timeout=30):
    """(rc, stdout, stderr); rc is None when the call did not run or did not finish."""
    try:
        p = run(argv, capture_output=True, text=True, cwd=cwd, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "", f"timed out after {timeout}s"
    except (OSError, ValueError) as exc:
        return None, "", str(exc)
    return p.returncode, p.stdout or "", p.stderr or ""


def _first(text):
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "no stderr")


def session_tree(repo, sid, run=None):
    """This session's tree nodes: status listed | none | blind | unreadable, never a guess."""
    run = run or subprocess.run
    res = {"status": "blind", "nodes": [], "started_at": None, "why": None, "stderr": ""}
    if not sid:
        res["why"] = "no SID: pass --sid or set MIND_SID"
        return res
    sys.path.insert(0, SCRIPT_DIR)
    from _runtime_bash import bash_cmd  # resolved here, so the goal mode never needs bash
    try:
        rc, out, err = _child(run, bash_cmd(os.path.join(SCRIPT_DIR, "session-binding-read.sh"),
                                            sid, "--field", "started_at"), repo)
    except ValueError as exc:  # bash_cmd: a Windows command line too long to pass
        rc, out, err = None, "", str(exc)
    if rc not in (0, 1):
        res.update(status="unreadable", why=f"session-binding-read rc {rc}: {_first(err)}")
        return res
    start = out.strip().splitlines()[-1].strip().strip("\"'") if rc == 0 and out.strip() else ""
    if not start or start == "null":
        res["why"] = "no session start for this SID"
        return res
    res["started_at"] = start
    rc, out, err = _child(run, [sys.executable, os.path.join(SCRIPT_DIR, "tree-edit-since.py"),
                                start, "--list"], repo, {**os.environ, "MIND_SID": sid},
                          TREE_TIMEOUT)
    nodes = [ln.strip() for ln in out.splitlines() if ln.strip()]
    # rc 1 is also tree-edit-since's refusal (bad timestamp, no tree dir, a traceback), so
    # it is "none" only beside no stderr but the foreign-session note it prints on a scan.
    odd = [ln for ln in err.splitlines()
           if ln.strip() and "attributed to another session" not in ln]
    res["stderr"] = err
    if rc == 0 and nodes:
        res.update(status="listed", nodes=nodes)
    elif rc == 1 and not nodes and not odd:
        res["status"] = "none"
    else:
        why = _first("\n".join(odd)) if odd else f"{len(nodes)} line(s) on stdout"
        res.update(status="unreadable", why=f"tree-edit-since rc {rc}: {why}")
    return res


def compute_session(repo, sid, run=None):
    res = {"mode": "session", "sid": sid or None, "framework_files": [], "truncated": False,
           "framework_error": None, "scope": SESSION_SCOPE}
    rc, top = _git(repo, "rev-parse", "--show-toplevel")
    if rc != 0:
        res["framework_error"] = ("no git program" if rc == 127
                                  else f"not a git work tree: {repo}")
    else:
        try:
            res["framework_files"], res["truncated"] = framework_only(
                worktree_files(top.strip() or repo, strict=True))
        except ScopeError as exc:
            res["framework_error"] = str(exc)
    res["tree"] = session_tree(repo, sid, run)
    return res


def render_session(res):
    if res["framework_error"]:
        lines = [f"FRAMEWORK: UNREADABLE ({res['framework_error']})"]
    else:
        lines = list(res["framework_files"]) or ["FRAMEWORK: none"]
        if res["truncated"]:
            lines.append(f"TRUNCATED: more than {CAP} framework files; only the first {CAP} are listed")
    tree = res["tree"]
    if tree["status"] == "listed":
        lines += [f"TREE {n}" for n in tree["nodes"]]
    elif tree["status"] == "none":
        lines.append("TREE: none")
    else:
        lines.append(f"TREE: {tree['status'].upper()} ({tree['why']})")
    lines.append(res["scope"])
    return "\n".join(lines) + "\n"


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


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("goal_id", nargs="?")
    ap.add_argument("--started-at", help="the goal record's started_at (labels prior-goal files)")
    ap.add_argument("--session", action="store_true",
                    help="this chat session's scope: worktree framework files and its tree nodes")
    ap.add_argument("--sid", help="with --session: the session id (default $MIND_SID)")
    ap.add_argument("--repo", default=os.getcwd())
    ap.add_argument("--now", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.session == bool(a.goal_id) or (a.session and a.started_at) or (a.sid and not a.session):
        print("goal-framework-scope: give a goal id or --session, not both; --started-at goes"
              " with a goal id and --sid with --session", file=sys.stderr)
        return 2
    if a.session:
        res = compute_session(a.repo, a.sid or os.environ.get("MIND_SID", "").strip(), run)
        if res["tree"]["stderr"]:
            sys.stderr.write(res["tree"]["stderr"])
        del res["tree"]["stderr"]
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            sys.stdout.write(render_session(res))
        return 2 if res["framework_error"] else 0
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
