#!/usr/bin/env python3
"""stop-closeout.py - the tidy-up a stop does by itself (, owner directives 2026-12-16).

A stop is the moment a person walks away, so it is the best moment to clean and the worst
moment to ask. This script saves what the session made, deletes what it can PROVE is spent,
and prints one block. It asks the user nothing. What the stopping session made itself and
left unfinished is the AGENT's to finish before the stop ends: the block lists it under
YOURS TO FINISH BEFORE THE STOP ENDS and its last line reads RUN AGAIN. Only what is still
open after the last round goes to the user, under NEEDED BY USER BEFORE STOPPING, which on a
normal stop reads "nothing".

WHAT IT DELETES, AND THE PROOF EACH ONE NEEDS (a thing with no proof is kept, with its reason):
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
  retired archive  a refs/retired/<date>/ ref on origin older than retired_keep_days.

WHAT THE STOPPING SESSION MADE ITSELF is judged as its owner would judge it. "Made" needs three
facts: one of the session's own commands made it (one it only named, in a log or a sentence,
is not its own); this box's reflog shows it created here after the session began; and origin's
branch of that name, if there is one, was first written by this box's push, not by a fetch. A
local copy of a branch somebody else pushed is not made here, whatever it was copied from. For a branch or worktree it made, the idle wait and the open-goal hold do
not apply (the one who would come back is the one leaving), and a branch whose work is already
on the default branch by any commit (a squash, a rebase) counts as merged. What it made and
did not merge ends one of three ways: landed, the head of an open pull request, or retired
(--retire: the tip is archived on origin under refs/retired/ and read back, the decision is
posted to the decisions board, then the branch is deleted here and on origin). A chat stop also names the code files this session's own
commits changed that have had no fresh-eyes review as they now stand, in one line: the review
is optional and the stop never waits for it.

It also fires the box's housekeeping pass (scratch idle past its keep period, stale processes,
the temp purge), which gates itself and runs detached. This session's own scratch is left: a
stopped session lands in assistant mode and stays usable.
Every deletion is written to core/logs/stop-closeout.jsonl BEFORE it happens, with the line
that restores it. A deletion that cannot be logged does not happen.

WHAT IT NEVER TOUCHES: another session's uncommitted files, an unmerged branch or a dirty
worktree of anybody's (its maker's stop lists it; nobody else's stop does), a stash, a locked
worktree, and anything it could not read. An unreadable answer skips its lane; it is never
read as empty.

THE OTHER REPOS THIS SESSION WORKED IN (the clones this agent may write to whose folder name
its own commands used) are read for its own leftovers only: a branch or worktree it made there
(the same three facts), a file its own edits named that changed since it began and is not
committed, and a commit it made there that origin holds in no branch and by no other commit.
A finished branch or worktree of its own goes, with the same proofs. The rest is listed for
the agent to finish. Nobody else's branch, worktree or file in those repos is read, listed or
touched.

A WORKER BODY lands nothing on the default branch itself: its carrier ref on origin
(refs/workers/<agent>/<sid>) takes its checkout to the reducer. So a branch or worktree of a
worker's own is finished once its commits are in the Body's own checkout, and the checkout is
one more item to finish until the carrier ref holds it. On origin a worker deletes only a
branch it pushed itself: everybody else's merged branches wait for another stop.

A MIND WITH NO REMOTE (a repo with no origin; nobody has to keep a Mind on a host) is tidied
the same way against its own main or master: the commit is the whole save and nothing is sent
anywhere, a branch or worktree is finished once its work is on that branch, and a retired
branch is archived under refs/retired/ in this repo. None of that is a problem to report.

A CHAT STOP PUBLISHES EVERY COMMIT OF ITS OWN: the one it just made and the ones the session's
commands made or signed along the way that origin's branch does not hold. session-close-push.sh
picks how: with the session-end pull when nobody's uncommitted work is in the tree, and
otherwise onto origin's tip inside the object store, so the tree somebody is working in is
never merged under them and origin is still kept current.

ROUNDS: each real run ends with a verdict in the ledger. RUN AGAIN means the agent does the
listed items and makes the same call again; after max_rounds in a row or with --final the run
is the last one and says DONE.
It never fails a stop: every lane is fenced, each run has a time budget, and the exit code is
0 unless the arguments are wrong (2 when a --retire was refused).

  stop-closeout.sh --agent NAME [--sid SID] [--path chat|runner|worker] [--dry-run] [--json] [--final]
  stop-closeout.sh --agent NAME --retire BRANCH --reason "why the work is not wanted" [--in REPO]
  stop-closeout.sh --agent NAME --encode-check      one line: did this session run an encode pass
"""
from __future__ import annotations

import argparse
import calendar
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
import _iteration_commit_result  # noqa: E402  the commit-result parse, shared with session-close-flush.py
from _claude_records import find_records  # noqa: E402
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
    "time_budget_s": 420,
    "max_rounds": 4,
    "delete_local_merged": True,
    "local_branch_idle_hours": 24,
    "max_local_branches": 200,
    "delete_remote_merged": True,
    "remote_branch_idle_days": 7,
    "max_remote_branches": 100,
    "mirror_remotes": [],
    "remove_worktrees": True,
    "worktree_idle_hours": 72,
    "max_worktrees": 20,
    "retired_keep_days": 30,
    "review_at_stop": True,
    "review_max_files": 12,
    "fire_housekeeping": True,
    "sibling_repos": True,
    "protected_prefixes": ["release/", "recover/", "promote/", "backup/"],
}

# Reasons that mean "this round ran out of time or cap", never "this must stay".
CUTS = ("not reached this round", "over this stop's cap or time", "no time left this stop")

# Ignored files a clean worktree may hold and lose: all of it is rebuilt by a build or a run.
REGENERABLE = {"node_modules", ".next", "__pycache__", ".pytest_cache", "build", "dist",
               ".gradle", ".venv", "venv", ".mypy_cache", ".ruff_cache", "target"}


# ── plumbing ─────────────────────────────────────────────────────────────────

def run(cmd, cwd=None, timeout=60, env=None, inp=None):
    """(rc, stdout, stderr). Never raises: 124 is a timeout, 127 a command that did not start."""
    try:
        p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=max(1, timeout), env=env,
                           input=inp)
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
    try:                                 # two stops on one box share this file
        from _fileops import locked_append_jsonl as locked  # type: ignore
    except Exception:  # noqa: BLE001
        locked = None

    def log(entry):
        row = {"ts": _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "epoch": int(time.time()),
               "agent": agent, "sid": sid, **entry}
        try:
            ledger.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        if locked is not None:
            try:
                locked(ledger, row)
                return True
            except Exception:  # noqa: BLE001 - the plain append below still records it
                pass
        try:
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
    for cand in ("main", "master"):          # a repo with no origin: its own branch of that name
        rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % cand)
        if rc == 0:
            return cand
    return "main"


def has_origin(repo):
    """An origin remote is configured here. Read from the config, so a remote that only does
    not answer right now is never mistaken for none."""
    return git(repo, "remote", "get-url", "origin")[0] == 0


def judge_ref(repo):
    """The ref 'merged' is judged against: origin's default branch, or in a repo with no origin
    remote its own main or master (a Mind may live on one box and on no host). '' when neither
    can be named: then nothing is judged."""
    if has_origin(repo):
        return "refs/remotes/origin/%s" % default_branch(repo)
    for cand in ("main", "master"):
        if git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % cand)[0] == 0:
            return "refs/heads/%s" % cand
    return ""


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


# ── what this session made: evidence from its own record ─────────────────────

_TS_RE = re.compile(rb'"timestamp"\s*:\s*"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)')
_COMMIT_RE = re.compile(rb'\[(?:detached HEAD|[^\]\[\s]{1,120}) (?:\(root-commit\) )?([0-9a-f]{7,40})\]'
                        rb'|commit_sha\\*"\s*:\s*\\*"([0-9a-f]{7,40})')
# A call that MAKES a commit: a git verb that writes one, or a script that commits. Only such a
# call's own output names this session's commits. A log, a show, a goal record or a ledger it
# printed names other sessions' commits too, made after this one began (research PR 998).
_COMMIT_CALL_RE = re.compile(
    r"\bgit(?:\s+-[cC]\s+\S+|\s+--?[\w-]+(?:=\S+)?)*\s+(?:commit|cherry-pick|revert|am|merge|pull)(?![\w-])"
    r"|\b(?:iteration-commit|iteration-close|worker-own-merge|worker-ref-consume)\.sh\b")
_LEAD = r"(?:(?<![\w/-])|(?<=origin/)|(?<=refs/heads/))"
_TRAIL = r"(?![\w/-]|\.\w)"
# Only the lines of a record that name a git verb are kept: they are all the ownership tests
# below read, and the file contents a session sends are many times their size.
_CMD_RE = re.compile(r"git|checkout|switch|branch|worktree|push")
# A command that MAKES a branch, up to its name: switch -c, checkout -b, git branch, or the
# -b/--branch flag of any wrapper. Naming a branch (log, diff, delete, prose) makes nothing.
_MAKES = (r"(?:switch\s+(?:-[cC]|--create)\s+|checkout\s+(?:-B|--orphan)\s+"
          r"|\bgit(?:\s+-[cC]\s+\S+)*\s+branch\s+(?:(?:--track|--no-track|-t)\s+)*"
          r"|(?<![\w-])(?:-b|--branch)[\s=]+)[\"']?")


# A line that writes a file: an edit tool's call, or a command that changes one in place.
_EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_EDIT_RE = re.compile(r"\b(?:[Ee]dit|[Ww]rite|MultiEdit|write_text|write_bytes|writeFile\w*)\s*\("
                      r"|\bsed\s+-i|\btee\s|\bgit\s+(?:apply|mv|rm)\b|\b(?:mv|cp|rm)\s"
                      r"|(?<![<>=-])>>?\s*[\w\"'./~$-]")


def _slashes(text):
    """One spelling for a path, however a command or a script wrote its separators."""
    return (text or "").replace("\\\\", "/").replace("\\", "/")


