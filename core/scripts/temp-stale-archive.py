#!/usr/bin/env python3
"""temp-stale-archive.py - move stale, unreviewed temp items of agents whose main session runs on
ANOTHER machine into a box-local archive (g-353-13724; owner approval 2026-12-13).

WHY. The temp review (/drain-temp) runs only where an agent's main session runs: the precheck that
files it is a reducer phase, and a worker Body may not run it (worker_execute.py). Machines that run
no agent's main session still collect temp items (worker Bodies, assistant seats), and nothing there
reviews them. A machine without the agent's runner claim never uploads that temp/ either, so the copy
there can be the only one. Measured 2026-12-13 on one desktop: four agents held 11 to 47 items each,
waiting for a review that never runs there. The owner's ruling that day: keep the review where it is,
and on those machines move week-old items into a local archive, deleting nothing.

WHEN IT ACTS ON AN AGENT. Only on a successful read of the live runner claims
(owncloud_sync._owned_claims provenance "live-claims"), when this machine holds no fresh RUNNING claim
for the agent AND another machine does. A failed read returns an EMPTY owned set ("transient-error",
"unknown-machine"), which looks exactly like "this machine owns nothing": reading it that way would
move the main machine's own items, so any other provenance moves nothing (exit 3). An agent whose main
session runs nowhere right now (no fresh RUNNING claim) is left alone: its own machine may be about to
review it. The local backend means one machine runs every agent: nothing to do (exit 0).

WHAT IT MOVES. The items the review lists as pending (temp_decisions.build_pending: undecided, changed
since their decision, or a keep that expired) that also are
  - untouched for --min-age-days (default 7): the newest mtime-or-ctime of the item and everything
    under it, by lane S's junction-safe walk (ctime too: a copy keeps an old mtime)
  - not named by a durable record the purge's cited set reads (the knowledge tree, reasoning bank,
    guardrails and pattern signatures): a set that cannot be read at all moves nothing, and a set
    read only in part protects only what it read
  - not held by a running process this user can see (its cwd or an argv path inside it, and on Linux
    an open file; lane S's scan). On Windows the rename stands in for an open-file scan: Windows
    refuses it while a file under the item is open
  - free of git work: every checkout found in the item's first 5 levels has no changed or untracked
    file and no commit off every remote-tracking branch (a stash and a detached HEAD count), and none
    is a linked worktree or submodule (a .git FILE), which a move would cut from its main checkout
  - readable in full, not a link, and on Windows every moved path stays within 259 characters
build_pending already leaves out dotfiles, drained/, scratch/, receipted folders, git-tracked files,
items whose decision is in force and items in flight (touched within 120 minutes).

HOW. Dry run is the default; --apply changes things. Per agent, one run folder
core/logs/temp-archive/<agent>/<UTC stamp>/ gets RECEIPT.md first (IN-PROGRESS). Each item is named in
that receipt and then RENAMED into items/<name> (the same device: nothing is copied and nothing is
deleted; Windows refuses the rename while a file under the item is open), so a run stopped in the
middle still leaves its receipt naming what it moved. Every file is hashed before and after and compared
(paths, sizes, sha256); a mismatch moves the item back. MANIFEST.json and SHA256SUMS then list every
file, and the receipt ends COMPLETE or PARTIAL; a run in which no item lands removes its own empty
folder. Each move is recorded in the agent's
temp/.temp-decisions.jsonl as event "moved", lane "temp-archive", with `where` naming the archived
path: the item's history stays readable, and a same-named item that turns up later is pending again.

The archive is box-local (outside temp/ and every synced tree), never reviewed or purged, and does
not expire: it can be the only copy, and it is on this machine only (guard-8022). To return an item
for review on this machine, move items/<name> back to agents/<agent>/temp/<name> when nothing of that
name is there, then touch it: a move keeps an item's dates (on Windows its creation date too), so an
item put back unchanged is old enough for the next run to move it again.

housekeeping-tick lane R runs it with --apply --format json on every machine, once per
temp_stale_archive_interval_hours (default 24; 0 turns it off).

  temp-stale-archive.py                      DRY RUN: list what would move, change nothing
  temp-stale-archive.py --apply              move it
  temp-stale-archive.py --agent NAME         only that agent dir (repeatable)

Exit: 0 done, or a dry run; 2 usage; 3 refused (claims unreadable, or the cited set or the
live-process scan unavailable while an item was old enough to need it); 4 partial (an item was not
moved, an agent's census could not be taken ("unmeasured" names it), the time budget left items
unstarted, or a run folder, receipt or decision-log row could not be written; the next run judges
what is left afresh).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import temp_decisions as TD  # noqa: E402  the decision log, the review's census and the cited set

GOAL_ID = "g-353-13724"
LANE = "temp-archive"
BY = "temp-stale-archive"
DEFAULT_MIN_AGE_DAYS = 7.0
MIN_AGE_FLOOR_DAYS = 1.0       # a lower value would sweep work in progress; the review's own window is 2 hours
MIN_APPLY_S = 120.0            # a slow census still leaves the apply phase up to this long past the budget
ELIGIBLE = ("undecided", "changed-since-decision", "keep-expired")
WIN_PATH_MAX = 259             # MAX_PATH less its terminating NUL
NAME_MARGIN = 4                # room for a run folder's "-N" suffix
VERDICT_ORDER = ("move", "keep-young", "keep-cited", "keep-live", "keep-git", "keep-long-path",
                 "keep-link", "keep-unreadable", "keep-cited-unknown", "keep-live-unknown")


def _load_sweep():
    """session-scratch-sweep.py, for what lane S already proved: its junction-safe walk, its
    live-process scan, its long-path spelling and its hash. One implementation of each."""
    spec = importlib.util.spec_from_file_location("temp_stale_archive_sweep",
                                                  SCRIPT_DIR / "session-scratch-sweep.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SW = _load_sweep()


def utc_stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))


def _x(path) -> str:
    """`path` spelled for I/O that may reach past MAX_PATH on Windows (lane S's _ext_path)."""
    return SW._ext_path(os.fspath(path))


# -- who runs each agent's main session ----------------------------------------------------------

def _stale_seconds(be, oc) -> int:
    """The freshness window owncloud_sync._owned_claims applies: the env override, else the backend's
    own value, else that module's default. A test pins this reading to _owned_claims'."""
    fallback = getattr(be, "runner_stale_seconds", oc._OWNERSHIP_STALE_SECONDS_DEFAULT)
    try:
        return int(os.environ.get("OWNERSHIP_STALE_SECONDS", fallback))
    except (TypeError, ValueError):
        return fallback


def claim_view(now: float | None = None) -> dict:
    """{"provenance", "mine", "elsewhere", "error"} from the live runner claims. Never raises.

    `mine` is owncloud_sync._owned_claims, the one implementation of "this machine runs X".
    `elsewhere` comes from a second read of the same table: agents with a fresh RUNNING claim held by
    another machine. The reads disagree only when a claim moves between them, and either one saying
    "mine" wins, so a disagreement can only make this run move less."""
    try:
        import owncloud_sync as oc
        owned, provenance, _since = oc._owned_claims()
    except Exception as exc:     # a permission gap re-raises there by design: never read it as "owns nothing"
        return {"provenance": "error", "mine": set(), "elsewhere": set(),
                "error": ("%s: %s" % (type(exc).__name__, exc))[:300]}
    if provenance != "live-claims":
        return {"provenance": provenance, "mine": set(owned or ()), "elsewhere": set(), "error": None}
    try:
        from storage_backend import get_backend
        be = get_backend()
        me = getattr(be, "machine_id", None)
        claims = list(be.list_runner_claims())
        stale = _stale_seconds(be, oc)
    except Exception as exc:
        return {"provenance": "error", "mine": set(owned), "elsewhere": set(),
                "error": ("second claim read: %s: %s" % (type(exc).__name__, exc))[:300]}
    if not me or me == "unknown":
        return {"provenance": "unknown-machine", "mine": set(owned), "elsewhere": set(), "error": None}
    now = time.time() if now is None else now
    fresh = [c for c in claims
             if getattr(c, "agent_state", None) == "RUNNING"
             and isinstance(getattr(c, "heartbeat_at", None), (int, float))
             and (now - c.heartbeat_at) < stale]
    mine = set(owned) | {c.agent for c in fresh if c.machine_id == me}
    return {"provenance": "live-claims", "mine": mine,
            "elsewhere": {c.agent for c in fresh if c.machine_id not in (None, "", "unknown", me)} - mine,
            "error": None}


# -- the item checks -----------------------------------------------------------------------------

def agent_dirs(agents_dir, only: list[str] | None = None) -> list[tuple[str, Path]]:
    """[(agent, temp dir)] for every agent dir here with a real temp/ (never a link)."""
    base = Path(agents_dir)
    try:
        names = sorted(p.name for p in base.iterdir() if SW._real_dir(p))
    except OSError:
        return []
    out = []
    for name in names:
        if only and name not in only:
            continue
        temp = base / name / "temp"
        if SW._real_dir(temp):
            out.append((name, temp))
    return out


def inventory(path, hashes: bool = True) -> dict:
    """{"files": {rel: [size, sha256 or None]}, "links": [rel], "other": [rel]} for one item, rel ""
    for a single file. Never walks into a symlink or a junction: a rename moves the link itself, and
    its target is not the item's to record. Raises OSError when any part cannot be read."""
    top = _x(path)
    st = os.lstat(top)
    inv: dict = {"files": {}, "links": [], "other": []}
    if stat.S_ISREG(st.st_mode):
        inv["files"][""] = [st.st_size, SW.sha_file(top) if hashes else None]
        return inv
    if not stat.S_ISDIR(st.st_mode) or SW._junction(st):
        raise OSError("not a regular file or folder: %s" % path)
    stack = [""]
    while stack:
        rel = stack.pop()
        with os.scandir(os.path.join(top, rel) if rel else top) as it:
            for e in it:
                r = os.path.join(rel, e.name) if rel else e.name
                s = e.stat(follow_symlinks=False)
                if stat.S_ISLNK(s.st_mode) or SW._junction(s):
                    inv["links"].append(r)
                elif stat.S_ISDIR(s.st_mode):
                    stack.append(r)
                elif stat.S_ISREG(s.st_mode):
                    inv["files"][r] = [s.st_size, SW.sha_file(e.path) if hashes else None]
                else:
                    inv["other"].append(r)
    inv["links"].sort()
    inv["other"].sort()
    return inv


def open_each(path, inv: dict) -> None:
    """Open every file of an inventory for reading and close it again. The final check does not
    hash (that is the move's own work), and a stat reads a file with mode 000 as fine, so without
    this such an item got "move", the apply failed at its pre-move hash, and the lane ran its full
    census again on every tick. Raises OSError on the first file that cannot be opened."""
    top = _x(path)
    for rel in inv["files"]:
        with open(os.path.join(top, rel) if rel else top, "rb"):
            pass


def primary_refs(project_root) -> list[str]:
    """The object names of every ref of the primary checkout, as lane S's main() reads them for
    SW.git_risk's `held`: a temp clone's commit that the project itself holds (a release tag) is not
    lost by a move. Unreadable: [], and git_risk keeps its remote-tracking check alone."""
    try:
        fr = subprocess.run(["git", "-C", str(project_root), "for-each-ref", "--format=%(objectname)"],
                            capture_output=True, text=True, timeout=60,
                            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.TimeoutExpired):
        return []
    return fr.stdout.split() if fr.returncode == 0 else []


def git_hold(item_path, git_roots: list[str], held=()) -> str | None:
    """Why a folder holding git checkouts stays where it is, or None. A rename loses no git data, but
    the review's rule holds here too (git work stays where its owner left it), and a linked worktree
    or submodule (.git is a FILE) would be cut from its main checkout. Git work is lane S's reading
    (SW.git_risk): any status line, untracked files included, and any commit on no remote-tracking
    branch, a stash and a detached HEAD included. `held`: primary_refs()."""
    if len(git_roots) >= SW.GIT_ROOT_CAP:
        return "holds %d or more git checkouts, more than this run examines" % SW.GIT_ROOT_CAP
    for rel in git_roots:
        root = os.path.normpath(os.path.join(os.fspath(item_path), rel))
        if os.path.isfile(_x(os.path.join(root, ".git"))):
            return "git checkout '%s' is a linked worktree or submodule (.git is a file)" % rel
        why = SW.git_risk(_x(root), held=held)
        if why:
            return "git checkout '%s' has git work (%s)" % (rel, why)
    return None


def long_path(dest_item: str, inv: dict) -> str | None:
    """Why a moved path would be too long for Windows tools, or None (always None elsewhere). The
    rename itself would work, but most tools cannot open, copy or delete a file past MAX_PATH, so an
    item that would put one there stays in temp/."""
    if os.name != "nt":
        return None
    rels = [r for r in list(inv["files"]) + inv["links"] + inv["other"] if r]
    worst = max([len(dest_item)] + [len(os.path.join(dest_item, r)) for r in rels]) + NAME_MARGIN
    if worst > WIN_PATH_MAX:
        return "a moved path would be %d characters, past the %d Windows tools read" % (worst, WIN_PATH_MAX)
    return None


def census(agent: str, temp: Path, view: dict, now: float, cutoff: float) -> dict:
    """One agent: whether this run may act on it, and its eligible items with the verdicts that need
    no shared scan (link, unreadable, young). An old item's verdict stays None for judge()."""
    c = {"agent": agent, "temp": temp, "items": [], "status": None, "pending": 0, "decided": 0}
    if agent in view["mine"]:
        c["status"] = "runs-here"
        return c
    if agent not in view["elsewhere"]:
        c["status"] = "runs-nowhere"
        return c
    try:
        items, summary = TD.build_pending(temp, detail=False)
    except Exception as exc:
        c["status"], c["error"] = "census-error", str(exc)[:200]
        return c
    if summary.get("tracked_lookup") != "ok":
        c["status"] = "tracked-lookup-failed"      # a git-tracked file would read as pending
        return c
    c["status"], c["pending"] = "candidate", summary.get("pending", 0)
    for it in items:
        if it.get("why_pending") not in ELIGIBLE:
            c["decided"] += 1                       # a decision in force: the review finishes it
            continue
        path = temp / it["name"]
        e = {"agent": agent, "name": it["name"], "kind": it["kind"], "path": str(path),
             "why_pending": it["why_pending"], "files": 0, "bytes": 0, "git_roots": [],
             "newest": None, "age_days": None, "verdict": None, "reason": None}
        try:
            if SW._is_link(_x(path)):
                e["verdict"], e["reason"] = "keep-link", "a symlink or junction is never followed"
            else:
                w = SW.walk_entry(str(path))
                e.update(files=w["files"], bytes=w["bytes"], git_roots=w["git_roots"], newest=w["newest"],
                         age_days=round((now - w["newest"]) / 86400, 1))
                if w["unreadable"]:
                    e["verdict"], e["reason"] = "keep-unreadable", "%d unreadable path(s)" % w["unreadable"]
                elif w["newest"] >= cutoff:
                    e["verdict"], e["reason"] = "keep-young", "touched %.1f days ago" % e["age_days"]
        except OSError as exc:
            e["verdict"], e["reason"] = "keep-unreadable", str(exc)[:160]
        c["items"].append(e)
    return c


def _final(agent: str, e: dict, planned: dict, held=()) -> tuple[str, str]:
    """The verdict of an old, uncited, unheld item: git work, path length, else move."""
    if e["git_roots"]:
        why = git_hold(e["path"], e["git_roots"], held)
        if why:
            return "keep-git", why
    try:
        inv = inventory(e["path"], hashes=False)
        open_each(e["path"], inv)
    except OSError as exc:
        return "keep-unreadable", str(exc)[:160]
    why = long_path(os.path.join(planned[agent], "items", e["name"]), inv)
    if why:
        return "keep-long-path", why
    return "move", "untouched %.1f days, no decision in force (%s)" % (e["age_days"], e["why_pending"])


def judge(ctxs: list[dict], *, cited, holders: dict, live_ok: bool, planned: dict, held=()) -> None:
    """The verdict of every old item, from the shared scans: the first reason to keep it, else move."""
    for c in ctxs:
        for e in c["items"]:
            if e["verdict"] is not None:
                continue
            if cited is None:
                e["verdict"], e["reason"] = "keep-cited-unknown", "the cited set could not be read"
                continue
            by = TD.citing_paths(e["name"], cited)
            pids = holders.get(((c["agent"], "temp"), SW._norm(e["name"])))
            if by:
                e["verdict"], e["reason"] = "keep-cited", "named by %s" % ", ".join(by[:3])
            elif not live_ok:
                e["verdict"], e["reason"] = "keep-live-unknown", "the live-process scan is unavailable"
            elif pids:
                e["verdict"], e["reason"] = "keep-live", "held by pid %s" % pids
            else:
                e["verdict"], e["reason"] = _final(c["agent"], e, planned, held)


# -- the move ------------------------------------------------------------------------------------

def _move_back(dst: str, src: str) -> str:
    if os.path.lexists(_x(src)):
        return "NOT moved back: something new is at its temp/ path; the item stays at %s" % dst
    try:
        os.rename(_x(dst), _x(src))
        return "moved back to temp/"
    except OSError as exc:
        return "LEFT IN THE ARCHIVE at %s (move back failed: %s)" % (dst, exc)


def move_item(e: dict, items_dir: Path, cutoff: float) -> dict:
    """Rename one item into items_dir and prove the archive holds exactly what temp/ held: the same
    paths, sizes and sha256 of every file, and the same link paths. Never raises."""
    src, dst = e["path"], os.path.join(str(items_dir), e["name"])
    res = {"name": e["name"], "kind": e["kind"], "why_pending": e["why_pending"],
           "age_days": e["age_days"], "outcome": None}
    moved = False
    try:
        if not os.path.lexists(_x(src)) or SW._is_link(_x(src)):
            res["outcome"] = "kept: gone, or now a link"
            return res
        if SW.walk_entry(src)["newest"] >= cutoff:
            res["outcome"] = "kept: touched since the census"
            return res
        before = inventory(src)
        fp = TD.stats(src, e["kind"])[0]       # the decision log's own fingerprint of the item
        if os.path.lexists(_x(dst)):
            res["outcome"] = "kept: the archive path already exists"
            return res
        try:                              # named in the receipt first: a run stopped mid-move leaves it findable
            with open(items_dir.parent / "RECEIPT.md", "a", encoding="utf-8", errors="backslashreplace",
                      newline="\n") as fh:
                fh.write("- %s\n" % e["name"])
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            res["outcome"] = "kept: the receipt could not name it first (%s)" % (exc.strerror or exc)
            return res
        try:
            os.rename(_x(src), _x(dst))   # one device: nothing copied, nothing deleted
        except OSError as exc:            # Windows refuses while a file under it is open
            res["outcome"] = "kept: move refused (%s)" % (exc.strerror or exc)
            return res
        moved = True
        after = inventory(dst)
        if after != before:
            res["outcome"] = "moved back: the archive did not match what temp/ held; " + _move_back(dst, src)
            return res
        res.update(outcome="moved", where=dst, fp=fp, files=len(before["files"]),
                   bytes=sum(v[0] for v in before["files"].values()), inventory=before)
    except Exception as exc:              # one item never stops the run
        res["outcome"] = "error: %s" % str(exc)[:200]
        if moved:
            res["outcome"] += "; " + _move_back(dst, src)
    return res


def _rel(path: str, root) -> str:
    try:
        return Path(os.path.abspath(path)).relative_to(Path(os.path.abspath(root))).as_posix()
    except ValueError:
        return Path(path).as_posix()


def ledger_row(agent: str, e: dict, r: dict, where: str) -> dict:
    """The decision-log row of one move (event "moved": temp_decisions treats it as the item leaving)."""
    row = {"ts": TD._now_ts(), "item": e["name"], "kind": e["kind"], "event": "moved", "lane": LANE,
           "where": where,
           "why": ("untouched %.1f days with no decision in force (%s); %s's main session runs on another "
                   "machine, where its review runs; moved, not deleted (%s)"
                   % (e["age_days"], e["why_pending"], agent, GOAL_ID)),
           "fp": r["fp"], "bytes": r["bytes"], "by": BY, "host": TD._host()}
    if e["kind"] == "dir":
        row["files"] = r["files"]
    return row


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", errors="backslashreplace", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_receipt(run_dir: Path, header: dict, results: list[dict], status: str) -> None:
    moved = [r for r in results if r["outcome"] == "moved"]
    kept = [r for r in results if r["outcome"] != "moved"]
    a, days = header["agent"], header["min_age_days"]
    lines = [
        "# RECEIPT: %s's temp items moved into this machine's archive" % a,
        "",
        "Status: %s" % status,
        "Started: %s UTC, by core/scripts/temp-stale-archive.py (housekeeping-tick lane R, %s)"
        % (header["started"], GOAL_ID),
    ]
    if header.get("finished"):
        lines.append("Finished: %s UTC" % header["finished"])
    lines += [
        "Moved: %d item(s), %d file(s), %d bytes. Not moved: %d. Left for the next run: %d."
        % (len(moved), sum(r["files"] for r in moved), sum(r["bytes"] for r in moved), len(kept),
           header.get("deferred", 0)),
        "",
        "## What this is",
        "",
        "Items from agents/%s/temp/ on this machine that no review had decided, each untouched for at "
        "least %g days. This machine does not run %s's main session (another machine held its runner "
        "claim when this run started), and the review runs only there, so nothing here would ever have "
        "reviewed them. The owner approved moving such items aside on 2026-12-13." % (a, days, a),
        "",
        "Nothing was deleted. Each item was renamed into items/, and every file was read before and "
        "after the move and compared (paths, sizes, sha256). MANIFEST.json lists each item and "
        "SHA256SUMS each file (check with sha256sum -c SHA256SUMS from this folder).",
        "",
        "This folder is box-local: it is not synced, not reviewed, not purged, and it does not expire. "
        "It can be the only copy, and it is on this machine only (guard-8022).",
        "",
        "## How to put an item back",
        "",
        "On this machine, move items/<name> to agents/%s/temp/<name>, and only when nothing of that "
        "name is there, then touch it: a move keeps an item's dates (on Windows its creation date too), "
        "so an item put back unchanged is old enough for the next run to move it again. Do not copy an "
        "item into another machine's temp/ or into the shared store." % a,
        "",
        "Each move is recorded in agents/%s/temp/.temp-decisions.jsonl (event \"moved\", lane \"%s\")."
        % (a, LANE),
    ]
    if moved:
        lines += ["", "## Moved", ""] + [
            "- %s (%s, %d file(s), %d bytes, untouched %.1f days)%s" % (
                r["name"], r["kind"], r["files"], r["bytes"], r["age_days"],
                "" if r.get("logged", True) else "; NOT recorded in the decision log: %s" % r.get("log_error"))
            for r in moved]
    if kept:
        lines += ["", "## Not moved", ""] + ["- %s: %s" % (r["name"], r["outcome"]) for r in kept]
    if status == "IN-PROGRESS":
        lines += ["", "## Started", "",
                  "Each item below was named here just before it was renamed into items/. While this receipt "
                  "says IN-PROGRESS the run is going, or it stopped before it finished: an item named below "
                  "that is in items/ then has no row in the decision log. Put it back as described above, or "
                  "leave it here.", ""]
    _write_atomic(run_dir / "RECEIPT.md", "\n".join(lines) + "\n")


def write_manifest(run_dir: Path, header: dict, results: list[dict]) -> None:
    """MANIFEST.json (each item, each file's size and sha256) and SHA256SUMS (paths under this folder)."""
    items, sums = [], []
    for r in results:
        if r["outcome"] != "moved":
            continue
        inv = r.pop("inventory")
        files = {rel.replace(os.sep, "/"): v for rel, v in sorted(inv["files"].items())}
        for rel, (_size, sha) in files.items():
            sums.append(SW.sums_line(sha, "/".join(["items", r["name"]] + ([rel] if rel else []))))
        items.append({"name": r["name"], "kind": r["kind"], "why_pending": r["why_pending"],
                      "age_days": r["age_days"], "fp": r["fp"], "files": r["files"], "bytes": r["bytes"],
                      "links": [x.replace(os.sep, "/") for x in inv["links"]],
                      "other": [x.replace(os.sep, "/") for x in inv["other"]], "sha256": files})
    _write_atomic(run_dir / "SHA256SUMS", "".join(sums))
    doc = {"agent": header["agent"], "goal": GOAL_ID, "started": header["started"],
           "min_age_days": header["min_age_days"], "host": TD._host(), "items": items,
           "not_moved": [{"name": r["name"], "outcome": r["outcome"]}
                         for r in results if r["outcome"] != "moved"],
           "deferred": header.get("deferred", 0)}
    _write_atomic(run_dir / "MANIFEST.json", json.dumps(doc, indent=1) + "\n")


def make_run_dir(base: Path, stamp: str) -> Path:
    """A new run folder named for the run's start; never an existing one."""
    os.makedirs(base, exist_ok=True)
    for n in range(1, 100):
        p = base / (stamp if n == 1 else "%s-%d" % (stamp, n))
        try:
            os.mkdir(p)
            return p
        except FileExistsError:
            continue
    raise OSError("no free run folder name under %s" % base)


def apply_agent(c: dict, *, archive_root: Path, project_root, stamp: str, cutoff: float,
                min_age_days: float, limit: int | None, deadline: float | None, clock) -> dict:
    """Move one agent's `move` items, oldest first, into a new run folder."""
    todo = sorted((e for e in c["items"] if e["verdict"] == "move"), key=lambda e: e["newest"])
    if limit is not None:
        todo = todo[:max(0, limit)]
    out = {"planned": len(todo), "moved": 0, "moved_files": 0, "moved_bytes": 0, "unlogged": 0,
           "deferred": 0, "not_moved": [], "run_dir": None, "status": None}
    if not todo:
        return out
    if deadline is not None and clock() > deadline:
        out["deferred"] = len(todo)
        return out
    header = {"agent": c["agent"], "started": utc_stamp(time.time()), "min_age_days": min_age_days,
              "finished": None, "deferred": 0}
    try:
        run_dir = make_run_dir(Path(archive_root) / c["agent"], stamp)
        out["run_dir"] = str(run_dir)
        items_dir = run_dir / "items"
        os.mkdir(items_dir)
        write_receipt(run_dir, header, [], "IN-PROGRESS")   # the receipt is in place before any item lands
    except OSError as exc:
        out.update(status="FAILED", deferred=len(todo), error="no run folder: %s" % str(exc)[:200])
        return out
    results: list[dict] = []
    for i, e in enumerate(todo):
        if deadline is not None and clock() > deadline:
            out["deferred"] = header["deferred"] = len(todo) - i
            break
        r = move_item(e, items_dir, cutoff)
        if r["outcome"] == "moved":
            try:
                TD.append_rows(c["temp"], [ledger_row(c["agent"], e, r, _rel(r["where"], project_root))])
                r["logged"] = True
            except Exception as exc:     # the move stands; the receipt and the manifest still record it
                r["logged"], r["log_error"] = False, str(exc)[:200]
        results.append(r)
    done = [r for r in results if r["outcome"] == "moved"]
    out.update(moved=len(done), moved_files=sum(r["files"] for r in done),
               moved_bytes=sum(r["bytes"] for r in done),
               unlogged=sum(1 for r in done if not r.get("logged")),
               not_moved=[{"item": "%s/%s" % (c["agent"], r["name"]), "outcome": r["outcome"]}
                          for r in results if r["outcome"] != "moved"])
    out["status"] = "COMPLETE" if len(done) == len(todo) else "PARTIAL"
    if not done:
        # Nothing landed (each move was refused, found gone, moved back or deferred). Drop this run's
        # own folder rather than leave an empty receipt on every retry of an item a program keeps open:
        # only the receipt this run wrote is removed, and rmdir refuses a folder that holds anything.
        try:
            if not os.listdir(items_dir):
                os.remove(run_dir / "RECEIPT.md")
                os.rmdir(items_dir)
                os.rmdir(run_dir)
                out["run_dir"] = None
                return out
        except OSError:
            pass                # the folder stays, and its receipt is finished below
    try:
        write_manifest(run_dir, header, results)
        header["finished"] = utc_stamp(time.time())
        write_receipt(run_dir, header, results, out["status"])
    except Exception as exc:    # the moves stand, the decision log has them, the IN-PROGRESS receipt names them
        out["status"], out["error"] = "RECEIPT-ERROR", "receipt not finished: %s" % str(exc)[:200]
    return out


# -- the run -------------------------------------------------------------------------------------

def render(doc: dict) -> str:
    m = doc["meta"]
    cl = m.get("claims") or {}
    lines = ["temp-stale-archive: %s at %s UTC; items untouched %g days or more" % (
                 m["mode"], m["at"], m["min_age_days"]),
             "runner claims: %s%s" % (cl.get("provenance"), (" (%s)" % cl["error"]) if cl.get("error") else "")]
    if doc.get("not_applicable"):
        lines.append("not applicable: " + doc["not_applicable"])
    if doc.get("refused"):
        lines.append("REFUSED: " + doc["refused"])
    for a, d in sorted(doc.get("agents", {}).items()):
        v = ", ".join("%s %d" % (k, n) for k, n in (d.get("verdicts") or {}).items())
        lines.append("  %-12s %-22s%s" % (a, d["status"], ("pending %d; %s" % (d.get("pending", 0), v)) if v else ""))
    for it in doc.get("items", []):
        age = "age unknown" if it["age_days"] is None else "%s days" % it["age_days"]
        lines.append("    %-18s %s/%s  (%s) %s" % (it["verdict"], it["agent"], it["name"], age, it["reason"]))
    ap = doc.get("apply")
    if ap:
        lines.append("applied: moved %d of %d planned (%d files, %d bytes); not moved %d; deferred %d; "
                     "run folders: %s" % (ap["moved"], ap["planned"], ap["moved_files"], ap["moved_bytes"],
                                          len(ap["not_moved"]), ap["deferred"], ", ".join(ap["run_dirs"]) or "none"))
        for n in ap["not_moved"]:
            lines.append("  not moved: %s: %s" % (n["item"], n["outcome"]))
        for x in ap["errors"]:
            lines.append("  error: %s" % x)
    return "\n".join(lines)


def _emit(doc: dict, as_json: bool, rc: int) -> int:
    print(json.dumps(doc) if as_json else render(doc))
    return rc


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Move stale, unreviewed temp items of agents whose main session "
                                 "runs on another machine into a box-local archive. Dry run unless --apply.")
    ap.add_argument("--agent", action="append", default=[], help="only this agent dir (repeatable; default: every one)")
    ap.add_argument("--min-age-days", type=float, default=DEFAULT_MIN_AGE_DAYS,
                    help="move only items untouched this long (default %g; at least %g)" % (
                        DEFAULT_MIN_AGE_DAYS, MIN_AGE_FLOOR_DAYS))
    ap.add_argument("--apply", action="store_true", help="move for real (default: list only)")
    ap.add_argument("--limit-items", type=int, help="with --apply: at most N items per agent, oldest first")
    ap.add_argument("--time-budget-s", type=float, default=0.0,
                    help="with --apply: start no new item after this many seconds (a census that runs long "
                         "still leaves the apply phase up to %g s past it); exit 4 (0 = no limit)" % MIN_APPLY_S)
    ap.add_argument("--top", type=int, default=200, help="items listed in the output (default 200)")
    ap.add_argument("--format", choices=("human", "json"), default="human")
    return ap


