#!/usr/bin/env python3
"""Orchestrator Phase -0.5d: print self.md and program.md only when not in context.

The loop Read agents/<agent>/self.md (52-58 KB) and cat world/program.md at the
top of EVERY iteration, though what they restore is lost only at a compaction or
a new session. This prints each identity file (Scope.identity_files) the caller
must Read, one absolute path a line, and prints nothing for a file that is both:

  1. held as a WHOLE Read in this session's context-reads tracker, the one the
     digest loaders use: cleared at compaction (precompact-checkpoint.sh,
     sessionstart-orchestrator.sh Step 2.9) and empty for a new session; and
  2. byte-identical to what it was when this loader last printed it (a sha256
     kept beside the tracker and cleared with it, so a helper's Read after a
     compaction never stands in for the caller's), so an edit by any tool or agent
     re-arms the read even where no Edit hook saw it.

A file that fails test 2 is also dropped from the tracker, so only a real Read
re-arms it. A missing or empty file is skipped, as Phase -0.5d always did. A
ranged Read never counts as whole. On any error every existing file is printed:
fail open to the old every-iteration read.

Usage: load-identity.sh [--session-id SID]   (default $MIND_SID)
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import context_reads as engine


def _present(scope):
    """Identity files that exist and are non-empty, as normalized paths."""
    return [engine.normalize_path(p) for p in scope.identity_files
            if os.path.isfile(p) and os.path.getsize(p) > 0]


def to_read(scope, session_id=None):
    """Paths the caller must Read now. Raises on a tracker it cannot use."""
    tracker = engine.tracker_path(scope, session_id)
    if tracker is None:
        raise RuntimeError("no context-reads tracker for this agent")
    full, _partial = engine.read_tracker_split(scope, session_id=session_id)
    stamps_file = engine.identity_stamps_path(tracker)
    try:
        stamps = json.loads(stamps_file.read_text(encoding="utf-8"))
        if not isinstance(stamps, dict):
            stamps = {}
    except (OSError, ValueError):
        stamps = {}
    out = []
    for path in _present(scope):
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if path in full and stamps.get(path) == digest:
            continue
        if path in full:
            engine.remove_from_tracker(scope, path, session_id)
        stamps[path] = digest
        out.append(path)
    if out:
        tmp = stamps_file.with_name(stamps_file.name + ".tmp")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(stamps, sort_keys=True), encoding="utf-8")
        os.replace(tmp, stamps_file)
    return out


def load(scope, session_id=None):
    """(paths, note): to_read, or every present file plus a note on any error."""
    try:
        return to_read(scope, session_id), ""
    except Exception as exc:  # noqa: BLE001 - fail open to reading identity
        return _present(scope), f"[load-identity] {exc!r}: printing every identity file\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session-id", default=None, help="session id (default $MIND_SID)")
    args = parser.parse_args(argv)
    from _paths import PROJECT_ROOT, WORLD_DIR, AGENT_DIR, AGENT_NAME
    scope = engine.Scope(project_root=PROJECT_ROOT, world_dir=WORLD_DIR,
                         agent_dir=AGENT_DIR, agent_name=AGENT_NAME)
    paths, note = load(scope, args.session_id or os.environ.get("MIND_SID") or None)
    if note:
        sys.stderr.write(note)
    sys.stdout.write("".join(p + "\n" for p in paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