def find_transcript(sid, home=None):
    """This session's own record on this box, or None: the longest copy, in whichever settings
    folder it lies. `home`: one records folder to read instead."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{7,63}", sid or ""):
        return None
    try:
        hits = ([p for p in Path(home).glob("*/%s.jsonl" % sid) if p.is_file()] if home
                else find_records(sid))
        return max(hits, key=lambda p: p.stat().st_size) if hits else None
    except OSError:
        return None


def _strings(node, out):
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for v in node.values():
            _strings(v, out)
    elif isinstance(node, list):
        for v in node:
            _strings(v, out)


def _made_commits(raw, maker, commits):
    """Add the commits named in the output of this record line's commit-making calls. Output of
    any other call (a log, a show, a record it read) is not this session's word that it made
    them."""
    try:
        doc = json.loads(raw)
    except ValueError:
        return
    msg = doc.get("message") if isinstance(doc, dict) else None
    parts = msg.get("content") if isinstance(msg, dict) else None
    for part in parts if isinstance(parts, list) else []:
        if (isinstance(part, dict) and part.get("type") == "tool_result"
                and part.get("tool_use_id") in maker):
            out = []
            _strings(part.get("content"), out)
            for m in _COMMIT_RE.finditer("\n".join(out).encode("utf-8", "replace")):
                commits[(m.group(1) or m.group(2)).decode()] = True


def session_evidence(sid, transcript=None, deadline=None, max_bytes=2 * 10 ** 9):
    """What this session's own record shows it did: the lines of every command and edit it sent
    that name a git verb (inputs), the commits its commit-making calls reported (commits; a
    sha it only read in other output is not one), the session lines
    it wrote into commit messages (trailers), and its first moment (start).
    ok=False when the record could not be read: then nothing is called this session's own, and
    nothing is deleted on that word."""
    ev = {"ok": False, "start": None, "inputs": "", "commits": [], "trailers": [], "note": "",
          "edits": "", "text": ""}
    path = Path(transcript) if transcript else find_transcript(sid)
    if not path:
        ev["note"] = "this session's record was not found on this box"
        return ev
    chunks, commits, wrote, maker = [], {}, [], set()
    try:
        if path.stat().st_size > max_bytes:
            ev["note"] = "this session's record is too large to read"
            return ev
        with open(path, "rb") as fh:
            for raw in fh:
                if deadline and time.time() > deadline:
                    ev["note"] = "this session's record was not read in time"
                    return ev
                if ev["start"] is None:
                    m = _TS_RE.search(raw)
                    if m:
                        ev["start"] = calendar.timegm(time.strptime(m.group(1).decode(),
                                                                    "%Y-%m-%dT%H:%M:%S"))
                if b'"tool_result"' in raw and maker and _COMMIT_RE.search(raw):
                    _made_commits(raw, maker, commits)
                if b'"tool_use"' not in raw:
                    continue
                try:
                    doc = json.loads(raw)
                except ValueError:
                    continue
                msg = doc.get("message") if isinstance(doc, dict) else None
                parts = msg.get("content") if isinstance(msg, dict) else None
                for part in parts if isinstance(parts, list) else []:
                    if isinstance(part, dict) and part.get("type") == "tool_use":
                        first = len(chunks)
                        _strings(part.get("input"), chunks)
                        inp = part.get("input")
                        if part.get("id") and any(_COMMIT_CALL_RE.search(x)
                                                  for x in chunks[first:]):
                            maker.add(part["id"])
                        if part.get("name") in _EDIT_TOOLS and isinstance(inp, dict):
                            wrote.append(str(inp.get("file_path") or inp.get("notebook_path")
                                             or ""))
    except Exception:  # noqa: BLE001 - unread for any reason: nothing is called its own
        ev["note"] = "this session's record could not be read"
        return ev
    if ev["start"] is None:
        ev["note"] = "this session's record carries no time"
        return ev
    text = "\n".join(chunks)
    # The session line this session wrote into its own commit messages names its commits even
    # when a commit printed nothing this record kept.
    trailers = list(dict.fromkeys(
        re.findall(r"Claude-Session:\s*(https?://[\w./:%-]+)", text)))[:5]
    lines = text.splitlines()
    ev.update(ok=True, commits=list(commits), trailers=trailers,
              inputs="\n".join(ln for ln in lines if _CMD_RE.search(ln)),
              # For a repo other than this one: the files its edit tools named and every line
              # of its own that writes a file (edits), and all it sent, to find a name in.
              edits=_slashes("\n".join(wrote + [ln for ln in lines if _EDIT_RE.search(ln)])),
              text=text)
    return ev


def _named(ev, name):
    """The session's own commands or edits named this branch, as a whole name."""
    if not (ev and ev.get("ok") and name) or name not in ev["inputs"]:
        return False
    return bool(re.search(_LEAD + re.escape(name) + _TRAIL, ev["inputs"]))


def _made_by(ev, name):
    """One of the session's own command lines made a branch of this name."""
    if not (ev and ev.get("ok") and name) or name not in ev["inputs"]:
        return False
    return bool(re.search(_MAKES + re.escape(name) + _TRAIL, ev["inputs"]))


def _pushed_by(ev, short):
    """One of the session's own command lines pushed this branch by name: the name is an
    argument of that push, not a word later on the line (another command, a comment)."""
    if not (ev and ev.get("ok") and short) or short not in ev["inputs"]:
        return False
    return bool(re.search(r"\bpush\b[^\n;&|#]{0,300}?(?:(?<=[\s:+\"'])|(?<=refs/heads/))"
                          + re.escape(short) + _TRAIL, ev["inputs"]))


def _first_seen(repo, ref):
    """(unix time, message) of the oldest entry this box's reflog keeps for ref, or None."""
    rc, out, _ = git(repo, "reflog", "show", "--date=unix", "--format=%gd%x09%gs", ref)
    lines = (out or "").strip().splitlines()
    m = re.search(r"@\{(\d+)\}", lines[-1]) if rc == 0 and lines else None
    return (int(m.group(1)), lines[-1].partition("\t")[2]) if m else None


def _pushed_here(repo, ev, short):
    """This box wrote origin's branch first, by a push, since the session began. A branch
    somebody else pushed reaches this box by a fetch, and the reflog says which it was."""
    seen = _first_seen(repo, "refs/remotes/origin/%s" % short)
    return bool(seen and seen[0] >= ev["start"] - 60 and "push" in seen[1])


def _own_branch(repo, ev, short):
    """'made' when this session created the branch on this box, 'used' when it only named it,
    '' otherwise. 'made' needs every half: one of its own commands made a branch of that name
    (naming one, in a log or a sentence, is not making it); the branch was created here since
    the session began; and origin's branch of that name, if there is one, was first written by
    this box's push. Without the last, a local copy of somebody else's branch (made from
    FETCH_HEAD, a sha, another remote) would read as this session's work."""
    if not _named(ev, short):
        return ""
    seen = _first_seen(repo, "refs/heads/%s" % short)
    if (_made_by(ev, short) and seen and seen[0] >= ev["start"] - 60
            and "Created from" in seen[1]):
        rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet",
                       "refs/remotes/origin/%s" % short)
        if rc != 0 or _pushed_here(repo, ev, short):
            return "made"
    return "used"


def _own_worktree(ev, path):
    if not (ev and ev.get("ok")) or not path:
        return ""
    tail = "/".join(Path(path).as_posix().rstrip("/").split("/")[-2:])
    # Its own command added it: a worktree it only looked into belongs to whoever did.
    if not any(re.search(r"worktree\s+add\b[^\n;&|#]*?" + re.escape(t) + r"(?![\w.-])",
                         ev["inputs"]) for t in (tail, tail.replace("/", "\\"))):
        return ""
    seen = _first_seen(path, "HEAD")
    return "made" if seen and seen[0] >= ev["start"] - 60 else "used"


def _said(ev, name):
    """The session's own commands or edits used this folder name, as a whole name."""
    text = (ev or {}).get("text") or ""
    return bool(ev and ev.get("ok") and name and name in text
                and re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text))


def _edited(ev, name, rel):
    """One of the session's own edits, or a line of its own that writes a file, names this
    file of the repo called name. A file it only read is not one it changed. The path must
    follow the repo's folder name, or stand by itself on a line that names the repo (a command
    run from inside it): a deeper path that only ends the same way is another file."""
    rel = _slashes(rel).strip("/")
    text = (ev or {}).get("edits") or ""
    if not (ev and ev.get("ok") and rel and name and rel in text):
        return False
    pat = re.compile(r"(?:(?<![\w.-])%s/|(?<![\w./-]))%s(?![\w-]|\.\w)"
                     % (re.escape(name), re.escape(rel)))
    return any(name in ln and pat.search(ln) for ln in text.splitlines() if rel in ln)


def adds_nothing(repo, sha, base_ref):
    """Merging sha into the default branch would change no file there: its work is already on
    it, whatever commits delivered it (a squash, a rebase). False on a conflict, an old git,
    or any answer that could not be read."""
    rc, out, _ = git(repo, "merge-tree", "--write-tree", base_ref, sha, timeout=60)
    if rc != 0 or not out.strip():
        return False
    rc2, tree, _ = git(repo, "rev-parse", "--verify", "--quiet", "%s^{tree}" % base_ref)
    return rc2 == 0 and bool(tree.strip()) and out.split()[0] == tree.strip()


def _ahead(repo, sha, base_ref):
    rc, out, _ = git(repo, "rev-list", "--count", "%s..%s" % (base_ref, sha))
    try:
        return int(out.strip()) if rc == 0 else None
    except ValueError:
        return None


# ── lane: tracking refs ──────────────────────────────────────────────────────

def lane_refs(repo, dry, budget):
    """Fetch, and drop tracking refs whose branch is gone. ok=False means origin was not read,
    and every lane that judges 'merged' then stands down."""
    if not has_origin(repo):
        # Nothing to fetch and nothing to prune. The lanes judge against this repo's own branch.
        if judge_ref(repo):
            return {"ok": True, "pruned": 0, "local_only": True}
        return {"ok": False, "note": "no origin remote and no main or master branch here"}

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

def _push(repo, env, budget, sha=None, whole_branch=False):
    """sha: one commit or a list of them, oldest first. The route the script took comes back
    with it: no-remote (nothing to publish to), only-session, or normal. A normal route whose
    merge did not land ends only-session, so that word is read last."""
    args = [BASH, (SCRIPT_DIR / "session-close-push.sh").as_posix(), "--repo",
            Path(repo).as_posix(), "--strict"]
    for one in ([sha] if isinstance(sha, str) else list(sha or [])):
        args += ["--commit", one]
    if whole_branch:        # the script otherwise sends only what is named (another session's never)
        args.append("--whole-branch")
    rc, out, err = run(args, cwd=repo, timeout=budget.take(330), env=env)
    route = ("no-remote" if "ROUTE no-remote" in out
             else "only-session" if "ROUTE only-session" in out else "normal")
    m = re.search(r"ROUTE only-session [^\n]*\binflight=(\d+)", out)
    return {"rc": rc, "route": route, "tail": (err or out).strip().splitlines()[-1:],
            "inflight": int(m.group(1)) if m else 0}


