#!/usr/bin/env python3
"""wm_temp_hygiene.py - who left a working-memory temp behind, and the sweep that clears it.

THE GAP (g-115-13517 measured it; g-115-15985 closes it). Both working-memory writers,
wm.write_yaml and the daemon's wm_write._write_wm, publish through a per-writer temp
(<target>.<8 chars>.tmp, from mkstemp) and unlink it in an except-BaseException block.
That block does not run when the process is killed: SIGTERM and SIGKILL leave the temp on
disk (SIGINT raises, so it is cleaned). Nothing recorded who made the temp and nothing
removed it: a 10,559,611-byte temp sat beside a live working-memory.yaml for five days,
with no process to name and no sweeper to remove it.

THE LOG. record_create and record_done append one JSON row when the writer makes its temp
and one when it renames or unlinks it, to the machine-local core/logs/wm-temp-creators.jsonl
(core/logs/ is git-ignored and never synced). A create row with no done row, whose writer is
gone, is the orphan's creator: it names the pid, the parent pid, the command and the call
chain. Neither call can raise or hold up a write.
  SIZE CAP (guard-586). Past MAX_LOG_BYTES the log is COMPACTED, not truncated to its last N
  rows: a busy box writes thousands of temps a day, so a truncate would drop an orphan's row
  within hours, and that row is the one the log exists for. Compaction drops every
  create/done pair and keeps the create rows that have no done row, newest KEEP_ORPHANS.
  A row lost to a compaction racing another process's append loses only the diagnosis,
  never data: the temp is on disk whether or not its row is.

THE SWEEP archives, verifies, removes and reads back one agent's orphans:
  SET, by inclusion (guard-7402): regular files in the agent's cross-session state dir and in
  each of its per-session dirs whose WHOLE name matches TEMP_RE, mkstemp's shape for a
  working-memory temp. A symlink, a directory or any other name is never touched.
  AGE GATE, default 120 minutes (the longest write POST measured was 139.97 s), refused
  below MIN_AGE_MINUTES: a gate under the longest write turns the sweep into the thing that
  deletes a live write.
  ARCHIVE (archive-before-delete): <agent>/temp/wm-temp-sweep-<UTC>-<pid>/ holds
  .archive-marker, written FIRST so the temp purge keeps the directory; one gzip per temp;
  and RECEIPT.json: the enumeration with sha256, the creator row of each temp, the result
  for each, and how to restore. HOW MUCH OF EACH TEMP IS KEPT: all of it. The sha256 in the
  receipt covers the whole file, so only a whole copy can be verified against it, and a
  partial dump is diagnosed from where it stops. Measured 2026-11-25 on a live working
  memory: 3,967,638 bytes gzip to 1,535,269 (38.7%), so the whole 10.5 MB orphan that
  prompted this costs about 4 MB, and an orphan is rare.
  VERIFY, then DESTROY (guard-5670): each archive is read back and compared on bytes and
  sha256 with the enumeration; at destroy time each temp is re-hashed and removed only if it
  still matches its archived copy, so a temp that changed since is left and reported. A last
  read-back confirms the removed paths are gone and their archives still read.
  DRY-RUN unless --apply.

CALLERS: housekeeping-tick lane W runs it with --apply on every executed tick for the bound
agent (a temp lives on the box that made it, so the caller must run per box); by hand:
  py -3 core/scripts/wm_temp_hygiene.py sweep --agent <name> [--apply]

Exit: 0 swept, partial, nothing to sweep or dry run (the JSON status says which); 1 nothing
could be archived, so nothing was removed; 2 usage.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

LOG_NAME = "wm-temp-creators.jsonl"
# core/logs/ is box-local and git-ignored. A test or a child process repoints this global.
LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / LOG_NAME
MAX_LOG_BYTES = 256 * 1024
KEEP_ORPHANS = 200
# mkstemp's own shape: prefix "<target name>.", eight characters of [a-z0-9_], suffix ".tmp".
TEMP_RE = re.compile(r"^working-memory\.yaml\.[a-z0-9_]{8}\.tmp$")
DEFAULT_AGE_MINUTES = 120.0
MIN_AGE_MINUTES = 10.0
MARKER_TEXT = "wm_temp_hygiene sweep archive: RECEIPT.json names what was archived and how to restore\n"
_CHUNK = 1 << 20
_LOG_LOCK = threading.Lock()


def _utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# -- the creator log ---------------------------------------------------------

def _via(skip: int, depth: int = 3) -> list[str]:
    """The call chain above the writer, as module.function names: it names the endpoint or
    command that was writing when the process died."""
    names: list[str] = []
    try:
        frame = sys._getframe(skip)
        while frame is not None and len(names) < depth:
            names.append(f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_name}")
            frame = frame.f_back
    except Exception:  # noqa: BLE001 - a diagnostic must not fail the write it describes
        pass
    return names


def _compact(path: Path) -> None:
    """Over the cap: keep the create rows that have no done row, newest KEEP_ORPHANS."""
    tmp = path.with_name(f"{path.name}.compact-{os.getpid()}.tmp")
    try:
        rows = []
        for line in path.read_bytes().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append((line, row))
        done = {r.get("tmp") for _, r in rows if r.get("ev") == "done"}
        keep = [ln for ln, r in rows if r.get("ev") == "create" and r.get("tmp") not in done]
        tmp.write_bytes(b"".join(ln + b"\n" for ln in keep[-KEEP_ORPHANS:]))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _append(row: dict) -> None:
    """Append one row, compacting past the cap. Swallows every Exception."""
    try:
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
        with _LOG_LOCK:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(LOG_PATH, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, line)
                size = os.fstat(fd).st_size
            finally:
                os.close(fd)
            if size > MAX_LOG_BYTES:
                _compact(LOG_PATH)
    except Exception:  # noqa: BLE001 - best-effort by contract
        pass


def record_create(tmp, who: str) -> None:
    """Call right after the writer made its temp. who names the writer."""
    tmp = Path(tmp)
    _append({"ev": "create", "ts": _utc(), "tmp": tmp.name, "dir": str(tmp.parent),
             "pid": os.getpid(), "ppid": os.getppid(), "who": who,
             "cmd": os.path.basename(sys.argv[0] or "")[:60], "via": _via(3)})


def record_done(tmp, outcome: str) -> None:
    """Call when the temp is renamed over its target ('renamed'), unlinked by its writer
    ('unlinked') or removed by the sweep ('swept')."""
    _append({"ev": "done", "ts": _utc(), "tmp": Path(tmp).name, "pid": os.getpid(), "outcome": outcome})


def creator_of(name: str) -> dict | None:
    """The newest create row for the temp called name, or None: it was made before the
    log existed, or its row was compacted away."""
    try:
        lines = LOG_PATH.read_bytes().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("ev") == "create" and row.get("tmp") == name:
            return row
    return None


# -- the sweep ---------------------------------------------------------------

def _sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _archive_one(src: Path, gz_path: Path) -> tuple[str, int]:
    """Stream src into gz_path; return the sha256 and byte count of what was READ from src."""
    h = hashlib.sha256()
    n = 0
    with open(src, "rb") as fin, open(gz_path, "wb") as raw:
        with gzip.GzipFile(filename=src.name, mode="wb", fileobj=raw, mtime=0) as gz:
            for chunk in iter(lambda: fin.read(_CHUNK), b""):
                h.update(chunk)
                n += len(chunk)
                gz.write(chunk)
        raw.flush()
        os.fsync(raw.fileno())
    return h.hexdigest(), n


def _read_back(gz_path: Path) -> tuple[str, int] | None:
    """(sha256, byte count) of what the archive decompresses to; None when it cannot be read."""
    h = hashlib.sha256()
    n = 0
    try:
        with gzip.open(gz_path, "rb") as g:
            for chunk in iter(lambda: g.read(_CHUNK), b""):
                h.update(chunk)
                n += len(chunk)
    except (OSError, EOFError, zlib.error):
        return None
    return h.hexdigest(), n


def _enumerate(dirs, now: float) -> list[dict]:
    found = []
    for d in dirs:
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if not TEMP_RE.match(e.name):
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                found.append({"path": Path(e.path), "bytes": st.st_size, "mtime": st.st_mtime,
                              "age_s": now - st.st_mtime})
    return found


def _describe(n: int, e: dict) -> dict:
    return {"n": n, "path": str(e["path"]), "name": e["path"].name, "bytes": e["bytes"],
            "mtime": _utc(e["mtime"]), "age_minutes": round(e["age_s"] / 60.0, 1),
            "creator": creator_of(e["path"].name)}


def _write_json(path: Path, doc: dict) -> None:
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(doc, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    os.replace(part, path)


def _destroy(row: dict) -> str:
    """Remove one archived temp, only if it still matches its archived copy."""
    p = Path(row["path"])
    try:
        st = os.lstat(p)
        if not (stat.S_ISREG(st.st_mode) and st.st_size == row["bytes_read"]
                and _sha256_of(p) == row["sha256"]):
            return "changed-since-archive"
        os.unlink(p)
    except FileNotFoundError:
        return "already-gone"
    except OSError as exc:
        return f"destroy-failed: {type(exc).__name__}"
    record_done(p, "swept")
    return "removed"


def _apply(report: dict, eligible: list, dirs, archive_root: Path, gate_s: float,
           agent: str | None, caller: str) -> None:
    entries = report["entries"]
    adir = archive_root / (f"wm-temp-sweep-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
                           f"-{os.getpid()}")
    try:
        adir.mkdir(parents=True)
        (adir / ".archive-marker").write_text(MARKER_TEXT, encoding="utf-8")  # FIRST: the purge keeps the dir
    except OSError as exc:
        report.update(status="archive-failed", error=f"{type(exc).__name__}: {exc}")
        return
    report["archive"] = str(adir)
    report["receipt"] = str(adir / "RECEIPT.json")
    for e, row in zip(eligible, entries):
        row["archive_file"] = f"{row['n']:03d}-{row['name']}.gz"
        gz = adir / row["archive_file"]
        try:
            row["sha256"], row["bytes_read"] = _archive_one(e["path"], gz)
            row["gz_bytes"] = gz.stat().st_size
        except OSError as exc:
            row["result"] = f"archive-failed: {type(exc).__name__}"
            continue
        if row["bytes_read"] != row["bytes"]:
            row["result"] = "changed-during-archive"  # a live writer: left alone
        elif _read_back(gz) != (row["sha256"], row["bytes_read"]):
            row["result"] = "archive-unverified"
        else:
            row["verified"] = True
    receipt = {
        "what": "orphaned working-memory temps, archived and then removed by the wm_temp_hygiene sweep",
        "why": ("a writer killed mid-dump (SIGTERM, SIGKILL) leaves its per-writer temp, and nothing "
                "else removes it (g-115-15985)"),
        "at": _utc(), "by": {"caller": caller, "agent": agent, "pid": os.getpid()},
        "pattern": TEMP_RE.pattern, "age_gate_minutes": gate_s / 60.0,
        "kept_of_each_temp": ("all of it, gzipped: the sha256 here covers the whole file, so only a whole "
                              "copy can be verified against it"),
        "restore": ("gunzip -c <archive_file> > <a scratch path>, then read it. Do NOT put it back beside "
                    "the live working-memory.yaml: a name that matches the pattern is swept again, and a "
                    "temp is never read as the document."),
        "entries": entries,
    }
    _write_json(adir / "RECEIPT.json", dict(receipt, status="archived, removal pending"))
    for row in entries:
        if row.get("verified"):
            row["result"] = _destroy(row)
    for row in entries:
        if row.get("result") == "removed":
            gone = not os.path.lexists(row["path"])
            kept = _read_back(adir / row["archive_file"]) == (row["sha256"], row["bytes_read"])
            row["readback"] = "ok" if gone and kept else f"FAILED gone={gone} archive_intact={kept}"
    seen = {r["path"] for r in entries}
    report["appeared_during_run"] = [str(e["path"]) for e in _enumerate(dirs, time.time())
                                     if e["age_s"] >= gate_s and str(e["path"]) not in seen]
    report["removed"] = sum(1 for r in entries if r.get("result") == "removed")
    report["left_in_place"] = [{"path": r["path"], "result": r["result"]}
                               for r in entries if r.get("result") != "removed"]
    if report["removed"] == len(entries):
        report["status"] = "swept"
    elif not any(r.get("verified") for r in entries):
        report["status"] = "archive-failed"
    else:
        report["status"] = "partial"
    _write_json(adir / "RECEIPT.json", dict(receipt, status=report["status"], removed=report["removed"],
                                            left_in_place=report["left_in_place"]))


def sweep(dirs, archive_root, *, apply: bool = False, age_minutes: float = DEFAULT_AGE_MINUTES,
          now: float | None = None, agent: str | None = None, caller: str = "cli") -> dict:
    """Sweep the working-memory temps in dirs older than age_minutes. Nothing is written
    unless apply; see the module docstring. Returns the report (its status says what happened)."""
    if age_minutes < MIN_AGE_MINUTES:
        raise ValueError(f"age gate {age_minutes} minutes is under the {MIN_AGE_MINUTES} minute floor")
    now = time.time() if now is None else now
    gate_s = age_minutes * 60.0
    found = _enumerate(dirs, now)
    eligible = [e for e in found if e["age_s"] >= gate_s]
    report = {"mode": "apply" if apply else "dry-run", "age_gate_minutes": age_minutes,
              "found": len(found), "younger_than_gate": len(found) - len(eligible),
              "eligible": len(eligible),
              "entries": [_describe(i, e) for i, e in enumerate(eligible, 1)]}
    if not eligible:
        report["status"] = "nothing-to-sweep"
    elif not apply:
        report["status"] = "dry-run"
    else:
        _apply(report, eligible, dirs, Path(archive_root), gate_s, agent, caller)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Working-memory temp hygiene (g-115-15985).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sw = sub.add_parser("sweep", help="archive, verify and remove one agent's orphaned working-memory temps")
    sw.add_argument("--agent", help="agent whose dirs to sweep (default: $MIND_AGENT)")
    sw.add_argument("--age-minutes", type=float, default=DEFAULT_AGE_MINUTES,
                    help=f"only temps at least this old (default {DEFAULT_AGE_MINUTES:g}, floor {MIN_AGE_MINUTES:g})")
    sw.add_argument("--apply", action="store_true", help="archive and remove; without it nothing is written")
    sw.add_argument("--caller", default="cli", help="who ran this, recorded in the receipt")
    args = ap.parse_args(argv)
    agent = args.agent or os.environ.get("MIND_AGENT", "")
    if not agent:
        print("wm_temp_hygiene: no agent: pass --agent or set MIND_AGENT", file=sys.stderr)
        return 2
    if args.age_minutes < MIN_AGE_MINUTES:
        print(f"wm_temp_hygiene: --age-minutes {args.age_minutes:g} is under the {MIN_AGE_MINUTES:g} minute floor",
              file=sys.stderr)
        return 2
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _paths import agent_dir, agent_sessions_root, agent_state_dir
    dirs = [agent_state_dir(agent)]
    try:
        dirs += sorted(p for p in agent_sessions_root(agent).iterdir() if p.is_dir())
    except OSError:
        pass
    report = sweep(dirs, agent_dir(agent) / "temp", apply=args.apply, age_minutes=args.age_minutes,
                   agent=agent, caller=args.caller)
    print(json.dumps(report, sort_keys=True, default=str))
    return 1 if report["status"] == "archive-failed" else 0


if __name__ == "__main__":
    sys.exit(main())
