#!/usr/bin/env python3
"""stop-closeout.py - the tidy-up a stop does by itself (, owner directive 2026-12-16).

A stop is the moment a person walks away, so it is the best moment to clean and the worst
moment to ask. This script saves what the session made, deletes what it can PROVE is spent,
and prints one block. It asks nothing. Whatever it could not settle goes under one heading,
NEEDED BY USER BEFORE STOPPING, and on a normal stop that heading reads "nothing".

WHAT IT DELETES, AND THE PROOF EACH ONE NEEDS (a thing with no proof is left, in silence):
  tracking refs    git fetch --prune: refs whose branch is gone from the remote.
  local branch     the tip is an ancestor of origin's default branch (nothing on it is
                   unmerged), it is checked out nowhere, no open goal names it, and its reflog
                   has been quiet for local_branch_idle_hours. Deleted by compare-and-swap on
                   the tip read at classification, so a branch that moved in between is left.
  remote branch    the same ancestry and goal checks, the tip commit is older than
                   remote_branch_idle_days and this box has seen the ref unmoved that long,
                   no local branch of that name is left, and no OPEN pull request uses it as
                   head or base (a pull request whose base is deleted is closed, guard-4067).
                   The delete is lease-protected: the remote itself refuses it when the branch
                   no longer names the commit that was judged. A remote named in mirror_remotes
                   that holds the branch at that same commit loses it FIRST, because a mirror
                   that syncs back re-creates on origin what was deleted only there; a mirror
                   that holds another commit, or does not answer, leaves the branch everywhere.
  worktree         registered, not locked, clean, nothing ignored but build output, every
                   commit its HEAD ever named is merged, quiet for worktree_idle_hours, and
                   holding no link or junction (git removes THROUGH a junction on Windows,
                   guard-7858). Removed with worktree-teardown.sh, which stops the worktree's
                   own daemon first. That script ends by pruning EVERY gone worktree record,
                   so while one such record names an unmerged commit no worktree is removed.
It also fires the box's housekeeping pass (scratch idle past its keep period, stale processes,
the temp purge), which gates itself and runs detached. This session's own scratch is left: a
stopped session lands in assistant mode and stays usable.
Every deletion is written to core/logs/stop-closeout.jsonl BEFORE it happens, with the line
that restores it. A deletion that cannot be logged does not happen.

WHAT IT NEVER TOUCHES: another session's uncommitted files, a branch that is not merged by
ancestry (a squash-merged one stays with the repo hygiene sweep), a stash, a locked worktree,
and anything it could not read. An unreadable answer skips its lane; it is never read as empty.

It never fails a stop: every lane is fenced, the run has a time budget, and the exit code is 0
unless the arguments are wrong.

  stop-closeout.sh --agent NAME [--sid SID] [--path chat|runner|worker] [--dry-run] [--json]
  stop-closeout.sh --agent NAME --encode-check      one line: did this session run an encode pass
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
try:
    from _paths import PROJECT_ROOT as _PR  # type: ignore
    PROJECT_ROOT = Path(_PR)
except Exception:  # noqa: BLE001
    PROJECT_ROOT = SCRIPT_DIR.parent.parent

GIT = shutil.which("git") or "git"
try:                                    # never the bare name: on Windows that can be the WSL stub
    from _runtime_bash import BASH  # type: ignore
except Exception:  # noqa: BLE001
    BASH = shutil.which("bash") or "bash"
LEDGER = PROJECT_ROOT / "core" / "logs" / "stop-closeout.jsonl"
HEADING = "NEEDED BY USER BEFORE STOPPING"
HARD_LIMIT_S = 540      # the whole run stays inside one 600 s tool call
BULK_ALARM = 25         # at this depth session-close-push ships only the session's own commit
PUSH_S = 30             # one lease-protected remote delete. A deleting call keeps its whole
TEARDOWN_S = 120        # timeout once started, and starts only with that much time left.

DEFAULTS = {
    "enabled": True,
    "time_budget_s": 240,
    "delete_local_merged": True,
    "local_branch_idle_hours": 24,
    "max_local_branches": 50,
    "delete_remote_merged": True,
    "remote_branch_idle_days": 7,
    "max_remote_branches": 20,
    "mirror_remotes": [],
    "remove_worktrees": True,
    "worktree_idle_hours": 72,
    "max_worktrees": 5,
    "fire_housekeeping": True,
    "protected_prefixes": ["release/", "recover/", "promote/", "backup/"],
}

# Ignored files a clean worktree may hold and lose: all of it is rebuilt by a build or a run.
REGENERABLE = {"node_modules", ".next", "__pycache__", ".pytest_cache", "build", "dist",
               ".gradle", ".venv", "venv", ".mypy_cache", ".ruff_cache", "target"}


# ── plumbing ─────────────────────────────────────────────────────────────────

def run(cmd, cwd=None, timeout=60, env=None):
    """(rc, stdout, stderr). Never raises: 124 is a timeout, 127 a command that did not start."""
    try:
        p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=max(1, timeout), env=env)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ss" % timeout
    except Exception as exc:  # noqa: BLE001
        return 127, "", str(exc)[:300]


def git(repo, *args, timeout=30):
    # A stop never waits on a credential prompt: a remote that wants one just does not answer.
    return run([GIT, "-C", str(repo), *args], timeout=timeout,
               env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"))


def load_config(path=None):
    cfg = dict(DEFAULTS)
    try:
        import yaml  # type: ignore
        p = path or (SCRIPT_DIR.parent / "config" / "aspirations.yaml")
        block = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("stop_closeout") or {}
        cfg.update({k: v for k, v in block.items() if k in DEFAULTS})
    except Exception:  # noqa: BLE001 - a config that cannot be read means the shipped defaults
        pass
    return cfg


class Budget:
    def __init__(self, seconds):
        self.end = time.time() + float(seconds)

    def left(self):
        return self.end - time.time()

    def take(self, want):
        """The timeout a call may use: what it wants, cut to what is left."""
        return max(1, int(min(want, self.left())))


def make_log(agent, sid, path=None):
    """The deletion ledger writer. Returns False when the line could not be written."""
    ledger = Path(path) if path else LEDGER

    def log(entry):
        row = {"ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "agent": agent,
               "sid": sid, **entry}
        try:
            ledger.parent.mkdir(parents=True, exist_ok=True)
            with open(ledger, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            return True
        except OSError:
            return False
    return log


def _hygiene():
    """The repo hygiene sweep's own classifier: one rule for what a merged branch is."""
    spec = importlib.util.spec_from_file_location("repo_hygiene_sweep",
                                                  SCRIPT_DIR / "repo-hygiene-sweep.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def default_branch(repo):
    rc, out, _ = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if rc == 0 and out.strip():
        return out.strip().split("/", 1)[-1]
    for cand in ("main", "master"):
        rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/%s" % cand)
        if rc == 0:
            return cand
    return "main"


def is_ancestor(repo, sha, ref):
    rc, _, _ = git(repo, "merge-base", "--is-ancestor", sha, ref)
    return rc == 0


def current_branch(repo):
    rc, out, _ = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    return out.strip() if rc == 0 else ""


def remote_heads(repo, remote, timeout=45):
    """{branch: sha} for every branch the remote holds, read now and matched by its whole
    name. None when the remote did not answer: that is never an empty remote."""
    rc, out, _ = git(repo, "ls-remote", "--heads", remote, timeout=timeout)
    if rc != 0:
        return None
    heads = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/"):].strip()] = sha.strip()
    return heads


def worktrees(repo):
    """Every registered worktree, the main checkout first. None when git could not list them."""
    rc, out, _ = git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return None
    items, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur:
                items.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur["path"] = val
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val.split("refs/heads/", 1)[-1]
        elif key in ("locked", "prunable", "detached", "bare"):
            cur[key] = True
    return items


def _branches_in_use(repo, gitdirs):
    """Every branch a worktree has checked out, or is rebasing or bisecting (git lists those
    two as detached). None when that could not be read. gitdirs caches each worktree's git
    dir, so a second look costs one git call."""
    wts = worktrees(repo)
    if wts is None:
        return None
    used = {w["branch"] for w in wts if w.get("branch")}
    for w in wts:
        path = w.get("path") or ""
        if path not in gitdirs:
            rc, out, _ = git(path, "rev-parse", "--absolute-git-dir")
            if rc != 0 or not out.strip():
                if Path(path).is_dir():
                    return None             # a live worktree that cannot be read
                continue                    # a gone one holds nothing
            gitdirs[path] = Path(out.strip())
        for rel in ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START"):
            try:
                name = (gitdirs[path] / rel).read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if name:
                used.add(name.split("refs/heads/", 1)[-1])
    return used


def _norm(p):
    return os.path.normcase(os.path.realpath(str(p)))


# ── lane: tracking refs ──────────────────────────────────────────────────────

def lane_refs(repo, dry, budget):
    """Fetch, and drop tracking refs whose branch is gone. ok=False means origin was not read,
    and every lane that judges 'merged' then stands down."""
    rc, _, _ = git(repo, "remote", "get-url", "origin")
    if rc != 0:
        return {"ok": False, "note": "no origin remote"}

    def refs():
        rc2, out, _ = git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes/origin")
        return set(out.split()) if rc2 == 0 else set()

    before = refs()
    if dry:
        rc, _, err = git(repo, "fetch", "origin", timeout=budget.take(90))
        rc2, out, err2 = git(repo, "remote", "prune", "--dry-run", "origin",
                             timeout=budget.take(60))
        would = len([ln for ln in (out + err2).splitlines() if "would prune" in ln])
        return {"ok": rc == 0, "pruned": 0, "would_prune": would,
                "note": "" if rc == 0 else "fetch failed: %s" % err.strip()[-160:]}
    rc, _, err = git(repo, "fetch", "--prune", "origin", timeout=budget.take(90))
    if rc != 0:
        return {"ok": False, "note": "fetch failed: %s" % err.strip()[-160:]}
    return {"ok": True, "pruned": len(before - refs())}


def ahead_of_origin(repo):
    rc, out, _ = git(repo, "rev-list", "--count",
                     "refs/remotes/origin/%s..HEAD" % default_branch(repo))
    try:
        return int(out.strip()) if rc == 0 else None
    except ValueError:
        return None


# ── lane: save (commit this session's work, push) ────────────────────────────

def _push(repo, env, budget, sha=None):
    args = [BASH, (SCRIPT_DIR / "session-close-push.sh").as_posix(), "--repo",
            Path(repo).as_posix(), "--strict"]
    if sha:
        args += ["--commit", sha]
    rc, out, err = run(args, cwd=repo, timeout=budget.take(330), env=env)
    route = "only-session" if "ROUTE only-session" in out else "normal"
    return {"rc": rc, "route": route, "tail": (err or out).strip().splitlines()[-1:]}


def lane_save(repo, session_agent, sid, path, dry, budget):
    """A chat session's stop commits and pushes here. A runner's stop did both already
    (graceful-stop D6.62 and D6.65) and a worker's went to its own carrier ref."""
    out = {"committed": 0, "push": None}
    if path != "chat" or dry:
        return out
    if not sid:
        out["no_sid"] = True             # nothing names this session's files: not committed
        return out
    env = dict(os.environ, MIND_AGENT=session_agent, MIND_SID=sid)
    rc, so, se = run([BASH, (SCRIPT_DIR / "iteration-commit.sh").as_posix(),
                      "--goal-id", "stop-closeout", "--title", "session close: stop close-out",
                      "--outcome", "deep", "--type", "chore", "--repo", Path(repo).as_posix(),
                      "--session-sid", sid], cwd=repo, timeout=budget.take(150), env=env)
    out["commit_rc"] = rc                # 0 also when there was nothing to commit
    out["commit_tail"] = (se or so).strip().splitlines()[-1:]
    sha = None
    for line in reversed(so.splitlines()):
        if '"commit_sha"' in line:
            try:
                doc = json.loads(line)
                if doc.get("files_committed"):
                    sha, out["committed"] = doc.get("commit_sha"), len(doc["files_committed"])
            except ValueError:
                pass
            break
    out["sha"] = sha
    out["push"] = _push(repo, env, budget, sha)
    return out


# ── lane: branches ───────────────────────────────────────────────────────────

def _reflog_age_h(repo, ref, now):
    """Hours since this box last moved the ref. None when it kept no reflog: then it stays."""
    rc, out, _ = git(repo, "reflog", "show", "-n", "1", "--date=unix", "--format=%gd", ref)
    m = re.search(r"@\{(\d+)\}", out or "")
    if rc != 0 or not m:
        return None
    return (now - int(m.group(1))) / 3600.0


def _commit_age_d(repo, sha, now):
    rc, out, _ = git(repo, "log", "-1", "--format=%ct", sha)
    try:
        return (now - int(out.strip())) / 86400.0 if rc == 0 else None
    except ValueError:
        return None


def delete_local_branch(repo, name, sha, log):
    """Compare-and-swap delete: the ref goes only while it still names the sha that was judged."""
    if not log({"lane": "local-branch", "action": "delete", "target": name, "sha": sha,
                "restore": "git branch %s %s" % (name, sha)}):
        return False
    rc, _, _ = git(repo, "update-ref", "-d", "refs/heads/%s" % name, sha)
    if rc != 0:
        return False
    git(repo, "config", "--remove-section", "branch.%s" % name)
    rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % name)
    return rc != 0


