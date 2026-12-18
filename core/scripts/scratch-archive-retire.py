#!/usr/bin/env python3
"""scratch-archive-retire.py - retire a temp/scratch-archive-* folder ().

session-scratch-sweep.py writes temp/scratch-archive-<run>/ folders (RECEIPT.md +
SHA256SUMS + the archived entries) and its KEEP line used to say "/drain-temp
decides this folder's fate". No tool actually retired them: the temp purge spares
a receipted folder (temp-drain-purge.sh:490, temp_decisions.py:507), and the
sweep's own graveyard only holds tombstones, not archives. This step is the
retiring step.

DRY RUN IS THE DEFAULT (guard-5494, guard-1301). --apply is the only flag that
changes anything. Each folder named on the command line, or every
temp/scratch-archive-* folder when none is named, gets one verdict:

  retire            not cited in any durable store, SHA256SUMS verifies, not the
                    current run's folder -> MOVE into the graveyard, write a
                    tombstone receipt OUTSIDE temp/ (archive-before-delete step 6)
  refuse-cited      a durable store names this folder -> nothing is touched
  refuse-sums       SHA256SUMS does not verify -> nothing is touched
  refuse-current    this folder is the one the most recent sweep run wrote ->
                    nothing is touched (it may still be needed)
  refuse-missing    no SHA256SUMS at the top level -> nothing is touched
  refuse-young      discovered folder younger than --older-than-days (default
                    30, g-378-18297) -> nothing is touched; a later run retires
                    it once it passes the age. Folders NAMED on the command line
                    are exempt from the age (an explicit ask is deliberate;
                    every other guard still applies). --older-than-days 0
                    disables the age filter.

The graveyard move is a move-aside, never a hard delete (archive-before-delete
step 5). The folder's bytes land in
core/logs/scratch-graveyard/scratch-retire-<agent>-<folder-name>-<stamp>/<folder-name>/ and
a RECEIPT.md is written beside them, outside temp/, naming the folder, its
bytes, the SHA256SUMS hash, when, by whom, and the restore steps. The retirement
is also recorded in agents/<agent>/temp/.temp-decisions.jsonl (event deleted,
lane scratch).

The retention rule is --older-than-days (g-378-18297, owner directive
2026-12-12 "no scratch files left behind unswept"; the tree node
fleet-storage-growth-root-causes proposed 30 days after receipt). housekeeping-tick
lane X invokes this script with --apply on the machine stamp, so retirement is
automatic: dry run stays the manual default, the lane is the automated caller.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

GIB = 1024 ** 3
MIB = 1024 ** 2
ARCHIVE_RE = re.compile(r"^scratch-archive-(\d{8}T\d{6})$")
RETIRE_GOAL = "g-378-18201"


def _load_sweep():
    """Import session-scratch-sweep.py (hyphenated name, so importlib) for
    corpus_plan, scan_citations, world_control, _ext_path."""
    path = SCRIPT_DIR / "session-scratch-sweep.py"
    spec = importlib.util.spec_from_file_location("session_scratch_sweep", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def utc_stamp(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t if t is not None else time.time()))


def discover_archive_dirs(temp_dir: Path) -> list[Path]:
    """Every temp/scratch-archive-* folder, oldest first by the stamp in its name."""
    out = []
    if not temp_dir.is_dir():
        return out
    for d in sorted(temp_dir.iterdir()):
        if d.is_dir() and ARCHIVE_RE.match(d.name):
            out.append(d)
    out.sort(key=lambda d: ARCHIVE_RE.match(d.name).group(1))
    return out


def folder_stats(adir: Path) -> dict:
    """{bytes, files, dirs, newest} of a scratch-archive folder (apparent bytes)."""
    total_bytes = 0
    files = 0
    dirs = 0
    newest = 0.0
    for root, ds, fns in os.walk(adir):
        dirs += len(ds)
        for fn in fns:
            p = os.path.join(root, fn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            total_bytes += st.st_size
            files += 1
            newest = max(newest, st.st_mtime, st.st_ctime)
    try:
        st = os.lstat(adir)
        newest = max(newest, st.st_mtime, st.st_ctime)
    except OSError:
        pass
    return {"bytes": total_bytes, "files": files, "dirs": dirs, "newest": newest}


def folder_age_days(adir: Path, now: float) -> float:
    """Days since the folder's newest mtime/ctime (the stamp in its name is the
    run time, but the files inside may be newer)."""
    st = folder_stats(adir)
    if not st["newest"]:
        return 0.0
    return (now - st["newest"]) / 86400


def verify_sums(adir: Path) -> tuple[bool, str]:
    """(ok, detail). ok=True when SHA256SUMS exists at the top level and
    `sha256sum -c` reports 0 mismatches. detail says why not."""
    sums = adir / "SHA256SUMS"
    if not sums.is_file():
        return False, "no SHA256SUMS at the top level"
    try:
        r = subprocess.run(["sha256sum", "-c", "SHA256SUMS"],
                           cwd=str(adir), capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, "sha256sum could not run: %s" % e
    if r.returncode != 0:
        bad = [ln for ln in r.stdout.splitlines() if "FAILED" in ln]
        return False, "SHA256SUMS mismatch: %d file(s) failed (%s)" % (
            len(bad), bad[0][:80] if bad else "see sha256sum output")
    return True, "SHA256SUMS verified (%d files)" % sum(1 for ln in r.stdout.splitlines() if "OK" in ln)


def sha256sums_hash(adir: Path) -> str | None:
    """sha256 of the SHA256SUMS file itself, for the tombstone receipt."""
    sums = adir / "SHA256SUMS"
    if not sums.is_file():
        return None
    h = hashlib.sha256()
    with open(sums, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def citation_check(sweep, adir: Path, now: float, agent: str) -> tuple[bool, dict]:
    """(cited, cstats). cited=True when any durable store names this folder.
    Fail closed: if the scan cannot be verified, cited=True (refuse to retire)."""
    from _paths import WORLD_DIR, agents_root
    world = Path(WORLD_DIR) if WORLD_DIR else None
    control = sweep.world_control(world)
    names = {adir.name}
    cited, cstats = sweep.scan_citations(names, sweep.corpus_plan(world, agents_root()), control)
    cited_ok = cstats["files"] > 0 and cstats["control_ok"] is True
    if not cited_ok:
        # fail closed: a scan we cannot trust is a refusal, not a pass
        return True, {**cstats, "refused": "citation scan could not be verified (control token %s)" % (
            "not found" if control else "unavailable")}
    is_cited = adir.name in cited
    return is_cited, {**cstats, "hits": cited.get(adir.name, {}).get("hits", 0),
                      "sources": cited.get(adir.name, {}).get("sources", [])}


def current_archive(agent: str, now: float) -> Path | None:
    """The folder the most recent sweep run wrote, if it is < RETIRE_AGE_DAYS old.
    The most recent run's archive may still be needed (the graveyard keeps
    tombstones 7 days; the archive is the off-box copy)."""
    from _paths import agent_dir
    adir = agent_dir(agent)
    dirs = discover_archive_dirs(adir / "temp")
    if not dirs:
        return None
    newest = dirs[-1]                       # sorted by stamp, last is newest
    age = folder_age_days(newest, now)
    if age < 7.0:                            # same floor as the graveyard's GRAVEYARD_DAYS
        return newest
    return None


def write_tombstone_receipt(tomb_path: Path, folder_name: Path, stats: dict, sums_hash: str | None,
                            agent: str, now: float, cited: bool) -> None:
    """A RECEIPT.md at the tombstone location, OUTSIDE temp/ (archive-before-delete
    step 6: a receipt never lives inside the store it describes)."""
    lines = [
        "# RECEIPT: scratch-archive retirement",
        "",
        "status: RETIRED (moved aside, not deleted)",
        "when: %s (UTC) by agent %s, goal %s" % (utc_stamp(now), agent, RETIRE_GOAL),
        "retired: %s" % folder_name.name,
        "from: %s" % str(folder_name),
        "bytes: %d (%.2f MiB), files: %d, dirs: %d" % (
            stats["bytes"], stats["bytes"] / MIB, stats["files"], stats["dirs"]),
        "sha256sums_hash: %s" % (sums_hash or "n/a"),
        "cited: %s" % ("yes" if cited else "no"),
        "restore: move %s/<contents> into a NEW directory outside every scratch root, "
        "then verify against SHA256SUMS (cd <tomb> && sha256sum -c SHA256SUMS). "
        "Do NOT restore into agents/<agent>/temp/scratch-archive-<stamp>/ (the name "
        "is gone; a new sweep would not know it) or into any scratch root (the next "
        "sweep would take it again)." % str(tomb_path),
        "",
        "This receipt lives at the tombstone, outside temp/ (archive-before-delete "
        "step 6). The retirement is also a row in agents/%s/temp/.temp-decisions.jsonl "
        "(lane scratch, event deleted)." % agent,
        "",
    ]
    tomb_path.mkdir(parents=True, exist_ok=True)
    (tomb_path / "RECEIPT.md").write_text("\n".join(lines), encoding="utf-8")


def log_retirement(temp_dir: Path, folder_name: str, stats: dict, tomb_path: Path, agent: str,
                   now: float) -> None:
    """Record the retirement in the temp decision log (temp_decisions.append_rows)."""
    import temp_decisions
    row = {
        "ts": utc_stamp(now),
        "item": folder_name,
        "kind": "dir",
        "event": "deleted",
        "lane": "scratch",
        "why": "retired by scratch-archive-retire.py; moved to %s" % str(tomb_path),
        "bytes": stats["bytes"],
        "files": stats["files"],
        "by": "scratch-archive-retire",
        "host": socket.gethostname(),
    }
    temp_decisions.append_rows(temp_dir, [row])


def retire_folder(adir: Path, agent: str, now: float, sweep, *, apply: bool,
                  older_than_days: float = 30.0) -> dict:
    """One folder's verdict + (when apply) the move. Returns a result dict.

    `older_than_days` is the retention rule (g-378-18297): a folder younger than
    that many days gets `refuse-young` — the sweep may still be cited by its own
    run, and the owner's 2026-12-12 directive is 30 days. A folder NAMED on the
    command line is exempt (an explicit ask is deliberate, and the citation and
    sums guards still apply)."""
    result = {"folder": adir.name, "path": str(adir), "verdict": None, "reason": "",
              "bytes": 0, "files": 0, "age_days": 0.0, "tomb": None}
    if not adir.is_dir():
        result["verdict"] = "refuse-missing"
        result["reason"] = "folder does not exist"
        return result
    stats = folder_stats(adir)
    result["bytes"] = stats["bytes"]
    result["files"] = stats["files"]
    result["age_days"] = round(folder_age_days(adir, now), 1)
    # 1. SHA256SUMS verify (before the age check: a young folder with a broken
    # checksum must still report refuse-sums, not hide it behind refuse-young)
    sums_ok, sums_detail = verify_sums(adir)
    if not sums_ok:
        result["verdict"] = "refuse-sums"
        result["reason"] = sums_detail
        return result
    # 2. retention age (named folders are exempt; see docstring)
    if older_than_days > 0 and adir.name not in _NAMED_FOLDERS and result["age_days"] < older_than_days:
        result["verdict"] = "refuse-young"
        result["reason"] = ("younger than the %g-day retention rule (age %.1f days); "
                            "retire it on a later run" % (older_than_days, result["age_days"]))
        return result
    # 3. current-run guard
    cur = current_archive(agent, now)
    if cur is not None and cur.resolve() == adir.resolve():
        result["verdict"] = "refuse-current"
        result["reason"] = "this is the folder the most recent sweep run wrote (age %.1f days < 7); " \
                           "it may still be needed" % result["age_days"]
        return result
    # 4. citation check (fail closed)
    is_cited, cstats = citation_check(sweep, adir, now, agent)
    if is_cited:
        result["verdict"] = "refuse-cited"
        hits = cstats.get("hits", 0)
        sources = cstats.get("sources", [])
        result["reason"] = "cited in %d durable record(s): %s" % (
            hits, "; ".join(sources[:3]) if sources else "scan could not be verified")
        return result
    # retire
    result["verdict"] = "retire"
    result["reason"] = "not cited, SHA256SUMS verified, not the current run"
    if not apply:
        return result
    # move aside + tombstone receipt + decision log
    from _paths import PROJECT_ROOT, agent_dir
    graveyard = Path(PROJECT_ROOT) / "core" / "logs" / "scratch-graveyard"
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now))
    # one tomb base per folder, so two folders retired in the same second each keep
    # their own RECEIPT.md; the run stamp stays last for the sweep's RETIRE_TOMB_RE
    tomb_base = graveyard / ("scratch-retire-%s-%s-%s" % (agent, adir.name, stamp))
    tomb_path = tomb_base / adir.name
    sums_hash = sha256sums_hash(adir)       # before the move: afterwards the folder is gone
    try:
        tomb_base.mkdir(parents=True, exist_ok=True)
        shutil.move(str(adir), str(tomb_path))
    except (OSError, shutil.Error) as e:
        result["verdict"] = "refuse-move"
        result["reason"] = "move failed: %s" % e
        return result
    write_tombstone_receipt(tomb_base, adir, stats, sums_hash, agent, now, is_cited)
    temp_dir = agent_dir(agent) / "temp"
    log_retirement(temp_dir, adir.name, stats, tomb_path, agent, now)
    result["tomb"] = str(tomb_path)
    return result


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Retire a temp/scratch-archive-* folder (g-378-18201). "
                    "Dry run is the default; --apply moves the folder aside.")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"),
                    help="agent whose temp/ to retire from (default $MIND_AGENT)")
    ap.add_argument("folders", nargs="*", help="specific scratch-archive-* folder names; "
                    "when none, every temp/scratch-archive-* folder is considered")
    ap.add_argument("--apply", action="store_true",
                    help="move retired folders into the graveyard (default: list only)")
    ap.add_argument("--older-than-days", type=float, default=30.0,
                    help="retention rule (g-378-18297): a discovered folder younger than this "
                         "many days gets refuse-young (default 30; 0 disables the age filter). "
                         "Folders named on the command line are exempt.")
    ap.add_argument("--format", choices=("human", "json"), default="human")
    return ap


# Set by main() for the run's duration: folder names the caller put on the command
# line. retire_folder exempts them from the retention age (an explicit ask is
# deliberate; the citation and sums guards still apply). A module global keeps the
# existing retire_folder(adir, agent, now, sweep, apply=...) call shape intact for
# every current caller and test.
_NAMED_FOLDERS: set[str] = set()


def main(argv: list[str] | None = None, *, now: float | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.agent:
        print("scratch-archive-retire: no --agent and $MIND_AGENT is unset", file=sys.stderr)
        return 3
    from _paths import agent_dir
    now = now if now is not None else time.time()
    adir = agent_dir(args.agent)
    temp_dir = adir / "temp"
    sweep = _load_sweep()
    # which folders
    if args.folders:
        _NAMED_FOLDERS.clear()
        _NAMED_FOLDERS.update(args.folders)
        targets = []
        for name in args.folders:
            if not ARCHIVE_RE.match(name):
                # a bare temp/scratch-archive-<stamp> name only: no path, no "..", so a
                # named folder can never reach outside temp/
                print("scratch-archive-retire: %s is not a scratch-archive-<stamp> folder name "
                      "directly under %s" % (name, temp_dir), file=sys.stderr)
                return 3
            p = temp_dir / name
            if not p.is_dir():
                print("scratch-archive-retire: %s is not a directory under %s" % (name, temp_dir),
                      file=sys.stderr)
                return 3
            targets.append(p)
    else:
        targets = discover_archive_dirs(temp_dir)
    if not targets:
        print("scratch-archive-retire: no temp/scratch-archive-* folders found under %s" % temp_dir,
              file=sys.stderr)
        return 0
    results = []
    for t in targets:
        r = retire_folder(t, args.agent, now, sweep, apply=args.apply,
                          older_than_days=args.older_than_days)
        results.append(r)
    # render
    as_json = args.format == "json"
    if not as_json:
        mode = "APPLY" if args.apply else "DRY RUN (nothing changed)"
        print("scratch-archive-retire: %s, agent %s, %d folder(s)" % (mode, args.agent, len(results)))
        for r in results:
            line = "  %-40s %10d B (%6.1f MiB)  %5.1f days  %s" % (
                r["folder"], r["bytes"], r["bytes"] / MIB, r["age_days"], r["verdict"])
            if r["reason"]:
                line += ": " + r["reason"]
            if r.get("tomb"):
                line += "\n    -> moved to %s" % r["tomb"]
            print(line)
        retired = [r for r in results if r["verdict"] == "retire"]
        print("\n%d retire, %d refused" % (len(retired), len(results) - len(retired)))
        if not args.apply:
            print("dry run: nothing changed. --apply to move aside.")
    doc = {"mode": "APPLY" if args.apply else "DRY RUN", "agent": args.agent,
           "at": utc_stamp(now), "results": results,
           "retired": sum(1 for r in results if r["verdict"] == "retire"),
           "refused": sum(1 for r in results if r["verdict"].startswith("refuse"))}
    if as_json:
        print(json.dumps(doc))
    refused = any(r["verdict"].startswith("refuse-") for r in results)
    return 4 if (args.apply and refused) else 0


if __name__ == "__main__":
    sys.exit(main())