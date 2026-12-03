#!/usr/bin/env python3
"""session_seen -- what this session was already shown by a recency read, as a per-session ledger of ids.

WHY (2026-12-01). The worker loop's light prime runs its recency half on every re-entry (user directive
g-306-298: no session on entry-time rails). Measured 2026-12-01 on the alpha world, that half printed
106,519 B each time: the guardrail id index (77,415 B) and the ten newest reasoning-bank entries (29,104 B),
nearly all of it the bytes the session had already been shown. A worker with a 131k-token window re-enters
after every compaction, and the worker Bodies that handed goals back with no progress written had a median
of 6 compactions per claim (window 1, 2026-11-28 to 12-01), against 1 for the claims that closed.
With a ledger of the ids a session has seen, a re-entry prints only what is new since the last read and
names what it left out: the "guardrail-index delta" the directive asked for, which the light prime
could not serve until now (core/config/rationale/worker-cycle-preamble.md).

THE LEDGER. agents/<agent>/sessions/<SID>/light-prime-seen-<kind>: a first line '#first-shown <UTC time>',
then one id per line. It is a session file, like the light-prime-done sentinel beside it: no store
write, no counter, no working-memory change.

FAIL OPEN TOWARD MORE OUTPUT. No session to key on, or a ledger that cannot be read, means "nothing
shown yet": the caller prints the whole read. A ledger that cannot be written leaves the next re-entry
printing the whole read again. Nothing here can make a read print less than it should.

SEEN_DIR_ENV is the test seam: a folder that holds the ledgers instead of the session folder.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SEEN_DIR_ENV = "SESSION_SEEN_DIR"
LEDGER_PREFIX = "light-prime-seen-"
HEADER = "#first-shown "


def _warn(msg: str) -> None:
    sys.stderr.write("[session-seen] " + msg + "\n")


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def ledger_path(kind: str) -> Path | None:
    """This session's ledger for `kind`, or None when there is no session folder to key on."""
    override = os.environ.get(SEEN_DIR_ENV, "").strip()
    if override:
        base = Path(override)
    else:
        agent = os.environ.get("MIND_AGENT", "").strip()
        sid = os.environ.get("MIND_SID", "").strip()
        if not agent or not sid:
            return None
        sys.path.insert(0, str(SCRIPT_DIR))
        from _paths import agent_session_dir
        base = agent_session_dir(agent, sid)
    if not base.is_dir():
        return None
    return base / (LEDGER_PREFIX + kind)


def read_ledger(path: Path | None) -> tuple[set, str] | None:
    """(ids seen, time of the first read) or None: no ledger yet, or one that cannot be read."""
    if path is None or not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        _warn(f"cannot read {path} ({type(exc).__name__}); printing the whole read")
        return None
    first = lines[0][len(HEADER):].strip() if lines and lines[0].startswith(HEADER) else "?"
    return {ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")}, first


def write_ledger(path: Path | None, ids, first: str) -> bool:
    """Replace the ledger atomically. False (with a warning) when it cannot be written."""
    if path is None:
        return False
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(HEADER + first + "\n" + "".join(i + "\n" for i in sorted(ids)), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as exc:
        _warn(f"cannot write {path} ({type(exc).__name__}); the next re-entry prints the whole read again")
        return False


def filter_json(text: str, kind: str, reread: str, path: Path | None):
    """(text to print, ledger update or None) for a JSON-array recency read.

    The whole read the first time, then only the records this session has not seen, under a note that
    names the ones left out. The caller writes the update AFTER printing, so a print that fails never
    leaves a ledger claiming the session saw it."""
    try:
        records = json.loads(text)
    except ValueError:
        records = None
    if not isinstance(records, list):
        _warn("the read is not a JSON list; printing it unchanged")
        return text, None
    ids = [str(r["id"]) for r in records if isinstance(r, dict) and r.get("id")]
    if path is None:
        _warn("no session folder to key on; printing the whole read")
        return text, None
    ledger = read_ledger(path)
    if ledger is None:
        return text, (set(ids), now_utc())
    seen, first = ledger
    new = [r for r in records if not (isinstance(r, dict) and str(r.get("id")) in seen)]
    old = [i for i in ids if i in seen]
    note = (f"[light prime] {len(new)} of these {len(records)} newest {kind} entries are new since this "
            f"session last read them (first read {first}Z).")
    if old:
        note += f" Not repeated, shown earlier this session: {' '.join(old)}. Read one again: {reread}"
    return note + "\n" + json.dumps(new, ensure_ascii=False), (seen | set(ids), first)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="command", required=True)
    fj = sub.add_parser("filter-json", help="stdin: a JSON array of records with an 'id'; stdout: what to print")
    fj.add_argument("--kind", required=True, help="ledger name and the noun in the note, e.g. reasoning-bank")
    fj.add_argument("--reread", required=True, help="the command that reads one record again, with <id>")
    args = ap.parse_args(argv)
    path = ledger_path(args.kind)
    out, update = filter_json(sys.stdin.read().rstrip("\n"), args.kind, args.reread, path)
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
    if update is not None:
        write_ledger(path, *update)
    return 0


if __name__ == "__main__":
    sys.exit(main())