def open_pr_refs(repo, budget=None):
    """Every branch an OPEN pull request uses as head or base. None when that cannot be read."""
    gh = shutil.which("gh")
    if not gh:
        return None
    limit = 300
    rc, out, _ = run([gh, "pr", "list", "--state", "open", "--limit", str(limit), "--json",
                      "headRefName,baseRefName"], cwd=repo,
                     timeout=budget.take(45) if budget else 45)
    if rc != 0:
        return None
    try:
        rows = json.loads(out or "[]")
    except ValueError:
        return None
    if len(rows) >= limit:        # a full page may be a cut page
        return None
    return {r.get(k) for r in rows for k in ("headRefName", "baseRefName") if r.get(k)}


def delete_remote_branch(repo, short, sha, log, mirrors=()):
    """Mirrors first, origin last. Each delete is lease-protected: the remote compares, and a
    branch that no longer names sha is refused there, not lost. A remote that refuses stops
    the walk, so origin keeps a branch its mirror would not give up."""
    ref = "refs/heads/%s" % short
    for remote in tuple(mirrors) + ("origin",):
        if not log({"lane": "remote-branch", "action": "delete", "remote": remote,
                    "target": short, "sha": sha,
                    "restore": "git push %s %s:%s" % (remote, sha, ref)}):
            return False
        rc, _, err = git(repo, "push", "--force-with-lease=%s:%s" % (ref, sha), remote,
                         ":%s" % ref, timeout=PUSH_S)
        log({"lane": "remote-branch", "action": "result", "remote": remote, "target": short,
             "ok": rc == 0, "why": "" if rc == 0 else err.strip()[-160:]})
        if rc != 0:
            return False
    git(repo, "update-ref", "-d", "refs/remotes/origin/%s" % short)
    return True