def _own_unpublished(repo, ev, cap=60):
    """This session's own commits that HEAD holds and origin's branch does not, oldest first:
    the ones its commands reported or signed, made since it began. A chat session that
    committed along the way owes those to origin as much as the commit its stop makes, and a
    commit nobody names is one session-close-push.sh takes for another session's."""
    jref = judge_ref(repo)
    if not (ev and ev.get("ok") and jref.startswith("refs/remotes/")):
        return []
    said = [s for s in (ev.get("commits") or []) if re.fullmatch(r"[0-9a-f]{7,40}", s or "")]
    signed = set(ev.get("trailers") or [])
    start = int(ev.get("start") or 0)
    rc, out, _ = git(repo, "log", "--reverse", "--no-merges", "-n", str(cap),
                     "--format=%H%x09%ct%x09%(trailers:key=Claude-Session,valueonly,separator=%x20)",
                     "%s..HEAD" % jref, timeout=60)
    mine = []
    for line in out.splitlines() if rc == 0 else []:
        full, _, rest = line.partition("\t")
        when, _, urls = rest.partition("\t")
        if not when.strip().isdigit() or int(when) < start - 60:
            continue                         # older than the session: a sha it only read about
        if any(full.startswith(s) for s in said) or signed & set(urls.split()):
            mine.append(full)
    return mine


def lane_save(repo, session_agent, sid, path, dry, budget, ev=None):
    """A chat session's stop commits and pushes here. A runner's stop did both already
    (graceful-stop D6.62 and D6.65) and a worker's went to its own carrier ref. ev (the
    session's own record) names the commits it made along the way, which go out with the
    stop's own."""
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
    res = _iteration_commit_result.parse(rc, so, se)
    out["commit_rc"] = rc                # 0 also when there was nothing to commit
    out["commit_tail"] = res["tail"]
    if res["skipped"]:
        out["skipped"] = True            # rc 0, but no commit ran: not "nothing to commit"
    sha = res["sha"]
    if sha:
        out["committed"] = res["files"]
    out["sha"] = sha
    named = list(dict.fromkeys(_own_unpublished(repo, ev) + ([sha] if sha else [])))
    if sha and len(named) > 1:               # the stop's own commit is the newest: it goes last
        rc, full, _ = git(repo, "rev-parse", "--verify", "--quiet", "%s^{commit}" % sha)
        if rc == 0 and full.strip() in named[:-1]:
            named = named[:-1]
    out["named"] = named
    out["push"] = _push(repo, env, budget, named)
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


def _own_refs(repo, ev, hyg):
    """The hygiene classifier's answer for another repo, cut to the branches this session's
    own commands made or pushed: nobody else's branch there is read or judged."""
    res = {"merged_candidates": [], "unmerged_report": [], "kept": [], "error": None}
    base, jref = default_branch(repo), judge_ref(repo)
    rc, so, se = git(repo, "for-each-ref", "--format=%(refname)\t%(objectname)", "refs/heads",
                     "refs/remotes/origin", timeout=60)
    if rc != 0:
        res["error"] = (se or so).strip()[:200]
        return res
    for line in so.splitlines():
        full, _, sha = line.partition("\t")
        for lead, tag in (("refs/heads/", ""), ("refs/remotes/origin/", "origin/")):
            if full.startswith(lead):
                short = full[len(lead):]
                break
        else:
            continue
        if (short == base or short in hyg.PROTECTED_BRANCHES
                or short.startswith(tuple(hyg.USER_NAMESPACES))
                or not (_made_by(ev, short) or _pushed_by(ev, short))):
            continue
        entry = {"branch": tag + short, "sha": sha.strip()}
        if jref and is_ancestor(repo, entry["sha"], jref):
            res["merged_candidates"].append(dict(entry, ancestry_merged=True))
        else:
            res["unmerged_report"].append(entry)
    return res


NOT_OURS = "left to another stop: a worker deletes on origin only what it pushed"


def lane_branches(repo, cfg, dry, budget, log, open_goals=None, pr_refs=None, now=None,
                  ev=None, own_only=False, handed=(), sent=()):
    """Every branch is deleted or kept with its reason in items. A branch this session made
    (ev) is judged as its owner would: finished means gone now, unfinished is the stopping
    agent's to settle (todo). Every other branch follows the rules a sweep follows.
    own_only (another repo this session worked in): only its own branches are read at all.
    handed and sent (a worker Body): refs that hold its finished work besides the default
    branch, for a branch here and for one it pushed."""
    out = {"local_deleted": [], "remote_deleted": [], "left": 0, "note": "", "items": [],
           "cut": 0}
    now = now or time.time()
    hyg = _hygiene()
    if own_only:
        res = _own_refs(repo, ev, hyg)
    else:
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
    base_ref = judge_ref(repo)
    if not base_ref:
        out["note"] = "no default branch could be named, branches left"
        return out
    local_only = base_ref.startswith("refs/heads/")
    if local_only and not own_only:
        # The sweep's classifier judges against origin's branch, which this repo does not
        # have: what it called unmerged is judged again against the repo's own branch.
        landed = [c for c in res["unmerged_report"] if is_ancestor(repo, c["sha"], base_ref)]
        res["unmerged_report"] = [c for c in res["unmerged_report"] if c not in landed]
        res["merged_candidates"] += [dict(c, ancestry_merged=True) for c in landed]
    on_main = current_branch(repo)
    shielded = tuple(cfg["protected_prefixes"])
    # A namespace with a branch checked out somewhere is somebody's live work: all of it stays.
    live = tuple(sorted({b.split("/", 1)[0] + "/" for b in checked if "/" in b}))
    prs = []

    def open_prs():
        if not prs:
            prs.append(pr_refs() if pr_refs is not None else open_pr_refs(repo, budget))
        return prs[0]

    def keep(where, short, sha, why, own="", todo=False, **facts):
        out["left"] += 1
        out["cut"] += why in CUTS
        out["items"].append(dict(kind="branch", where=where, name=short, sha=sha, why=why,
                                 mine=own, todo=bool(todo), **facts))

    def drop_local(short, sha, own):
        if not cfg["delete_local_merged"]:
            return keep("here", short, sha, "switched off", own)
        if len(out["local_deleted"]) >= int(cfg["max_local_branches"]) or budget.left() < 5:
            return keep("here", short, sha, CUTS[0], own)
        if dry:
            return out["local_deleted"].append(short)
        # The first look is seconds old by now, and update-ref does not refuse a branch a
        # worktree has checked out since: look again right before the delete.
        used = _branches_in_use(repo, gitdirs)
        if used is not None and short not in used and delete_local_branch(repo, short, sha, log):
            return out["local_deleted"].append(short)
        return keep("here", short, sha, "in use or moved since it was judged", own)

    rows = [(c["branch"], c["sha"],
             "merged" if c.get("ancestry_merged") else "merged by a pull request only")
            for c in res["merged_candidates"]]
    rows += [(c["branch"], c["sha"], "not merged") for c in res["unmerged_report"]]
    rows += [(c["branch"], c["sha"], "named by an open goal") for c in res["kept"]]
    made, open_here, remote = set(), set(), []
    for name, sha, state in rows:
        if name.startswith("origin/"):
            remote.append((name.split("origin/", 1)[-1], sha, state))
            continue
        if budget.left() < 5:                # not judged: said so, never called kept
            keep("here", name, sha, CUTS[2])
            continue
        short, own = name, _own_branch(repo, ev, name)
        if own_only and own != "made":
            continue                         # another repo: nobody else's branch is listed
        if own == "made":
            made.add(short)
        if short in checked:
            # Its own worktree is listed by the worktree lane. The main checkout left on its
            # own branch is listed by nothing else, so that one is its maker's to switch back.
            here = own == "made" and short == on_main
            keep("here", short, sha, "checked out in a worktree", own, todo=here, on_main=here)
        elif short.startswith(shielded):
            keep("here", short, sha, "protected name", own)
        elif own == "made":
            # This session's own branch: no idle wait, and an open goal naming it does not
            # hold it, because the one who would come back to it is the one walking away.
            if (state == "merged" or is_ancestor(repo, sha, base_ref)
                    or adds_nothing(repo, sha, base_ref)
                    or any(is_ancestor(repo, sha, h) for h in handed)):
                drop_local(short, sha, own)
                continue
            rc, tip, _ = git(repo, "rev-parse", "--verify", "--quiet",
                             "refs/remotes/origin/%s" % short)
            on_origin = rc == 0 and tip.strip() == sha
            refs = open_prs() if on_origin else set()
            if on_origin and refs is not None and short in refs:
                drop_local(short, sha, own)  # origin holds the tip and a pull request tracks it
                continue
            open_here.add(short)
            keep("here", short, sha, "not merged", own, todo=True,
                 ahead=_ahead(repo, sha, base_ref), on_origin=on_origin,
                 pr=None if refs is None else False, local=local_only)
        elif state != "merged":
            keep("here", short, sha, state, own)
        elif short.startswith(live):
            keep("here", short, sha, "its namespace has a branch checked out", own)
        else:
            age = _reflog_age_h(repo, "refs/heads/%s" % short, now)
            if age is None or age < float(cfg["local_branch_idle_hours"]):
                keep("here", short, sha, "inside its idle period", own)
            else:
                drop_local(short, sha, own)
    if not remote:
        return out
    if not cfg["delete_remote_merged"]:
        for short, sha, _ in remote:
            keep("origin", short, sha, "switched off")
        return out
    narrow = own_only or cfg["delete_remote_merged"] == "own"
    if narrow:                               # only what this session pushed is asked about
        mine = [r for r in remote
                if ev and ev.get("ok") and (r[0] in made or _pushed_by(ev, r[0]))]
        if not own_only:
            for short, sha, state in remote:
                if (short, sha, state) not in mine:
                    keep("origin", short, sha, NOT_OURS)
        remote = mine
        if not remote:
            return out
    refs = open_prs()
    if refs is None:
        for short, sha, _ in remote:
            keep("origin", short, sha, "open pull requests unreadable")
        out["note"] = "open pull requests unreadable, remote branches left"
        return out
    heads = {}
    for name in ["origin"] + [m for m in (cfg.get("mirror_remotes") or []) if m != "origin"]:
        if name != "origin" and git(repo, "remote", "get-url", name)[0] != 0:
            continue                         # this clone has no such remote
        heads[name] = remote_heads(repo, name, budget.take(45))
        if heads[name] is None:
            for short, sha, _ in remote:
                keep("origin", short, sha, "a remote did not answer")
            out["note"] = "remote %s did not answer, remote branches left" % name
            return out
    mirrors = [m for m in heads if m != "origin"]
    for short, sha, state in remote:
        if budget.left() < 5:
            keep("origin", short, sha, CUTS[2])
            continue
        own = ""
        if ev and ev.get("ok"):
            mine = short in made or _pushed_by(ev, short)
            # The stop's own fetch stores every branch new to this box, so "first seen since
            # the session began" proves nothing: the first write must be this box's push.
            if mine and _pushed_here(repo, ev, short):
                own = "made"
            elif mine or _named(ev, short):
                own = "used"
        if narrow and own != "made":
            if not own_only:
                keep("origin", short, sha, NOT_OURS, own)
            continue
        merged = state == "merged"
        if own == "made" and not merged:
            merged = (is_ancestor(repo, sha, base_ref) or adds_nothing(repo, sha, base_ref)
                      or any(is_ancestor(repo, sha, h) for h in sent))
        rc, _, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % short)
        local_left = rc == 0 and short not in out["local_deleted"]
        on = [m for m in mirrors if short in heads[m]]
        if short in refs:
            keep("origin", short, sha, "an open pull request uses it", own)
        elif short.startswith(shielded):
            keep("origin", short, sha, "protected name", own)
        elif not merged:
            keep("origin", short, sha, state, own,
                 todo=own == "made" and short not in open_here,
                 ahead=_ahead(repo, sha, base_ref) if own == "made" else None)
        elif local_left:
            keep("origin", short, sha, "a local branch of that name is left", own)
        elif own != "made" and (short in checked or short.startswith(live)):
            keep("origin", short, sha, "its namespace has a branch checked out", own)
        elif (heads["origin"].get(short) != sha          # it moved, or it is gone
              or any(heads[m][short] != sha for m in on)):   # a mirror holds another commit
            keep("origin", short, sha, "moved, or a mirror holds another commit", own)
        else:
            # A branch pushed today can point at an old commit, so the tip's date is not
            # enough: the tracking ref must also have sat unmoved on this box for the whole
            # period. A branch this session pushed itself needs no such wait.
            age = _commit_age_d(repo, sha, now)
            seen = _reflog_age_h(repo, "refs/remotes/origin/%s" % short, now)
            if own != "made" and (age is None or seen is None or min(age, seen / 24.0)
                                  < float(cfg["remote_branch_idle_days"])):
                keep("origin", short, sha, "inside its idle period", own)
            elif (len(out["remote_deleted"]) >= int(cfg["max_remote_branches"])
                  or budget.left() < PUSH_S * (len(on) + 1)):
                keep("origin", short, sha, CUTS[0], own)
            elif dry or delete_remote_branch(repo, short, sha, log, on):
                out["remote_deleted"].append(short)
            else:
                keep("origin", short, sha, "the remote refused the delete", own)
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


