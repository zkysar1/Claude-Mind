"""Where Claude Code keeps its session records on this machine ().

One session is one file, ``<settings folder>/projects/<project>/<session id>.jsonl``. The settings
folder is ``~/.claude`` unless the session was started with ``CLAUDE_CONFIG_DIR``, which a machine
with several seats uses to give each seat its own login (``~/.claude-<seat>``). The variable is in
that session's own environment only: a timer, the daemon and every other seat run without it.

So there are two questions, and a reader has to know which one it asks:

  * "which folder is MY session's?"      -> ``seat_config_dir()``
  * "what records does this machine have?" -> ``records_roots()`` and the two finders built on it.
    They read every ``~/.claude*`` folder that holds records, whoever asks.

This is the only place in core/scripts that builds these paths; ``test_claude_records.py`` fails on
a second one. Ten readers built ``~/.claude/projects`` themselves until 2026-12-28, so on a machine
whose seats use their own folders the transcript archive never received a record, and the liveness
reader answered "no transcript" for a loop that was running.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Optional

_SID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{7,63}")


def _moved_dir() -> Optional[Path]:
    """The settings folder this process's environment names, or None."""
    name = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(name).expanduser() if name else None


def seat_config_dir() -> Path:
    """The settings folder of the session this process belongs to."""
    return _moved_dir() or Path.home() / ".claude"


def records_root(config_dir) -> Path:
    """The records of one settings folder."""
    return Path(config_dir) / "projects"


def records_roots(home: Optional[Path] = None) -> List[Path]:
    """The records folder of every settings folder on this machine: the default one first, then this
    session's own, then each further ``~/.claude*``. One folder under two names counts once; one this
    user may not look into is passed over (``os.path.isdir`` says no where ``Path.is_dir`` raises)."""
    base = Path(home) if home else Path.home()
    out, seen = [], set()
    for folder in [base / ".claude", _moved_dir(), *sorted(base.glob(".claude*"))]:
        if folder is None:
            continue
        root = records_root(folder)
        real = os.path.realpath(root)
        if real not in seen and os.path.isdir(root):
            seen.add(real)
            out.append(root)
    return out


def project_slug(project_root) -> str:
    """The folder name Claude Code makes from a project path: every character that is no letter and
    no digit becomes ``-`` (``/opt/my_repo`` -> ``-opt-my-repo``, ``C:/my-repo`` -> ``C--my-repo``)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(project_root))


def project_dirs(project_root) -> List[Path]:
    """One project's records folder in every settings folder that has it. When none has it, the
    default path alone, so that a reader can name what is missing."""
    slug = project_slug(project_root)
    found = [root / slug for root in records_roots() if os.path.isdir(root / slug)]
    return found or [records_root(Path.home() / ".claude") / slug]


def find_records(sid: str) -> List[Path]:
    """Every copy of one session's record on this machine, the last written one first. It is matched
    by the session id alone, so the name made from the project path is never guessed."""
    if not _SID_RE.fullmatch(sid or ""):
        return []
    hits = []
    for root in records_roots():
        for path in root.glob("*/%s.jsonl" % sid):
            try:
                hits.append((path.stat().st_mtime, path))
            except OSError:  # gone since the folder was listed
                continue
    return [path for _, path in sorted(hits, key=lambda h: h[0], reverse=True)]