def lane_branches(repo, cfg, dry, budget, log, open_goals=None, pr_refs=None, now=None):
    out = {"local_deleted": [], "remote_deleted": [], "left": 0, "note": ""}
    now = now or time.time()
    hyg = _hygiene()
    if open_goals is None:
        ids, text, note = hyg.load_open_goal_ids(PROJECT_ROOT)
        if note:
            out["note"] = "goal index unreadable, branches left"
            return out
    else:
        ids, text = open_goals
    res = hyg.lane_branches(Path(repo), ids, text, True, {})
    if res.get("error"):
        out["note"] = "refs unreadable, branches left"
        return out
    gitdirs = {}
    checked = _branches_in_use(repo, gitdirs)
    if checked is None:
        out["note"] = "worktrees unreadable, branches left"
        return out
    # A namespace with a branch checked out somewhere is somebody's live work: all of it stays.
    live = tuple(sorted({b.split("/", 1)[0] + "/" for b in checked if "/" in b}))
    protected = tuple(cfg["protected_prefixes"]) + live
    out["left"] = len(res["unmerged_report"]) + len(res["kept"])
    remote = []
    for c in res["merged_candidates"]:
        name, sha = c["branch"], c["sha"]
        is_remote = name.startswith("origin/")
        short = name.split("origin/", 1)[-1] if is_remote else name
        if not c.get("ancestry_merged") or short.startswith(protected) or short in checked:
            out["left"] += 1
            continue
        if is_remote:
            remote.append((short, sha))
            continue
        age = _reflog_age_h(repo, "refs/heads/%s" % short, now)
        if (not cfg["delete_local_merged"] or age is None
                or age < float(cfg["local_branch_idle_hours"])
                or len(out["local_deleted"]) >= int(cfg["max_local_branches"])
                or budget.left() < 5):
            out["left"] += 1
            continue
        if dry:
            out["local_deleted"].append(short)
            continue
        # The first look is seconds old by now, and update-ref does not refuse a branch a
        # worktree has checked out since: look again right before the delete.
        used = _branches_in_use(repo, gitdirs)
        if used is not None and short not in used and delete_local_branch(repo, short, sha, log):
            out["local_deleted"].append(short)
        else:
            out["left"] += 1
    if not remote:
        return out
    if not cfg["delete_remote_merged"]:
        out["left"] += len(remote)
        return out
    refs = pr_refs() if pr_refs is not None else open_pr_refs(repo, budget)
    if refs is None:
        out["left"] += len(remote)
        out["note"] = "open pull requests unreadable, remote branches left"
        return out
    heads = {}
    for name in ["origin"] + [m for m in (cfg.get("mirror_remotes") or []) if m != "origin"]:
        if name != "origin" and git(repo, "remote", "get-url", name)[0] != 0:
            continue                         # this clone has no such remote
        heads[name] = remote_heads(repo, name, budget.take(45))
        if heads[name] is None:
            out["left"] += len(remote)
            out["note"] = "remote %s did not answer, remote branches left" % name
            return out
    mirrors = [m for m in heads if m != "origin"]
    for short, sha in remote:
        age = _commit_age_d(repo, sha, now)
        # A branch pushed today can point at an old commit, so the tip's date is not enough:
        # the tracking ref must also have sat unmoved on this box for the whole period.
        seen = _reflog_age_h(repo, "refs/remotes/origin/%s" % short, now)
        rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % short)
        on = [m for m in mirrors if short in heads[m]]
        if (short in refs or rc == 0 or age is None or seen is None
                or min(age, seen / 24.0) < float(cfg["remote_branch_idle_days"])
                or heads["origin"].get(short) != sha          # it moved, or it is gone
                or any(heads[m][short] != sha for m in on)    # a mirror holds another commit
                or len(out["remote_deleted"]) >= int(cfg["max_remote_branches"])
                or budget.left() < PUSH_S * (len(on) + 1)):
            out["left"] += 1
            continue
        if dry or delete_remote_branch(repo, short, sha, log, on):
            out["remote_deleted"].append(short)
        else:
            out["left"] += 1
    if out["remote_deleted"] and not dry:    # read back what the pushes said they did
        after = remote_heads(repo, "origin")
        if after is None:
            out["note"] = "the remote deletes could not be read back"
        else:
            held = [s for s in out["remote_deleted"] if s not in after]
            if len(held) != len(out["remote_deleted"]):
                out["left"] += len(out["remote_deleted"]) - len(held)
                out["note"] = "a remote delete did not hold"
                out["remote_deleted"] = held
    return out