def _all_on(repo, shas, refs, cap=100):
    """Every sha is on one of refs. False when there are too many to check."""
    uniq = [s for s in dict.fromkeys(shas) if s and set(s) != {"0"}]
    if len(uniq) > cap:
        return False
    return all(any(is_ancestor(repo, s, r) for r in refs) for s in uniq)


def _landed_otherwise(repo, head, shas, base_ref, cap=100):
    """The worktree's HEAD adds nothing to the default branch (a squash or a rebase landed its
    work), and every other commit its reflog names is on the default branch or behind HEAD."""
    uniq = [s for s in dict.fromkeys(shas) if s and set(s) != {"0"}]
    if not head or len(uniq) > cap or not adds_nothing(repo, head, base_ref):
        return False
    return all(is_ancestor(repo, s, base_ref) or is_ancestor(repo, s, head) for s in uniq)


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


def _keep_worktree(repo, w, cfg, out, budget, base_ref, now, scan_s, own="", handed=()):
    """Why this worktree stays, or None when every proof of a finished one holds. One this
    session made itself (own) skips the idle wait: the one who would come back is leaving."""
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
    if own != "made" and idle < float(cfg["worktree_idle_hours"]):
        return "used in the last %d h" % int(cfg["worktree_idle_hours"])
    shas = [w.get("head")] + reflog.split()
    if not (_all_merged(repo, shas, base_ref)
            or (own == "made" and _landed_otherwise(repo, w.get("head"), shas, base_ref))
            or (own == "made" and handed
                and _all_on(repo, shas, (base_ref,) + tuple(handed)))):
        return "its HEAD or reflog names a commit not on the default branch"
    if not _only_regenerable_ignored(path):
        return "has uncommitted or ignored files"
    if has_links(path, time.time() + scan_s):
        return "holds a link or junction"
    return None


def _rel(repo, path):
    try:
        return Path(path).resolve().relative_to(Path(repo).resolve()).as_posix()
    except (OSError, ValueError):
        return Path(path).as_posix()


def lane_worktrees(repo, cfg, dry, budget, log, remover=None, now=None, scan_s=20, ev=None,
                   own_only=False, handed=()):
    """own_only (another repo this session worked in): only a worktree it made is read, and
    no gone record is pruned. handed (a worker Body): refs that hold its finished work besides
    the default branch."""
    out = {"removed": [], "kept": [], "pruned": 0, "empty_dirs": 0, "left": 0, "note": "",
           "items": [], "cut": 0}
    now = now or time.time()
    wts = worktrees(repo)
    if wts is None or not wts:
        out["note"] = "worktrees unreadable"
        return out
    base_ref = judge_ref(repo)
    if not base_ref:
        out["note"] = "no default branch could be named, worktrees left"
        return out
    remover = remover or (lambda p: _teardown(repo, p))
    # Gone records first. worktree-teardown.sh ends with git worktree prune, which drops EVERY
    # gone record and its reflog (rb-101845), so one unproven record keeps every worktree.
    prunable = [] if own_only else [w for w in wts[1:] if w.get("prunable")]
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
        own = _own_worktree(ev, path)
        if own_only and own != "made":
            continue                        # another repo: nobody else's worktree is listed
        why = _keep_worktree(repo, w, cfg, out, budget, base_ref, now, scan_s, own, handed)
        if not why and not proven:
            why = "a gone worktree record with unmerged commits would be pruned with it"
        if not why and not dry:
            again = worktrees(repo)
            if budget.left() < TEARDOWN_S:
                why = "no time left this stop"
            elif again is None or (not own_only and any(x.get("prunable") for x in again)):
                why = "a gone worktree record appeared while this ran"
        if why:
            out["left"] += 1
            out["kept"].append({"path": path, "why": why})
            out["cut"] += why in CUTS
            out["items"].append({"kind": "worktree", "where": "here", "name": _rel(repo, path),
                                 "why": why, "mine": own,
                                 "todo": own == "made" and why not in CUTS + ("switched off",)})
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
    if own_only:
        return out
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
            if d.is_symlink():              # os.walk would start inside the target and empty it
                os.unlink(d)
            else:
                for sub, _, _ in os.walk(d, topdown=False):
                    os.rmdir(sub)
            out["empty_dirs"] += 1
        except OSError:
            out["left"] += 1
    return out


# ── lane: a worker Body's carrier ref ────────────────────────────────────────

