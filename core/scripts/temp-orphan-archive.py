#!/usr/bin/env python3
"""temp-orphan-archive.py - move week-old pending temp items into a box-local
archive on boxes that do NOT run that agent's main session (g-353-13724).

The owner approved this on 2026-12-13: the temp review runs only where an
agent's MAIN session runs; a box with no runner claim never uploads temp/
(owncloud_sync sweep owned-prune), so nobody else sees those files and the
local copy is the only one. Measured 2026-12-13 on one such desktop: items
awaiting review, bravo 47, zeta 23, foxtrot 20, echo 11. This lane archives
those items - it DELETES NOTHING. Every file is copied to a box-local archive
folder, read back and verified (sha256, count, bytes), and only then is the
original removed from temp/ (move, never a hard delete: archive-before-delete).

WHEN IT ACTS on agent X (all four must hold, evaluated in this order):
  1. the claim read SUCCEEDED with provenance 'live-claims'
     (owncloud_sync._owned_claims). TRAP: 'transient-error' and
     'unknown-machine' return an EMPTY owned set, so reading empty as "not
     mine" would move the main box's own files - this lane never acts on any
     other provenance;
  2. this machine holds NO claim for X (X not in the owned set);
  3. ANOTHER machine holds a fresh RUNNING claim for X (a claim row, machine
     != this machine's id, agent_state == RUNNING, heartbeat within the
     ownership-stale window);
  4. the storage backend is NOT the local backend (local => single machine,
     nothing is orphaned; never acts).
Agent running nowhere: no row, or no fresh RUNNING row elsewhere => nothing
moves. The archive folder has NO EXPIRY (owner directive): nothing in this
repo prunes it.

WHAT MOVES: top-level temp/ items the review lists as pending (the same
temp_decisions.build_pending gate: a decision in force - keep, a pending
discard, decided-not-executed - keeps the item; fresh items never move),
untouched for >= --min-age-days (newest mtime or ctime; a folder by its
newest entry), and not held by a running process. STAY PUT on top of that:
cited items, git-tracked files, dotfiles, drained/ and scratch/ (managed
dirs), receipted folders, folders holding git work (lane R's git hold: a
changed or untracked file, a stash or a commit on no remote-tracking branch,
in any checkout in the folder's first levels), anything with a decision in
force, anything held by a live process, anything younger than the age gate.
When the review cannot read the cited set or the git-tracked set, nothing
moves: an item could not be shown uncited or untracked.

WHERE: core/logs/temp-archive/<agent>/temp-archive-<stamp>/ - box-local,
outside every synced tree (core/logs/ is not a sync root), so it is never
synced, reviewed or purged. One folder per agent per run. RECEIPT.md is
written FIRST (the temp purge never deletes a folder that carries a
RECEIPT), then each item: copy -> verify every file by sha256 -> write its
SHA256SUMS lines -> remove the original. Never overwrites: an existing archive path refuses the item and the
original stays. Each move is recorded in the agent's
temp/.temp-decisions.jsonl (lane "orphan-archive", event "deleted" so the
item's pending decision does not apply to a file that is no longer there;
the why names the archive path).

Off-switch: temp_orphan_archive_interval_hours <= 0 disables the lane.
Lock: core/logs/temp-archive.lock, one run of the machine at a time.
Time bound: --time-budget-s N stops STARTING a new item after N seconds;
the run records what was deferred and the next run judges it afresh.
--dry-run (the DEFAULT) lists and changes nothing; --apply is the only flag
that moves anything. --agent narrows to one agent dir (default $MIND_AGENT).

  temp-orphan-archive.py                          DRY RUN, one agent
  temp-orphan-archive.py --all-agents             DRY RUN, every agent dir
  temp-orphan-archive.py --all-agents --apply     archive the orphans for real
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import socket
import stat
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import temp_decisions  # the review's own gate: pending list, fingerprints, stay-put classes


def _load_stale_archive():
    """temp-stale-archive.py (lane R), for its git hold: one reading of git work for both lanes."""
    spec = importlib.util.spec_from_file_location("temp_orphan_archive_lane_r",
                                                  SCRIPT_DIR / "temp-stale-archive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TSA = _load_stale_archive()

DEFAULT_MIN_AGE_DAYS = 7.0
DEFAULT_ARCHIVE_CAP_GIB = 2.0    # per agent and run: bounds the copy, which holds bytes twice
MIN_APPLY_S = 60.0              # a slow claim read still leaves the apply phase this long
COPY_CHUNK = 4 * 1024 * 1024
GIB = 1024 ** 3
MIB = 1024 ** 2
GOAL_ID = "g-353-13724"
LANE = "orphan-archive"
TS_FMT = "%Y-%m-%dT%H:%M:%S"


def utc_stamp(t: float | None = None) -> str:
    return time.strftime(TS_FMT, time.gmtime(t if t is not None else time.time()))


def _real_dir(p) -> bool:
    try:
        return p.is_dir() and not p.is_symlink()
    except OSError:
        return False


def _agent_names(agents_dir) -> list[str]:
    try:
        return sorted(p.name for p in Path(agents_dir).iterdir()
                      if _real_dir(p) and not p.name.startswith("_"))
    except OSError:
        return []


# -- the claim guard (the load-bearing part;  outcome 2) ----------

def claim_verdict(agent: str, *, owned: set | None, provenance: str,
                  remote_holder: bool, backend_kind: str) -> tuple[bool, str]:
    """(may_act, why) for one agent. PURE: every input is injected, so the
    trap cases are unit-testable without a backend. The four conditions and
    their order ARE the contract (docstring 'WHEN IT ACTS')."""
    if backend_kind != "own-cloud":
        return False, "local backend: single machine, nothing is orphaned"
    if provenance != "live-claims":
        # 'transient-error' and 'unknown-machine' return an EMPTY owned set;
        # acting on it would move the main box's own files.
        return False, "claim read not proven (provenance=%s): never acts" % provenance
    if owned is None:
        return False, "owned set is None (local-backend projection): never acts"
    if agent in owned:
        return False, "this machine holds the claim for %s: it IS the main box" % agent
    if not remote_holder:
        return False, "no fresh RUNNING claim for %s on any other machine: running nowhere" % agent
    return True, ("claim read proven; this machine holds no claim for %s; "
                  "another machine holds a fresh RUNNING claim" % agent)


def remote_running_holder(agent: str, me: str | None, stale_seconds: int) -> tuple[bool, str]:
    """(bool, why): does ANOTHER machine hold a fresh RUNNING claim for agent?
    Reads the live claim table through the backend. Any failure => False
    (fail closed: no remote holder proven => nothing moves)."""
    try:
        from storage_backend import get_backend
        be = get_backend()
        claims = be.list_runner_claims()
    except Exception as exc:  # noqa: BLE001 - any read failure is 'no holder proven'
        return False, "claim table unreadable (%s: %s)" % (type(exc).__name__, str(exc)[:120])
    now = time.time()
    for c in claims:
        if getattr(c, "agent", None) != agent:
            continue
        mid = getattr(c, "machine_id", None)
        if not mid or mid == me:
            continue          # this machine's own row (or an unattributable one) is not 'another machine'
        if getattr(c, "agent_state", None) != "RUNNING":
            continue
        hb = getattr(c, "heartbeat_at", 0) or 0
        if now - hb < stale_seconds:
            return True, "machine %s holds a fresh RUNNING claim (heartbeat %ds ago)" % (
                mid, int(now - hb))
    return False, "no fresh RUNNING claim for %s on any other machine" % agent


def _owned_for_box():
    """(owned, provenance, backend_kind) for THIS box, via the one ownership
    implementation (owncloud_sync._owned_claims). OwnCloudPermissionError
    propagates: a persistent IAM gap must fail loud, not read as 'orphan'."""
    from owncloud_sync import _owned_claims
    owned, provenance, _hs = _owned_claims()
    kind = os.environ.get("STORAGE_BACKEND", "").strip().lower() or "local"
    return owned, provenance, kind


# -- freshness / hold detection ----------------------------------------------

def newest_mtime(path: str) -> float:
    """Newest mtime at any depth (a folder by its newest entry): the 'untouched
    for 7 days' reading. mtime only, matching temp_decisions.newest_mtime — the
    review's own freshness gate — so both gates see the same population. ctime is
    deliberately EXCLUDED: it cannot be back-dated (a copy or a fresh write gives
    it now), so including it makes every new file look 0 days old and the age
    gate never fires. A copy that kept old mtimes is exactly what this gate wants
    to see as old."""
    st = os.lstat(path)
    newest = st.st_mtime
    if stat.S_ISDIR(st.st_mode):
        for root, dirs, files in os.walk(path, followlinks=False):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for name in dirs + files:
                try:
                    s = os.lstat(os.path.join(root, name))
                    newest = max(newest, s.st_mtime)
                except OSError:
                    continue
    return newest


def held_by_process(name: str, temp_dir: Path) -> list[int]:
    """Pids whose cwd, open fd or argv path is inside temp_dir/name (Linux
    /proc only; empty elsewhere - on Windows the archive copy's rename refusal
    is the hold check, as in lane S)."""
    if os.name == "nt":
        return []
    target = os.path.realpath(str(temp_dir / name))
    out: list[int] = []
    me = os.getpid()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        if int(pid) == me:
            continue
        base = "/proc/" + pid
        targets: list[str] = []
        try:
            targets.append(os.readlink(base + "/cwd"))
            for fd in os.listdir(base + "/fd"):
                try:
                    targets.append(os.readlink(base + "/fd/" + fd))
                except OSError:
                    pass
            with open(base + "/cmdline", "rb") as fh:
                targets += [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            continue
        for t in targets:
            rt = os.path.realpath(t)
            if rt == target or rt.startswith(target.rstrip(os.sep) + os.sep):
                out.append(int(pid))
                break
    return out


# -- candidate selection -------------------------------------------------------

def select_candidates(agent_dir: Path, *, now: float, min_age_days: float,
                      live_holds: dict | None = None, held=()) -> tuple[list[dict], dict]:
    """The items this lane would move, oldest first. Built on the review's OWN
    pending gate (temp_decisions.build_pending) so every stay-put class the
    review enforces is enforced here by construction; then the lane's extra
    guards: age >= min_age_days, not held by a process, no git work in a folder
    (lane R's git_hold; `held` is its primary_refs())."""
    temp_dir = agent_dir / "temp"
    if not _real_dir(temp_dir):
        return [], {"skipped": "no temp/ dir"}
    cutoff = now - min_age_days * 86400
    try:
        items, summary = temp_decisions.build_pending(str(temp_dir), detail=True,
                                                      include_fresh=False)
    except Exception as exc:  # noqa: BLE001 - a broken review gate must not move anything
        return [], {"skipped": "pending scan failed (%s: %s)" % (type(exc).__name__, str(exc)[:120])}
    if summary.get("cited_lookup") != "ok":         # a cited item would read as uncited
        return [], dict(summary, skipped="the cited set could not be read: no item can be shown uncited")
    if summary.get("tracked_lookup") != "ok":       # a git-tracked file would read as pending
        return [], dict(summary, skipped="the git-tracked set could not be read: no file can be shown untracked")
    live_holds = live_holds or {}
    out: list[dict] = []
    for it in items:
        name, kind = it["name"], it["kind"]
        path = str(temp_dir / name)
        if it.get("cited"):
            continue                                   # cited: a durable record names it
        if kind == "dir":
            g = it.get("git") or {}
            if g.get("unpushed") or g.get("dirty") or g.get("unreadable"):
                continue                               # unpushed or dirty git work (or unprovable)
            try:
                w = TSA.SW.walk_entry(path)
            except OSError:
                continue                               # unreadable: its git work cannot be ruled out
            if w["unreadable"] or (w["git_roots"] and TSA.git_hold(path, w["git_roots"], held)):
                continue                               # git work anywhere inside (or unprovable)
        newest = newest_mtime(path)
        if newest > cutoff:
            continue                                   # younger than the age gate
        holds = held_by_process(name, temp_dir) or live_holds.get(name, [])
        if holds:
            continue                                   # held by a running process
        try:
            st = os.lstat(path)
        except OSError:
            continue
        out.append({"name": name, "kind": kind, "path": path,
                    "bytes": st.st_size if stat.S_ISREG(st.st_mode) else 0,
                    "age_days": round((now - newest) / 86400, 1),
                    "why_pending": it.get("why_pending", "undecided")})
    out.sort(key=lambda c: c["age_days"], reverse=True)
    return out, summary


def _tree_bytes(path: str) -> int:
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for f in files:
            try:
                s = os.lstat(os.path.join(root, f))
                if stat.S_ISREG(s.st_mode):
                    total += s.st_size
            except OSError:
                continue
    return total


# -- copy / verify / remove ---------------------------------------------------

def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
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
    return h.hexdigest(), n


def copy_item(src: str, dst: str) -> dict:
    """Copy one item (file or tree) to dst. Returns the record map
    {'files': {rel: (sha256, bytes)}, 'links': {rel: target}, 'dirs': n,
    'skipped': n}. Symlinks stay symlinks; special files are skipped."""
    out: dict = {"files": {}, "links": {}, "dirs": 0, "skipped": 0}
    st = os.lstat(src)
    if stat.S_ISLNK(st.st_mode):
        os.symlink(os.readlink(src), dst)
        out["links"][""] = os.readlink(src)
        return out
    if not stat.S_ISDIR(st.st_mode):
        if not stat.S_ISREG(st.st_mode):
            out["skipped"] += 1
            return out
        h, n = copy_hash(src, dst)
        out["files"][""] = (h, n)
        try:
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
            os.chmod(dst, stat.S_IMODE(st.st_mode))
        except OSError:
            pass
        return out
    os.makedirs(dst)
    out["dirs"] = 1
    for root, dirs, files in os.walk(src, followlinks=False):
        rel = os.path.relpath(root, src)
        base = dst if rel == "." else os.path.join(dst, rel)
        for d in list(dirs):
            sp = os.path.join(root, d)
            if os.path.islink(sp):
                dirs.remove(d)
                os.symlink(os.readlink(sp), os.path.join(base, d))
                out["links"][os.path.normpath(os.path.join(rel, d))] = os.readlink(sp)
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
    return out


def verify_item(dst: str, rec: dict) -> dict:
    """Independent read-back: every file's sha256 + bytes, every symlink, the
    file/link/dir counts. {ok, files, bytes, links, dirs, bad[], bad_count}"""
    bad: list[str] = []
    n_files = n_bytes = n_links = 0
    if "" in rec["files"] or "" in rec["links"]:
        items = [("", dst)]
        n_dirs = 0
    else:
        items = []
        n_dirs = 1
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
            if rec["links"].get(relp) != os.readlink(p):
                bad.append("link:" + relp)
        elif os.path.isfile(p):
            try:
                sha = sha_file(p)
                size = os.path.getsize(p)
            except OSError:
                bad.append("unreadable:" + relp)
                continue
            n_files += 1
            n_bytes += size
            exp = rec["files"].get(relp)
            if exp is None or exp[0] != sha or exp[1] != size:
                bad.append("mismatch:" + relp)
    exp_bytes = sum(v[1] for v in rec["files"].values())
    ok = (not bad and n_files == len(rec["files"]) and n_bytes == exp_bytes
          and n_links == len(rec["links"]) and n_dirs == rec["dirs"])
    return {"ok": ok, "files": n_files, "bytes": n_bytes, "links": n_links,
            "dirs": n_dirs, "bad": bad[:5], "bad_count": len(bad)}


def remove_original(path: str, copied: dict | None = None) -> list[str]:
    """Remove the copied item from temp/ (the move's second half). A symlink
    unlinks; a tree deletes files then dirs, deepest first. Returns errors.

    `copied` is copy_item's record. When given, a tree loses only the files
    and links that record names: one written after the copy has no archive
    copy, so it stays, and the folders holding it are not removed (an error
    names it)."""
    errors: list[str] = []
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except OSError as exc:
            errors.append(str(exc))
        return errors
    names = None if copied is None else set(copied["files"]) | set(copied["links"])
    for root, dirs, files in os.walk(path, topdown=False):
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for f in files + links:
            relp = os.path.normpath(os.path.relpath(os.path.join(root, f), path))
            if names is not None and relp not in names:
                errors.append("not in the archive copy, left in temp/: %s" % relp)
                continue
            try:
                os.unlink(os.path.join(root, f))
            except OSError as exc:
                errors.append(str(exc))
        for d in dirs:
            if d in links:
                continue
            try:
                os.rmdir(os.path.join(root, d))
            except OSError as exc:
                errors.append(str(exc))
    try:
        os.rmdir(path)
    except OSError as exc:
        errors.append(str(exc))
    return errors


def _remove_partial_copy(dst: str) -> None:
    """Delete this run's own half-made archive copy of an item whose copy failed. Best effort."""
    try:
        if os.path.islink(dst) or not os.path.isdir(dst):
            os.unlink(dst)
        else:
            import shutil
            shutil.rmtree(dst)
    except OSError:
        pass


# -- the run -------------------------------------------------------------------

def write_text(path: Path, lines: list[str]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)


def _receipt_header(agent: str, now: float, status: str) -> list[str]:
    return [
        "# RECEIPT: temp orphan archive", "",
        "status: %s" % status,
        "when: %s (UTC) by agent %s, goal %s" % (
            utc_stamp(now), os.environ.get("MIND_AGENT", "?"), GOAL_ID),
        "what: week-old pending temp/ items of agent %s, copied from a box that "
        "does NOT run its main session (claim proven elsewhere). Every file was "
        "verified by sha256 before the original was removed. NOTHING DELETED: the "
        "archive has no expiry." % agent, "",
    ]


def _fit(c: dict, adir: Path, spent: int, cap: int, cap_gib: float) -> tuple[int, str | None]:
    """(bytes, None) when the item fits this run's cap and its archive path is
    free, else (bytes, why it is left). The same checks for a dry run and --apply."""
    try:
        size = c["bytes"] if c["kind"] == "file" else _tree_bytes(c["path"])
    except OSError:
        return 0, "left: unreadable"
    if spent + size > cap:
        return size, "left: does not fit this run's archive cap (%.1f GiB)" % cap_gib
    if os.path.lexists(str(adir / c["name"])):
        return size, "left: archive path already exists (never overwrite)"
    return size, None


def _plan(rec: dict, candidates: list[dict], adir: Path, *, cap_gib: float,
          deadline: float | None, clock) -> dict:
    """A dry run: what --apply would move, and nothing written: no archive
    folder, no receipt, no copy."""
    results: list[dict] = []
    cap = int(cap_gib * GIB)
    spent = 0
    deferred = 0
    for i, c in enumerate(candidates):
        if deadline is not None and clock() > deadline:
            deferred = len(candidates) - i
            break
        row = dict(c)
        size, left = _fit(c, adir, spent, cap, cap_gib)
        if left:
            row["outcome"] = left
        else:
            spent += size
            row["outcome"] = "would-move"
            row["would_archive_to"] = str(adir / c["name"])
        results.append(row)
    rec["moved"] = [r for r in results if r["outcome"] == "would-move"]
    rec["left"] = [r for r in results if r["outcome"] != "would-move"]
    rec["deferred"] = deferred
    rec["would_archive_dir"] = str(adir)
    return rec


def run_agent(agent: str, agent_dir: Path, *, apply: bool, min_age_days: float,
              cap_gib: float, now: float, deadline: float | None,
              clock, archive_root: Path, held=(), beat=None) -> dict:
    """One agent's lane run. Never raises. Returns the per-agent record. A dry
    run (apply=False) lists and writes nothing. `held`: TSA.primary_refs().
    `beat`: called before each item is copied, to keep the run lock fresh."""
    rec: dict = {"agent": agent, "acted": False, "moved": [], "left": [], "error": None}
    # The claim guard FIRST: a wrong verdict here would move the main box's files.
    try:
        owned, provenance, kind = _owned_for_box()
    except Exception as exc:  # noqa: BLE001 - a failed claim read is 'no verdict', never 'orphan'
        rec["error"] = "claim read failed (%s: %s)" % (type(exc).__name__, str(exc)[:160])
        return rec
    me = None
    stale = 3900
    try:
        from storage_backend import get_backend
        be = get_backend()
        me = getattr(be, "machine_id", None)
        stale = int(getattr(be, "runner_stale_seconds", 3900) or 3900)
    except Exception:  # noqa: BLE001
        pass
    # One authoritative verdict: probe the remote holder FIRST, then hand its
    # real value to claim_verdict. A two-step verdict that short-circuits on
    # remote_holder=False would never reach remote_running_holder, so the
    # "another machine holds it" condition could never be satisfied.
    # remote_running_holder is fail-closed and resolved through module globals
    # (a test may inject it); a direct `from storage_backend import` would not.
    remote, remote_why = remote_running_holder(agent, me, stale)
    may_act, why = claim_verdict(agent, owned=owned, provenance=provenance,
                                 remote_holder=remote, backend_kind=kind)
    rec["claim"] = {"provenance": provenance, "backend": kind, "may_act": may_act,
                    "why": why, "remote_holder": remote, "remote_why": remote_why}
    if not may_act:
        return rec
    rec["acted"] = True
    candidates, summary = select_candidates(agent_dir, now=now, min_age_days=min_age_days,
                                            held=held)
    rec["pending_summary"] = {k: summary.get(k) for k in ("pending", "fresh", "kept", "skipped")}
    if not candidates:
        return rec
    # Archive folder: box-local, outside every synced tree. RECEIPT.md FIRST.
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now))
    adir = archive_root / agent / ("temp-archive-" + stamp)
    if not apply:
        return _plan(rec, candidates, adir, cap_gib=cap_gib, deadline=deadline, clock=clock)
    os.makedirs(adir, exist_ok=True)
    write_text(adir / "RECEIPT.md",
               _receipt_header(agent, now, "IN-PROGRESS")
               + ["moved: see results.jsonl", "",
                  "KEEP: this folder is never synced, reviewed or purged, and never expires.",
                  "RESTORE: copy <item> back into agents/%s/temp/ and check SHA256SUMS." % agent, ""])
    sums_path = adir / "SHA256SUMS"
    results: list[dict] = []
    cap = int(cap_gib * GIB)
    spent = 0
    deferred = 0
    with open(adir / "results.jsonl", "w", encoding="utf-8") as rf, \
            open(sums_path, "w", encoding="utf-8", newline="\n") as sums:
        def record(row: dict) -> None:
            # Every item gets its row, moved or left: the receipt points here for both.
            results.append(row)
            rf.write(json.dumps(row, ensure_ascii=True) + "\n")
            rf.flush()

        for i, c in enumerate(candidates):
            if deadline is not None and clock() > deadline:
                deferred = len(candidates) - i
                break
            if beat is not None:
                beat()
            row = dict(c)
            size, left = _fit(c, adir, spent, cap, cap_gib)
            if left:
                row["outcome"] = left
                record(row)
                continue
            dst = adir / c["name"]
            existed = os.path.lexists(dst)
            try:
                rec_copy = copy_item(c["path"], str(dst))
            except Exception as exc:  # noqa: BLE001
                row["outcome"] = "left: copy failed (%s)" % str(exc)[:120]
                # The original never left temp/, so a half-made copy is only clutter that
                # would come back on every run while the item stays pending.
                if not existed:
                    _remove_partial_copy(str(dst))
                record(row)
                continue
            ver = verify_item(str(dst), rec_copy)
            if not ver["ok"]:
                try:
                    os.replace(str(dst), str(dst) + ".FAILED")
                except OSError:
                    pass
                row["outcome"] = "left: archive verify failed (%d bad)" % ver["bad_count"]
                row["verify"] = ver
                record(row)
                continue
            # The copy is whole, so its sums go down before anything leaves temp/: a removal
            # that stops part-way leaves files that exist only in the archive.
            spent += size
            for relp, (sha, _) in sorted(rec_copy["files"].items()):
                rel = "/".join([c["name"]] + ([relp] if relp else []))
                sums.write("%s  %s\n" % (sha, rel))
            sums.flush()
            os.fsync(sums.fileno())
            row["archived_to"] = str(dst)
            row["verified"] = {"files": ver["files"], "bytes": ver["bytes"]}
            errs = remove_original(c["path"], rec_copy)
            if errs:
                row["outcome"] = ("left: original removal failed (%s); archive copy kept, "
                                  "what was not removed stays in temp/" % errs[0][:120])
                record(row)
                continue
            row["outcome"] = "moved"
            record(row)
    sums.close()
    moved = [r for r in results if r["outcome"] == "moved"]
    rec["moved"] = moved
    rec["left"] = [r for r in results if r["outcome"] != "moved"]
    rec["deferred"] = deferred
    rec["archive_dir"] = str(adir)
    _log_moves(agent, agent_dir, moved, adir)
    write_text(adir / "RECEIPT.md",
               _receipt_header(agent, now, "PARTIAL" if deferred else "COMPLETE")
               + ["moved: %d items, %d files, %.2f MiB" % (
                     len(moved),
                     sum(r.get("verified", {}).get("files", 0) for r in moved),
                     sum(r["bytes"] for r in moved) / MIB),
                  "left: %d (see results.jsonl)" % len(rec["left"]),
                  "files: results.jsonl (per item), SHA256SUMS (verify: cd this dir "
                  "&& sha256sum -c SHA256SUMS)", "",
                  "KEEP: this folder is never synced, reviewed or purged, and never expires.",
                  "RESTORE: copy <item> back into agents/%s/temp/ and check SHA256SUMS." % agent, ""])
    return rec