# ── lane: worktrees ──────────────────────────────────────────────────────────

def _is_link(entry):
    try:
        if entry.is_symlink():
            return True
        isj = getattr(os.path, "isjunction", None)
        if isj is not None:
            return bool(isj(entry.path))
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attrs & 0x400)          # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return True                         # unreadable counts as a link: the worktree stays


def has_links(root, deadline):
    """True when the tree holds a symlink or a junction, or could not be read in time."""
    stack = [str(root)]
    while stack:
        if time.time() > deadline:
            return True
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if _is_link(e):
                        return True
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
        except OSError:
            return True
    return False


def _worktree_idle_h(repo, path, now):
    rc, out, _ = git(path, "rev-parse", "--absolute-git-dir")
    if rc != 0 or not out.strip():
        return None
    gd = Path(out.strip())
    newest = 0.0
    for p in (gd / "HEAD", gd / "index", gd / "logs" / "HEAD", Path(path)):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return (now - newest) / 3600.0 if newest else None


def _all_merged(repo, shas, base_ref, cap=100):
    """Every sha is on the default branch. False when there are too many to check."""
    uniq = [s for s in dict.fromkeys(shas) if s and set(s) != {"0"}]
    if len(uniq) > cap:
        return False
    return all(is_ancestor(repo, s, base_ref) for s in uniq)


