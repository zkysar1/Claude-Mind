#!/usr/bin/env python3
"""Archive a goal's prior outcome_note before a recurring supersede overrides the shrink floor ().

CALLED BY closure-evidence-write.sh, and only on one path: the recurring supersede
composed a note below field-shrink-guard's floor (25% of the prior note), the
provenance grant for replacing that note holds, and the script is about to retry
the write with --override-shrink. This file is the archive-before-delete half of
that override: the prior note is copied out of the record, and read back, BEFORE
anything is replaced. A lesson that lives only in a hand-written note is not
recoverable from a snapshot pointer (guard-3230), so the copy is a readable file.

SINK. The same file goal-field-append.py's note rotation writes
(`audit-reports/goal-note-archive/<goal>.<field>.md` under the world dir), so a
reader looks in one place for everything a note-history cut moved off a record.
test_closure_note_archive.py pins the two paths equal. World dir resolution is
MIND_WORLD first, then _paths.WORLD_DIR, the order _paths itself uses.

    py -3 core/scripts/closure-note-archive.py --goal <id> [--field outcome_note] \\
        [--achieved <n>] < note.txt          # invoke with py -3 / python3, NEVER bash

OUTPUT, key=value lines on stdout (shell-friendly, nothing to JSON-decode):
    success (exit 0)   sink=<path>  sha256=<hex of the archived text>  chars=<n>
                       post_mark_chars=<n>
    failure (exit 1)   error=<one line reason>   -- nothing was archived and the
                       caller must not override anything

post_mark_chars is the length of the text AFTER the note's last provenance mark
line. The supersede grant covers text up to that mark; whatever follows was
written by hand after the grant was given, and the caller says so aloud.

IDEMPOTENT ON RETRY. A retry of a failed override finds its own header (the
sha256 of the same text) and does not append a second copy; the read-back still
runs against the copy already there.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import sys
from pathlib import Path

AUTO_MARK = "[closure-evidence:auto]"
DEFER_MARK = "[closure-evidence:deferred]"
# The full written shape closure-evidence-write.sh's _ce_marker_ach requires. A
# line that only starts with a token is prose that mentions it, not a mark.
WRITTEN_SHAPE = " by closure-evidence-write.sh (achievedCount="


def world_dir() -> Path:
    env = os.environ.get("MIND_WORLD")
    if env:
        return Path(os.path.abspath(env))
    from _paths import WORLD_DIR  # resolved per-agent; never derived by hand
    if WORLD_DIR is None:
        raise RuntimeError("the world dir is unresolved (no MIND_WORLD, no configured world path)")
    return Path(WORLD_DIR)


def sink_path(goal_id: str, field: str) -> Path:
    d = world_dir() / "audit-reports" / "goal-note-archive"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{goal_id}.{field}.md"


def post_mark_chars(text: str) -> int:
    """Chars after the LAST provenance mark line; 0 when the note carries no mark."""
    lines = text.split("\n")
    last = -1
    for i, line in enumerate(lines):
        if (line.startswith(AUTO_MARK) or line.startswith(DEFER_MARK)) and WRITTEN_SHAPE in line:
            last = i
    if last < 0:
        return 0
    return len("\n".join(lines[last + 1:]).strip())


def archive(goal_id: str, field: str, text: str, achieved: str) -> dict:
    """Append `text` to the sink, fsync, read it back. Raises on any doubt."""
    sink = sink_path(goal_id, field)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    stamp = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    header = (f"\n\n<!-- superseded {stamp} from {goal_id}.{field}: {len(text)} chars, "
              f"sha256 {sha}; replaced at occurrence achievedCount={achieved or 'unknown'} "
              f"by closure-evidence-write.sh (g-115-9996) -->\n")
    payload = (header + text + "\n").encode("utf-8")
    before = sink.read_bytes() if sink.exists() else b""
    already = f"sha256 {sha};".encode("utf-8") in before and text.encode("utf-8") in before
    if not already:
        with sink.open("ab") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    # A write that returned is not a write that landed: confirm by an independent
    # read of the file, on content (the bytes just written), not on size.
    back = sink.read_bytes()
    if already:
        if text.encode("utf-8") not in back:
            raise RuntimeError("the archived copy found for this text could not be read back")
    elif len(back) <= len(before) or not back.endswith(payload):
        raise RuntimeError("the archive read-back did not match what was written")
    return {"sink": str(sink), "sha256": sha, "chars": len(text),
            "post_mark_chars": post_mark_chars(text)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--field", default="outcome_note")
    ap.add_argument("--achieved", default="")
    args = ap.parse_args(argv)
    # Strict decode: a note that is not valid UTF-8 is not archived, and the
    # caller then does not override anything.
    try:
        text = sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError as exc:
        print(f"error=the note on stdin is not valid UTF-8 ({exc.reason})")
        return 1
    if not text.strip():
        print("error=the note to archive is empty, so there is nothing to archive")
        return 1
    try:
        res = archive(args.goal, args.field, text, args.achieved)
    except Exception as exc:  # noqa: BLE001 - fail CLOSED: any doubt means nothing is overridden
        print("error=" + " ".join(f"{type(exc).__name__}: {exc}".split()))
        return 1
    for key in ("sink", "sha256", "chars", "post_mark_chars"):
        print(f"{key}={res[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
