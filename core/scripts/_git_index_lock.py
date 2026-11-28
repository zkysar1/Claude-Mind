#!/usr/bin/env python3
"""One predicate for "this .git/index.lock is verifiably stale" ().

Callers: iteration-push.sh (before it skips on a held lock), iteration-commit.sh
(clear_stale_git_lock_if_dead) and the watchdog's git-index-lock probe. Keep the
judgement here; a caller adds none of its own.

A lock is STALE only when ALL hold (guard-883, guard-853, rb-2459); any doubt,
including a process table that cannot be read, answers "not stale":
  1. its age is at least the bound (DEFAULT_MIN_AGE_S);
  2. no git process works on this repository and no readable process holds the
     lock file open;
  3. no sibling <op>-<PID>.lock names a live process;
  4. the file is unchanged (inode, size, mtime) across two reads RECHECK_S apart,
     and conditions 2 and 3 still hold at the second read.

THE BOUND. A live commit holds index.lock for as long as its hooks run. Measured
2026-11-26: this repo's pre-commit took 5.4 s on a 20-core Linux box; guard-901
records a Windows box where a commit outran the 2-minute tool default (its full
length was not recorded). 900 s is more than seven times that floor. Condition 2
is the guard for anything slower: a live holder is a running git process.

WHAT IT CANNOT SEE. A holder in another PID namespace or on another host that
shares the checkout, and a non-git program (a git library) of another user that
a non-root caller cannot inspect. A process table that hides other users'
processes answers "unknown", never "stale".

REMOVAL BY A SCRIPT. The loop's scripts may remove a lock that meets all four
conditions: iteration-commit.sh has done so since g-115-1673, then at 30 s. That
is a statement about this repository's reviewed scripts only. It is not a way
around a harness refusal of an agent's own removal command, and an agent whose
command is refused still does not retry it by another route.

CLI: _git_index_lock.py {check|clear} --repo R [--git-dir D] [--min-age S]
  rc 0  check: stale        clear: removed
  rc 1  anything else (absent, fresh, live process, unknown, removal failed)
  rc 2  usage error
One line on stdout states the verdict and why.
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

DEFAULT_MIN_AGE_S = 900
# No override takes the bound under the pre- iteration-commit value.
MIN_AGE_FLOOR_S = 30
MIN_AGE_ENV = "GIT_INDEX_LOCK_STALE_S"
RECHECK_S = 2.0
CLEAR_LOG = "index-lock-clear.log"
# Long-lived git helpers that never take index.lock; counting them would keep a
# dead lock "held" for as long as they run.
_DAEMONS = ("credential-cache--daemon", "fsmonitor--daemon")
_SIBLING_RE = re.compile(r"-(\d+)\.lock$")
PROC = "/proc"


def bounded_age(value) -> float:
    """A usable bound: the default for anything unreadable, never under the floor."""
    try:
        age = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_MIN_AGE_S)
    return max(age, float(MIN_AGE_FLOOR_S)) if math.isfinite(age) else float(DEFAULT_MIN_AGE_S)


def default_min_age() -> float:
    return bounded_age(os.environ.get(MIN_AGE_ENV) or DEFAULT_MIN_AGE_S)


def _is_git(name: str) -> bool:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base == "git" or base.startswith("git-")


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _is_daemon(argv: list) -> bool:
    """The daemon NAME as the subcommand or the program, never a word inside an
    argument (a commit message may mention it)."""
    prog = argv[0].rsplit("/", 1)[-1]
    return any(argv[1:2] == [d] or prog == "git-" + d for d in _DAEMONS)


def _hides_processes() -> bool:
    """/proc mounted with hidepid, read by a non-root user."""
    if getattr(os, "geteuid", lambda: 0)() == 0:
        return False
    try:
        with open(f"{PROC}/mounts", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                f = line.split()
                if len(f) > 3 and f[1] == "/proc" and f[2] == "proc":
                    if re.search(r"hidepid=(1|2|4|noaccess|invisible|ptraceable)", f[3]):
                        return True
    except OSError:
        return False
    return False


def _scan_proc(repo: str) -> Optional[tuple]:
    pids, gits = set(), []
    if _hides_processes():
        return None
    try:
        entries = os.listdir(PROC)
    except OSError:
        return None
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        pids.add(pid)
        try:
            with open(f"{PROC}/{pid}/cmdline", "rb") as fh:
                argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except FileNotFoundError:
            continue  # exited while we looked
        except OSError:
            argv = None  # unreadable, which is not the same as empty
        try:
            with open(f"{PROC}/{pid}/comm", "r", encoding="utf-8", errors="replace") as fh:
                comm = fh.read().strip()
        except FileNotFoundError:
            continue
        except OSError:
            if argv is None:
                return None  # a live process we cannot identify at all
            comm = ""
        if not (_is_git(comm) or (argv and _is_git(argv[0]))):
            continue
        if argv == [] or (argv and _is_daemon(argv)):
            continue  # a zombie (empty cmdline), or a helper daemon
        try:
            cwd = os.path.realpath(os.readlink(f"{PROC}/{pid}/cwd"))
        except (FileNotFoundError, ProcessLookupError):
            continue  # exited while we looked
        except OSError:
            cwd = None  # cannot tell where it works: count it
        if cwd is not None and not _under(cwd, repo) and not any(repo in a for a in argv or []):
            continue
        gits.append(pid)
    return (pids, gits) if os.getpid() in pids else None


def _scan_tasklist() -> Optional[tuple]:
    """Windows: names only, so every git.exe on the box counts."""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    pids, gits = set(), []
    for row in csv.reader(io.StringIO(out.stdout)):
        if len(row) < 2 or not row[1].isdigit():
            continue
        pids.add(int(row[1]))
        if _is_git(row[0]):
            gits.append(int(row[1]))
    return (pids, gits) if os.getpid() in pids else None


def _scan_ps() -> Optional[tuple]:
    """No /proc and not Windows: names only, so every git process counts."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                             text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    pids, gits = set(), []
    for line in out.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pids.add(int(parts[0]))
        if _is_git(parts[1].strip()):
            gits.append(int(parts[0]))
    return (pids, gits) if os.getpid() in pids else None


