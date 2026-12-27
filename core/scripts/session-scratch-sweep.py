#!/usr/bin/env python3
"""session-scratch-sweep.py - list, archive and reclaim stale session scratch
(g-115-13702; one temp home, user directive 2026-11-09; every agent on every box, 2026-12-12).

Session scratch has ONE home: agents/<agent>/temp/scratch/<SID>/ (temp-store.md).
It is box-local (the sync skips it) and nothing else reclaims it by age while its
session lives. One live session's scratch reached 25 GiB on a disk shared by 31
containers. This sweep reclaims it, and drains the two retired homes the hooks
now refuse: agents/<agent>/sessions/<SID>/scratch/ and agents/<agent>/session/
scratch/. housekeeping-tick lane S runs it with --all-agents --apply on every box
(owner directive 2026-12-12: scratch is cleaned automatically, on every machine,
and none is left behind). By hand:

  session-scratch-sweep.py                       DRY RUN, one agent: list, change nothing
  session-scratch-sweep.py --all-agents          DRY RUN, every agent that has scratch here
  session-scratch-sweep.py --all-agents --apply  archive what needs it, move the rest aside

DRY RUN IS THE DEFAULT (guard-5494, guard-1301). --apply is the only flag that
changes anything. Each top-level entry of a scratch root gets exactly one
verdict, the first that holds:

  keep-symlink / keep-pinned / keep-unreadable   never followed / --keep NAME, or a
                                                 .pin-<name> file beside it / a
                                                 subtree could not be read
  delete-rebuildable   the entry holds a .scratch-rebuildable file, nothing in it was
                   touched for --rebuild-age-days (1 by default), no process is inside
                   it and it holds no unsaved git work
  keep-young       newest mtime-or-ctime in the tree is inside --min-age-days (14 by
                   default; ctime too: cp -a and tar x keep old mtimes on new copies)
  keep-live        a running process has its cwd, an open file or an argv path
                   inside the entry (/proc on Linux; psutil cwd+argv on Windows)
  archive-then-delete   old, and the entry is NAMED in a durable store, or holds
                   a git checkout with uncommitted/unpushed work, or the
                   citation scan could not be verified (fail closed)
  hold-then-delete  the same, but no archive can be made (the archive home is
                   unusable, or the entry alone is bigger than one run's
                   --archive-cap-gib): moved aside whole and kept RETAIN_DAYS (30)
  keep-cited-no-archive  the same, but it does not fit what is left of THIS
                   run's archive cap: it waits for the next run
  delete           old, uncited, not held, no unsaved git work

A READ COUNTS AS USE, AND A PIN KEEPS (g-378-18312). The idle clock above is the newest
mtime-or-ctime, which a read never moves, so scratch-reuse-touch.py (a PostToolUse hook,
registered in core/config/hook-registry.json) touches the top-level entry when a tool
call reads or runs it: an entry a later session still opens does not age out. A read that
names no path the hook can resolve (a script that builds the path, a shell variable other
than MIND_SID and MIND_AGENT) is invisible to it. To keep an entry past any idle window,
create an empty file named .pin-<name> beside it (touch .pin-notes.md pins notes.md in the
same folder): the sweep keeps the entry and the marker, and removing the marker unpins it.
A marker whose entry is gone is an ordinary entry and is swept when old.

A REBUILDABLE COPY GOES AFTER A DAY, WHEREVER IT SITS (g-378-19263). A directory that holds a file
named .scratch-rebuildable is a copy its maker can make again from what is recorded beside it (an
export of a commit, a variant of an export). The idle window above never reaches one that sits inside
a working folder touched every day, and such a folder held 84 of them: 24 GiB, 1.75 million files. So
a marked directory with nothing inside touched for --rebuild-age-days (1), no process inside and no
unsaved git work is moved out of an entry that stays, as a row of its own named <entry>/<path>, into a
scratch-rebuild-<agent>-<stamp> run, which is deleted REBUILD_GRAVE_DAYS (2) later. It is never
archived and no citation is looked up for it. The marker's own times count as no use, and neither do
the times of the directory that holds it, so a marker written into an old copy does not make the copy
young. A pin keeps everything inside the pinned entry, copies too. Whatever makes such a copy writes
the marker; nothing else should carry one.

A SIZE BUDGET PER AGENT AND BOX (g-378-19263). Age alone bounds nothing: 24 boxes held 350 GiB of
scratch and 337 GiB of it was inside the idle window. When what an agent keeps after this run is over
--budget-gib (10), its largest entries idle --pressure-age-days (3) or more are judged as old ones,
largest first, until the rest fits: the live-process, citation and git checks all still apply, and
each such entry goes to the same graveyard and archive as an old one. An entry touched inside the
pressure window, a held one and a pinned one are never taken, so an agent can stay over its budget; the
report then says STILL OVER and how much stays.

A LISTING OF SCRATCH IS NOT A CITATION (g-378-19263). A find or ls of scratch that was kept in a store
names every entry it walked. One such file named 613 of the 690 "cited" entries on one box, and each
then waited for an archive copy nobody would read. A corpus file read in loose mode that names
LISTING_MIN_NAMES (100) entries or more is counted as a listing and cites none; the report names it.
The narrative stores, read in plain mode, are never treated so.

A symlink or a Windows directory junction inside an entry is counted and removed
as a link and never walked into, and an archive records a junction without
copying through it. Python reports a junction as a plain directory, so os.walk
descends into it even with followlinks=False, and a delete that walked in emptied
the junction's target (measured 2026-11-10, guard-7858's class). A top-level one
is keep-symlink.

A regenerable tree inside an entry (node_modules or .next beside its package.json, a
virtualenv holding its pyvenv.cfg, a rebuildable copy) is moved with the entry but never
copied into the archive: one clean worktree held 153,238 of its 153,636 files in
node_modules (g-115-14860). The archive's RECEIPT.md lists what it left out; the
graveyard keeps it until it is deleted. A git checkout is judged by the
structure of its .git, not its name (git_risk): a clone by every ref it holds, a linked
worktree by its own status and HEAD. A clone's commit that a ref of the primary checkout
also holds, such as the one behind a fetched release tag, is not counted as unsaved work.

NOTHING IS REMOVED IN PLACE (archive-before-delete.md step 5: move-aside over hard
delete). --apply MOVES each entry into a box-local graveyard,
core/logs/scratch-graveyard/<run>/tombstones/<root>/<name>, in three kinds of run:
scratch-sweep-<agent>-<stamp> (delete, archive-then-delete) is deleted GRAVEYARD_DAYS
(7) after the time in its name, scratch-hold-<agent>-<stamp> (hold-then-delete)
RETAIN_DAYS (30), scratch-rebuild-<agent>-<stamp> (delete-rebuildable) REBUILD_GRAVE_DAYS (2). A run whose RECEIPT still says IN-PROGRESS (its sweep died) is left
alone STALE_RUN_DAYS (60) longer. The 7 days cover the scan's known blind spot: a
citation in a goal already evicted from the queue is invisible to it. On Windows
the move is also the open-file check: Windows refuses to move a directory while
any file under it is open or is a process's cwd (measured 2026-11-09), and a
refused move keeps the entry.

A scratch-retire-<agent>-<folder>-<stamp> run is the tomb of scratch-archive-retire.py (housekeeping lane X, g-378-18297): a
legacy temp/scratch-archive-* folder moved aside. --retire-tomb-days N deletes one N days after the time in its
name; 0, the default and what lane S ships, leaves every tomb alone, and the graveyard report counts the waiting
ones (guard-1301: the deletion is armed after a restore positive control on a real tomb).

An archive-then-delete entry is moved first, then COPIED from its tombstone into
core/logs/scratch-archive/<agent>/scratch-archive-<run>/<root>/<name>. That folder is
box-local like the graveyard: it lies outside every synced tree, so an identifier that
scratch held never leaves the box (g-356-52). Its RECEIPT.md is written before anything
else lands in it, and the sweep deletes it RETAIN_DAYS (30) after the time in its name.
Every file is read back and compared (sha256, count, bytes). If the copy fails, the entry
is moved back. Archives made before 2026-12-12 sit in the agent's own temp/ and sync;
this sweep neither reads nor retires them.

--all-agents sweeps every agent dir under the agents root that holds scratch. The citation
corpus, the live-process scan and the git ref list are read ONCE and shared; each agent
gets its own graveyard run and archive, smallest backlog first. Neither scan runs when no
entry is old enough to need it. --time-budget-s N stops STARTING a new entry (or a
graveyard deletion) after N seconds, finishes the one in hand and exits 4: the next run
judges what was deferred afresh. The N seconds count from the start, scans included, but
the apply phase always gets MIN_APPLY_S of its own, so a slow scan cannot leave every run
with nothing moved. A root with no entry left, idle past --min-age-days, is
removed with rmdir.

Every move is recorded in agents/<agent>/temp/.temp-decisions.jsonl (event
deleted, lane scratch, item = the entry's path under the agent dir). The run's
manifest.jsonl, results.jsonl and RECEIPT.md sit at the top of its graveyard dir.
--apply is refused when the citation scan or the live-process scan cannot be
verified.

Not covered: a process that holds nothing open but reads a path later is
invisible. An entry with an unreadable subtree is kept (keep-unreadable) and
counted: nothing here can prove its age or copy it.
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _paths import SESSION_DIRNAME, SESSIONS_DIRNAME  # noqa: E402  (the agent-dir layout: never a literal, )

DEFAULT_MIN_AGE_DAYS = 14.0  # was 7 until : at 7 days 181 of 221 reused entries were still there at their first later read, at 14 days 207 ()
PIN_PREFIX = ".pin-"       # an empty file ".pin-<name>" beside an entry keeps <name> past any idle window ()
GRAVEYARD_DAYS = 7.0       # a tombstoned entry stays recoverable this long
RETAIN_DAYS = 30.0         # a held entry and an archive stay this long (the owner's 30-day sweep-archive precedent, )
STALE_RUN_DAYS = 60.0      # a run whose RECEIPT still says IN-PROGRESS (its sweep died) is left alone this much longer
MIN_APPLY_S = 120.0         # a slow scan still leaves the apply phase this long: every run moves something
DEFAULT_ARCHIVE_CAP_GIB = 2.0   # per agent and run: bounds the copy, which holds an entry's bytes twice until its graveyard run goes
# A REBUILDABLE COPY is a directory that holds a file named REBUILD_MARKER: whatever made the copy says with it
# that the copy can be made again from what is recorded beside it (an export of a commit, a variant of an
# export). Nobody needs one once it sits idle, wherever it sits: in one working folder touched every day, 84 such
# copies held 24.3 of its 31.8 GiB and 1.75 of its 1.95 million files, none touched for a day ().
REBUILD_MARKER = ".scratch-rebuildable"
DEFAULT_REBUILD_AGE_DAYS = 1.0  # a marked copy idle this long is moved aside (0 = never)
REBUILD_GRAVE_DAYS = 2.0        # and deleted this long after that: it can be rebuilt, the hold covers a wrong marker
# A SIZE BUDGET per agent and box. Age alone bounds nothing: 24 boxes held 350 GiB of scratch and 337 GiB of
# it was younger than the idle window (). Over the budget, the largest entries idle
# DEFAULT_PRESSURE_AGE_DAYS go first, until what stays fits.
DEFAULT_BUDGET_GIB = 10.0       # 0 = no budget
DEFAULT_PRESSURE_AGE_DAYS = 3.0
# A corpus file that names this many scratch entries is a LISTING of scratch, not a citation of any of them:
# one stored file listing named 613 of 690 "cited" entries on one box, so each was copied before it could go.
LISTING_MIN_NAMES = 100
LOOSE_LABEL = "temp/scratch"    # root for files left directly in temp/scratch/, outside any <SID>
RUN_RE = re.compile(r"^(scratch-sweep|scratch-hold|scratch-rebuild)-.+-(\d{8}T\d{6})$")
RUN_KEEP_DAYS = {"sweep": GRAVEYARD_DAYS, "hold": RETAIN_DAYS, "rebuild": REBUILD_GRAVE_DAYS}   # a run's kind -> days kept
RUN_VERDICTS = {"sweep": ("delete", "archive-then-delete"), "hold": ("hold-then-delete",),
                "rebuild": ("delete-rebuildable",)}
# scratch-archive-retire.py's tombs (housekeeping lane X, ). gc_graveyard leaves them alone unless it is given
# retire_days: the deletion ships OFF (guard-1301) and is armed after a restore positive control on a real tomb.
RETIRE_TOMB_RE = re.compile(r"^(scratch-retire)-.+-(\d{8}T\d{6})$")
ARCHIVE_RE = re.compile(r"^scratch-archive-(\d{8}T\d{6})$")
SCAN_WORKERS = 8           # threads reading the citation corpus: the cost is a file open, not CPU
SCAN_BLOCK = 2 * 1024 * 1024
SNAPSHOT_PY_MIN = 50       # .py files directly inside a core/scripts dir => framework snapshot
KIND_DEPTH = 5             # how far below an entry kind/git detection looks
GIT_ROOT_CAP = 5           # git checkouts examined per entry
COPY_CHUNK = 4 * 1024 * 1024
TEXT_EXTS = {".md", ".jsonl", ".json", ".yaml", ".yml", ".txt", ".out", ".tsv", ".csv"}
MAX_TEXT_BYTES = 512 * 1024 * 1024
WORLD_SKIP_TOP = {".history", ".git", "body-staged-wm", "telemetry"}
AGENT_SKIP_DIRS = {SESSIONS_DIRNAME, "temp", SESSION_DIRNAME, ".history", ".git", "node_modules"}
# Regenerable dependency trees (; the module docstring says why): the archive-first copy leaves
# them out. The name is not enough: node_modules and .next need the package manifest beside them and a
# virtualenv its pyvenv.cfg, so a source package called venv, or a tree nothing can rebuild, is archived
# like any file.
REGEN_MANIFEST = {"node_modules": "package.json", ".next": "package.json"}
REGEN_VENV_NAMES = {"venv", ".venv", "virtualenv"}
PLAIN_WORLD = {"aspirations.jsonl", "aspirations-archive.jsonl",
               "reasoning-bank.jsonl", "guardrails.jsonl"}
PLAIN_AGENT = {"aspirations.jsonl", "experience.jsonl", "experience-archive.jsonl",
               "journal.jsonl"}
PLAIN_AGENT_DIRS = {"experience", "journal"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_])?")
GOAL_ID = "g-115-13702"
GIB = 1024 ** 3
MIB = 1024 ** 2


def utc_stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t if t is not None else time.time()))


# -- enumeration --------------------------------------------------------------

def _junction(s: os.stat_result) -> bool:
    """True when an lstat result is a Windows directory junction. Python reports a junction as
    a plain directory (S_ISDIR true, S_ISLNK and os.path.islink false), so os.walk descends into
    it even with followlinks=False. Measured 2026-11-10 on the desktop box: walking an entry
    counted its junction's target as its own, and remove_tree emptied the target. Always False
    off Windows, where the field does not exist: the guard below returns before the constant is
    read, because stat.IO_REPARSE_TAG_MOUNT_POINT exists only on Windows and naming it raises
    AttributeError on every other platform."""
    tag = getattr(s, "st_reparse_tag", None)
    if tag is None:
        return False
    return tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def _is_link(p) -> bool:
    """A symlink or a junction: recorded or removed as a link, never walked into."""
    try:
        s = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISLNK(s.st_mode) or _junction(s)


def _real_dir(p: Path) -> bool:
    return p.is_dir() and not _is_link(p)


def _regen_kind(parent: str, name: str) -> str | None:
    """What makes parent/name regenerable, or None. "dependency": node_modules or .next with the package
    manifest beside it, or a virtualenv (venv, .venv, virtualenv) holding its pyvenv.cfg. "copy": a
    directory that holds REBUILD_MARKER. Callers ask only about a real directory: walk_entry and copy_tree
    route a symlink or a junction before they get here."""
    manifest = REGEN_MANIFEST.get(name)
    if manifest is not None and os.path.isfile(os.path.join(parent, manifest)):
        return "dependency"
    if name in REGEN_VENV_NAMES and os.path.isfile(os.path.join(parent, name, "pyvenv.cfg")):
        return "dependency"
    if os.path.isfile(os.path.join(parent, name, REBUILD_MARKER)):
        return "copy"
    return None


def _regen_tree(parent: str, name: str) -> bool:
    """True when parent/name is regenerable (_regen_kind): the archive-first copy leaves it out."""
    return _regen_kind(parent, name) is not None


def discover(adir: Path, sessions_root: Path, state_dir: Path,
             sids: list[str] | None = None) -> list[tuple[str, str]]:
    """[(label, scratch_dir)] for every scratch root of one agent. The label is the
    root's path under the agent dir; it names the root in archives, receipts and
    the temp decision log. The rest of this file calls it "session".

      temp/scratch/<SID>       the one home
      temp/scratch             files left directly in it (enumerate_entries skips its dirs)
      sessions/<SID>/scratch   retired home, drained here
      session/scratch          retired home, drained here

    --sid narrows to those sessions and skips the two roots that have no session."""
    out: list[tuple[str, str]] = []
    home = adir / "temp" / "scratch"
    if _real_dir(home) and not _is_link(adir / "temp"):
        for sd in sorted(home.iterdir()):
            if _real_dir(sd) and (not sids or sd.name in sids):
                out.append(("temp/scratch/" + sd.name, str(sd)))
        if not sids:
            out.append((LOOSE_LABEL, str(home)))
    if _real_dir(sessions_root):
        for sd in sorted(sessions_root.iterdir()):
            sc = sd / "scratch"
            if _real_dir(sd) and _real_dir(sc) and (not sids or sd.name in sids):
                out.append(("%s/%s/scratch" % (sessions_root.name, sd.name), str(sc)))
    if not sids and _real_dir(state_dir) and _real_dir(state_dir / "scratch"):
        out.append((state_dir.name + "/scratch", str(state_dir / "scratch")))
    return out


def _ext_path(path) -> str:
    """`path` spelled so a walk rooted at it reaches every descendant on Windows.

    A tree under a short root can hold paths past MAX_PATH (260 chars), and with
    LongPathsEnabled off (measured on the desktop box) os.walk silently skips each
    directory past it while lstat/open raise WinError 3. The \\\\?\\ extended-length
    form lifts the limit, and os.walk/scandir join every descendant onto the root's
    spelling, so the ROOT is what must carry it. _long_path.long_path prefixes only a
    path that is itself long, which is right for one file and wrong for a walk root
    (guard-507). Every I/O call on a tree goes through this; paths kept in records,
    receipts and messages stay plain. No-op off Windows."""
    s = os.fspath(path)
    if os.name != "nt" or s.startswith("\\\\?\\"):
        return s
    s = os.path.abspath(s)              # the prefix needs absolute, backslashed, no . or ..
    return "\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s


def _disk(s: os.stat_result) -> int:
    """Bytes a file occupies on disk. Windows stat has no st_blocks: apparent size there,
    and scandir reports st_nlink 0, so a hard link counts once per name (an over-count)."""
    blocks = getattr(s, "st_blocks", None)
    return s.st_size if blocks is None else blocks * 512


def walk_entry(path: str) -> dict:
    """Stats of one top-level scratch entry. Never follows a symlink or a junction. "regen" holds what each
    regenerable tree inside it contributes ({rel path: files, bytes, disk_bytes, newest, marked}); the
    entry's own totals still count those files. A tree's "marked" says it is a rebuildable copy (it holds
    REBUILD_MARKER) and not a dependency tree; the entry's own "marked" that the entry itself holds one.
    A marker file is a label, and so is a marked directory that sits inside the entry: their own times move
    no clock, so writing a marker into a copy that already exists makes neither the copy nor its entry look
    used. A tree's "newest" is the newest time INSIDE the tree; a tree with nothing inside takes its
    directory's mtime, so a copy that was only just started is never taken for an idle one. An entry that is
    itself marked starts from its own directory's mtime like any entry: the kit's backfill restores it."""
    path = _ext_path(path)
    st = os.lstat(path)
    w = {"files": 0, "dirs": 0, "other": 0, "bytes": 0, "disk_bytes": 0, "unreadable": 0,
         # An entry directory is judged by what it holds: its own ctime moves on every rename, and the
         # sweep's own move-back is a rename, which restarted the age clock for 7 more days ().
         "newest": (st.st_mtime if stat.S_ISDIR(st.st_mode) and not _junction(st)
                    else max(st.st_mtime, st.st_ctime)), "newest_mtime": st.st_mtime,
         "git_roots": [], "core_scripts_py": 0, "regen": {}, "marked": False}
    if stat.S_ISLNK(st.st_mode) or _junction(st):
        w["other"] = 1
        return w
    if not stat.S_ISDIR(st.st_mode):
        if stat.S_ISREG(st.st_mode):
            w["files"], w["bytes"], w["disk_bytes"] = 1, st.st_size, _disk(st)
        else:
            w["other"] = 1
        return w
    w["dirs"] = 1
    w["marked"] = os.path.isfile(os.path.join(path, REBUILD_MARKER))
    seen: set = set()
    own: dict = {}                      # {regenerable tree: its directory's own mtime}
    stack = [(path, 0, None)]           # (dir, depth, the regenerable tree it sits in, as a key of w["regen"])
    while stack:
        d, depth, tree = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            w["unreadable"] += 1
            continue
        py_here = 0
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    w["unreadable"] += 1
                    continue
                m = s.st_mode
                r = w["regen"][tree] if tree is not None else None
                real_dir = stat.S_ISDIR(m) and not _junction(s)     # a junction falls to "other", as a symlink does
                why = _regen_kind(d, e.name) if real_dir and tree is None else None
                # A marker is a label, and so is the directory it marks: their own times are not use.
                if not ((e.name == REBUILD_MARKER and stat.S_ISREG(m)) or why == "copy"):
                    w["newest"] = max(w["newest"], s.st_mtime, s.st_ctime)
                    w["newest_mtime"] = max(w["newest_mtime"], s.st_mtime)
                    if r is not None:
                        r["newest"] = max(r["newest"], s.st_mtime, s.st_ctime)
                if (e.name == ".git" and depth < KIND_DEPTH
                        and len(w["git_roots"]) < GIT_ROOT_CAP):
                    w["git_roots"].append(os.path.relpath(d, path))
                if real_dir:
                    w["dirs"] += 1
                    sub = tree
                    if why:                                             # the root of a regenerable tree
                        sub = os.path.relpath(e.path, path)
                        w["regen"][sub] = {"files": 0, "bytes": 0, "disk_bytes": 0, "newest": 0.0,
                                           "marked": why == "copy"}
                        own[sub] = s.st_mtime
                    stack.append((e.path, depth + 1, sub))
                elif stat.S_ISREG(m):
                    w["files"] += 1
                    w["bytes"] += s.st_size
                    if r is not None:
                        r["files"] += 1
                        r["bytes"] += s.st_size
                    if s.st_nlink > 1:
                        key = (s.st_dev, s.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                    w["disk_bytes"] += _disk(s)
                    if r is not None:
                        r["disk_bytes"] += _disk(s)
                    if e.name.endswith(".py"):
                        py_here += 1
                else:
                    w["other"] += 1
        if py_here >= SNAPSHOT_PY_MIN and d.replace(os.sep, "/").endswith("/core/scripts"):
            w["core_scripts_py"] = max(w["core_scripts_py"], py_here)
    for rel, r in w["regen"].items():           # a tree with nothing in it is as old as its own directory
        r["newest"] = r["newest"] or own[rel]
    return w


def kind_of(path: str, w: dict) -> str:
    if _is_link(path):
        return "symlink"
    if not os.path.isdir(path):
        return "file"
    if w["core_scripts_py"]:
        return "snapshot-root"
    if w["git_roots"]:
        return "git-checkout"
    return "iteration-dir"


def enumerate_entries(roots: list[tuple[str, str]]) -> list[dict]:
    rows: list[dict] = []
    for session, scratch in roots:
        try:
            names = sorted(os.listdir(scratch))
        except OSError:
            continue
        for name in names:
            p = os.path.join(scratch, name)
            if session == LOOSE_LABEL and os.path.isdir(p) and not _is_link(p):
                continue                    # a <SID> dir: a root of its own
            try:
                w = walk_entry(p)
            except OSError:
                continue
            w.update({"session": session, "scratch": scratch, "name": name, "path": p,
                      "kind": kind_of(p, w)})
            rows.append(w)
    return rows


# -- evidence: citations, live holders, git work ------------------------------

def corpus_plan(world_dir: Path | None, agents_dir: Path | None) -> list[tuple[Path, str, str]]:
    """[(file, mode, label)]. mode 'plain' = any token hit counts (narrative stores);
    'loose' = a token counts only on a line that also says 'scratch'."""
    plan: list[tuple[Path, str, str]] = []
    # Knowledge-tree nodes sit past MAX_PATH too (2026-11-10, desktop box: a plain walk skipped
    # 7 files without a word, in dirs it could not list, and could not open 43 more it listed),
    # so a citation there never counted. Labels are relative, so they do not change.
    world_dir = Path(_ext_path(world_dir)) if world_dir else None
    agents_dir = Path(_ext_path(agents_dir)) if agents_dir else None
    # Unlike the scratch walkers, these walks follow a junction on purpose: reading more can only
    # add citations, and a citation keeps an entry, so following is the safe direction here.

    def add(path: Path, mode: str, label: str) -> None:
        if path.suffix.lower() in TEXT_EXTS:
            plan.append((path, mode, label))

    if world_dir and world_dir.is_dir():
        for root, dirs, files in os.walk(world_dir):
            rel = os.path.relpath(root, world_dir)
            dirs[:] = [d for d in dirs if d not in (".history", ".git")
                       and not (rel == "." and d in WORLD_SKIP_TOP)]
            for fn in sorted(files):
                p = Path(root) / fn
                mode = "plain" if (rel == "." and fn in PLAIN_WORLD) else "loose"
                add(p, mode, "world/" + (fn if rel == "." else os.path.join(rel, fn)))
    if agents_dir and agents_dir.is_dir():
        for adir in sorted(agents_dir.iterdir()):
            if not adir.is_dir():
                continue
            for root, dirs, files in os.walk(adir):
                dirs[:] = [d for d in dirs if d not in AGENT_SKIP_DIRS]
                parent = os.path.basename(root)
                for fn in sorted(files):
                    mode = "plain" if (fn in PLAIN_AGENT or parent in PLAIN_AGENT_DIRS) else "loose"
                    add(Path(root) / fn, mode, "agents/" + os.path.relpath(Path(root) / fn, agents_dir))
            # live state that can still point at a scratch dir: the cross-session dir's files, temp/'s
            # working docs and each session dir's own top-level files (working memory, binding) - never
            # the scratch trees
            live_dirs = [adir / SESSION_DIRNAME, adir / "temp"]
            if (adir / SESSIONS_DIRNAME).is_dir():
                live_dirs += [sd for sd in sorted((adir / SESSIONS_DIRNAME).iterdir()) if sd.is_dir()]
            for ld in live_dirs:
                if ld.is_dir():
                    for f in sorted(ld.iterdir()):
                        # never a dotfile: temp/.temp-decisions.jsonl names every entry this sweep
                        # moved, and reading it would make each of those names look cited forever
                        if f.is_file() and not f.name.startswith("."):
                            add(f, "loose", "agents/" + os.path.relpath(f, agents_dir))
    return plan


TOKEN_RE_B = re.compile(rb"[A-Za-z0-9_](?:[A-Za-z0-9_.\-]*[A-Za-z0-9_])?")
SCRATCH_B = re.compile(rb"scratch|Scratch|SCRATCH")


def _line_aligned_blocks(fh):
    """Byte blocks of an open file, each ending at a newline (the last at EOF), so a token is
    never cut in two and a scratch line is never split."""
    carry = b""
    while True:
        data = fh.read(SCAN_BLOCK)
        if not data:
            if carry:
                yield carry
            return
        data = carry + data
        cut = data.rfind(b"\n") + 1
        if cut:
            yield data[:cut]
            carry = data[cut:]
        else:
            carry = data


def _scan_one(path: Path, mode: str, wanted_b: frozenset, odd_b: tuple):
    """({token as bytes: occurrences}, file size) for one corpus file, or None when it cannot be read
    or is past MAX_TEXT_BYTES. Bytes, not text: a 'loose' file with no scratch in it is never split into
    lines or tokenized, which is nearly every file of the corpus. 'plain' = every token counts; 'loose' =
    only the tokens of a line that also says scratch."""
    hits: dict = {}

    def tally(data: bytes) -> None:
        if wanted_b:
            found = Counter(TOKEN_RE_B.findall(data))
            for tok in wanted_b.intersection(found):
                hits[tok] = hits.get(tok, 0) + found[tok]
        for n in odd_b:                       # names the token regex cannot spell: substring, as before
            k = data.count(n)
            if k:
                hits[n] = hits.get(n, 0) + k

    try:
        size = path.stat().st_size
        if size > MAX_TEXT_BYTES:
            return None
        with open(path, "rb") as fh:
            for block in _line_aligned_blocks(fh):
                if mode != "loose":
                    tally(block)
                    continue
                lines, end = [], 0
                for m in SCRATCH_B.finditer(block):
                    if m.start() < end:
                        continue              # another hit on a line already taken
                    a = block.rfind(b"\n", 0, m.start()) + 1
                    end = block.find(b"\n", m.end())
                    end = len(block) if end < 0 else end
                    lines.append(block[a:end])
                if lines:
                    tally(b"\n".join(lines))
    except OSError:
        return None
    return hits, size


def scan_citations(names: set, plan: list, control: str | None = None,
                   workers: int = SCAN_WORKERS) -> tuple[dict, dict]:
    """{name: {'hits': n, 'sources': [labels]}}, stats. A name counts as cited when it
    appears as a whole token (path segments split) in a corpus file under the file's mode. A loose
    file that names LISTING_MIN_NAMES of the names or more is a listing of scratch and cites none.
    The files are read by 'workers' threads: on a Windows desktop 150,000 opens, not the
    tokenizing, took 5 of the 7 minutes of one pass."""
    wanted = {n for n in names if TOKEN_RE.fullmatch(n)}
    odd = sorted(n for n in names if n not in wanted)
    if control:
        wanted.add(control)
    wanted_b = frozenset(n.encode("ascii") for n in wanted)
    odd_b = tuple(n.encode("utf-8", "replace") for n in odd)
    odd_name = dict(zip(odd_b, odd))
    cited: dict = {}
    stats = {"files": 0, "bytes": 0, "unreadable": 0, "control": control, "control_ok": None,
             "workers": workers, "listings": 0, "listing_files": []}

    def record(tok: str, label: str, n: int) -> None:
        d = cited.setdefault(tok, {"hits": 0, "sources": []})
        d["hits"] += n
        if label not in d["sources"] and len(d["sources"]) < 5:
            d["sources"].append(label)

    def job(item):
        path, mode, _label = item
        return _scan_one(path, mode, wanted_b, odd_b)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (_path, mode, label), res in zip(plan, pool.map(job, plan)):
            if res is None:
                stats["unreadable"] += 1
                continue
            hits, size = res
            stats["files"] += 1
            stats["bytes"] += size
            if mode == "loose" and len(hits) >= LISTING_MIN_NAMES:
                # A listing of scratch (a find or an ls kept as evidence) names every entry it walked: a
                # reference to none of them. The narrative stores (mode plain) are never read this way: one
                # of them names many entries because many records each name their own.
                stats["listings"] += 1
                if len(stats["listing_files"]) < 5:
                    stats["listing_files"].append(label)
                continue
            for tok, n in hits.items():
                record(odd_name.get(tok) or tok.decode("ascii"), label, n)
    if control:
        stats["control_ok"] = control in cited
        if control not in names:
            cited.pop(control, None)
    return cited, stats


def world_control(world_dir: Path | None) -> str | None:
    """The id of the first record of the world aspirations store: a token the scan
    MUST find, which proves the primary store was read and tokenized."""
    if not world_dir:
        return None
    try:
        with open(Path(world_dir) / "aspirations.jsonl", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    v = json.loads(line).get("id")
                    return v if isinstance(v, str) and TOKEN_RE.fullmatch(v) else None
    except (OSError, ValueError, AttributeError):
        return None
    return None


def _norm(p: str) -> str:
    """A path spelled so two spellings compare equal: Windows case and separators
    folded, and the /c/... form an MSYS shell puts in argv read as C:/... ."""
    if os.name == "nt":
        m = re.match(r"^/([A-Za-z])/(.*)$", p)
        if m:
            p = "%s:/%s" % (m.group(1), m.group(2))
    return os.path.normcase(os.path.normpath(p))


def _proc_targets(stats: dict):
    """Yield (pid, [paths]) from Linux /proc: cwd, every open fd, argv."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return
    me = os.getpid()
    for pid in pids:
        if int(pid) == me:
            continue
        base = "/proc/" + pid
        targets: list[str] = []
        try:
            targets.append(os.readlink(base + "/cwd"))
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            stats["unreadable"] += 1
            continue
        try:
            for fd in os.listdir(base + "/fd"):
                try:
                    targets.append(os.readlink(base + "/fd/" + fd))
                except OSError:
                    pass
        except OSError:
            stats["unreadable"] += 1
        try:
            with open(base + "/cmdline", "rb") as fh:
                targets += [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except OSError:
            pass
        stats["scanned"] += 1
        yield int(pid), targets


def _psutil_targets(stats: dict):
    """Yield (pid, [paths]) from psutil on Windows: cwd and argv only. Listing open
    files took 58 s per pass on a desktop (2026-11-09); the tombstone move covers
    them instead, because Windows refuses it while a file under the entry is open.
    Without psutil nothing is scanned, so --apply is refused (fail closed)."""
    try:
        import psutil
    except ImportError:
        return
    me = os.getpid()
    for p in psutil.process_iter(["cwd", "cmdline"]):
        if p.pid == me:
            continue
        cwd, argv = p.info.get("cwd"), p.info.get("cmdline")
        if cwd is None and argv is None:          # access denied, or already gone
            stats["unreadable"] += 1
            continue
        stats["scanned"] += 1
        yield p.pid, ([cwd] if cwd else []) + list(argv or [])


def live_holders(roots: list[tuple]) -> tuple[dict, dict]:
    """{(root key, entry): [pids]} for processes whose cwd, open fd or argv path is inside a scratch
    root; the entry name is spelled by _norm. A root key is whatever the caller labels the root with
    (main passes (agent, label)). An entry of "" is a process whose cwd IS the root, which keeps an
    emptied root from being removed under it. {'available': False} when no process could be read.
    stats["deep"] is {(root key, held path under the root, spelled by _norm): {pids}}, for a caller that
    must ask about a directory INSIDE an entry; main takes it out before the stats are printed."""
    prefixes: dict = {}
    for s, sc in roots:             # processes report resolved paths; argv may carry the unresolved spelling
        for p in (os.path.realpath(sc), os.path.abspath(sc)):
            prefixes[_norm(p).rstrip(os.sep) + os.sep] = s
    lead = os.path.commonprefix(list(prefixes)).rstrip(os.sep) if prefixes else ""
    stats = {"available": False, "scanned": 0, "unreadable": 0,
             "source": "psutil" if os.name == "nt" else "/proc"}
    holders: dict = {}
    deep: dict = {}
    for pid, targets in (_psutil_targets(stats) if os.name == "nt" else _proc_targets(stats)):
        for t in targets:
            if t.endswith(" (deleted)"):
                t = t[:-10]
            t = _norm(t)
            if not t.startswith(lead):  # the cheap test first: most of a process's paths are nowhere near
                continue
            for prefix, session in prefixes.items():
                if t.startswith(prefix):
                    rest = t[len(prefix):].rstrip(os.sep)
                    entry = rest.split(os.sep, 1)[0]
                    if entry:
                        holders.setdefault((session, entry), set()).add(pid)
                        deep.setdefault((session, rest), set()).add(pid)
                elif t == prefix.rstrip(os.sep):
                    holders.setdefault((session, ""), set()).add(pid)
    stats["available"] = stats["scanned"] > 0
    stats["deep"] = deep
    return {k: sorted(v) for k, v in holders.items()}, stats


def git_risk(repo_dir: str, timeout: int = 60, held: list[str] | tuple = ()) -> str | None:
    """None when moving the checkout loses no git work; otherwise the reason. Read-only
    (GIT_OPTIONAL_LOCKS=0). Structure decides what is judged, never a name (guard-7903, guard-7498). A
    checkout that holds its own refs (a clone, and a submodule, whose .git is a file too) is judged by its
    status and every ref it holds: --all adds HEAD, the stash and tags to the branches, so a commit on a
    detached HEAD and stashed work are seen. A LINKED worktree, whose git dir is not the common dir, is
    judged by its own status and its own HEAD, because its branches, tags and stash belong to the shared
    clone, which the move does not touch. --remotes reads the local remote-tracking cache, so a stale cache
    errs toward keeping. `held` is the object names of refs kept elsewhere (main() passes every ref of the
    primary checkout): a clone's commit that one of them also holds is not lost. A clone fetches tags and
    --remotes subtracts only refs/remotes/*, so without them a release tag whose commit is on no
    remote-tracking branch read as unpushed work in 19 of 24 clean clones (rb-101776, g-115-15470). Only
    the commits and tags of `held` that the clone has are subtracted, because git refuses a missing object;
    when none are, the check is the remote-tracking one alone."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")

    def run(args: list[str], stdin: str | None = None):
        return subprocess.run(["git", "-C", repo_dir] + args, capture_output=True,
                              text=True, timeout=timeout, env=env, input=stdin)
    try:
        st = run(["status", "--porcelain"])
        if st.returncode != 0:
            return "git-status-failed"
        if st.stdout.strip():
            return "uncommitted-changes"
        ids = run(["rev-parse", "--git-dir", "--git-common-dir"]).stdout.splitlines()
        if len(ids) != 2:
            return "git-log-failed"
        git_dir, common_dir = (os.path.normcase(os.path.realpath(os.path.join(repo_dir, p))) for p in ids)
        log = ["log", "HEAD" if git_dir != common_dir else "--all", "--not", "--remotes", "--oneline", "-n", "1"]
        neg = ""
        if held and git_dir == common_dir:
            have = run(["cat-file", "--batch-check=%(objectname) %(objecttype)"], "\n".join(held) + "\n")
            if have.returncode == 0:
                neg = "".join("^%s\n" % ln.split()[0] for ln in have.stdout.splitlines()
                              if ln.endswith((" commit", " tag")))
        lg = run(log + ["--stdin"], neg) if neg else run(log)
        if lg.returncode != 0:
            return "git-log-failed"
        if lg.stdout.strip():
            return "unpushed-commits"
    except (OSError, subprocess.TimeoutExpired):
        return "git-unavailable"
    return None


# -- verdicts -----------------------------------------------------------------

def pin_target(name: str) -> str | None:
    """The entry the marker file `name` keeps (".pin-notes.md" keeps "notes.md"), or None when `name` is no marker."""
    if name.startswith(PIN_PREFIX) and len(name) > len(PIN_PREFIX):
        return name[len(PIN_PREFIX):]
    return None


def _git_work(git_roots: list, base: str, git_check) -> str | None:
    """Why the first checkout at base/<git_roots> with unsaved git work has some, or None."""
    for gr in git_roots if git_check is not None else ():
        risk = git_check(os.path.normpath(os.path.join(base, gr)))
        if risk:
            return risk
    return None


def annotate(entries: list[dict], *, now: float, min_age_days: float, keep: set,
             archive_ok: bool, cited: dict, cited_ok: bool, holders: dict, live_ok: bool,
             git_check=git_risk, archive_why: str | None = None, rebuild_age_days: float = 0.0) -> None:
    cutoff = now - min_age_days * 86400
    rebuild_cutoff = now - rebuild_age_days * 86400 if rebuild_age_days > 0 else None
    present = {(e["scratch"], _norm(e["name"])) for e in entries}
    pinned = {(e["scratch"], _norm(t)) for e in entries for t in [pin_target(e["name"])] if t}
    for e in entries:
        e["age_days"] = round((now - e["newest"]) / 86400, 1)
        e["cited_by"] = []
        e["held_by"] = holders.get((e["session"], _norm(e["name"])), [])
        e["git_risk"] = None
        if e["kind"] == "symlink":
            e["verdict"], e["reason"] = "keep-symlink", "top-level symlink is never followed"
        elif e["name"] in keep:
            e["verdict"], e["reason"] = "keep-pinned", "named by --keep"
        elif (e["scratch"], _norm(e["name"])) in pinned:
            e["verdict"], e["reason"] = "keep-pinned", "pinned by %s%s beside it" % (PIN_PREFIX, e["name"])
        elif pin_target(e["name"]) and (e["scratch"], _norm(pin_target(e["name"]))) in present:
            e["verdict"], e["reason"] = "keep-pinned", "the pin marker of %s" % pin_target(e["name"])
        elif e["unreadable"]:
            e["verdict"], e["reason"] = "keep-unreadable", "%d unreadable path(s)" % e["unreadable"]
        elif (rebuild_cutoff is not None and e.get("marked") and e["newest"] < rebuild_cutoff
              and not e["held_by"] and not _git_work(e["git_roots"], e["path"], git_check)):
            # The entry is itself a rebuildable copy: whatever made it can make it again, so no citation is
            # looked up and nothing is archived. It goes to a rebuild run, kept REBUILD_GRAVE_DAYS.
            e["verdict"], e["reason"] = "delete-rebuildable", "rebuildable copy (holds %s), idle %.1f d" % (
                REBUILD_MARKER, e["age_days"])
        elif e["newest"] >= cutoff and not e.get("pressure"):   # press() marks the entries the size budget takes early
            # : a young entry a durable store names must carry its cited_by and git_risk,
            # so the dry run can show what the first armed run will copy (the archive cap then decides).
            c = cited.get(e["name"])
            if c:
                e["cited_by"] = c["sources"]
            if e["git_roots"] and git_check is not None:
                for gr in e["git_roots"]:
                    risk = git_check(os.path.normpath(os.path.join(e["path"], gr)))
                    if risk:
                        e["git_risk"] = risk
                        break
            e["verdict"], e["reason"] = "keep-young", "touched %.1f d ago" % e["age_days"]
        elif e["held_by"]:
            e["verdict"], e["reason"] = "keep-live", "held by pid %s" % e["held_by"]
        else:
            c = cited.get(e["name"])
            why = []
            if c:
                e["cited_by"] = c["sources"]
                why.append("named %d time(s) in %s" % (c["hits"], ", ".join(c["sources"][:3])))
            if not cited_ok:
                why.append("citation scan not verified")
            if not live_ok:
                why.append("live-process scan unavailable")
            if e["git_roots"] and git_check is not None:
                for gr in e["git_roots"]:
                    risk = git_check(os.path.normpath(os.path.join(e["path"], gr)))
                    if risk:
                        e["git_risk"] = risk
                        why.append("git checkout '%s': %s" % (gr, risk))
                        break
            if why:
                if archive_ok:
                    e["verdict"] = "archive-then-delete"
                else:                       # no archive home: moved aside whole instead of left to grow
                    e["verdict"] = "hold-then-delete"
                    why.append("no archive can be made (%s): moved aside whole" % (archive_why or "archive unavailable"))
                e["reason"] = "; ".join(why)
            else:
                e["verdict"], e["reason"] = "delete", "uncited, idle %.1f d" % e["age_days"]
            if e.get("pressure"):
                e["reason"] = "%s; %s" % (e["pressure"], e["reason"])


def copy_bytes(e: dict) -> int:
    """Disk bytes the archive-first copy of an entry writes: the entry less its dependency trees."""
    return e["disk_bytes"] - sum(v["disk_bytes"] for v in (e.get("regen") or {}).values())


def spend_cap(entries: list[dict], cap: int, cap_gib: float) -> None:
    """One agent's per-run archive cap, spent oldest first like run_apply. An entry bigger than the whole
    cap can never be archived, so it is moved aside whole (hold-then-delete) instead of staying for good
    (80 GiB of such entries sat in place on 23 boxes, 2026-12-12). One that merely does not fit what is
    left waits for the next run. A refused row spends nothing, so one of them cannot stall the younger rows
    behind it (g-115-15039)."""
    spent = 0
    for e in sorted(entries, key=lambda x: x["newest"]):
        if e["verdict"] != "archive-then-delete":
            continue
        size = copy_bytes(e)
        if size > cap:
            e["verdict"] = "hold-then-delete"
            e["reason"] += "; it alone is bigger than one run's archive cap (%.1f GiB): moved aside whole" % cap_gib
        elif spent + size > cap:
            e["verdict"] = "keep-cited-no-archive"
            e["reason"] += "; it does not fit what is left of this run's archive cap (%.1f GiB)" % cap_gib
        else:
            spent += size


def totals(entries: list[dict]) -> dict:
    t: dict = {}
    for e in entries:
        r = t.setdefault(e["verdict"], {"entries": 0, "files": 0, "bytes": 0, "disk_bytes": 0})
        r["entries"] += 1
        r["files"] += e["files"]
        r["bytes"] += e["bytes"]
        r["disk_bytes"] += e["disk_bytes"]
    return t


# -- rebuildable copies and the size budget -----------------------------------

MOVED = tuple(v for vs in RUN_VERDICTS.values() for v in vs)      # the verdicts that leave the scratch root
KEPT = ("keep-young", "keep-live", "keep-cited-no-archive")        # an entry that stays: its idle rebuildable copies still go


def _held_inside(deep: dict, session: str, rel: str) -> list[int]:
    """Pids holding a path at or below rel, a path under the scratch root `session` (live_holders' deep)."""
    rel = _norm(rel)
    pre = rel + os.sep
    return sorted({p for (s, t), pids in deep.items() if s == session and (t == rel or t.startswith(pre))
                   for p in pids})


def idle_copies(e: dict, *, now: float, rebuild_age_days: float, deep: dict) -> list[str]:
    """The rebuildable copies inside entry e that may go now, as paths under the entry: each holds
    REBUILD_MARKER, nothing inside it was touched for rebuild_age_days, and no process is inside it."""
    if rebuild_age_days <= 0:
        return []
    cutoff = now - rebuild_age_days * 86400
    return [rel for rel in sorted(e.get("regen") or {})
            if e["regen"][rel].get("marked") and e["regen"][rel]["newest"] < cutoff
            and not _held_inside(deep, e["session"], os.path.join(e["name"], rel))]


def press(entries: list[dict], *, now: float, budget: int, pressure_age_days: float,
          rebuild_age_days: float, deep: dict) -> dict:
    """One agent's size budget, applied after annotate. Over the budget, the largest keep-young entries
    idle pressure_age_days are marked (e["pressure"] holds the reason) until what stays fits; the caller then
    has annotate judge each marked entry as it judges an old one. What already leaves in this run (an old
    entry, an idle rebuildable copy) is counted out first. An entry a process holds is never marked: it
    could not move, and every later run would spend itself on it again. Returns {budget_bytes, disk_bytes,
    after_bytes, pressed}; after_bytes is what stays on disk if every planned move happens."""

    def stays(e: dict) -> int:
        if e["verdict"] in MOVED:
            return 0
        if e["verdict"] not in KEPT:
            return e["disk_bytes"]
        return e["disk_bytes"] - sum(e["regen"][rel]["disk_bytes"] for rel in idle_copies(
            e, now=now, rebuild_age_days=rebuild_age_days, deep=deep))

    left = sum(stays(e) for e in entries)
    info = {"budget_bytes": budget, "disk_bytes": sum(e["disk_bytes"] for e in entries), "after_bytes": left,
            "pressed": 0}
    if budget <= 0 or left <= budget:
        return info
    floor = now - pressure_age_days * 86400
    why = "scratch over its budget (%.1f GiB of %g)" % (info["disk_bytes"] / GIB, budget / GIB)
    for e in sorted((e for e in entries if e["verdict"] == "keep-young" and e["newest"] < floor
                     and not e["held_by"]), key=lambda x: -stays(x)):
        if left <= budget:
            break
        left -= stays(e)
        e["pressure"] = why
        info["pressed"] += 1
    info["after_bytes"] = left
    return info


def carve_copies(entries: list[dict], *, now: float, rebuild_age_days: float, deep: dict,
                 git_check=git_risk) -> list[dict]:
    """One row for each rebuildable copy that goes now out of an entry that stays (KEPT, so never out of a
    pinned one). A row is an entry of its own, named <entry>/<path inside it>, with the verdict
    delete-rebuildable; its files and bytes leave the row of the entry it sat in, so nothing is counted
    twice. A copy with unsaved git work, or with a part that cannot be read, stays where it is. Moving a
    copy out changes the directory it sat in, which the entry's own idle clock reads as a touch: an entry
    that would have aged out waits one window longer, once."""
    rows: list[dict] = []
    for e in entries:
        if e["verdict"] not in KEPT:
            continue
        for rel in idle_copies(e, now=now, rebuild_age_days=rebuild_age_days, deep=deep):
            p = os.path.join(e["path"], rel)
            try:
                w = walk_entry(p)               # read again, close to the move: apply_entry compares with this
            except OSError:
                continue
            if w["unreadable"] or _git_work(w["git_roots"], p, git_check):
                continue
            r = e["regen"].pop(rel)
            for k in ("files", "bytes", "disk_bytes"):
                e[k] -= r[k]
            age = round((now - (r["newest"] or w["newest_mtime"])) / 86400, 1)
            w.update({"session": e["session"], "scratch": e["scratch"], "path": p, "kind": "rebuildable-copy",
                      "name": "%s/%s" % (e["name"], rel.replace(os.sep, "/")), "age_days": age,
                      "cited_by": [], "held_by": [], "git_risk": None, "verdict": "delete-rebuildable",
                      "reason": "rebuildable copy (holds %s) inside %s, idle %.1f d" % (
                          REBUILD_MARKER, e["name"], age)})
            if "agent" in e:
                w["agent"] = e["agent"]
            rows.append(w)
    return rows


# -- archive / delete ---------------------------------------------------------

def sha_file(path: str, drop_cache: bool = False) -> str:
    """sha256 of a file. drop_cache evicts its pages first so the read comes from the
    device, not from the cache the copy just filled (a read-back worth the name)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        if drop_cache and hasattr(os, "posix_fadvise"):
            try:
                os.posix_fadvise(fh.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass
        for chunk in iter(lambda: fh.read(COPY_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_hash(src: str, dst: str) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        for chunk in iter(lambda: fi.read(COPY_CHUNK), b""):
            h.update(chunk)
            fo.write(chunk)
            n += len(chunk)
    try:
        os.utime(dst, ns=(os.stat(src).st_atime_ns, os.stat(src).st_mtime_ns))
        os.chmod(dst, stat.S_IMODE(os.stat(src).st_mode))
    except OSError:
        pass
    return h.hexdigest(), n


def _special_kind(mode: int) -> str:
    """The type name of a socket, FIFO or device, as the archive manifest records it."""
    return ("fifo" if stat.S_ISFIFO(mode) else "socket" if stat.S_ISSOCK(mode)
            else "char-device" if stat.S_ISCHR(mode) else "block-device" if stat.S_ISBLK(mode) else "other")


def copy_tree(src: str, dst: str) -> dict:
    """Copy src to dst. Returns {'files': {rel: (sha, size)}, 'links': {rel: target},
    'junctions': {rel: target}, 'dirs': n, 'skipped': n, 'special': {rel: type}, 'pruned': [rel]}. Symlinks stay symlinks; a
    junction is recorded and neither followed nor recreated, since its target is not part of the entry;
    a regenerable dependency tree (_regen_tree) is listed in 'pruned' and neither created nor copied;
    sockets/fifos/devices hold no content: they are left out of the copy, counted in 'skipped' and
    recorded by path and type in 'special' (g-378-18469)."""
    src, dst = _ext_path(src), _ext_path(dst)
    out = {"files": {}, "links": {}, "junctions": {}, "dirs": 1, "skipped": 0, "special": {}, "pruned": []}
    st = os.lstat(src)
    if not stat.S_ISDIR(st.st_mode):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if stat.S_ISREG(st.st_mode):
            out["files"][""] = copy_hash(src, dst)
        elif stat.S_ISLNK(st.st_mode):
            os.symlink(os.readlink(src), dst)
            out["links"][""] = os.readlink(src)
        else:
            out["skipped"] += 1
            out["special"][""] = _special_kind(st.st_mode)
        return out
    os.makedirs(dst)
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = os.path.relpath(root, src)
        base = dst if rel == "." else os.path.join(dst, rel)
        for d in list(dirs):
            sp = os.path.join(root, d)
            if os.path.islink(sp):
                dirs.remove(d)
                os.symlink(os.readlink(sp), os.path.join(base, d))
                out["links"][os.path.normpath(os.path.join(rel, d))] = os.readlink(sp)
            elif _is_link(sp):                  # a junction: os.walk lists it as a directory
                dirs.remove(d)
                out["junctions"][os.path.normpath(os.path.join(rel, d))] = os.readlink(sp)
            elif _regen_tree(root, d):          # rebuilt from its manifest: walk_entry counted it, nothing copies it
                dirs.remove(d)
                out["pruned"].append(os.path.normpath(os.path.join(rel, d)))
            else:
                os.makedirs(os.path.join(base, d), exist_ok=True)
                out["dirs"] += 1
        for f in files:
            sp = os.path.join(root, f)
            relp = os.path.normpath(os.path.join(rel, f))
            mode = os.lstat(sp).st_mode
            if stat.S_ISLNK(mode):
                os.symlink(os.readlink(sp), os.path.join(base, f))
                out["links"][relp] = os.readlink(sp)
            elif stat.S_ISREG(mode):
                out["files"][relp] = copy_hash(sp, os.path.join(base, f))
            else:
                out["skipped"] += 1
                out["special"][relp] = _special_kind(mode)
    return out


def verify_copy(dst: str, expect: dict) -> dict:
    """Independent read-back of dst against what copy_tree recorded: every file's
    sha256 and size (read from the device, not the page cache), every symlink target,
    and the file, byte, link and directory counts."""
    dst = _ext_path(dst)
    bad: list[str] = []
    n_files = n_bytes = n_links = 0
    n_dirs = 1
    if "" in expect["files"] or "" in expect["links"]:        # the entry was a single file/link
        items = [("", dst)]
        n_dirs = expect["dirs"]
    else:
        items = []
        for root, dirs, files in os.walk(dst, followlinks=False):
            rel = os.path.relpath(root, dst)
            for name in dirs + files:
                p = os.path.join(root, name)
                items.append((os.path.normpath(os.path.join(rel, name)), p))
                if name in dirs and not os.path.islink(p):
                    n_dirs += 1
    for relp, p in items:
        if os.path.islink(p):
            n_links += 1
            if expect["links"].get(relp) != os.readlink(p):
                bad.append("link:" + relp)
        elif os.path.isfile(p):
            try:
                sha = sha_file(p, drop_cache=True)
                size = os.path.getsize(p)
            except OSError:
                bad.append("unreadable:" + relp)
                continue
            n_files += 1
            n_bytes += size
            exp = expect["files"].get(relp)
            if exp is None or exp[0] != sha or exp[1] != size:
                bad.append("mismatch:" + relp)
    exp_bytes = sum(v[1] for v in expect["files"].values())
    ok = (not bad and n_files == len(expect["files"]) and n_bytes == exp_bytes
          and n_links == len(expect["links"]) and n_dirs == expect["dirs"])
    return {"ok": ok, "files": n_files, "bytes": n_bytes, "links": n_links, "dirs": n_dirs,
            "expected_files": len(expect["files"]), "expected_bytes": exp_bytes,
            "bad": bad[:5], "bad_count": len(bad)}


def _unlink_file(path: str) -> None:
    """os.unlink that also deletes a read-only file. git writes its object files read-only and Windows
    refuses to unlink one (WinError 5), so a scratch entry holding a git checkout could never be removed:
    5,995 errors left 5 graveyard runs undeleted (measured 2026-11-30). Only a plain file is chmod'ed;
    chmod follows a link to its target, so a link is left as it is."""
    try:
        os.unlink(path)
    except PermissionError:
        if _is_link(path):
            raise
        os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
        os.unlink(path)


def remove_tree(path: str) -> list[str]:
    """Delete a tree; return the errors. A symlink or junction in it is unlinked, which removes
    the link alone, and never walked into. A bottom-up os.walk cannot prune, and it walked into
    a junction and emptied the junction's target (measured 2026-11-10), so the walk is top-down
    and the directories go afterwards, deepest first."""
    path = _ext_path(path)
    errors: list[str] = []
    if _is_link(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except OSError as exc:
            errors.append(str(exc))
        return errors
    walked: list[str] = []
    for root, dirs, files in os.walk(path):
        walked.append(root)
        for d in list(dirs):
            p = os.path.join(root, d)
            if _is_link(p):
                dirs.remove(d)
                try:
                    os.unlink(p)
                except OSError as exc:
                    errors.append(str(exc))
        for f in files:
            try:
                _unlink_file(os.path.join(root, f))
            except OSError as exc:
                errors.append(str(exc))
    for d in reversed(walked):                  # a top-down walk lists parents first; the root is last
        try:
            os.rmdir(d)
        except OSError as exc:
            errors.append(str(exc))
    return errors


def sums_line(sha: str, rel: str) -> str:
    if "\\" in rel or "\n" in rel:
        return "\\%s  %s\n" % (sha, rel.replace("\\", "\\\\").replace("\n", "\\n"))
    return "%s  %s\n" % (sha, rel)


def inside(child: str, parent: str) -> bool:
    c, p = os.path.realpath(child), os.path.realpath(parent)
    return c.startswith(p.rstrip(os.sep) + os.sep)


def _move_back(grave: Path, path: str) -> str:
    """Return a tombstoned entry to where it was; say what happened."""
    try:
        os.rename(_ext_path(grave), _ext_path(path))
        return "entry moved back to its scratch dir"
    except OSError as exc:
        return "entry LEFT IN THE GRAVEYARD at %s (move back failed: %s)" % (grave, exc)


def apply_entry(e: dict, run_dir: Path, archive, now_fn=time.time) -> dict:
    """Move one entry into the graveyard, archiving it from its tombstone first when
    the verdict says so. `archive` is (archive_dir, sums_fh), or None when this run
    has no archive. Never raises."""
    res = {"session": e["session"], "name": e["name"], "verdict": e["verdict"],
           "files": e["files"], "bytes": e["bytes"], "disk_bytes": e["disk_bytes"],
           "newest": utc_stamp(e["newest"]), "at": utc_stamp(now_fn()), "outcome": None}
    grave = part = final = None
    try:
        if not inside(e["path"], e["scratch"]) or os.path.islink(e["path"]):
            res["outcome"] = "refused: path is not a real child of its scratch dir"
            return res
        if e["verdict"] == "archive-then-delete" and archive is None:
            res["outcome"] = "refused: this run has no archive"
            return res
        fresh = walk_entry(e["path"])
        if (fresh["files"], fresh["bytes"], fresh["newest"]) != (e["files"], e["bytes"], e["newest"]):
            res["outcome"] = "kept: changed since enumeration"
            return res
        target = run_dir / "tombstones" / e["session"] / e["name"]
        os.makedirs(_ext_path(target.parent), exist_ok=True)
        if os.path.lexists(_ext_path(target)):
            res["outcome"] = "refused: tombstone path already exists"
            return res
        try:
            os.rename(_ext_path(e["path"]), _ext_path(target))   # Windows refuses while anything under it is open or a cwd
        except OSError as exc:
            res["outcome"] = "kept: move refused (%s)" % (exc.strerror or exc)
            return res
        grave = target
        res["tombstone"] = str(grave)
        if e["verdict"] == "archive-then-delete":
            adir, sums_fh = archive
            final = adir / e["session"] / e["name"]
            part = final.with_name(final.name + ".partial")
            os.makedirs(_ext_path(final.parent), exist_ok=True)
            if os.path.exists(_ext_path(final)) or os.path.exists(_ext_path(part)):
                res["outcome"] = "refused: archive path already exists; " + _move_back(grave, e["path"])
                return res
            rec = copy_tree(str(grave), str(part))
            if hasattr(os, "sync"):
                os.sync()                       # push the copy to the device before it is read back
            ver = verify_copy(str(part), rec)
            res["archive"] = {k: ver[k] for k in ("ok", "files", "bytes", "links", "bad_count")}
            res["archive"]["skipped_special"] = rec["skipped"]
            res["archive"]["special"] = {k: rec["special"][k] for k in sorted(rec["special"])[:50]}
            res["archive"]["junctions"] = rec["junctions"]
            regen = e.get("regen") or {}
            res["archive"]["not_copied"] = {rel: {k: regen[rel][k] for k in ("files", "bytes")}
                                            for rel in sorted(rec.get("pruned", ())) if rel in regen}
            # The read-back checks the copy against copy_tree's own record. This checks that record
            # against the enumeration less the dependency trees it set aside (the one _regen_tree
            # decides both), so a walk that silently left part of the tree out fails here.
            copied = (len(rec["files"]), sum(v[1] for v in rec["files"].values()))
            aside = (sum(v["files"] for v in regen.values()), sum(v["bytes"] for v in regen.values()))
            whole = copied == (e["files"] - aside[0], e["bytes"] - aside[1])
            if not ver["ok"] or not whole:
                os.replace(_ext_path(part), _ext_path(str(final) + ".FAILED"))
                less = " less %d, %d in dependency trees set aside" % aside if regen else ""
                why = ("read-back mismatch" if not ver["ok"]
                       else "copy holds %d files, %d bytes; enumerated %d, %d%s" % (
                           copied + (e["files"], e["bytes"], less)))
                res["outcome"] = "archive-failed (%s): %s" % (why, _move_back(grave, e["path"]))
                return res
            # The ledger text is built and checked BEFORE the copy is published, so a file name that
            # cannot be written fails here with no live archive copy (). SHA256SUMS is opened
            # with errors="surrogateescape": a non-UTF-8 name round-trips as its original bytes.
            ledger = "".join(
                sums_line(sha, "/".join([e["session"], e["name"]] + ([rel.replace(os.sep, "/")] if rel else [])))
                for rel, (sha, _) in sorted(rec["files"].items()))   # SHA256SUMS paths use "/" on every OS
            ledger.encode("utf-8", "surrogateescape")
            if rec["special"]:                  # a pipe, socket or device holds no content: its path and type are the record
                with open(_ext_path(str(final) + ".special.tsv"), "w", encoding="utf-8",
                          errors="surrogateescape", newline="\n") as sp:
                    for rel in sorted(rec["special"]):
                        sp.write("%s\t%s\n" % (rec["special"][rel], rel.replace(os.sep, "/") or "."))
            os.replace(_ext_path(part), _ext_path(final))
            try:
                sums_fh.write(ledger)
                sums_fh.flush()
                os.fsync(sums_fh.fileno())
            except Exception:
                os.replace(_ext_path(final), _ext_path(str(final) + ".FAILED"))   # no live copy without its ledger
                raise
            res["archived_to"] = str(final)
        res["outcome"] = "deleted"
    except Exception as exc:                      # one entry never stops the run
        res["outcome"] = "error: %s" % str(exc)[:200]
        if part is not None and os.path.lexists(_ext_path(part)):   # a half copy never keeps a live name
            try:
                os.replace(_ext_path(part), _ext_path(str(final) + ".FAILED"))
                res["outcome"] += "; partial copy renamed %s.FAILED" % final.name
            except OSError as exc2:
                res["outcome"] += "; partial copy LEFT at %s (%s)" % (part, exc2)
        if grave is not None and e["verdict"] == "archive-then-delete":
            res["outcome"] += "; " + _move_back(grave, e["path"])   # never leave a cited entry unarchived
    return res


def _write_text(path: Path, lines: list[str]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)


def write_receipt(run_dir: Path, header: dict, results: list[dict], status: str) -> None:
    """RECEIPT.md of a graveyard run: what was moved here, and how to get it back."""
    done = [r for r in results if r["outcome"] == "deleted"]
    arch = [r for r in done if r["verdict"] == "archive-then-delete"]
    other = [r for r in results if r["outcome"] != "deleted"]
    hold = header.get("kind") == "hold"
    rebuild = header.get("kind") == "rebuild"
    days = header.get("keep_days", GRAVEYARD_DAYS)
    if rebuild:
        what = ("rebuildable copies inside agents/%s's scratch roots, each a directory that holds a file named "
                "%s, with nothing inside it touched for %s days and no process inside it, were MOVED into "
                "tombstones/<root>/<entry>/<path inside the entry> here. Whatever made a copy can make it again "
                "from what is recorded beside it, so none was archived. This whole directory is deleted %g days "
                "after the time in its name." % (
                    header["agent"], REBUILD_MARKER, header.get("rebuild_age_days", DEFAULT_REBUILD_AGE_DAYS), days))
    elif hold:
        what = ("top-level entries of agents/%s's scratch roots (temp/scratch/<SID>, and the retired "
                "sessions/<SID>/scratch and session/scratch) untouched for %s days that a durable store names, "
                "or that hold unsaved git work, and that no archive could be made for, were MOVED, whole, into "
                "tombstones/<root>/<name> here. This whole directory is deleted %g days after the time in its "
                "name." % (header["agent"], header["min_age_days"], days))
    else:
        what = ("top-level entries of agents/%s's scratch roots (temp/scratch/<SID>, and the retired "
                "sessions/<SID>/scratch and session/scratch) untouched for %s days were MOVED into "
                "tombstones/<root>/<name> here. This whole directory is deleted %g days after the time in "
                "its name. Entries named in a durable store, or holding unsaved git work, were also copied to "
                "%s and verified there first, except their regenerable dependency trees (node_modules, .next, "
                "virtualenvs) and rebuildable copies: those are moved here and not copied." % (
                    header["agent"], header["min_age_days"], days,
                    header.get("archive_dir") or "an archive (none this run)"))
    _write_text(run_dir / "RECEIPT.md", [
        "# RECEIPT: session scratch %s" % ("rebuildable copies" if rebuild else "hold" if hold else "sweep"),
        "",
        "status: %s" % status,
        "when: %s (UTC) by agent %s, goal %s" % (header["started"], header["agent"], GOAL_ID),
        "what: " + what,
        "",
        "moved: %d entries, %d files, %.2f GiB on disk (%d archived first: %d files, %.2f GiB)" % (
            len(done), sum(r["files"] for r in done), sum(r["disk_bytes"] for r in done) / GIB,
            len(arch), sum(r["files"] for r in arch), sum(r["disk_bytes"] for r in arch) / GIB),
        "not moved: %d (see results.jsonl, field outcome)" % len(other),
        "every move is also a row in agents/%s/temp/.temp-decisions.jsonl (lane scratch)" % header["agent"],
        "",
        "files: manifest.jsonl (the plan), results.jsonl (what happened per entry), verify.json",
        "",
        "RESTORE (before this directory is deleted): move tombstones/<root>/<name> into a NEW directory "
        "outside every scratch root. Moving it back into a scratch root only makes the next sweep move "
        "it again, because it is still old.",
        "",
    ])


def write_archive_receipt(adir: Path, header: dict, results: list[dict], status: str) -> None:
    """RECEIPT.md of a temp/ archive folder. Written before anything else lands in the
    folder: the temp purge never deletes a folder that carries a RECEIPT."""
    arch = [r for r in results if r.get("archived_to")]
    junctions = ["  %s/%s/%s -> %s" % (r["session"], r["name"], rel.replace(os.sep, "/"), target)
                 for r in arch for rel, target in sorted(r["archive"].get("junctions", {}).items())]
    set_aside = ["  %s/%s/%s (%d files, %.1f MiB)" % (r["session"], r["name"], rel.replace(os.sep, "/"),
                                                      v["files"], v["bytes"] / MIB)
                 for r in arch for rel, v in sorted(r["archive"].get("not_copied", {}).items())]

    def held(r: dict, key: str) -> int:             # what this entry's archive holds: the entry less its set-aside trees
        return r[key] - sum(v[key] for v in r["archive"].get("not_copied", {}).values())
    _write_text(adir / "RECEIPT.md", [
        "# RECEIPT: session scratch archive",
        "",
        "status: %s" % status,
        "when: %s (UTC) by agent %s, goal %s" % (header["started"], header["agent"], GOAL_ID),
        "what: scratch entries untouched for %s days that a durable store names, or that hold "
        "uncommitted or unpushed git work, copied here before the sweep moved them to %s (box-local, "
        "deleted after %s days). Every file was read back and compared (sha256, count, bytes). "
        "Regenerable dependency trees (node_modules, .next, virtualenvs) and rebuildable copies are not copied."
        % (header["min_age_days"], header["run_dir"], GRAVEYARD_DAYS),
        "",
        "archived: %d entries, %d files, %.2f GiB" % (
            len(arch), sum(held(r, "files") for r in arch), sum(held(r, "bytes") for r in arch) / GIB),
        "files: <root>/<name> per entry; SHA256SUMS (verify: cd <this dir> && sha256sum -c SHA256SUMS)",
        *(["junctions, recorded and not copied (a junction's target is not part of its entry):"]
          + junctions if junctions else []),
        *(["regenerable dependency trees and rebuildable copies, not copied (rebuild a dependency tree from the "
           "manifest beside it and a copy with whatever made it; the graveyard run holds the originals until it "
           "is deleted):"] + set_aside if set_aside else []),
        "",
        "KEEP: the sweep deletes this folder %g days after the time in its name. It is box-local: it never "
        "syncs, so no other machine holds a copy. To keep something longer, copy it out into a NEW "
        "directory outside every scratch root first." % header.get("retain_days", RETAIN_DAYS),
        "RESTORE: copy <root>/<name> into a NEW directory outside every scratch root, then run the "
        "check above.",
        "",
    ])


def nearest_existing(path) -> Path:
    """`path` (a str or a Path), or its closest ancestor that exists: a directory made on first
    use is judged by the one it will be made in. A link counts as existing even when its target does
    not, so an archive home on a drive that is gone reads as missing, not as the folder above it."""
    path = Path(path)
    while not os.path.lexists(path) and path != path.parent:
        path = path.parent
    return path


def device_free(path):
    """shutil.disk_usage of the device `path` sits on, or None when it cannot be read. Only
    printed for information: a root moved aside or removed during the run must not fail it."""
    try:
        return shutil.disk_usage(nearest_existing(path))
    except OSError:
        return None


def dest_check(dest: Path, scratch_dirs: list[str], need: int) -> str | None:
    """None when the archive parent is usable, else why not. The archive is box-local, under
    core/logs/scratch-archive/<agent>/: this checkout's device, like the scratch itself."""
    if not dest.is_dir():
        return "archive destination %s does not exist" % dest
    if not os.access(dest, os.W_OK | os.X_OK):
        return "archive destination is not writable"
    for sc in scratch_dirs:
        if inside(str(dest), sc) or os.path.realpath(str(dest)) == os.path.realpath(sc):
            return "archive destination is inside a scratch dir that this run deletes from"
    free = shutil.disk_usage(dest).free
    if free < int(need * 1.1) + 64 * MIB:
        return "archive destination has %.1f GiB free, plan needs %.1f GiB" % (free / GIB, need / GIB)
    return None


def _log_row(r: dict, kind: str, now_fn) -> dict:
    """A deletion row for temp/.temp-decisions.jsonl (the temp_decisions shape)."""
    where = "moved to %s, deleted after %g days" % (r["tombstone"], r.get("keep_days", GRAVEYARD_DAYS))
    if r.get("archived_to"):
        where += "; archived to %s" % r["archived_to"]
    return {"ts": utc_stamp(now_fn()), "item": "%s/%s" % (r["session"], r["name"]), "kind": kind,
            "event": "deleted", "lane": "scratch", "why": "%s; %s" % (r["reason"], where),
            "bytes": r["bytes"], "files": r["files"], "by": "session-scratch-sweep",
            "host": socket.gethostname()}


def run_apply(entries: list[dict], *, agent: str, min_age_days: float, graveyard: Path,
              archive_base: Path | None, temp_dir: Path | None, limit: int | None,
              now_fn=time.time, kind: str = "sweep", deadline: float | None = None,
              clock=time.monotonic, stats: dict | None = None,
              rebuild_age_days: float = DEFAULT_REBUILD_AGE_DAYS) -> tuple[Path, list[dict], Path | None]:
    """Apply every verdict of one kind, oldest first: "sweep" = delete and archive-then-delete (its
    run dir is kept GRAVEYARD_DAYS), "hold" = hold-then-delete (its own run dir, kept RETAIN_DAYS),
    "rebuild" = delete-rebuildable (its own run dir, kept REBUILD_GRAVE_DAYS).
    Returns the graveyard run dir, the per-entry results and the archive folder (None if unused). Past
    deadline (a clock() reading) no new entry is started: how many were left goes to stats["deferred"]
    and the receipt says PARTIAL."""
    keep_days = RUN_KEEP_DAYS[kind]
    todo = sorted((e for e in entries if e["verdict"] in RUN_VERDICTS[kind]), key=lambda e: e["newest"])
    if limit is not None:
        todo = todo[:limit]
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now_fn()))
    run_dir = graveyard / ("scratch-%s-%s-%s" % (kind, agent, stamp))
    os.makedirs(run_dir)
    header = {"agent": agent, "kind": kind, "keep_days": keep_days, "retain_days": RETAIN_DAYS,
              "started": utc_stamp(now_fn()), "min_age_days": min_age_days,
              "rebuild_age_days": rebuild_age_days, "run_dir": str(run_dir), "archive_dir": None}
    write_receipt(run_dir, header, [], "IN-PROGRESS")
    with open(run_dir / "manifest.jsonl", "w", encoding="utf-8") as mf:
        for e in todo:
            row = {k: e[k] for k in ("session", "name", "kind", "verdict", "reason", "files", "bytes",
                                     "disk_bytes", "age_days", "cited_by", "git_risk")}
            row["newest"] = utc_stamp(e["newest"])
            mf.write(json.dumps(row) + "\n")
        mf.flush()
        os.fsync(mf.fileno())
    import temp_decisions                       # the temp decision log's own writer and lock
    if temp_dir is not None:
        try:
            os.makedirs(temp_dir, exist_ok=True)    # an agent with only a retired home may have no temp/ yet
        except OSError:
            pass
    archive = None                              # (archive_dir, sums_fh), made on first need
    results: list[dict] = []
    deferred = 0
    try:
        with open(run_dir / "results.jsonl", "w", encoding="utf-8") as rf:
            for i, e in enumerate(todo):
                if deadline is not None and clock() > deadline:
                    deferred = len(todo) - i
                    break
                if e["verdict"] == "archive-then-delete" and archive is None and archive_base is not None:
                    adir = archive_base / ("scratch-archive-" + stamp)
                    os.makedirs(adir)
                    header["archive_dir"] = str(adir)
                    write_archive_receipt(adir, header, [], "IN-PROGRESS")   # the sentinel goes in first
                    # newline="\n": sha256sum -c reads a CR as part of the file name (guard-863)
                    archive = (adir, open(adir / "SHA256SUMS", "w", encoding="utf-8", errors="surrogateescape",
                                          newline="\n"))
                r = apply_entry(e, run_dir, archive, now_fn)
                r["reason"] = e["reason"]
                r["keep_days"] = keep_days
                if r["outcome"] == "deleted":
                    try:
                        temp_decisions.append_rows(temp_dir, [_log_row(
                            r, "dir" if os.path.isdir(r["tombstone"]) else "file", now_fn)])
                        r["logged"] = True
                    except Exception as exc:        # the move stands; the receipt still records it
                        r["logged"] = False
                        r["log_error"] = str(exc)[:200]
                results.append(r)
                rf.write(json.dumps(r) + "\n")
                rf.flush()
    finally:
        if archive is not None:
            archive[1].close()
    if stats is not None:
        stats["deferred"] = deferred
    bad = [r for r in results if r["outcome"] != "deleted"]
    status = "COMPLETE" if not bad and not deferred else "PARTIAL"
    write_receipt(run_dir, header, results, status)
    if archive is not None:
        write_archive_receipt(archive[0], header, results, status)
    (run_dir / "verify.json").write_text(json.dumps({
        "planned": len(todo), "deleted": len(results) - len(bad), "not_deleted": len(bad),
        "deferred": deferred,
        "archived_ok": sum(1 for r in results if r.get("archive", {}).get("ok")),
        "logged": sum(1 for r in results if r.get("logged"))}, indent=1) + "\n", encoding="utf-8")
    return run_dir, results, (archive[0] if archive is not None else None)