def lane_carrier(repo, agent, sid, budget):
    """Is this worker Body's checkout on its carrier ref on origin? published is True, False,
    or None when that could not be read (then nothing is said either way). held is True only
    while origin itself shows it: the ref holds HEAD now, or HEAD holds nothing origin's
    default branch and the ref do not."""
    out = {"ref": "refs/workers/%s/%s" % (agent, sid), "published": None, "held": False,
           "ahead": 0, "note": ""}
    rc, head, _ = git(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    head = head.strip()
    if not (agent and sid) or rc != 0 or not head:
        out["note"] = "no session id or no HEAD, so the carrier ref was not read"
        return out
    rc, so, _ = git(repo, "ls-remote", "origin", out["ref"], timeout=budget.take(45))
    if rc != 0:
        out["note"] = "origin did not answer for the carrier ref"
        return out
    tip = so.split()[0] if so.strip() else ""
    known = bool(tip) and git(repo, "cat-file", "-e", "%s^{commit}" % tip)[0] == 0
    if tip == head or (known and is_ancestor(repo, head, tip)):
        out["published"] = out["held"] = True
        return out
    args = ["rev-list", "--count", head, "--not", judge_ref(repo)] + ([tip] if known else [])
    rc, n, _ = git(repo, *args)
    try:
        out["ahead"] = int(n.strip()) if rc == 0 else None
    except ValueError:
        out["ahead"] = None
    if out["ahead"] == 0:
        out["published"] = out["held"] = True
        return out
    # The reducer deletes a carrier ref it has merged. The push that fed the ref left a marker
    # naming the commit and the session, so a drained ref is told from one never written.
    rc, gd, _ = git(repo, "rev-parse", "--absolute-git-dir")
    try:
        mark = (Path(gd.strip()) / "iteration-push-worker-published").read_text(
            encoding="utf-8", errors="replace").split() if rc == 0 and gd.strip() else []
    except OSError:
        mark = []
    if mark[:2] == [head, sid]:
        out["published"] = True
    elif out["ahead"] is None:
        out["note"] = "the commits off the carrier ref could not be counted"
    else:
        out["published"] = False
    return out


# ── lane: the other repos this session worked in ─────────────────────────────

def sibling_candidates():
    """The other clones this agent may write to, by the hygiene sweep's own roster: main
    checkouts only, because a linked worktree is reached through the repo that owns it. None
    when the roster could not be read: that is never an empty roster."""
    try:
        repos, err = _hygiene().enumerate_repos(PROJECT_ROOT)
    except Exception:  # noqa: BLE001
        return None
    if err and "enumerated 0" in err:
        return []
    if err and len(repos) <= 1:
        return None
    home = _norm(PROJECT_ROOT)
    return [Path(p) for p in repos[1:] if _norm(p) != home and (Path(p) / ".git").is_dir()]


def _other_repos():
    """sibling_candidates, except inside a test run, which must never open the real repos."""
    return [] if os.environ.get("PYTEST_CURRENT_TEST") else sibling_candidates()


def _plain_remove(repo, path):
    """git's own removal, which refuses a worktree that is not clean and prunes no other."""
    rc, _, _ = git(repo, "-c", "core.longpaths=true", "worktree", "remove", str(path),
                   timeout=TEARDOWN_S)
    return rc == 0 and not Path(path).exists()


def _loose_files(repo, name, ev):
    """Files in another repo's main checkout that this session's own edits named, that changed
    since it began and are not committed. One item, or none."""
    rc, so, _ = git(repo, "status", "--porcelain", "--untracked-files=all", timeout=60)
    mine = []
    for line in so.splitlines() if rc == 0 else []:
        rel = line[3:].split(" -> ")[-1].strip().strip('"')
        try:
            fresh = (Path(repo) / rel).stat().st_mtime >= ev["start"] - 60
        except OSError:
            fresh = "D" in line[:2]      # a file it removed has no time left to read
        if fresh and _edited(ev, name, rel):
            mine.append(rel.rstrip("/"))
    if not mine:
        return []
    return [{"kind": "files", "where": "here", "name": "uncommitted files", "files": mine[:6],
             "count": len(mine), "why": "not committed", "mine": "made", "todo": True}]


def _session_commits(repo, ev, cap=80):
    """The commits this session's record reports that exist in this repo and were made since
    the session began (a short sha that only happens to match an older commit is not one)."""
    shas = [s for s in (ev.get("commits") or [])[-cap:] if re.fullmatch(r"[0-9a-f]{7,40}", s or "")]
    if not shas:
        return []
    rc, so, _ = run([GIT, "-C", str(repo), "cat-file", "--batch-check"],
                    inp="\n".join(shas) + "\n", timeout=30)
    found = []
    for line in so.splitlines() if rc == 0 else []:
        parts = line.split()
        if len(parts) != 3 or parts[1] != "commit":
            continue
        rc, ct, _ = git(repo, "log", "-1", "--format=%ct", parts[0])
        try:
            if rc == 0 and int(ct.strip()) >= ev["start"] - 60:
                found.append(parts[0])
        except ValueError:
            pass
    return found


def _unpushed(repo, shas, listed):
    """Of this session's commits here: the ones on a local branch that origin holds in no
    branch and whose work is not on the default branch by other commits. One item a branch.
    A branch already listed as this session's own is not listed twice."""
    if not has_origin(repo):
        return []                        # no remote there: a commit in that repo is saved
    base_ref = judge_ref(repo)
    by = {}
    for sha in shas:
        rc, on, _ = git(repo, "for-each-ref", "--contains", sha, "--format=%(refname:short)",
                        "refs/remotes/origin")
        if rc != 0 or on.strip():
            continue
        rc, at, _ = git(repo, "for-each-ref", "--contains", sha, "--format=%(refname:short)",
                        "refs/heads")
        heads = at.split() if rc == 0 else []
        if not heads or set(heads) & set(listed) or adds_nothing(repo, sha, base_ref):
            continue
        by.setdefault(heads[0], []).append(sha)
    return [{"kind": "commits", "where": "here", "name": b, "count": len(s), "sha": s[-1],
             "why": "not on origin", "mine": "made", "todo": True} for b, s in by.items()]


def lane_siblings(cands, ev, cfg, dry, budget, log, pr_refs=None, now=None, remover=None):
    """The other repos this session worked in, known by its own commands having used their
    folder name: what it made there and left. A finished branch or worktree of its own goes,
    with the proofs this repo's lanes use. An unfinished one, a file it changed and did not
    commit, and a commit of its own that origin does not hold are the stopping agent's to
    finish (todo). Nobody else's branch, worktree or file there is read, listed or touched,
    and a repo it never named is not opened."""
    out = {"repos": [], "items": [], "local_deleted": [], "remote_deleted": [], "removed": [],
           "note": ""}
    if not (ev and ev.get("ok")):
        return out
    named = [Path(p) for p in cands if _said(ev, Path(p).name)]
    if not named:
        return out
    said = _slashes(ev.get("text") or "")
    named.sort(key=lambda p: p.as_posix() not in said)      # a repo named by its path first
    hyg, notes = _hygiene(), []
    for p in named:
        name = p.name
        if budget.left() < 60:              # not read: said so, never called clean
            out["items"].append({"kind": "repo", "where": "here", "name": name, "repo": name,
                                 "why": CUTS[2], "mine": "", "todo": False})
            continue
        out["repos"].append(name)
        items = _loose_files(p, name, ev)
        own = _own_refs(p, ev, hyg)
        shas = _session_commits(p, ev)
        wts = worktrees(p) or []
        if (shas or own["merged_candidates"] or own["unmerged_report"]
                or any(_own_worktree(ev, w.get("path")) == "made" for w in wts[1:])):
            refs = lane_refs(p, dry, budget)
            if not refs.get("ok"):
                notes.append("%s: %s, so nothing there was judged"
                             % (name, refs.get("note") or "origin was not read"))
            else:
                slog = (lambda e, _n=name: log(dict(e, repo=_n)))
                wt = lane_worktrees(p, cfg, dry, budget, slog, now=now, ev=ev, own_only=True,
                                    remover=remover or (lambda w, _p=p: _plain_remove(_p, w)))
                br = lane_branches(p, cfg, dry, budget, slog, pr_refs=pr_refs, now=now, ev=ev,
                                   own_only=True)
                for key, got in (("removed", wt["removed"]), ("local_deleted", br["local_deleted"]),
                                 ("remote_deleted", br["remote_deleted"])):
                    out[key] += ["%s: %s" % (name, x) for x in got]
                notes += ["%s: %s" % (name, k["note"]) for k in (wt, br) if k.get("note")]
                items += wt["items"] + br["items"]
                items += _unpushed(p, shas, {i["name"] for i in br["items"]})
        for i in items:
            i["repo"], i["path"] = name, p.as_posix()
        out["items"] += items
    out["note"] = "; ".join(notes)[:300]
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


# ── a session's own unreviewed code, named before it walks away ──────────────

_CODE_RE = re.compile(r"(?:core/scripts/(?:[\w.-]+/)*[\w.-]+\.(?:py|sh)"
                      r"|mind_api/src/(?:[\w.-]+/)*[\w.-]+\.py"
                      r"|\.claude/skills/[\w.-]+/SKILL\.md)$")


def _is_code(rel):
    name = rel.rsplit("/", 1)[-1]
    return bool(_CODE_RE.match(rel)) and "/tests/" not in rel and not name.startswith("test_")


def session_code_files(repo, shas, cap=200):
    """Code files changed by the commits this session's own commands made, that still exist."""
    files = {}
    for sha in list(dict.fromkeys(s for s in shas if s))[:cap]:
        rc, out, _ = git(repo, "show", "--no-renames", "--name-only", "--format=",
                         "%s^{commit}" % sha)
        if rc != 0:
            continue                     # not a commit of this repo (a test fixture's, say)
        for rel in out.split("\n"):
            rel = rel.strip()
            if rel and _is_code(rel) and (Path(repo) / rel).is_file():
                files[rel] = True
    return sorted(files)


def session_commits(repo, ev, cap=300):
    """The commits this session made: the ones its commands reported, and every commit whose
    message carries a session line this session wrote."""
    shas, start = [], int(ev.get("start") or 0)
    for sha in list(ev.get("commits") or [])[:cap]:
        # A record also reports commits the session only read about (a log it printed, another
        # session's output). Its own were committed after it began.
        rc, out, _ = git(repo, "show", "-s", "--format=%ct", "%s^{commit}" % sha)
        if rc == 0 and out.strip().isdigit() and int(out.strip()) >= start - 60:
            shas.append(sha)
    for url in (ev.get("trailers") or []):
        exact = re.sub(r"([.\[\]*^$\\])", r"\\\1", url)        # the whole line, not a prefix of one
        rc, out, _ = git(repo, "log", "--all", "--grep=^Claude-Session: %s$" % exact,
                         "--format=%H", "-n", str(cap), timeout=90)
        if rc == 0:
            shas += out.split()
    return shas


def review_records(repo, budget=None):
    """Every agent's last fresh-eyes record. None when the shared state could not be read."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    rc, so, _ = run([BASH, (SCRIPT_DIR / "team-state-read.sh").as_posix(), "--field",
                     "agent_status", "--json"], cwd=repo,
                    timeout=budget.take(45) if budget else 45)
    if rc != 0:
        return None
    try:
        doc = json.loads(so)
    except ValueError:
        return None
    found, stack = [], [doc]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if isinstance(node.get("last_fresh_eyes_run"), dict):
                found.append(node["last_fresh_eyes_run"])
            stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            stack.extend(node)
    return found


def lane_review(repo, ev, cfg, budget, extra=(), asked=None, asked_at="", done=()):
    """What a stop lists for an optional fresh-eyes review: the code files this session's own
    commits changed that nobody has reviewed as they now stand. The stop names them in one
    line and never waits for the review. pending is what to review; asked is
    what this run asked for, with each file's signature. A file reviewed after this stop
    first asked counts as done even when the review's fixes changed it again. asked_at is the
    newest review record's time when this stop first asked (mark): the records' own clock, so
    no box's time zone enters the comparison. done is what an earlier round saw reviewed: the
    next review record replaces the one that showed it."""
    out = {"pending": [], "asked": {}, "note": "", "done": [], "mark": ""}
    files = session_code_files(repo, session_commits(repo, ev) + list(extra))
    if not files:
        return out
    try:
        from _fresh_eyes_signatures import file_sig  # type: ignore
        sigs = {f: file_sig(f, Path(repo)) for f in files}
    except Exception:  # noqa: BLE001
        out["note"] = "review signatures unreadable, so no file was listed for review"
        return out
    recs = review_records(repo, budget)
    if recs is None:
        out["note"] = "review records unreadable, so no file was listed for review"
        return out
    asked = asked or {}
    out["mark"] = max([str(r.get("time") or "") for r in recs] or [""])
    for f in files:
        ok = f in done
        for r in recs:
            sig = (r.get("content_signatures") or {}).get(f)
            if sig and sig == sigs[f]:
                ok = True
            elif (f in asked and str(r.get("time") or "") > asked_at
                  and (sig or f in (r.get("files") or []))):
                ok = True
        if ok and (f in asked or f in done):
            out["done"].append(f)
        if not ok:
            out["pending"].append(f)
    out["pending"] = out["pending"][:int(cfg["review_max_files"])]
    out["asked"] = {f: sigs[f] for f in out["pending"]}
    if out["pending"]:
        out.update(behind_main(repo, out["pending"], budget))
    return out


def behind_main(repo, files, budget=None):
    """How far this checkout is behind origin's default branch, and which of files read
    differently there: a review of those reads text the shared branch has moved past. alpha's
    field reading of 2026-12-16: 12 files asked for on a checkout 673 commits behind, 6 of them
    different on origin/main. Tree to tree, so it answers 'does the text differ', never 'who
    changed it' (guard-3094). {} when level with origin, or when the count cannot be read."""
    ref = "origin/" + default_branch(repo)
    rc, so, _ = git(repo, "rev-list", "--count", "HEAD.." + ref,
                    timeout=budget.take(20) if budget else 20)
    if rc != 0 or not so.strip().isdigit() or not int(so):
        return {}
    rc, names, _ = git(repo, "diff", "--name-only", "HEAD", ref, "--", *files,
                       timeout=budget.take(20) if budget else 20)
    differ = [f for f in files if f in set(names.splitlines())] if rc == 0 else None
    return {"behind": int(so), "differ": differ, "main_ref": ref}


# ── retire: the third way a session's own unmerged branch can end ────────────

def _record_retire(repo, agent, name, sha, reason, ref, keep_days, restore):
    """Write the decision where a later triage can read it (guard-6043). With the branch gone,
    a goal that cites its commit reads as work that never landed, and the next agent may land
    again what was dropped on purpose. The ledger is this box's only; the board is shared."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    # A repo with no remote keeps the archive itself, and its restore line is a plain branch.
    spot = "in that repo" if restore.startswith("git branch ") else "on origin"
    body = ("I retired branch %s (tip %s) at my session's stop because: %s. Its commits are not "
            "on the default branch and are not to be landed. Archive: %s %s, deleted "
            "after %d days. Restore: %s. Override if you disagree."
            % (name, sha, reason, ref, spot, keep_days, restore))
    rc, _, _ = run([BASH, (SCRIPT_DIR / "board-post.sh").as_posix(), "--channel", "decisions",
                    "--type", "decision", "--tags", "retired-branch,stop-closeout,%s" % sha[:10]],
                   cwd=repo, timeout=90, inp=body,
                   env=dict(os.environ, MIND_AGENT=agent or os.environ.get("MIND_AGENT", "")))
    return rc == 0


def retire(repo, sid, path, name, reason, cfg, log, ev=None, pr_refs=None, today=None,
           agent="", record=None, home=None, label=""):
    """Archive an unmerged branch this session made, then delete it. The tip is pushed to
    refs/retired/<date>/<name> on origin and read back BEFORE anything is deleted, so the work
    stays one fetch away until lane_retired deletes the archive retired_keep_days later. The
    decision is posted to the decisions board first too: no post, no delete.
    Returns {"ok": bool, "why": str, "refs": [...], "restore": str}. Refuses the default
    branch, a protected name, a branch in use, one with an open pull request, and any branch
    this session did not make: somebody else's unfinished work is not this stop's to end.
    For a branch in another repo, repo is that repo, home this one (the board post is made
    from here) and label the other repo's folder name."""
    def no(why):
        return {"ok": False, "why": why}

    reason = " ".join((reason or "").split())
    if len(reason) < 10:
        return no("give --reason: one sentence saying why this work is not wanted")
    if not re.fullmatch(r"[A-Za-z0-9][\w./-]*", name or "") or ".." in name:
        return no("not a branch name")
    local = not has_origin(repo)         # no remote: the archive is a ref in this repo
    if not (cfg["delete_local_merged"] and (local or cfg["delete_remote_merged"])):
        return no("branch deletion is switched off in stop_closeout")
    if name == default_branch(repo) or name.startswith(tuple(cfg["protected_prefixes"])):
        return no("the default branch and protected names are never retired")
    ev = ev if ev is not None else session_evidence(sid, deadline=time.time() + 90)
    if not ev.get("ok"):
        return no("%s, so it cannot be shown that this session made the branch"
                  % (ev.get("note") or "this session's record is unreadable"))
    made = _own_branch(repo, ev, name) == "made"
    pushed = (made or _pushed_by(ev, name)) and _pushed_here(repo, ev, name)
    if not (made or pushed):
        return no("this session did not make it. Open a pull request for it, or leave it: only "
                  "its maker's stop has to settle it")
    used = _branches_in_use(repo, {})
    if used is None or name in used:
        return no("a worktree has it checked out; switch that worktree away first")
    rc, out, _ = git(repo, "rev-parse", "--verify", "--quiet", "refs/heads/%s" % name)
    lsha = out.strip() if rc == 0 else ""
    heads = {} if local else remote_heads(repo, "origin")
    if heads is None:
        return no("origin did not answer")
    rsha = heads.get(name, "")
    if not (lsha or rsha):
        return no("no branch of that name here or on origin")
    if rsha and not pushed:
        return no("origin holds a branch of that name that this session did not push, so it is "
                  "somebody else's; nothing was deleted")
    mirrors = []
    if rsha:
        refs = pr_refs() if pr_refs is not None else open_pr_refs(repo)
        if refs is None:
            return no("open pull requests could not be read")
        if name in refs:
            return no("an open pull request uses it, so it is already settled; close the pull "
                      "request first if the work is truly not wanted")
        for m in (cfg.get("mirror_remotes") or []):
            if m == "origin" or git(repo, "remote", "get-url", m)[0] != 0:
                continue
            mh = remote_heads(repo, m)
            if mh is None or mh.get(name, rsha) != rsha:
                return no("mirror %s did not answer or holds another commit" % m)
            if name in mh:
                mirrors.append(m)
        if git(repo, "cat-file", "-e", "%s^{commit}" % rsha)[0] != 0:
            git(repo, "fetch", "origin", "refs/heads/%s" % name, timeout=60)
            if git(repo, "cat-file", "-e", "%s^{commit}" % rsha)[0] != 0:
                return no("origin's commit could not be fetched")
    day = today or time.strftime("%Y%m%d", time.gmtime())
    tips = [(lsha, "refs/retired/%s/%s" % (day, name))] if lsha else []
    if rsha and rsha != lsha:
        tips.append((rsha, "refs/retired/%s/%s%s" % (day, name, ".origin" if lsha else "")))
    for sha, ref in tips:
        if local:
            # Create only: an archive of that name made earlier today is never written over.
            rc, was, _ = git(repo, "rev-parse", "--verify", "--quiet", ref)
            if rc == 0 and was.strip() != sha:
                return no("an archive of that name from today holds another commit (%s); "
                          "nothing was deleted" % ref)
            rc, _, err = git(repo, "update-ref", ref, sha)
        else:
            rc, _, err = git(repo, "push", "origin", "%s:%s" % (sha, ref), timeout=60)
        if rc != 0:
            return no("%s refused the archive ref (%s); nothing was deleted"
                      % ("this repo" if local else "origin", err.strip()[-120:]))
    if local:
        rc, out, _ = git(repo, "for-each-ref", "--format=%(objectname)%09%(refname)",
                         "refs/retired/%s" % day)
    else:
        rc, out, _ = git(repo, "ls-remote", "origin", "refs/retired/%s/*" % day, timeout=45)
    held = {ln.partition("\t")[2].strip(): ln.partition("\t")[0].strip()
            for ln in out.splitlines()} if rc == 0 else {}
    if any(held.get(ref) != sha for sha, ref in tips):
        return no("the archive ref did not read back from %s; nothing was deleted"
                  % ("this repo" if local else "origin"))
    if local:
        restore = "git branch %s %s" % (name, tips[0][1])
    else:
        restore = " && ".join("git fetch origin %s:refs/heads/%s" % (ref, ref.split("/", 3)[3])
                              for _, ref in tips)
    if not log({"lane": "retire", "action": "archive", "target": name, "sha": tips[0][0],
                "refs": [r for _, r in tips], "reason": reason[:300], "restore": restore}):
        return no("the ledger could not be written; nothing was deleted")
    shown = "%s in %s" % (name, label) if label else name
    if not (record or _record_retire)(home or repo, agent, shown, tips[0][0], reason,
                                      tips[0][1], int(cfg["retired_keep_days"]), restore):
        return no("the decision could not be posted to the decisions board; nothing was deleted "
                  "(the archive ref stays and expires by itself)")
    done = {"ok": True, "why": "", "refs": [r for _, r in tips], "restore": restore,
            "local": local}
    if rsha and not delete_remote_branch(repo, name, rsha, log, mirrors):
        return dict(done, ok=False, why="a remote refused the delete; the archive ref stays and "
                                        "origin still has the branch%s"
                    % (", but a mirror may have dropped it (the ledger's result rows say which)"
                       if mirrors else ""))
    if lsha:
        used = _branches_in_use(repo, {})
        if used is None or name in used or not delete_local_branch(repo, name, lsha, log):
            return dict(done, ok=False, why="the local branch moved or came into use; it stays, "
                                            "and the archive ref holds the commit that was judged")
    return done


def lane_retired(repo, cfg, dry, budget, log, now=None, cap=20):
    """Delete retired-branch archives older than retired_keep_days (the owner's rule for a
    deliberately deleted thing: kept that long, then gone, guard-8026)."""
    out = {"expired": [], "note": ""}
    keep = float(cfg["retired_keep_days"])
    local = not has_origin(repo)         # no remote: the archives are refs in this repo
    if keep <= 0 or not cfg["delete_local_merged" if local else "delete_remote_merged"]:
        return out
    now = now or time.time()
    if local:
        rc, so, _ = git(repo, "for-each-ref", "--format=%(objectname)%09%(refname)",
                        "refs/retired")
    else:
        rc, so, _ = git(repo, "ls-remote", "origin", "refs/retired/*", timeout=budget.take(45))
    if rc != 0:
        out["note"] = "retired archives unreadable"
        return out
    for line in so.splitlines():
        sha, _, ref = line.partition("\t")
        sha, ref = sha.strip(), ref.strip()
        m = re.match(r"refs/retired/(\d{8})/.", ref)
        if not m:
            continue
        try:
            age = (now - calendar.timegm(time.strptime(m.group(1), "%Y%m%d"))) / 86400.0
        except ValueError:
            continue
        # The label is a day, not a moment: a full keep period after that day's last second.
        if age <= keep + 1 or len(out["expired"]) >= cap or budget.left() < PUSH_S:
            continue
        if dry:
            out["expired"].append(ref)
        elif log({"lane": "retired", "action": "expire", "target": ref, "sha": sha,
                  "restore": "none: its %d days are over" % keep}):
            if local:
                rc, _, _ = git(repo, "update-ref", "-d", ref, sha)
            else:
                rc, _, _ = git(repo, "push", "--force-with-lease=%s:%s" % (ref, sha), "origin",
                               ":%s" % ref, timeout=PUSH_S)
            if rc == 0:
                out["expired"].append(ref)
    return out


# ── rounds: a stop that still has work says RUN AGAIN, a bounded number of times ──

def prior_rounds(sid, ledger=None, now=None, window_s=6 * 3600):
    """(n, asked, asked_at, reviewed): how many close-outs in a row this session has just ended
    on RUN AGAIN, every file those runs asked a review for, the review mark of the first that
    asked (lane_review), and the files those runs saw reviewed."""
    if not sid:
        return 0, {}, "", []
    now = now or time.time()
    rows = []
    try:
        with open(Path(ledger) if ledger else LEDGER, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 400000))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return 0, {}, "", []
    for line in tail:
        if '"closeout"' not in line or sid not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("sid") == sid and row.get("lane") == "run"
                and row.get("action") == "closeout"):
            rows.append(row)
    n, asked, asked_at, reviewed = 0, {}, "", set()
    for row in reversed(rows):
        try:
            fresh = now - int(row.get("epoch") or 0) <= window_s
        except (TypeError, ValueError):
            fresh = False
        if row.get("verdict") != "RUN AGAIN" or not fresh:
            break
        n += 1
        reviewed.update(f for f in (row.get("reviewed") or []) if isinstance(f, str))
        if isinstance(row.get("asked_review"), dict) and row["asked_review"]:
            asked.update(row["asked_review"])
            asked_at = str(row.get("review_mark") or "")
    return n, asked, asked_at, sorted(reviewed)