def _only_regenerable_ignored(path):
    rc, out, _ = git(path, "status", "--porcelain", "--ignored", timeout=90)
    if rc != 0:
        return False
    for line in out.splitlines():
        if not line.startswith("!! "):
            return False                    # modified or untracked: not clean
        parts = [p for p in line[3:].strip().strip('"').split("/") if p]
        if not parts or not (set(parts) & REGENERABLE or parts[-1].endswith(".pyc")):
            return False
    return True


def _teardown(repo, path):
    rc, _, _ = run([BASH, (SCRIPT_DIR / "worktree-teardown.sh").as_posix(),
                    Path(path).as_posix(), "--quiet", "--owner", Path(repo).as_posix()],
                   cwd=repo, timeout=TEARDOWN_S)
    return rc == 0 and not Path(path).exists()


def _keep_worktree(repo, w, cfg, out, budget, base_ref, now, scan_s):
    """Why this worktree stays, or None when every proof of a finished one holds."""
    path = w.get("path") or ""
    if not cfg["remove_worktrees"]:
        return "switched off"
    if w.get("locked"):
        return "locked"
    if not Path(path).is_dir():
        return "not a folder"
    if len(out["removed"]) >= int(cfg["max_worktrees"]) or budget.left() < 30:
        return "over this stop's cap or time"
    rc, reflog, _ = git(path, "reflog", "show", "--format=%H", "HEAD")
    idle = _worktree_idle_h(repo, path, now)
    if rc != 0 or idle is None:
        return "unreadable"
    if idle < float(cfg["worktree_idle_hours"]):
        return "used in the last %d h" % int(cfg["worktree_idle_hours"])
    if not _all_merged(repo, [w.get("head")] + reflog.split(), base_ref):
        return "its HEAD or reflog names a commit not on the default branch"
    if not _only_regenerable_ignored(path):
        return "has uncommitted or ignored files"
    if has_links(path, time.time() + scan_s):
        return "holds a link or junction"
    return None


def lane_worktrees(repo, cfg, dry, budget, log, remover=None, now=None, scan_s=20):
    out = {"removed": [], "kept": [], "pruned": 0, "empty_dirs": 0, "left": 0, "note": ""}
    now = now or time.time()
    wts = worktrees(repo)
    if wts is None or not wts:
        out["note"] = "worktrees unreadable"
        return out
    base_ref = "refs/remotes/origin/%s" % default_branch(repo)
    remover = remover or (lambda p: _teardown(repo, p))
    # Gone records first. worktree-teardown.sh ends with git worktree prune, which drops EVERY
    # gone record and its reflog (rb-101845), so one unproven record keeps every worktree.
    prunable = [w for w in wts[1:] if w.get("prunable")]
    proven = True
    if prunable:
        rc, common, _ = git(repo, "rev-parse", "--git-common-dir")
        admin = None
        if rc == 0 and common.strip():
            cdir = Path(common.strip())
            admin = (cdir if cdir.is_absolute() else Path(repo) / cdir) / "worktrees"
        shas = [w.get("head") for w in prunable]
        matched = 0
        want = {_norm(Path(w["path"]) / ".git") for w in prunable if w.get("path")}
        try:
            for d in (admin.iterdir() if admin and admin.is_dir() else []):
                gitdir = (d / "gitdir")
                if gitdir.is_file() and _norm(gitdir.read_text(encoding="utf-8").strip()) in want:
                    matched += 1
                    lg = d / "logs" / "HEAD"
                    if lg.is_file():
                        for line in lg.read_text(encoding="utf-8", errors="replace").splitlines():
                            shas += line.split()[:2]
        except OSError:
            shas = [None]                 # unreadable: not proven
        if matched != len(prunable):
            shas = [None]                 # a record whose reflog was not found is not judged
        proven = bool(all(shas) and _all_merged(repo, shas, base_ref))
        if not proven:
            out["left"] += len(prunable)
        elif dry:
            out["pruned"] = len(prunable)
        elif log({"lane": "worktree", "action": "prune", "target": "gone worktree records",
                  "sha": ",".join(w.get("head", "") for w in prunable)}):
            rc, _, _ = git(repo, "worktree", "prune")
            out["pruned"] = len(prunable) if rc == 0 else 0
    for w in wts[1:]:
        path = w.get("path") or ""
        if w.get("prunable"):
            continue
        why = _keep_worktree(repo, w, cfg, out, budget, base_ref, now, scan_s)
        if not why and not proven:
            why = "a gone worktree record with unmerged commits would be pruned with it"
        if not why and not dry:
            again = worktrees(repo)
            if budget.left() < TEARDOWN_S:
                why = "no time left this stop"
            elif again is None or any(x.get("prunable") for x in again):
                why = "a gone worktree record appeared while this ran"
        if why:
            out["left"] += 1
            out["kept"].append({"path": path, "why": why})
            continue
        if dry:
            out["removed"].append(path)
            continue
        ok = False
        if log({"lane": "worktree", "action": "remove", "target": path, "sha": w.get("head"),
                "branch": w.get("branch"),
                "restore": "git worktree add %s %s" % (path, w.get("head"))}):
            ok = bool(remover(path))
            log({"lane": "worktree", "action": "result", "target": path, "ok": ok})
        if ok:
            out["removed"].append(path)
        else:
            out["left"] += 1
    # Folders left under .claude/worktrees that git no longer lists: only an empty one goes.
    home = Path(repo) / ".claude" / "worktrees"
    known = {_norm(w["path"]) for w in wts if w.get("path")}
    try:
        kids = [d for d in home.iterdir() if d.is_dir()] if home.is_dir() else []
    except OSError:
        kids = []
    for d in kids:
        if _norm(d) in known:
            continue
        if any(files for _, _, files in os.walk(d)):
            out["left"] += 1
            continue
        if dry:
            out["empty_dirs"] += 1
            continue
        try:                                # rmdir only: it removes a link, never its target
            for sub, _, _ in os.walk(d, topdown=False):
                os.rmdir(sub)
            out["empty_dirs"] += 1
        except OSError:
            out["left"] += 1
    return out