def _receipt_status(run_dir: Path) -> str | None:
    """The status line of a run's or an archive's RECEIPT.md (COMPLETE, PARTIAL, IN-PROGRESS), None when it
    has none or cannot be read."""
    try:
        with open(_ext_path(run_dir / "RECEIPT.md"), "r", encoding="utf-8", errors="replace") as fh:
            for _ in range(8):
                line = fh.readline()
                if line.startswith("status:"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def _expire(base: Path, name_re, keep_days_of, now: float, apply: bool, deadline, clock) -> dict:
    """Delete the dirs of base whose name matches name_re and whose UTC stamp is older than their keep
    time (a move keeps the entry's old mtimes, so only the stamp in the name says when a dir arrived). A dir
    whose RECEIPT still says IN-PROGRESS belongs to a sweep that died mid-run: it may hold the only copy of
    an entry, so it is counted and left for STALE_RUN_DAYS more. Dry run unless apply; past deadline
    nothing more is started."""
    out = {"runs": 0, "files": 0, "disk_bytes": 0, "errors": 0, "applied": apply,
           "in_progress_kept": 0, "deferred": 0}
    if not _real_dir(base):
        return out
    for d in sorted(base.iterdir()):
        m = name_re.match(d.name)
        if not m or not _real_dir(d):
            continue
        keep = keep_days_of(m)
        stamp = calendar.timegm(time.strptime(m.group(m.lastindex), "%Y%m%dT%H%M%S"))
        if stamp >= now - keep * 86400:
            continue
        if _receipt_status(d) == "IN-PROGRESS" and stamp >= now - (keep + STALE_RUN_DAYS) * 86400:
            out["in_progress_kept"] += 1
            continue
        if apply and deadline is not None and clock() > deadline:
            out["deferred"] += 1
            continue
        w = walk_entry(str(d))
        out["runs"] += 1
        out["files"] += w["files"]
        out["disk_bytes"] += w["disk_bytes"]
        if apply:
            out["errors"] += len(remove_tree(str(d)))
    return out


def gc_graveyard(base: Path, now: float, days: float, apply: bool,
                 deadline: float | None = None, clock=time.monotonic,
                 retire_days: float | None = None) -> dict:
    """Delete graveyard runs past their keep time: scratch-sweep-* after days, scratch-hold-* after
    RETAIN_DAYS, scratch-rebuild-* after REBUILD_GRAVE_DAYS. Dry run unless apply. Anything not named
    like a run is left alone.

    scratch-retire-* tombs (scratch-archive-retire.py, lane X) are deleted after retire_days, and ONLY when it
    is set: None leaves every tomb, however old, and `retire_tombs` reports how many wait (guard-1301)."""
    out = _expire(base, RUN_RE, lambda m: {"scratch-hold": RETAIN_DAYS,
                                           "scratch-rebuild": REBUILD_GRAVE_DAYS}.get(m.group(1), days),
                  now, apply, deadline, clock)
    if retire_days is None:
        waiting = 0
        if _real_dir(base):
            waiting = sum(1 for d in base.iterdir() if RETIRE_TOMB_RE.match(d.name) and _real_dir(d))
        out["retire_tombs"] = {"enabled": False, "waiting": waiting}
    else:
        out["retire_tombs"] = {"enabled": True, "keep_days": retire_days,
                               **_expire(base, RETIRE_TOMB_RE, lambda m: retire_days, now, apply, deadline, clock)}
    return out


def gc_archives(base: Path, now: float, days: float, apply: bool,
                deadline: float | None = None, clock=time.monotonic) -> dict:
    """Delete archives (base/<agent>/scratch-archive-<stamp>) older than days: the box-local archives of
    cited entries are kept a month, not for ever. Dry run unless apply. base itself may be a link: a machine
    short of space keeps it on its second drive (g-353-13823). Nothing below it is followed."""
    base = Path(os.path.realpath(base))
    out = {"runs": 0, "files": 0, "disk_bytes": 0, "errors": 0, "applied": apply,
           "in_progress_kept": 0, "deferred": 0}
    if not _real_dir(base):
        return out
    for adir in sorted(base.iterdir()):
        if not _real_dir(adir):
            continue
        part = _expire(adir, ARCHIVE_RE, lambda m: days, now, apply, deadline, clock)
        for k in ("runs", "files", "disk_bytes", "errors", "in_progress_kept", "deferred"):
            out[k] += part[k]
    return out


def remove_empty_roots(roots: list[tuple[str, str]], holders: dict, cutoff: float) -> list[str]:
    """rmdir every root with nothing left in it that no process has as its cwd and nothing touched since
    cutoff: a dead session's temp/scratch/<SID>, an emptied retired scratch dir. Never the loose-files home
    itself. os.rmdir removes an EMPTY directory only, so nothing here can delete a file."""
    gone: list[str] = []
    for label, sc in roots:
        if label == LOOSE_LABEL or (label, "") in holders:
            continue
        try:
            st = os.lstat(_ext_path(sc))
            if max(st.st_mtime, st.st_ctime) >= cutoff or os.listdir(_ext_path(sc)):
                continue
            os.rmdir(_ext_path(sc))
            gone.append(label)
        except OSError:
            continue
    return gone


# -- rendering / CLI ----------------------------------------------------------

VERDICT_ORDER = ("delete", "delete-rebuildable", "archive-then-delete", "hold-then-delete", "keep-cited-no-archive", "keep-live",
                 "keep-young", "keep-pinned", "keep-unreadable", "keep-symlink")


def render(entries: list[dict], meta: dict, top: int, verdicts: list[str]) -> str:
    t = totals(entries)
    arch, gy, cs, lv = meta["archive"], meta["graveyard"], meta["corpus"], meta["live"]
    multi = meta["agent"] == "*"
    corpus = ("citation corpus: not read (no entry is old enough to need it)" if cs.get("skipped") else
              "citation corpus: %d files, %.2f GB read, %d unreadable, control %s (%s)%s" % (
                  cs["files"], cs["bytes"] / 1e9, cs["unreadable"], cs["control"],
                  {True: "found", False: "NOT FOUND", None: "none"}[cs["control_ok"]],
                  "; %d listing(s) of scratch not counted as citations (%s)" % (
                      cs["listings"], ", ".join(cs.get("listing_files") or [])) if cs.get("listings") else ""))
    live = ("live scan: not run (no entry is old enough to need it)" if lv.get("skipped") else
            "live scan (%s): %s, %d processes read, %d unreadable" % (
                lv.get("source"), "available" if lv["available"] else "UNAVAILABLE",
                lv["scanned"], lv["unreadable"]))
    agc = meta.get("archive_gc") or {"runs": 0, "disk_bytes": 0, "applied": False, "in_progress_kept": 0}
    out = ["session-scratch-sweep %s  agent=%s  min-age=%gd  at %s UTC" % (
        meta["mode"], "* (%s)" % ",".join(meta["agents"]) if multi else meta["agent"],
        meta["min_age_days"], meta["at"]),
        "scratch: %d root(s), %d top-level entries, %.2f GiB on disk (%.2f GiB apparent)" % (
            meta["sessions"], len(entries), sum(e["disk_bytes"] for e in entries) / GIB,
            sum(e["bytes"] for e in entries) / GIB),
        corpus, live,
        "archive: %s" % ("core/logs/scratch-archive/<agent>/scratch-archive-<run>/ (box-local), cap %.1f GiB per "
                         "agent and run, kept %g days" % (arch["cap_gib"], arch["retain_days"]) if arch["ok"]
                         else "UNAVAILABLE (%s): cited entries are moved aside whole instead" % arch["why"]),
        "graveyard: %d run(s) past their keep time, %.2f GiB%s; %d archive(s) older than %g days, %.2f GiB%s" % (
            gy["runs"], gy["disk_bytes"] / GIB, " deleted" if gy["applied"] else " to delete",
            agc["runs"], arch["retain_days"], agc["disk_bytes"] / GIB, " deleted" if agc["applied"] else " to delete"),
        "", "%-24s %8s %10s %10s" % ("VERDICT", "ENTRIES", "FILES", "DISK_MiB")]
    for v in VERDICT_ORDER:
        if v in t:
            out.append("%-24s %8d %10d %10.0f" % (v, t[v]["entries"], t[v]["files"], t[v]["disk_bytes"] / MIB))
    kinds: dict = {}
    for e in entries:
        k = kinds.setdefault(e["kind"], [0, 0])
        k[0] += 1
        k[1] += e["disk_bytes"]
    out.append("kinds: " + ", ".join("%s %d (%.0f MiB)" % (k, v[0], v[1] / MIB) for k, v in sorted(kinds.items())))
    a = sum(copy_bytes(e) for e in entries if e["verdict"] == "archive-then-delete")   # a tree is moved, not copied
    d = sum(t.get(v, {}).get("disk_bytes", 0) for v in MOVED) - a
    out.append("to move aside now: %.2f GiB outright + %.2f GiB archived first" % (d / GIB, a / GIB))
    for name, b in sorted((meta.get("budget") or {}).items()):
        if b["budget_bytes"] and b["disk_bytes"] > b["budget_bytes"]:
            out.append("budget %s: %.2f GiB against %g; %.2f GiB stays after this run%s" % (
                name, b["disk_bytes"] / GIB, b["budget_bytes"] / GIB, b["after_bytes"] / GIB,
                "" if b["after_bytes"] <= b["budget_bytes"] else
                " — STILL OVER: the rest was touched inside %g d, is held or pinned, or waits for an archive" % (
                    meta.get("pressure_age_days", DEFAULT_PRESSURE_AGE_DAYS))))
    # : what the first armed run will copy from the young rows — the arming review reads
    # this from the report, not from a throwaway script.
    named = [e for e in entries if e["verdict"] == "keep-young" and e.get("cited_by")]
    if named:
        due = sum(copy_bytes(e) for e in named)
        out.append("young entries named by a durable store: %d (%.0f MiB, %.2f GiB) vs cap %.1f GiB/run%s" % (
            len(named), due / MIB, due / GIB, meta["archive"]["cap_gib"],
            "" if due <= meta["archive"]["cap_gib"] * GIB else
            " — OVER CAP: the first armed run copies what fits, the rest wait for the next run"))
        big = [e for e in named if e["files"] > 50000 or e["disk_bytes"] > GIB]
        if big:
            out.append("  young named row(s) over 50,000 files or 1 GiB (renaming avoids neither the copy nor the citations):")
            for e in big:
                out.append("    %-22s %6d files %9.1f MiB  %s" % (e["name"][:22], e["files"], e["disk_bytes"] / MIB,
                                                                  ("git: " + e["git_risk"]) if e.get("git_risk") else "git: clean"))
    if multi:
        out.append("")
        for name in meta["agents"]:
            ea = [e for e in entries if e.get("agent") == name]
            ta = totals(ea)
            out.append("  %-10s %6d entries %9.2f GiB   %s" % (
                name, len(ea), sum(e["disk_bytes"] for e in ea) / GIB,
                ", ".join("%s %d" % (v, ta[v]["entries"]) for v in VERDICT_ORDER if v in ta)))
    rows = [e for e in entries if not verdicts or e["verdict"] in verdicts]
    rows.sort(key=lambda e: -e["disk_bytes"])
    out += ["", "largest %d%s:" % (min(top, len(rows)), " (verdict %s)" % ",".join(verdicts) if verdicts else ""),
            "%-24s %-22s %-13s %6s %8s %9s  %s" % ("ROOT", "NAME", "KIND", "AGE_D", "FILES", "MiB",
                                                    "VERDICT / REASON")]
    for e in rows[:top]:
        root = re.sub(r"([0-9a-f]{8})-[0-9a-f-]{27}", r"\1", e["session"])   # a SID shown by its first 8
        if multi:
            root = "%s:%s" % (e["agent"], root)
        out.append("%-24s %-22s %-13s %6.1f %8d %9.1f  %s / %s" % (
            root[:24], e["name"][:22], e["kind"], e["age_days"], e["files"], e["disk_bytes"] / MIB,
            e["verdict"], e["reason"][:110]))
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="List, archive and reclaim stale session scratch. "
                                 "Dry run unless --apply.")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"), help="agent whose scratch to sweep (default $MIND_AGENT)")
    ap.add_argument("--all-agents", action="store_true",
                    help="every agent dir under the agents root that holds scratch (the scans run once, shared); ignores --agent")
    ap.add_argument("--sid", action="append", default=[], help="only this session's scratch (repeatable)")
    ap.add_argument("--min-age-days", type=float, default=DEFAULT_MIN_AGE_DAYS)
    ap.add_argument("--archive-cap-gib", type=float, default=DEFAULT_ARCHIVE_CAP_GIB,
                    help="most GiB one agent's run copies into the archive; a bigger entry is moved aside whole, one that "
                         "merely does not fit waits for the next run")
    ap.add_argument("--rebuild-age-days", type=float, default=DEFAULT_REBUILD_AGE_DAYS,
                    help="a directory holding a %s file with nothing inside touched for this many days is moved "
                         "aside, wherever it sits inside an entry that stays, and deleted %g days later (0 = never)" % (
                             REBUILD_MARKER, REBUILD_GRAVE_DAYS))
    ap.add_argument("--budget-gib", type=float, default=DEFAULT_BUDGET_GIB,
                    help="one agent's scratch on this box: over it, the largest entries idle --pressure-age-days "
                         "go first until the rest fits (0 = no budget)")
    ap.add_argument("--pressure-age-days", type=float, default=DEFAULT_PRESSURE_AGE_DAYS,
                    help="the budget never takes an entry touched inside this many days")
    ap.add_argument("--apply", action="store_true", help="archive and move aside for real (default: list only)")
    ap.add_argument("--limit-entries", type=int, help="with --apply: at most N entries per run, oldest first")
    ap.add_argument("--time-budget-s", type=float, default=0.0,
                    help="with --apply: start no new entry, and no graveyard deletion, after this many seconds "
                         "(the apply phase always gets MIN_APPLY_S, whatever the scans took); exit 4 (0 = no limit)")
    ap.add_argument("--retire-tomb-days", type=float, default=0.0,
                    help="with --apply: also delete scratch-retire-* graveyard tombs (scratch-archive-retire.py) older than this "
                         "many days; 0 leaves them alone (the shipped state, guard-1301)")
    ap.add_argument("--keep", action="append", default=[], help="never touch this top-level entry name (repeatable)")
    ap.add_argument("--no-git-check", action="store_true", help="skip the uncommitted/unpushed check of git checkouts (they then count as clean)")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--verdict", action="append", default=[], help="list only entries with this verdict (repeatable)")
    ap.add_argument("--manifest", help="write the full per-entry listing here as JSONL")
    ap.add_argument("--format", choices=("human", "json"), default="human")
    return ap


