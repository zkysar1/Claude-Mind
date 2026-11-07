"""One timestamped line for every child that died at start with 0xC0000142.

STATUS_DLL_INIT_FAILED is Windows refusing to start a child at all, so a gate that
fails open on a spawn error did not run, and nothing counted how often that
happens (g-115-14283). A caller hands note_child_exit() the exit code of a child it
just ran. The matching code appends one line to a box-local log, and per_day() is
the rate: `bash core/scripts/spawn-failures.sh`.

parent_alive sits beside each line because the count mixes two populations: a child
of an orphaned process fails this way while the rest of the box spawns normally
(guard-7847), and an exhausted box fails every parent alike.

note_child_exit() spawns nothing and never raises. It runs on the path where
spawning is what just failed, inside gates that have to fail open.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

DLL_INIT_FAILED = 3221225794       # unsigned, as subprocess reports it
DLL_INIT_FAILED_SIGNED = -1073741502  # the same code read as a C int

LOG_PATH = Path(__file__).resolve().parents[1] / "logs" / "spawn-failures.jsonl"

# Same shape as bash-inject-misses.jsonl: bounded, never a growing file. Larger,
# because the reader wants days and one bad hour can write hundreds of lines.
_LOG_ROTATE_BYTES = 1_000_000
_LOG_KEEP_LINES = 4_000
_COMMAND_HEAD_WORDS = 3
_COMMAND_HEAD_CHARS = 120


def _parent_alive():
    """True, False, or None when this platform cannot tell."""
    try:
        from tree_lock import _pid_alive
        return _pid_alive(os.getppid())
    except Exception:
        return None


def _rotate(path: Path) -> None:
    if path.exists() and path.stat().st_size > _LOG_ROTATE_BYTES:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines[-_LOG_KEEP_LINES:]) + "\n")


def note_child_exit(returncode, caller: str, argv) -> None:
    """Record `returncode` when it is the spawn failure. Any other code is a no-op."""
    if returncode not in (DLL_INIT_FAILED, DLL_INIT_FAILED_SIGNED):
        return
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _rotate(LOG_PATH)
        words = [str(a) for a in list(argv)[:_COMMAND_HEAD_WORDS]]
        record = {
            "ts": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            "caller": caller,
            "command": " ".join(words)[:_COMMAND_HEAD_CHARS],
            "exit_code": returncode,
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
            "parent_alive": _parent_alive(),
        }
        with open(LOG_PATH, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(record) + "\n")
    except Exception:  # a diagnostic must never change what its caller does
        pass


def per_day(log_path=None) -> dict:
    """{UTC date: {"total", "parent_dead"}}, oldest first. A torn line is not counted."""
    path = Path(log_path) if log_path else LOG_PATH
    days: dict = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
            day = days.setdefault(record["ts"][:10], {"total": 0, "parent_dead": 0})
        except (ValueError, KeyError, TypeError):
            continue
        day["total"] += 1
        day["parent_dead"] += record.get("parent_alive") is False
    return dict(sorted(days.items()))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Spawn failures recorded on this box, per UTC day.")
    ap.add_argument("--log", default=None, help="the log to read; default: this box's")
    args = ap.parse_args(argv)
    if args.log:
        from _path_helpers import normalize_msys_path
        path = Path(normalize_msys_path(args.log))
    else:
        path = LOG_PATH
    if not path.exists():
        print(f"no log at {path}: no wired caller has seen a spawn failure on this box")
        return 0
    days = per_day(path)
    for day, row in days.items():
        print(f"{day}  {row['total']}  (parent dead: {row['parent_dead']})")
    print(f"total  {sum(row['total'] for row in days.values())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