# ── lane: the per-box housekeeping pass ──────────────────────────────────────

def lane_housekeeping(repo, cfg, dry, budget, cmd=None):
    """Fire the box's housekeeping pass: scratch idle past its keep period, stale processes,
    the temp purge. It gates itself by cadence and runs detached, so the stop does not wait.

    This session's OWN scratch is left where it is. A stop lands the session in assistant
    mode and the user can keep working in it, so its scratch is not spent yet; sweeping it
    here also cost two minutes on a box with a checkout under temp (measured 2026-12-16)."""
    if dry or not cfg["fire_housekeeping"]:
        return {"fired": False, "note": "off"}
    if cmd is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"fired": False, "note": "off"}
    cmd = cmd or [sys.executable, str(SCRIPT_DIR / "housekeeping-tick.py"), "--tick",
                  "--source", "stop-closeout"]
    rc, _, _ = run(cmd, cwd=repo, timeout=budget.take(30))
    if rc != 0:
        return {"fired": False, "note": "housekeeping pass did not start (rc %s)" % rc}
    return {"fired": True}


# ── lane: is the loop the user just stopped still alive somewhere ────────────

def lane_loop(repo, agent, path, budget=None, status_text=None, own=False):
    """A stop typed on a box where the agent is idle changes nothing on the box that runs its
    loop: agent-state is per machine. Say so. It is the user's to act on only when the stop named
    an agent this session is not bound to; closing your own chat session never meant the loop
    (own=True: one plain line, no numbered item)."""
    if path != "chat":
        return None
    if status_text is None:
        rc, so, se = run([BASH, (SCRIPT_DIR / "runner-claim.sh").as_posix(), "status",
                          "--agent", agent], cwd=repo,
                         timeout=budget.take(60) if budget else 60,
                         env=dict(os.environ, MIND_AGENT=agent))
        status_text = so + se
    m = re.search(r"status: LIVE .*?RUNNING on '([^']+)'(?:, heartbeat (\d+)s old)?", status_text)
    if not m:
        return None
    beat = " (heartbeat %s s ago)" % m.group(2) if m.group(2) else ""
    if own:
        return ("%s's loop keeps running on %s%s; this stop closed only this chat session"
                % (agent, m.group(1), beat))
    return ("%s's loop is STILL RUNNING on %s%s. This stop did not stop it: agent state is per "
            "machine. To stop the loop, type /stop %s in the terminal on %s."
            % (agent, m.group(1), beat, agent, m.group(1)))


# ── encode check ─────────────────────────────────────────────────────────────

