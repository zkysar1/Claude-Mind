"""Changelog appends for the daemon's write path.

Mirrors `_fileops.append_changelog` schema AND locking exactly so daemon-
written entries are indistinguishable from fallback-path entries.

Schema (one JSONL line per write to base_dir/changelog.jsonl):
    {
      "timestamp": "<local ISO, second precision>",
      "agent": "<X-Mind-Agent value or 'system'>",
      "file": "<path relative to base_dir with forward slashes, or absolute if not relative>",
      "action": "create" | "edit" | "delete" | "restore",
      "summary": "<one-line description>",
      "lines_changed": <int>,
    }
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import file_locks

# file_locks puts core/scripts on sys.path. _fileops owns the one scratch predicate and the one spelling of a
# row's file field, so this twin imports them rather than restating them (, , rb-3733: a
# restated mirror rots).
from _fileops import changelog_rel_path, is_session_scratch_path  # noqa: E402


def append(base_dir: Path, agent_name: str, file_path: Path,
           action: str, summary: str = "", lines_changed: int = 0) -> None:
    """Append a changelog entry to `<base_dir>/changelog.jsonl`.

    Best-effort: write failures (full disk, permission) are swallowed so
    they don't propagate up and mask the underlying user-visible write.
    Mirrors _fileops.append_changelog's behaviour, including its skip: a write
    under session scratch (`_fileops.is_session_scratch_path`) appends nothing.

    CRITICAL: holds `changelog.lock` across the append (file_locks.locked
    uses path.with_suffix('.lock'), matching _fileops). Two writers — two
    daemon threads OR a daemon thread alongside a fallback-path direct-
    python writer — serialise on the same lock file. Without it, partial-
    line interleaving across OS page boundaries can produce corrupt JSONL
    on Windows (g-240-78, original incident: schema-drift-sweep crashed
    parsing torn lines). Do not "simplify" by dropping the lock.
    """
    base_dir = Path(base_dir)
    changelog = base_dir / "changelog.jsonl"

    rel_path = changelog_rel_path(base_dir.resolve(), file_path)

    if is_session_scratch_path(rel_path):
        return

    entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": agent_name,
        "file": rel_path,
        "action": action,
        "summary": summary,
        "lines_changed": lines_changed,
    }

    try:
        with file_locks.locked(changelog):
            with changelog.open("a", encoding="utf-8") as f:  # raw-append-guard-exempt: machine-local, owncloud_sync.py _EXCLUDE_NAMES
                f.write(json.dumps(entry, ensure_ascii=True) + "\n")
    except OSError:
        pass