def _agent_names(agents_dir) -> list[str]:
    """Every directory under the agents root. One with no scratch simply contributes no root."""
    try:
        return sorted(p.name for p in Path(agents_dir).iterdir() if _real_dir(p))
    except OSError:
        return []


def main(argv: list[str] | None = None, *, now: float | None = None, clock=time.monotonic) -> int:
    args = build_parser().parse_args(argv)
    if not args.agent and not args.all_agents:
        print("session-scratch-sweep: no --agent, no --all-agents and $MIND_AGENT is unset", file=sys.stderr)
        return 3
    from _paths import (PROJECT_ROOT, WORLD_DIR, agent_dir, agent_sessions_root, agent_state_dir,
                        agents_root)
    now = now if now is not None else time.time()
    deadline = clock() + args.time_budget_s if args.time_budget_s > 0 else None
    retire_days = args.retire_tomb_days if args.retire_tomb_days > 0 else None
    graveyard = Path(PROJECT_ROOT) / "core" / "logs" / "scratch-graveyard"
    archive_root = Path(PROJECT_ROOT) / "core" / "logs" / "scratch-archive"
    cutoff = now - args.min_age_days * 86400
    budget = int(max(0.0, args.budget_gib) * GIB)
    floor = now - args.pressure_age_days * 86400            # the budget never takes an entry touched since this
    rebuild_cutoff = now - args.rebuild_age_days * 86400 if args.rebuild_age_days > 0 else None
    ctxs: list[dict] = []
    for name in (_agent_names(agents_root()) if args.all_agents else [args.agent]):
        adir = agent_dir(name)
        roots = discover(adir, agent_sessions_root(name), agent_state_dir(name), args.sid)
        if args.all_agents and not roots:
            continue
        entries = enumerate_entries(roots)
        for e in entries:
            e["agent"] = name
        ctxs.append({"agent": name, "temp": adir / "temp", "roots": roots, "entries": entries})
    entries_all = [e for c in ctxs for e in c["entries"]]
    old = {e["name"] for e in entries_all if e["newest"] < cutoff}
    young = {e["name"] for e in entries_all if e["newest"] >= cutoff}   # : a young row that a durable
    world = Path(WORLD_DIR) if WORLD_DIR else None                       # store names must carry its cited_by, so
    control = None                                                       # the dry run can show what the first armed
    #                                                                      run will copy: both sets ride ONE scan.
    # Two more things move an entry that is not old, and each needs its scan: an agent over its budget has
    # its entries idle past the pressure window judged as old ones (both scans), and an idle rebuildable
    # copy goes unless a process is inside it (the live scan alone).
    for c in ctxs:
        c["over"] = budget > 0 and sum(e["disk_bytes"] for e in c["entries"]) > budget
    pressed = any(c["over"] and any(cutoff <= e["newest"] < floor for e in c["entries"]) for c in ctxs)
    copies = rebuild_cutoff is not None and any(
        (e["marked"] and e["newest"] < rebuild_cutoff)
        or any(r["marked"] and r["newest"] < rebuild_cutoff for r in e["regen"].values()) for e in entries_all)
    deep: dict = {}                             # {((agent, root), held path under the root): pids}
    if old or pressed:
        control = world_control(world)
        cited, cstats = scan_citations(old | young, corpus_plan(world, agents_root()), control)
        cited_ok = cstats["files"] > 0 and cstats["control_ok"] is True
    else:                                       # nothing is old enough to judge: a citation cannot move a verdict,
        cited, cited_ok = {}, True              # so no corpus read
        cstats = {"files": 0, "bytes": 0, "unreadable": 0, "control": None, "control_ok": None, "skipped": True}
    if old or pressed or copies:
        holders, lstats = live_holders([((c["agent"], label), sc) for c in ctxs for label, sc in c["roots"]])
        deep = lstats.pop("deep", {})
    else:                                       # and no process table read either
        holders = {}
        lstats = {"available": True, "scanned": 0, "unreadable": 0, "skipped": True,
                  "source": "psutil" if os.name == "nt" else "/proc"}
    held: list[str] = []                        # every ref of the primary checkout: a commit it holds is not lost
    if not args.no_git_check and any(e["git_roots"] for e in entries_all if e["newest"] < cutoff or pressed or copies):
        try:
            fr = subprocess.run(["git", "-C", str(PROJECT_ROOT), "for-each-ref", "--format=%(objectname)"],
                                capture_output=True, text=True, timeout=60,
                                env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
            held = fr.stdout.split() if fr.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            pass                                # unreadable: git_risk keeps the remote-tracking check alone
    cap = int(args.archive_cap_gib * GIB)
    by_agent: dict = {}                         # {(root, entry): pids} of each agent
    for (key, entry), pids in holders.items():
        by_agent.setdefault(key[0], {})[(key[1], entry)] = pids
    deep_by: dict = {}
    for (key, rest), pids in deep.items():
        deep_by.setdefault(key[0], {})[(key[1], rest)] = pids
    git_check = None if args.no_git_check else (lambda d: git_risk(d, held=held))
    for c in ctxs:
        probe = nearest_existing(archive_root / c["agent"])     # made on first use: judge the one it is made in
        # What this run may archive is what annotate can judge old: idle past the window and, over the budget,
        # also whatever is idle past the pressure window. The free space asked for covers that, never the cap.
        reach = max(cutoff, floor) if c["over"] else cutoff
        need = min(cap, sum(copy_bytes(e) for e in c["entries"] if e["newest"] < reach))
        c["why"] = dest_check(probe, [sc for _, sc in c["roots"]], need)
        c["holders"] = by_agent.get(c["agent"], {})
        c["deep"] = deep_by.get(c["agent"], {})
        judge = dict(now=now, min_age_days=args.min_age_days, keep=set(args.keep),
                     archive_ok=c["why"] is None, archive_why=c["why"], cited=cited, cited_ok=cited_ok,
                     holders=c["holders"], live_ok=lstats["available"], git_check=git_check,
                     rebuild_age_days=args.rebuild_age_days)
        annotate(c["entries"], **judge)
        c["budget"] = press(c["entries"], now=now, budget=budget, pressure_age_days=args.pressure_age_days,
                            rebuild_age_days=args.rebuild_age_days, deep=c["deep"])
        if c["budget"]["pressed"]:
            annotate([e for e in c["entries"] if e.get("pressure")], **judge)
        spend_cap(c["entries"], cap, args.archive_cap_gib)
        c["entries"] += carve_copies(c["entries"], now=now, rebuild_age_days=args.rebuild_age_days,
                                     deep=c["deep"], git_check=git_check)
        # What this plan leaves on disk, exactly: press() could only estimate it, because the archive cap may
        # make an entry it marked wait, and a copy with unsaved git work is not carved.
        c["budget"]["after_bytes"] = sum(e["disk_bytes"] for e in c["entries"] if e["verdict"] not in MOVED)
    entries_all = [e for c in ctxs for e in c["entries"]]      # with the rows carve_copies added
    gc = gc_graveyard(graveyard, now, GRAVEYARD_DAYS, apply=False, retire_days=retire_days)
    agc = gc_archives(archive_root, now, RETAIN_DAYS, apply=False)
    arch_why = next((c["why"] for c in ctxs if c["why"]), None)
    meta = {"mode": "APPLY" if args.apply else "DRY RUN (nothing changed)",
            "agent": "*" if args.all_agents else args.agent, "agents": [c["agent"] for c in ctxs],
            "min_age_days": args.min_age_days, "rebuild_age_days": args.rebuild_age_days,
            "pressure_age_days": args.pressure_age_days, "budget": {c["agent"]: c["budget"] for c in ctxs},
            "at": utc_stamp(now),
            "sessions": sum(len(c["roots"]) for c in ctxs),
            "corpus": cstats, "live": lstats, "graveyard": gc, "archive_gc": agc,
            "archive": {"ok": arch_why is None, "why": arch_why, "cap_gib": args.archive_cap_gib,
                        "retain_days": RETAIN_DAYS, "home": str(archive_root)}}
    if args.manifest:
        with open(args.manifest, "w", encoding="utf-8") as fh:
            for e in sorted(entries_all, key=lambda x: -x["disk_bytes"]):
                fh.write(json.dumps(e) + "\n")
    doc = {"meta": meta, "totals": totals(entries_all), "apply": None,
           "agents": {c["agent"]: {"roots": len(c["roots"]), "entries": len(c["entries"]),
                                   "disk_bytes": sum(e["disk_bytes"] for e in c["entries"]),
                                   "budget": c["budget"], "totals": totals(c["entries"])} for c in ctxs},
           "entries": sorted(entries_all, key=lambda x: -x["disk_bytes"])[: args.top]}
    as_json = args.format == "json"             # json: ONE document on stdout, printed last
    if not as_json:
        print(render(entries_all, meta, args.top, args.verdict))
    refused = None
    if args.apply and not lstats["available"]:
        refused = "the live-process scan is unavailable here"
    elif args.apply and not cited_ok:
        refused = "the citation scan could not be verified (control token %s)" % (
            "not found" if control else "unavailable")
    if refused or not args.apply:
        if refused:
            doc["refused"] = refused
            print("session-scratch-sweep: REFUSED --apply: " + refused, file=sys.stderr)
        if as_json:
            print(json.dumps(doc))
        return 3 if refused else 0
    out = sys.stderr if as_json else sys.stdout
    if deadline is not None:                    # the scans may have used the whole budget: the apply phase still gets a window
        deadline = max(deadline, clock() + MIN_APPLY_S)
    meta["graveyard"] = gc_graveyard(graveyard, now, GRAVEYARD_DAYS, apply=True, deadline=deadline, clock=clock,
                                     retire_days=retire_days)
    meta["archive_gc"] = gc_archives(archive_root, now, RETAIN_DAYS, apply=True, deadline=deadline, clock=clock)
    movable = RUN_VERDICTS
    run_dirs: list = []
    archive_dirs: list = []
    results_all: list[dict] = []
    deferred = 0
    emptied: list[str] = []
    first_root = next((sc for c in ctxs for _, sc in c["roots"]), None)
    before = device_free(first_root) if first_root else None
    # Smallest backlog first: a big one cannot use up the time budget before a small one is started.
    for c in sorted(ctxs, key=lambda x: sum(e["disk_bytes"] for e in x["entries"] if e["verdict"] in MOVED)):
        mine = {"moved": 0, "archived": 0, "not_moved": 0, "deferred": 0}
        for kind in ("rebuild", "sweep", "hold"):   # the copies first: they are the cheapest bytes to give back
            if not any(e["verdict"] in movable[kind] for e in c["entries"]):
                continue
            st: dict = {}
            run_dir, results, archive_dir = run_apply(
                c["entries"], agent=c["agent"], min_age_days=args.min_age_days, graveyard=graveyard,
                archive_base=archive_root / c["agent"] if c["why"] is None else None, temp_dir=c["temp"],
                limit=args.limit_entries, kind=kind, deadline=deadline, clock=clock, stats=st,
                rebuild_age_days=args.rebuild_age_days)
            run_dirs.append(run_dir)
            if archive_dir:
                archive_dirs.append(archive_dir)
            results_all += results
            deferred += st["deferred"]
            mine["moved"] += sum(1 for r in results if r["outcome"] == "deleted")
            mine["archived"] += sum(1 for r in results if r["outcome"] == "deleted" and r.get("archived_to"))
            mine["not_moved"] += sum(1 for r in results if r["outcome"] != "deleted")
            mine["deferred"] += st["deferred"]
        emptied += ["%s:%s" % (c["agent"], lab) for lab in remove_empty_roots(c["roots"], c["holders"], cutoff)]
        doc["agents"][c["agent"]]["apply"] = mine
    if not run_dirs:
        print("\nnothing to apply: no entry is movable under this policy", file=out)
    after = device_free(first_root) if first_root else None
    done = [r for r in results_all if r["outcome"] == "deleted"]
    doc["apply"] = {"run_dir": str(run_dirs[0]) if run_dirs else None, "run_dirs": [str(p) for p in run_dirs],
                    "archive_dir": str(archive_dirs[0]) if archive_dirs else None,
                    "archive_dirs": [str(p) for p in archive_dirs],
                    "planned": len(results_all) + deferred, "moved": len(done),
                    "archived": sum(1 for r in done if r.get("archived_to")),
                    "moved_files": sum(r["files"] for r in done),
                    "moved_disk_bytes": sum(r["disk_bytes"] for r in done),
                    "unlogged": sum(1 for r in done if not r.get("logged")),
                    "deferred": deferred, "empty_roots_removed": emptied,
                    "not_moved": [{"item": "%s/%s" % (r["session"], r["name"]), "outcome": r["outcome"]}
                                  for r in results_all if r["outcome"] != "deleted"]}
    if run_dirs:
        print("\napplied: %d of %d planned entries moved to the graveyard (%d files, %.2f GiB on disk, %d archived "
              "first); receipt %s" % (len(done), doc["apply"]["planned"], doc["apply"]["moved_files"],
                                      doc["apply"]["moved_disk_bytes"] / GIB, doc["apply"]["archived"],
                                      ", ".join(str(p) for p in run_dirs[:3]) + (
                                          " (+%d more)" % (len(run_dirs) - 3) if len(run_dirs) > 3 else "")),
              file=out)
        for r in results_all:
            if r["outcome"] != "deleted":
                print("  not moved: %s/%s: %s" % (r["session"], r["name"], r["outcome"]), file=out)
        if deferred:
            print("  deferred: %d entr%s past the %g s time budget; the next run judges them afresh" % (
                deferred, "y" if deferred == 1 else "ies", args.time_budget_s), file=out)
        if before and after:
            print("device free GiB: before %.1f, after %.1f (the graveyard is on the same device until it "
                  "is deleted)" % (before.free / GIB, after.free / GIB), file=out)
    if emptied:
        print("removed %d empty scratch root(s)" % len(emptied), file=out)
    gy, agc = meta["graveyard"], meta["archive_gc"]
    print("graveyard: %d run(s) past their keep time deleted (%.2f GiB, %d error(s)); %d interrupted run(s) left "
          "alone; archives: %d older than %g days deleted (%.2f GiB, %d error(s))" % (
              gy["runs"], gy["disk_bytes"] / GIB, gy["errors"], gy["in_progress_kept"], agc["runs"],
              RETAIN_DAYS, agc["disk_bytes"] / GIB, agc["errors"]), file=out)
    if as_json:
        print(json.dumps(doc))
    return 0 if len(done) == len(results_all) and not deferred else 4


if __name__ == "__main__":
    sys.exit(main())