def _describe(i):
    kind = i.get("kind")
    at = " in %s" % i["repo"] if i.get("repo") else ""
    if kind == "worktree":
        return "worktree %s%s (%s)" % (i.get("name"), at, i.get("why"))
    if kind == "files":
        more = i["count"] - len(i["files"])
        return ("%d file(s) you changed%s and did not commit: %s%s"
                % (i["count"], at, ", ".join(i["files"]), " and %d more" % more if more else ""))
    if kind == "commits":
        return ("%d commit(s) of yours on branch %s%s that origin does not hold (newest %s)"
                % (i["count"], i.get("name"), at, str(i.get("sha"))[:10]))
    if kind == "carrier":
        return ("this checkout: %d commit(s) are not on your carrier ref %s"
                % (i.get("ahead") or 0, i.get("name")))
    if i.get("on_main"):
        return ("branch %s%s (the checkout there is still on it: switch it back to the default "
                "branch, and the next round judges the branch)" % (i.get("name"), at))
    bits = ["%d commit(s) not on the default branch" % i["ahead"] if i.get("ahead")
            else "not merged into the default branch"]
    if i.get("local"):
        pass                             # a repo with no remote: nothing to push, no pull request
    elif i.get("where") == "origin":
        bits.append("on origin only")
    else:
        bits.append("also on origin" if i.get("on_origin") else "not pushed")
        bits.append("open pull requests unreadable" if i.get("pr") is None
                    else "no open pull request")
    return "branch %s%s (%s)" % (i.get("name"), at, ", ".join(bits))