def main(argv: list[str] | None = None, *, now: float | None = None, clock=time.monotonic,
         agents_dir=None, archive_root=None, project_root=None,
         view_fn=None, cited_fn=None, holders_fn=None) -> int:
    args = build_parser().parse_args(argv)
    if args.min_age_days < MIN_AGE_FLOOR_DAYS:
        print("temp-stale-archive: --min-age-days below %g is refused" % MIN_AGE_FLOOR_DAYS, file=sys.stderr)
        return 2
    if project_root is None:
        from _paths import PROJECT_ROOT
        project_root = PROJECT_ROOT
    if agents_dir is None:
        from _paths import agents_root
        agents_dir = agents_root()
    project_root, agents_dir = Path(project_root), Path(agents_dir)
    archive_root = Path(archive_root) if archive_root is not None else project_root / "core" / "logs" / "temp-archive"
    if SW.inside(str(archive_root), str(agents_dir)):
        print("temp-stale-archive: the archive home %s is inside the agents dir, which syncs" % archive_root,
              file=sys.stderr)
        return 2
    as_json = args.format == "json"
    now = time.time() if now is None else now
    deadline = clock() + args.time_budget_s if args.time_budget_s > 0 else None
    cutoff = now - args.min_age_days * 86400
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    doc: dict = {"meta": {"mode": "APPLY" if args.apply else "DRY RUN (nothing changed)", "at": utc_stamp(now),
                          "min_age_days": args.min_age_days, "archive_home": str(archive_root), "goal": GOAL_ID},
                 "agents": {}, "items": [], "totals": {}, "apply": None}
    view = (view_fn or claim_view)()
    doc["meta"]["claims"] = {"provenance": view.get("provenance"), "error": view.get("error"),
                             "runs_here": sorted(view.get("mine") or ()),
                             "runs_elsewhere": sorted(view.get("elsewhere") or ())}
    if view.get("provenance") == "local-backend":
        doc["not_applicable"] = "local backend: one machine runs every agent, and its review covers its temp/"
        return _emit(doc, as_json, 0)
    if view.get("provenance") != "live-claims":
        doc["refused_code"] = "claims-unreadable"
        doc["refused"] = "the runner claims could not be read (%s%s)" % (
            view.get("provenance"), (": " + view["error"]) if view.get("error") else "")
        return _emit(doc, as_json, 3)
    ctxs = [census(a, t, view, now, cutoff) for a, t in agent_dirs(agents_dir, args.agent)]
    old = [c for c in ctxs if any(e["verdict"] is None for e in c["items"])]
    if old:            # the two shared scans run only when an item is old enough to need them
        cited = (cited_fn or TD.cited_index)()
        holders, lstats = (holders_fn or SW.live_holders)([((c["agent"], "temp"), str(c["temp"])) for c in old])
    else:
        cited, holders, lstats = {}, {}, {"available": True, "skipped": True}
    planned = {c["agent"]: os.path.join(str(archive_root), c["agent"], stamp) for c in ctxs}
    held = primary_refs(project_root) if any(e["git_roots"] and e["verdict"] is None
                                             for c in ctxs for e in c["items"]) else []
    judge(ctxs, cited=cited, holders=holders, live_ok=bool(lstats.get("available")), planned=planned,
          held=held)
    doc["meta"]["cited"] = {"ok": cited is not None, "skipped": not old}
    doc["meta"]["live"] = {k: lstats[k] for k in ("available", "scanned", "unreadable", "source", "skipped")
                           if k in lstats}
    every = sorted((e for c in ctxs for e in c["items"]),
                   key=lambda e: (VERDICT_ORDER.index(e["verdict"]), e["agent"], e["name"]))
    for c in ctxs:
        d = {"status": c["status"]}
        if c.get("error"):
            d["error"] = c["error"]
        if c["status"] == "candidate":
            counts: dict = {}
            for e in c["items"]:
                counts[e["verdict"]] = counts.get(e["verdict"], 0) + 1
            d.update(pending=c["pending"], decided=c["decided"], eligible=len(c["items"]),
                     verdicts={k: counts[k] for k in VERDICT_ORDER if k in counts})
        doc["agents"][c["agent"]] = d
    unmeasured = sorted(a for a, d in doc["agents"].items()
                        if d["status"] in ("census-error", "tracked-lookup-failed"))
    if unmeasured:
        doc["unmeasured"] = unmeasured      # their items went unjudged: an applying run is partial, never clean
    for e in every:
        t = doc["totals"].setdefault(e["verdict"], {"items": 0, "files": 0, "bytes": 0})
        t["items"] += 1
        t["files"] += e["files"]
        t["bytes"] += e["bytes"]
    doc["items"] = [{k: e[k] for k in ("agent", "name", "kind", "verdict", "reason", "age_days", "files",
                                       "bytes", "why_pending")} for e in every[:max(0, args.top)]]
    refused = None
    if args.apply and old and cited is None:
        refused = ("cited-set-unreadable", "the cited set could not be read, so no item can be shown uncited")
    elif args.apply and old and not lstats.get("available"):
        refused = ("live-scan-unavailable", "the live-process scan is unavailable here")
    if refused:
        doc["refused_code"], doc["refused"] = refused
        return _emit(doc, as_json, 3)
    if not args.apply:
        return _emit(doc, as_json, 0)
    if deadline is not None:    # a census that used the budget still leaves the apply phase a window, but no
        # item starts more than MIN_APPLY_S past the budget, where the tick's timeout could stop a move halfway
        deadline = min(max(deadline, clock() + MIN_APPLY_S), deadline + MIN_APPLY_S)
    ap = {"planned": 0, "moved": 0, "moved_files": 0, "moved_bytes": 0, "unlogged": 0, "deferred": 0,
          "not_moved": [], "run_dirs": [], "errors": []}
    # Smallest backlog first: a big one cannot use up the time budget before a small one is started.
    for c in sorted(ctxs, key=lambda x: sum(e["bytes"] for e in x["items"] if e["verdict"] == "move")):
        if not any(e["verdict"] == "move" for e in c["items"]):
            continue
        r = apply_agent(c, archive_root=archive_root, project_root=project_root, stamp=stamp,
                        cutoff=cutoff, min_age_days=args.min_age_days, limit=args.limit_items,
                        deadline=deadline, clock=clock)
        d = {k: r.get(k) for k in ("planned", "moved", "deferred", "run_dir", "status", "error")}
        d["not_moved"] = len(r["not_moved"])
        doc["agents"][c["agent"]]["apply"] = d
        if r.get("error"):
            ap["errors"].append("%s: %s" % (c["agent"], r["error"]))
        for k in ("planned", "moved", "moved_files", "moved_bytes", "unlogged", "deferred"):
            ap[k] += r[k]
        ap["not_moved"] += r["not_moved"]
        if r["run_dir"]:
            ap["run_dirs"].append(r["run_dir"])
    doc["apply"] = ap
    clean = ap["moved"] == ap["planned"] and not ap["errors"] and not ap["unlogged"] and not unmeasured
    return _emit(doc, as_json, 0 if clean else 4)


if __name__ == "__main__":
    sys.exit(main())