def encode_ran(session_agent, sid, ledger=None):
    """The time of this session's last encode-session run, '' for none, None when unreadable."""
    if not sid:
        return None                      # with no id every row would match: unreadable
    try:
        if ledger is None:
            from _paths import agent_dir  # type: ignore
            ledger = Path(agent_dir(session_agent)) / "skill-invocations.jsonl"
        last = ""
        with open(ledger, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if sid in line and "encode-session" in line:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("sid") == sid and row.get("skill") == "encode-session":
                        last = str(row.get("ts") or "") or last
        return last
    except Exception:  # noqa: BLE001
        return None


# ── the run ──────────────────────────────────────────────────────────────────

def bound_agent_of(repo, sid):
    """The agent this session's own binding names; '' when it has none or it could not be read.
    The environment is not asked: MIND_AGENT can name an agent the session is not bound to (the
    stop skills pass it as a prefix)."""
    if sid:
        rc, so, _ = run([BASH, (SCRIPT_DIR / "session-binding-read.sh").as_posix(), sid,
                         "--field", "agent"], cwd=repo, timeout=20)
        name = so.strip().splitlines()[-1].strip() if rc == 0 and so.strip() else ""
        if re.fullmatch(r"[a-z0-9][a-z0-9-]*", name or ""):
            return name
    return ""


def session_agent_of(repo, sid, fallback):
    return bound_agent_of(repo, sid) or os.environ.get("MIND_AGENT") or fallback


def closeout(repo, agent, sid, path, dry, cfg, log=None, session_agent=None):
    hard = Budget(HARD_LIMIT_S)
    if path == "worker":                 # a worker Body's remote writes are its own carrier ref
        cfg = dict(cfg, delete_remote_merged=False)
    bound = session_agent or bound_agent_of(repo, sid)
    sess = bound or os.environ.get("MIND_AGENT") or agent
    log = log or make_log(sess, sid)
    res = {"agent": agent, "session_agent": sess, "path": path, "dry_run": dry, "needs": [],
           "notes": [], "seconds": {}}

    def fenced(name, fn):
        t0 = time.time()
        try:
            res[name] = fn()
        except Exception as exc:  # noqa: BLE001 - a lane that breaks never breaks the stop
            res[name] = {"note": "lane error: %s" % str(exc)[:120]}
        res["seconds"][name] = round(time.time() - t0, 1)
        note = (res[name] or {}).get("note") if isinstance(res[name], dict) else ""
        if note and note != "off":
            res["notes"].append("%s: %s" % (name, note))
        return res[name]

    save = fenced("save", lambda: lane_save(repo, sess, sid, path, dry, hard))
    where = Path(repo).as_posix()
    if path == "chat" and not dry:       # a save that did not happen is the user's to know
        if save.get("no_sid"):
            res["needs"].append("This session's work was NOT committed: no session id reached "
                                "the close-out. It is still on disk in %s, uncommitted." % where)
        elif save.get("commit_rc") != 0:
            why = " ".join(save.get("commit_tail") or [save.get("note") or ""])[:160]
            res["needs"].append("This session's work could NOT be committed (%s). It is still "
                                "on disk in %s, uncommitted." % (why or "no reason given", where))
    # The commit and push get their own clock: a push cut short is worse than a tidy skipped.
    budget = Budget(max(20.0, min(float(cfg["time_budget_s"]), hard.left())))
    refs = fenced("refs", lambda: lane_refs(repo, dry, budget))
    fresh = bool(refs.get("ok"))
    if path in ("chat", "runner") and not dry:
        main = default_branch(repo)
        push = save.get("push") or {}
        # "Ahead" means something only against a remote that was just read, on its own branch.
        ahead = ahead_of_origin(repo) if fresh and current_branch(repo) == main else None
        if ahead and ahead < BULK_ALARM and path == "runner":
            push = _push(repo, dict(os.environ, MIND_AGENT=sess, MIND_SID=sid or ""), hard)
            git(repo, "fetch", "origin", timeout=budget.take(60))
            ahead = ahead_of_origin(repo)
        res["ahead"] = ahead
        why = " ".join(push.get("tail") or [])[:160]
        why = " (%s)" % why if why else ""
        fix = "Run git push origin %s from %s, or tell the next session to." % (main, where)
        if ahead and ahead < BULK_ALARM and push.get("route") != "only-session":
            res["needs"].append("%d commit(s) on this box are NOT on origin, the shared remote: "
                                "the push did not go through%s. %s" % (ahead, why, fix))
        elif push and push.get("rc") != 0:
            res["needs"].append("The push at the end of this session FAILED%s, so its commits "
                                "may not be on origin, the shared remote. %s" % (why, fix))
        elif ahead and ahead >= BULK_ALARM:
            res["notes"].append("this box holds %d commits origin does not; they are not this "
                                "session's and stay here" % ahead)
    if fresh:
        fenced("branches", lambda: lane_branches(repo, cfg, dry, budget, log))
        fenced("worktrees", lambda: lane_worktrees(repo, cfg, dry, budget, log))
    else:
        res["notes"].append("origin was not read, so no branch or worktree was judged")
    fenced("housekeeping", lambda: lane_housekeeping(repo, cfg, dry, budget))
    try:
        own = bound == agent
        said = lane_loop(repo, agent, path, budget, own=own)
        if said and own:
            res["loop"] = said
        elif said:
            res["needs"].append(said)
    except Exception:  # noqa: BLE001
        pass
    if path == "chat":
        res["encode_ran"] = encode_ran(sess, sid)
    if not dry:
        log({"lane": "run", "action": "closeout", "target": path, "needs": len(res["needs"])})
    return res


def render(res):
    """One block. What the user must act on comes first, so a folded tool result still shows it."""
    dry = res.get("dry_run")
    did = "would be " if dry else ""
    save, refs = res.get("save") or {}, res.get("refs") or {}
    br, wt = res.get("branches") or {}, res.get("worktrees") or {}
    bar, box = "=" * 64, "#" * 64
    lines = []
    if res["needs"]:
        lines += [box, "#  %s (%d)" % (HEADING, len(res["needs"])), box]
        lines += ["  %d. %s" % (i, n) for i, n in enumerate(res["needs"], 1)]
        lines.append(box)
    else:
        lines.append(bar)
    lines.append("STOP CLOSE-OUT: %s (%s stop)%s"
                 % (res["agent"], res["path"], "  DRY RUN, nothing changed" if dry else ""))
    if not res["needs"]:
        lines.append("%s: nothing" % HEADING)
    if res["path"] == "chat":
        pushed = (save.get("push") or {}).get("rc") == 0
        if dry:
            lines.append("Saved:   not run in a dry run")
        elif save.get("no_sid") or save.get("commit_rc") != 0:
            lines.append("Saved:   NOTHING, see the numbered list above")
        elif save.get("committed"):
            lines.append("Saved:   %d file(s) committed%s" % (
                save["committed"], " and pushed" if pushed else ", NOT pushed"))
        else:
            lines.append("Saved:   nothing of this session's was left to commit")
    tidy = []
    n = refs.get("would_prune") if dry else refs.get("pruned")
    if n:
        tidy.append("%d gone remote ref(s) %spruned" % (n, did))
    for key, label in (("local_deleted", "merged local branch(es)"),
                       ("remote_deleted", "merged remote branch(es)")):
        if br.get(key):
            tidy.append("%d %s %sdeleted" % (len(br[key]), label, did))
    if wt.get("removed"):
        tidy.append("%d finished worktree(s) %sremoved" % (len(wt["removed"]), did))
    if wt.get("pruned") or wt.get("empty_dirs"):
        tidy.append("%d dead worktree record(s) and empty folder(s) %scleared"
                    % (int(wt.get("pruned") or 0) + int(wt.get("empty_dirs") or 0), did))
    if (res.get("housekeeping") or {}).get("fired"):
        tidy.append("housekeeping pass started (old scratch, stale processes)")
    lines.append("Tidied:  " + ("; ".join(tidy) if tidy else "nothing needed tidying"))
    left = int(br.get("left") or 0) + int(wt.get("left") or 0)
    if left:
        lines.append("Kept:    %d branch(es) and worktree(s) still in use or not proven merged"
                     % left)
    if res.get("notes"):
        lines.append("Skipped: " + "; ".join(res["notes"])[:300])
    if res.get("loop"):
        lines.append("Loop:    " + res["loop"])
    if res["path"] == "chat" and res.get("encode_ran") == "":
        lines.append("Encode:  no encode pass ran in this session")
    lines.append(bar)
    if res["path"] == "runner":
        lines += ["THE STOP ENDS HERE. Make the last two calls of the stop sequence now. If the",
                  "block above opens with %s, repeat that numbered list word" % HEADING,
                  "for word as the text in front of those calls; otherwise write no text at all."]
    elif res["path"] == "worker":
        lines += ["THE TIDY-UP IS DONE. Run the stop's remaining steps now, with no text between",
                  "them, and put the block above in front of the stop's final output line."]
    else:
        lines += ["THE STOP ENDS HERE. Run the stop's one remaining cleanup call, then end your",
                  "reply with the block above and write nothing after it."]
    lines += ["Ask nothing, offer nothing, start nothing. A question you can answer yourself is",
              "yours: answer it, act, and record what you decided. Only a real problem, idea or",
              "worry that you could not settle goes to the user, as one more numbered line under",
              "%s." % HEADING]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", required=True, help="the agent named on the /stop line")
    ap.add_argument("--sid", default=os.environ.get("MIND_SID") or "")
    ap.add_argument("--path", choices=("chat", "runner", "worker"), default="chat")
    ap.add_argument("--dry-run", action="store_true", help="judge everything, change nothing")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--encode-check", action="store_true")
    ap.add_argument("--repo", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    if os.environ.get("PYTEST_CURRENT_TEST") and not args.repo:
        print("stop-closeout: skipped under pytest (no --repo)")
        return 0
    repo = Path(args.repo) if args.repo else PROJECT_ROOT
    if args.encode_check:
        ran = encode_ran(session_agent_of(repo, args.sid, args.agent), args.sid)
        print("encode: %s" % ("unreadable" if ran is None else "ran %s" % ran if ran
                              else "not-run"))
        return 0
    cfg = load_config()
    if not args.json:                    # a call cut short still shows that this started
        print("stop-closeout: running (it saves, then tidies; allow a few minutes)", flush=True)
    if not cfg["enabled"]:
        print("stop-closeout: off (stop_closeout.enabled is false)\n%s: nothing" % HEADING)
        return 0
    try:
        res = closeout(repo, args.agent, args.sid, args.path, args.dry_run, cfg)
    except Exception as exc:  # noqa: BLE001 - never fail a stop
        print("#  %s (1)\n  1. The stop close-out did not run (%s), so it saved and tidied "
              "nothing. Uncommitted work may still be on disk in %s."
              % (HEADING, str(exc)[:200], Path(repo).as_posix()))
        return 0
    print(json.dumps(res, indent=2, default=str) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