def scan_processes(repo: str) -> Optional[tuple]:
    """(all pids, pids of git processes working on repo), or None when unreadable.
    A table that does not show this process is unreadable, never "no git"."""
    if os.name == "nt":
        return _scan_tasklist()
    if os.path.isdir("/proc/self"):
        return _scan_proc(repo)
    return _scan_ps()


def _rev_parse(repo: str, flag: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", repo, "rev-parse", flag],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def open_holders(lock: str) -> list:
    """Pids with the lock file open (a library holds it without being "git").
    Only processes whose descriptors this user may read are seen."""
    target, found = os.path.realpath(lock), []
    try:
        entries = os.listdir(PROC)
    except OSError:
        return found  # no /proc: conditions 2 and 3 carry the judgement
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            fds = os.listdir(f"{PROC}/{entry}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"{PROC}/{entry}/fd/{fd}") == target:
                    found.append(int(entry))
                    break
            except OSError:
                continue
    return found


def _identity(path: Path) -> Optional[tuple]:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _holders(gitdir: Path, repo: str) -> Optional[tuple]:
    """(state, detail) when a process may hold the lock, else None."""
    scan = scan_processes(repo)
    if scan is None:
        return ("unknown", "the process table could not be read")
    pids, gits = scan
    if gits:
        return ("live-process", "git process(es) on this repo: " + ",".join(map(str, gits[:5])))
    for sib in gitdir.glob("*.lock"):
        m = _SIBLING_RE.search(sib.name)
        if m and int(m.group(1)) in pids:
            return ("holder-alive", f"{sib.name} names a live process")
    opened = open_holders(str(gitdir / "index.lock"))
    if opened:
        return ("holder-alive", "the lock is open in: " + ",".join(map(str, opened[:5])))
    return None


def assess(repo: str, git_dir: Optional[str] = None, min_age: Optional[float] = None,
           recheck_s: float = RECHECK_S) -> dict:
    """Read-only verdict. state: absent | fresh | live-process | holder-alive |
    changed | unknown | stale."""
    repo = os.path.realpath(repo)
    # Scope processes on the work tree's root, whatever directory was named.
    repo = os.path.realpath(_rev_parse(repo, "--show-toplevel") or repo)
    min_age = default_min_age() if min_age is None else bounded_age(min_age)
    git_dir = git_dir or _rev_parse(repo, "--absolute-git-dir")
    res = {"state": "unknown", "detail": "git dir not resolved", "lock": None,
           "age_s": None, "min_age_s": min_age, "identity": None}
    if not git_dir:
        return res
    gitdir = Path(git_dir)
    lock = gitdir / "index.lock"
    res["lock"] = str(lock)
    try:
        first = _identity(lock)
        if first is None:
            res.update(state="absent", detail="no index.lock")
            return res
        age = time.time() - first[2] / 1e9
        res.update(age_s=int(age), identity=first)
        if age < min_age:
            res.update(state="fresh", detail=f"age {int(age)}s is under the {int(min_age)}s bound")
            return res
        held = _holders(gitdir, repo)
        if held is None:
            time.sleep(recheck_s)
            second = _identity(lock)
            if second is None:
                res.update(state="absent", detail="released during the re-check")
                return res
            if second != first:
                res.update(state="changed", detail="the lock changed between two reads")
                return res
            held = _holders(gitdir, repo)
    except OSError as e:
        res.update(state="unknown", detail=f"{type(e).__name__}: {e}")
        return res
    if held is not None:
        res.update(state=held[0], detail=f"age {int(age)}s but {held[1]}")
        return res
    res.update(state="stale", detail=(f"age {int(age)}s (bound {int(min_age)}s), no git "
                                      f"process on the repo, unchanged across two reads"))
    return res


def clear(repo: str, git_dir: Optional[str] = None, min_age: Optional[float] = None,
          recheck_s: float = RECHECK_S) -> dict:
    """assess(), then remove exactly the judged lock and dead sibling PID locks."""
    res = assess(repo, git_dir, min_age, recheck_s)
    res["cleared"] = False
    if res["state"] != "stale":
        return res
    lock = Path(res["lock"])
    # Listed BEFORE the removal: once index.lock is gone a new git may take it and
    # create a sibling of its own.
    siblings = [s for s in lock.parent.glob("*.lock") if _SIBLING_RE.search(s.name)]
    try:
        if _identity(lock) != res["identity"]:
            res.update(state="changed", detail="the lock changed before removal")
            return res
        os.remove(lock)
    except OSError as e:
        res.update(state="unknown", detail=f"removal failed: {type(e).__name__}: {e}")
        return res
    res["cleared"] = True
    for sib in siblings:
        try:
            os.remove(sib)
        except OSError:
            pass
    try:
        with open(lock.parent / CLEAR_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} cleared {lock}: {res['detail']}\n")
    except OSError:
        pass  # the caller still prints the verdict
    return res


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Judge or clear a stale .git/index.lock")
    ap.add_argument("action", choices=("check", "clear"))
    ap.add_argument("--repo", required=True)
    ap.add_argument("--git-dir")
    ap.add_argument("--min-age", type=float)
    args = ap.parse_args(argv)
    fn = clear if args.action == "clear" else assess
    res = fn(args.repo, args.git_dir, args.min_age)
    ok = res["cleared"] if args.action == "clear" else res["state"] == "stale"
    word = "cleared" if args.action == "clear" and ok else res["state"]
    print(f"index-lock {word}: {res['detail']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