def _left_behind(i, where):
    """The line the user reads for one thing this session made and did not finish."""
    kind, spot = i.get("kind"), i.get("path") or where
    if kind == "files":
        return ("This session changed %d file(s) in %s and did not commit them: %s. They are "
                "still on this box, uncommitted." % (i["count"], spot, ", ".join(i["files"])))
    if kind == "commits":
        return ("This session made %d commit(s) on branch %s in %s that origin does not hold. "
                "They are on this box only." % (i["count"], i.get("name"), spot))
    if kind == "carrier":
        return ("%d commit(s) of this worker Body are NOT on its carrier ref (%s), so the "
                "reducer cannot merge them. They are on this box only, in %s. Run bash "
                "core/scripts/iteration-push.sh --push-worker-ref there, or tell the next "
                "session to." % (i.get("ahead") or 0, i.get("name"), spot))
    return ("This session made %s and did not finish it. It is still %s."
            % (_describe(i), "on origin" if i.get("where") == "origin"
               else "on this box in %s" % spot))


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


# The stop's own code and the scripts its delete lanes run, as paths in the checkout it tidies,
# with the helpers those lanes load to decide or do a delete: housekeeping-tick.py's receipt
# predicate (temp_decisions.py) and the two files worktree-teardown.sh sources.
OWN_CODE = tuple("core/scripts/" + n for n in (
    "stop-closeout.py", "stop-closeout.sh", "repo-hygiene-sweep.py", "worktree-teardown.sh",
    "housekeeping-tick.py", "temp_decisions.py", "_paths.sh", "_runtime.sh"))


def own_code_unsettled(repo):
    """Why the delete lanes must run dry, or "" when they may delete.

    A stop runs the working-tree copy of its own code. The save lane has already committed this
    session's edits, so an edit still uncommitted there is another session's work in progress,
    and the code about to delete branches, worktrees and archives may be half written. Seen on
    2026-12-16 (alpha's field reading of g-378-18892): a co-resident session was editing
    stop-closeout.py while a stop would have deleted 3 local branches, 12 remote branches and
    2 worktree records with it. A state that cannot be read holds the lanes too."""
    rc, out, _ = git(repo, "--no-optional-locks", "status", "--porcelain",
                     "--untracked-files=no", "--", *OWN_CODE)
    if rc != 0:
        return "whether the close-out's own code is committed here could not be read"
    dirty = [line[3:] for line in out.splitlines() if line.strip()]
    if not dirty:
        return ""
    return "the close-out's own code is not committed here (%s)" % ", ".join(dirty[:3])


def closeout(repo, agent, sid, path, dry, cfg, log=None, session_agent=None, ledger=None,
             ev=None, final=False, siblings=None):
    hard = Budget(HARD_LIMIT_S)
    worker = path == "worker"
    if worker and cfg["delete_remote_merged"]:
        # On origin a worker Body deletes only a branch it pushed itself. Everybody else's
        # merged branches wait for a reducer's or a chat session's stop.
        cfg = dict(cfg, delete_remote_merged="own")
    bound = session_agent or bound_agent_of(repo, sid)
    sess = bound or os.environ.get("MIND_AGENT") or agent
    log = log or make_log(sess, sid, ledger)
    res = {"agent": agent, "session_agent": sess, "path": path, "dry_run": dry, "needs": [],
           "notes": [], "seconds": {}, "round": 1, "verdict": "DONE", "todo": [], "cut": 0,
           "retired_keep_days": int(cfg["retired_keep_days"])}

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

    if ev is None:                       # what this session made, read from its own record
        try:
            ev = session_evidence(sid, deadline=time.time() + 90)
        except Exception:  # noqa: BLE001 - then nothing is called this session's own
            ev = {"ok": False, "note": "this session's record could not be read"}
    save = fenced("save", lambda: lane_save(repo, sess, sid, path, dry, hard, ev=ev))
    where = Path(repo).as_posix()
    if path == "chat" and not dry:       # a save that did not happen is the user's to know
        if save.get("no_sid"):
            res["needs"].append("This session's work was NOT committed: no session id reached "
                                "the close-out. It is still on disk in %s, uncommitted." % where)
        elif save.get("commit_rc") != 0 or save.get("skipped"):
            why = " ".join(save.get("commit_tail") or [save.get("note") or ""])[:160]
            res["needs"].append("This session's work could NOT be committed (%s). It is still "
                                "on disk in %s, uncommitted." % (why or "no reason given", where))
    # The commit and push get their own clock: a push cut short is worse than a tidy skipped.
    budget = Budget(max(20.0, min(float(cfg["time_budget_s"]), hard.left())))
    refs = fenced("refs", lambda: lane_refs(repo, dry, budget))
    fresh = bool(refs.get("ok"))
    # A Mind with no remote: its commit is the whole save, and nothing about that is a problem.
    local_only = res["local_only"] = bool(refs.get("local_only"))
    if path in ("chat", "runner") and not dry:
        main = default_branch(repo)
        push = save.get("push") or {}
        # "Ahead" means something only against a remote that was just read, on its own branch.
        ahead = ahead_of_origin(repo) if fresh and current_branch(repo) == main else None
        if ahead and ahead < BULK_ALARM and path == "runner":
            push = _push(repo, dict(os.environ, MIND_AGENT=sess, MIND_SID=sid or ""), hard,
                         whole_branch=True)    # its own loop's commits, which it does not name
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
        elif ahead and push.get("route") == "only-session":
            # What it sent is on origin as other commits: the same work under another id.
            rest = ahead - len(save.get("named") or [])
            if rest > 0:
                res["notes"].append("this box holds %d commit(s) origin does not; the push sent "
                                    "only this session's own work, and these stay here" % rest)
        elif ahead and ahead >= BULK_ALARM:
            res["notes"].append("this box holds %d commits origin does not; they are not this "
                                "session's and stay here" % ahead)
        if push.get("inflight") and push.get("rc") == 0:
            res["notes"].append("origin was not merged into this checkout: %d tracked file(s) "
                                "here hold uncommitted work this stop did not commit"
                                % push["inflight"])
    # The lanes that delete run dry while the code doing the deleting is another session's
    # unfinished edit; what they would delete is still listed.
    held = "" if dry else own_code_unsettled(repo)
    tidy = dry or bool(held)
    if held:
        res["lanes_dry"] = True
        res["notes"].append("%s, so nothing was deleted; the lines above say what would be"
                            % held)
    handed, sent = (), ()
    if worker:
        # A worker's own work is finished once it is in the Body's own checkout. What it
        # pushed itself goes from origin only while origin's carrier ref holds that checkout.
        # With no remote there is no carrier ref: the checkout is all there is to hold it.
        car = {} if local_only else fenced("carrier",
                                           lambda: lane_carrier(repo, sess, sid, budget))
        handed, sent = ("HEAD",), (("HEAD",) if car.get("held") else ())
    if fresh:
        # Worktrees first: a branch is free to go only once the worktree holding it is gone.
        fenced("worktrees", lambda: lane_worktrees(repo, cfg, tidy, budget, log, ev=ev,
                                                   handed=handed))
        fenced("branches", lambda: lane_branches(repo, cfg, tidy, budget, log, ev=ev,
                                                 handed=handed, sent=sent))
        if not worker:
            fenced("retired", lambda: lane_retired(repo, cfg, tidy, budget, log))
    else:
        res["notes"].append("origin was not read, so no branch or worktree was judged")
    if cfg["sibling_repos"] and ev.get("ok"):
        if siblings is None:
            siblings = _other_repos()
        if siblings is None:
            res["notes"].append("the other repos this agent may write to could not be listed, "
                                "so none was read")
        elif siblings:
            fenced("siblings", lambda: lane_siblings(siblings, ev, cfg, tidy, budget, log))
    fenced("housekeeping", lambda: lane_housekeeping(repo, cfg, tidy, budget))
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
    n_prior, asked, asked_at, reviewed = prior_rounds(sid, ledger)
    if path == "chat" and cfg["review_at_stop"] and ev.get("ok"):
        fenced("review", lambda: lane_review(repo, ev, cfg, budget, [save.get("sha")],
                                             asked, asked_at, reviewed))
    items = [i for k in ("worktrees", "branches", "siblings")
             for i in ((res.get(k) or {}).get("items") or [])]
    car = res.get("carrier") or {}
    if worker and car.get("published") is False:
        items.append({"kind": "carrier", "where": "here", "name": car.get("ref"),
                      "ahead": car.get("ahead"), "why": "not on the carrier ref", "mine": "made",
                      "todo": True})
    todo = [i for i in items if i.get("todo")]
    cut = sum(1 for i in items if i.get("why") in CUTS)
    pending = (res.get("review") or {}).get("pending") or []
    if items and not ev.get("ok") and ev.get("note"):
        res["notes"].append("%s, so nothing here is called this session's own" % ev["note"])
    # The last round: the count is up, the caller said so, or no session id to count rounds by.
    last = final or not sid or n_prior + 1 >= int(cfg["max_rounds"])
    res.update(round=n_prior + 1, max_rounds=int(cfg["max_rounds"]), todo=todo, cut=cut)

    # The review is optional (owner, 2026-12-17): one line in the block, never another round.
    if pending:
        res["review_skipped"] = pending

    def settle():                        # the last round says what is still open, once
        for i in todo:
            res["needs"].append(_left_behind(i, where))
        if cut:
            res["notes"].append("%d item(s) were not reached; the next stop or housekeeping "
                                "pass continues" % cut)
    if (todo or cut) and not last:
        res["verdict"] = "RUN AGAIN"
    else:
        settle()
    if not dry:
        rev = res.get("review") or {}
        wrote = log({"lane": "run", "action": "closeout", "target": path,
                     "needs": len(res["needs"]), "verdict": res["verdict"],
                     "round": res["round"], "todo": len(todo),
                     "asked_review": rev.get("asked") or {}, "reviewed": rev.get("done") or [],
                     "review_mark": asked_at if asked else rev.get("mark") or ""})
        if not wrote and res["verdict"] == "RUN AGAIN":
            # The rounds are counted from these rows: with none written it would ask for ever.
            res["verdict"] = "DONE"
            settle()
            res["notes"].append("the ledger could not be written, so the rounds end here")
    return res