def _log_moves(agent: str, agent_dir: Path, moved: list[dict], adir: Path) -> None:
    """Record each move in the agent's temp/.temp-decisions.jsonl (lane
    orphan-archive). Event 'deleted' so the pending decision does not apply to
    a file that left temp/; the why names the archive path."""
    temp_dir = agent_dir / "temp"
    rows = []
    now = utc_stamp()
    host = socket.gethostname()
    for r in moved:
        rows.append({
            "ts": now, "item": r["name"], "kind": r["kind"],
            "event": "deleted", "lane": LANE,
            "why": ("orphan-archived: week-old pending item on a box with no claim "
                    "for %s while another machine runs it; copied to %s and "
                    "verified (sha256); original removed; archive has no expiry"
                    % (agent, r.get("archived_to", "?"))),
            "bytes": r.get("bytes"), "files": r.get("verified", {}).get("files"),
            "by": "temp-orphan-archive", "host": host,
        })
    if rows:
        try:
            temp_decisions.append_rows(str(temp_dir), rows)
        except Exception:  # noqa: BLE001 - the move stands; the receipt still records it
            pass


# -- CLI ----------------------------------------------------------------------

def take_lock(lock: Path, ttl_s: float) -> dict | None:
    """Create `lock` atomically. None: this run holds it. Else another run of
    this box is still at work and its age comes back. A lock older than ttl_s
    belongs to a killed run and is replaced. Mirrors housekeeping-tick's lane S
    lock. Raises OSError when no lock can be made at all."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue                    # it went between the two calls: take it
            if age < ttl_s:
                return {"held_for_s": int(age)}
            try:
                lock.unlink()               # a killed run's lock: replace it
            except OSError:
                return {"held_for_s": int(age), "stale_lock_removable": False}
            continue
        try:
            os.write(fd, ("%d %s\n" % (os.getpid(), utc_stamp())).encode())
        except OSError:
            pass                            # the file's existence is the lock
        finally:
            os.close(fd)
        return None
    return {"held_for_s": None}


def lock_token(lock: Path) -> str | None:
    """What this run wrote into the lock it took, or None when it cannot be read."""
    try:
        return lock.read_text(encoding="utf-8")
    except OSError:
        return None


def refresh_lock(lock: Path, token: str | None) -> None:
    """Touch the lock while it is still this run's, so a long run never reads as a killed one.
    Best effort: a lock that cannot be read or touched is left as it is."""
    if token is not None and lock_token(lock) == token:
        try:
            os.utime(lock)
        except OSError:
            pass


def release_lock(lock: Path, token: str | None) -> None:
    """Remove the lock only while it is still this run's: another run that took it as stale
    holds it now, and unlinking it would leave that run unguarded."""
    if token is not None and lock_token(lock) == token:
        try:
            lock.unlink()
        except OSError:
            pass


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Move week-old pending temp items into a box-local archive on "
                    "boxes with no claim for that agent. Dry run unless --apply. "
                    "Deletes nothing.")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"),
                    help="agent whose temp/ to archive (default $MIND_AGENT)")
    ap.add_argument("--all-agents", action="store_true",
                    help="every agent dir under the agents root")
    ap.add_argument("--min-age-days", type=float, default=DEFAULT_MIN_AGE_DAYS)
    ap.add_argument("--archive-cap-gib", type=float, default=DEFAULT_ARCHIVE_CAP_GIB,
                    help="most GiB one agent's run copies into the archive")
    ap.add_argument("--apply", action="store_true",
                    help="copy, verify and remove for real (default: list only)")
    ap.add_argument("--time-budget-s", type=float, default=0.0,
                    help="start no new item after this many seconds (the apply phase "
                         "always gets MIN_APPLY_S); exit 4 (0 = no limit)")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--format", choices=("human", "json"), default="human")
    return ap


def main(argv: list[str] | None = None, *, now: float | None = None,
         clock=time.monotonic) -> int:
    args = build_parser().parse_args(argv)
    if not args.agent and not args.all_agents:
        print("temp-orphan-archive: no --agent, no --all-agents and $MIND_AGENT is unset",
              file=sys.stderr)
        return 3
    from _paths import PROJECT_ROOT, agent_dir, agents_root
    now = now if now is not None else time.time()
    deadline = clock() + args.time_budget_s if args.time_budget_s > 0 else None
    archive_root = Path(PROJECT_ROOT) / "core" / "logs" / "temp-archive"
    names = _agent_names(agents_root()) if args.all_agents else [args.agent]
    doc: dict = {"mode": "APPLY" if args.apply else "DRY RUN (nothing changed)",
                 "agents": {}, "at": utc_stamp(now), "min_age_days": args.min_age_days}
    total_moved = total_left = deferred_total = 0
    as_json = args.format == "json"
    # One run of this box at a time when applying (a dry run changes nothing, so
    # it needs no lock). A lock older than the time budget belongs to a killed run.
    lock = archive_root.parent / "temp-archive.lock"
    held = TSA.primary_refs(PROJECT_ROOT)   # lane R's git hold: a commit the project holds is not lost
    token = None
    if args.apply:
        try:
            holder = take_lock(lock, args.time_budget_s or MIN_APPLY_S)
        except OSError as exc:
            doc["error"] = "lock-error: %s" % str(exc)[:160]
            if as_json:
                print(json.dumps(doc))
            print("temp-orphan-archive: REFUSED --apply: lock error: %s" % exc, file=sys.stderr)
            return 3
        if holder is not None:
            doc["error"] = "lock-held: %s" % holder
            if as_json:
                print(json.dumps(doc))
            print("temp-orphan-archive: REFUSED --apply: another run holds the lock (%s)"
                  % holder, file=sys.stderr)
            return 3
        token = lock_token(lock)
    try:
        for name in names:
            adir = agent_dir(name)
            if not _real_dir(adir):
                doc["agents"][name] = {"error": "no agent dir"}
                continue
            rec = run_agent(name, adir, apply=args.apply, min_age_days=args.min_age_days,
                            cap_gib=args.archive_cap_gib, now=now, deadline=deadline,
                            clock=clock, archive_root=archive_root, held=held,
                            beat=(lambda: refresh_lock(lock, token)) if args.apply else None)
            doc["agents"][name] = rec
            total_moved += len(rec.get("moved", []))
            total_left += len(rec.get("left", []))
            deferred_total += rec.get("deferred", 0)
    finally:
        if args.apply:
            release_lock(lock, token)
    doc["summary"] = {"moved": total_moved, "left": total_left, "deferred": deferred_total}
    if deadline is not None and args.apply:
        deadline = max(deadline, clock() + MIN_APPLY_S)
    if not as_json:
        print("temp-orphan-archive %s  agents=%d  min-age=%gd  at %s UTC" % (
            doc["mode"], len(doc["agents"]), args.min_age_days, doc["at"]))
        for name, rec in doc["agents"].items():
            claim = rec.get("claim") or {}
            print("\n  agent %s: %s" % (name, claim.get("why") or rec.get("error") or "no verdict"))
            for r in rec.get("moved", [])[: args.top]:
                print("    %-28s %-5s %6.1fd  %s" % (
                    r["name"][:28], r["kind"], r["age_days"], r["outcome"]))
            for r in rec.get("left", [])[: args.top]:
                print("    %-28s %-5s %6.1fd  %s" % (
                    r["name"][:28], r["kind"], r["age_days"], r["outcome"]))
        print("\nsummary: %d would-move/moved, %d left, %d deferred" % (
            total_moved, total_left, deferred_total))
    if as_json:
        print(json.dumps(doc))
    return 4 if deferred_total else 0


if __name__ == "__main__":
    sys.exit(main())