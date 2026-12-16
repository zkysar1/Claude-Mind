#!/usr/bin/env python3
"""Show what a goal store write did in one line, not in the goal record it echoes.

A successful aspirations-update-goal.sh or aspirations-complete-by.sh prints the
whole goal record as indent=2 JSON. A close makes one to seven such writes. Measured
2026-11-28 over 24 h on worker Bodies (g-115-16444): the echoes were 90 to 98% of
every landed close's output, 5 to 22 KB of it, and a close whose output passed the
tool-output cap was shown to its caller as its first ~2,000 characters only, so the
close's verdict at its end (CLOSE LANDED, or the NEXT step) never reached the caller.

stdin: one write's captured output, stderr merged in or not. stdout: every line that
is not part of a top-level goal record, unchanged and in order (warnings, refusal
text, notes), then, with --expect-status, one line per record removed:

    <label> <id> status=<status> (goal record not shown: <N> bytes)

or, when the record does not carry the status that was written, a WARNING line: a
write can answer success and leave the field as it was (guard-5066), and the record
was the only place that showed it. Without --expect-status a removed record prints
nothing: the caller reports the write in its own line.

Only an object that opens on a line that is exactly "{", closes on the next line
that is exactly "}", parses, and carries an id and a status is removed. A trailing
CR on those two lines is ignored: a native Windows python prints the record with
CRLF line ends. Anything
else is printed unchanged, so this never hides output that is not a goal record.
Always exits 0: the caller has already judged the write by its exit code.
"""
from __future__ import annotations

import argparse
import json
import sys


def split_records(text: str) -> tuple[list[str], list[tuple[dict, int]]]:
    """The lines to keep, and each goal record removed with its size in bytes."""
    lines = text.split("\n")
    kept: list[str] = []
    records: list[tuple[dict, int]] = []
    i = 0
    while i < len(lines):
        if lines[i].rstrip("\r") == "{":
            end = next((j for j in range(i + 1, len(lines)) if lines[j].rstrip("\r") == "}"), None)
            if end is not None:
                block = "\n".join(lines[i:end + 1])
                try:
                    obj = json.loads(block)
                except ValueError:
                    obj = None
                if isinstance(obj, dict) and (obj.get("id") or obj.get("goal_id")) and "status" in obj:
                    records.append((obj, len(block.encode("utf-8")) + 1))
                    i = end + 1
                    continue
        kept.append(lines[i])
        i += 1
    while kept and kept[-1] == "":
        kept.pop()
    return kept, records


def digest(text: str, label: str, expect_status: str | None) -> list[str]:
    kept, records = split_records(text)
    out = list(kept)
    if expect_status is None:
        return out
    for goal, size in records:
        gid = goal.get("id") or goal.get("goal_id")
        status = goal.get("status")
        if status != expect_status:
            out.append(
                f"{label} WARNING: {gid} reads status={status} after a write of "
                f"status={expect_status}. A write can answer success and leave the field "
                "as it was (guard-5066): read the goal back before going on."
            )
        else:
            out.append(f"{label} {gid} status={status} (goal record not shown: {size} bytes)")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--label", required=True, help="prefix for the lines this prints")
    ap.add_argument("--expect-status", default=None,
                    help="the status the write set; prints one line per record removed")
    args = ap.parse_args(argv)
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    out = digest(text, args.label, args.expect_status or None)
    if out:
        sys.stdout.buffer.write(("\n".join(out) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