def _review_files(res, files):
    """The files no review covers, each one that reads differently on origin marked *."""
    differ = (res.get("review") or {}).get("differ") or []
    return ", ".join(f + ("*" if f in differ else "") for f in files)


def _review_behind(res):
    """One sentence when the checkout the review would read is behind origin, else ""."""
    rv = res.get("review") or {}
    if not rv.get("behind"):
        return ""
    ref, differ = rv.get("main_ref") or "origin", rv.get("differ")
    head = "This checkout is %d commit(s) behind %s; " % (rv["behind"], ref)
    if differ is None:
        return head + "whether these files differ there could not be read."
    if not differ:
        return head + "none of these files differ there."
    return head + ("the files marked * differ there, so review those as %s has them "
                   "(git show %s:<path>)." % (ref, ref))


def render(res):
    """One block. What the user must act on comes first, so a folded tool result still shows it."""
    dry = res.get("dry_run")
    did = "would be " if dry else ""
    held = "would be " if dry or res.get("lanes_dry") else ""   # the delete lanes alone ran dry
    save, refs = res.get("save") or {}, res.get("refs") or {}
    br, wt = res.get("branches") or {}, res.get("worktrees") or {}
    bar, box = "=" * 64, "#" * 64
    again = res.get("verdict") == "RUN AGAIN"
    todo = res.get("todo") or []
    lines = []
    if res["needs"]:
        lines += [box, "#  %s (%d)" % (HEADING, len(res["needs"])), box]
        lines += ["  %d. %s" % (i, n) for i, n in enumerate(res["needs"], 1)]
        lines.append(box)
    else:
        lines.append(bar)
    rnd = ("  round %d of %d" % (res.get("round", 1), res.get("max_rounds", 1))
           if again or res.get("round", 1) > 1 else "")
    lines.append("STOP CLOSE-OUT: %s (%s stop)%s%s"
                 % (res["agent"], res["path"], "  DRY RUN, nothing changed" if dry else "", rnd))
    if not res["needs"]:
        lines.append("%s: nothing" % HEADING)
    if res["path"] == "chat":
        pushed = (save.get("push") or {}).get("rc") == 0
        if dry:
            lines.append("Saved:   not run in a dry run")
        elif save.get("no_sid") or save.get("commit_rc") != 0 or save.get("skipped"):
            lines.append("Saved:   NOTHING, see the numbered list above")
        elif save.get("committed"):
            lines.append("Saved:   %d file(s) committed%s" % (
                save["committed"],
                " (this Mind has no remote: kept in this repo)" if res.get("local_only")
                else " and pushed" if pushed else ", NOT pushed"))
        else:
            lines.append("Saved:   nothing of this session's was left to commit")
    tidy = []
    n = refs.get("would_prune") if dry else refs.get("pruned")
    if n:
        tidy.append("%d gone remote ref(s) %spruned" % (n, did))
    for key, label in (("local_deleted", "merged local branch(es)"),
                       ("remote_deleted", "merged remote branch(es)")):
        if br.get(key):
            tidy.append("%d %s %sdeleted" % (len(br[key]), label, held))
    if wt.get("removed"):
        tidy.append("%d finished worktree(s) %sremoved" % (len(wt["removed"]), held))
    if wt.get("pruned") or wt.get("empty_dirs"):
        tidy.append("%d dead worktree record(s) and empty folder(s) %scleared"
                    % (int(wt.get("pruned") or 0) + int(wt.get("empty_dirs") or 0), held))
    gone = (res.get("retired") or {}).get("expired")
    if gone:
        tidy.append("%d retired-branch archive(s) past their %d days %sdeleted"
                    % (len(gone), res.get("retired_keep_days", 30), held))
    sib = res.get("siblings") or {}
    n = sum(len(sib.get(k) or []) for k in ("local_deleted", "remote_deleted", "removed"))
    if n:
        tidy.append("%d finished branch(es) and worktree(s) of this session's own in other "
                    "repos %sdeleted" % (n, held))
    if (res.get("housekeeping") or {}).get("fired"):
        tidy.append("housekeeping pass started (old scratch, stale processes)")
    lines.append("Tidied:  " + ("; ".join(tidy) if tidy else "nothing needed tidying"))
    if again and todo:
        lines.append("YOURS TO FINISH BEFORE THE STOP ENDS (%d)" % len(todo))
        for k, i in enumerate(todo):
            lines.append("  %s. %s" % (chr(97 + k) if k < 26 else "#%d" % (k + 1), _describe(i)))
        worker = res["path"] == "worker"
        if any(i.get("kind") == "carrier" for i in todo):
            lines.append("  This checkout reaches the reducer by your carrier ref. Run: bash "
                         "core/scripts/iteration-push.sh --push-worker-ref")
        if any(i.get("kind") == "branch" for i in todo):
            if res.get("local_only"):
                lines += ["  A branch ends one of two ways: merged into the default branch "
                          "here; or, when its work is"]
            elif worker:
                lines += ["  A branch in this repo ends merged into this checkout, which your "
                          "carrier ref takes to the",
                          "  reducer. Any branch may also end as the head of an open pull "
                          "request or, when its work is"]
            else:
                lines += ["  A branch ends one of three ways: landed on the default branch; "
                          "pushed as the head of an",
                          "  open pull request; or, when its work is"]
            lines += ["  not wanted, retired (kept %s %d days):"
                      % ("in this repo" if res.get("local_only") else "on origin",
                         res.get("retired_keep_days", 30)),
                      '    bash core/scripts/stop-closeout.sh --agent %s --retire <branch> '
                      '--reason "<why>"' % res["agent"]]
            if any(i.get("repo") for i in todo if i.get("kind") == "branch"):
                lines.append("    for a branch in another repo, add: --in <repo>")
        if any(i.get("kind") == "worktree" for i in todo):
            lines.append("  A worktree ends with its work committed%s or discarded by you; the "
                         "next round removes it." % (" and merged into this checkout" if worker
                                                     else ""))
        if any(i.get("kind") in ("files", "commits") for i in todo):
            lines.append("  A change in another repo ends committed and on that repo's origin "
                         "(by a pull request where it lands work that way), or undone by you.")
    items = (wt.get("items") or []) + (br.get("items") or [])
    # Only this repo's lanes count here: another repo's lane lists nothing it keeps.
    left = (int(br.get("left") or 0) + int(wt.get("left") or 0)
            - sum(1 for i in items if i.get("todo") or i.get("why") in CUTS))
    if left > 0:
        why = {}
        for i in items:
            if not i.get("todo") and i.get("why") not in CUTS:
                why[i["why"]] = why.get(i["why"], 0) + 1
        top = sorted(why.items(), key=lambda kv: -kv[1])[:4]
        lines.append("Kept:    %d branch(es) and worktree(s) that are not this session's to finish%s"
                     % (left, ": " + "; ".join("%d %s" % (n, w) for w, n in top) if top else ""))
    if again and res.get("cut"):
        lines.append("Waiting: %d more not reached this round (time or cap); the next round "
                     "continues" % res["cut"])
    if sib.get("repos"):
        lines.append("Others:  read for this session's own leftovers: %s"
                     % ", ".join(sib["repos"][:8]))
    if res.get("notes"):
        lines.append("Skipped: " + "; ".join(res["notes"])[:300])
    if res.get("loop"):
        lines.append("Loop:    " + res["loop"])
    if res["path"] == "chat" and res.get("encode_ran") == "":
        lines.append("Encode:  no encode pass ran in this session")
    if res.get("review_skipped"):
        lines.append("Review:  optional, not run for %d code file(s) this session changed: %s"
                     % (len(res["review_skipped"]), _review_files(res, res["review_skipped"])))
        behind = _review_behind(res)
        if behind:
            lines.append("         " + behind)
    lines.append(bar)
    if again:
        lines += ["THE STOP IS NOT FINISHED (round %d of %d). Do every lettered item above yourself,"
                  % (res.get("round", 1), res.get("max_rounds", 1)),
                  "now, without asking the user, then make this same close-out call again. The",
                  "rounds end by themselves: after the last one, whatever is still open goes to the",
                  "user under %s and the stop ends." % HEADING]
        if res["path"] == "worker":
            lines.append("Do not run the stop's later steps yet: closing this Body cannot be undone.")
        lines.append("RUN AGAIN")
        return "\n".join(lines)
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
    ap.add_argument("--final", action="store_true",
                    help="make this the last round: what is still open goes to the user")
    ap.add_argument("--retire", metavar="BRANCH",
                    help="archive an unmerged branch this session made, then delete it")
    ap.add_argument("--reason", default="", help="with --retire: why the work is not wanted")
    ap.add_argument("--in", dest="inside", default="", metavar="REPO",
                    help="with --retire: the other repo the branch is in, by its folder name")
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
    if args.retire:
        sess = session_agent_of(repo, args.sid, args.agent)
        target, label, log = repo, "", make_log(sess, args.sid)
        if args.inside:
            hit = [p for p in (sibling_candidates() or [])
                   if Path(p).name == args.inside or _norm(p) == _norm(args.inside)]
            if len(hit) != 1:
                print("retire REFUSED: %s is not the folder name of one repo this agent may "
                      "write to; nothing was deleted" % args.inside)
                return 2
            target, label = Path(hit[0]), Path(hit[0]).name
            log = (lambda e, _log=log, _n=label: _log(dict(e, repo=_n)))
        r = retire(target, args.sid, args.path, args.retire, args.reason, cfg, log,
                   agent=sess, home=repo, label=label)
        if args.json:
            print(json.dumps(r, indent=2))
        elif r["ok"]:
            print("retired: %s is archived %s (%s) for %d days and deleted.\nrestore: %s"
                  % (args.retire, "in its repo" if r.get("local") else "on origin",
                     ", ".join(r["refs"]), int(cfg["retired_keep_days"]), r["restore"]))
        else:
            print("retire REFUSED: %s%s" % (r["why"], "\narchive kept: %s\nrestore: %s"
                                            % (", ".join(r["refs"]), r["restore"])
                                            if r.get("refs") else ""))
        return 0 if r["ok"] else 2
    if not args.json:                    # a call cut short still shows that this started
        print("stop-closeout: running (it saves, then tidies; allow a few minutes)", flush=True)
    if not cfg["enabled"]:
        print("stop-closeout: off (stop_closeout.enabled is false)\n%s: nothing" % HEADING)
        return 0
    try:
        res = closeout(repo, args.agent, args.sid, args.path, args.dry_run, cfg,
                       final=args.final)
    except Exception as exc:  # noqa: BLE001 - never fail a stop
        print("#  %s (1)\n  1. The stop close-out did not finish (%s). What it saved or tidied "
              "before that is not known here: uncommitted work may still be on disk in %s."
              % (HEADING, str(exc)[:200], Path(repo).as_posix()))
        return 0
    print(json.dumps(res, indent=2, default=str) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
