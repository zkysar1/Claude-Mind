"""_context_budget_read.py: the ONE shared resolver of a session's context-budget reading.

WHY. `context-budget-status.py` writes the reading of whichever session's status
line fired last into the agent-wide `agents/<agent>/session/context-budget.json`,
and a copy into the session's own `sessions/<SID>/context-budget.json` only when
that session dir already exists (g-378-19367, carrying commit 40b10f27db's banner
rule). One agent runs several sessions on one box (a worker Body beside an
assistant seat), so the agent-wide file is the LAST WRITER's reading, not this
session's. `context-budget-banner.sh` already carries the fix for its own output;
this module carries the same rule for every OTHER reader, so the rule lives in one
place instead of being transcribed into each consumer (guard-2676).

THE RULE (same three steps the banner runs):
  1. If a session id is known (caller passes `sid`, else `$MIND_SID`), look for
     the per-session copy `agents/<agent>/sessions/<SID>/context-budget.json`.
  2. If that copy exists, read IT — it is this session's own reading.
  3. Otherwise fall back to the agent-wide file, and REFUSE it when it is stamped
     with another session's id (`session_id` field set and != this sid): a caller
     that knows its session and found no copy of its own must not take another
     session's reading for its own.

WHAT IT DOES NOT DO. It does not decide anything — no zone is "too tight", no
meter is dropped here. It resolves WHICH file is this session's reading and hands
back its parsed JSON, or `None` when there is no readable reading for this session
(no file, unreadable file, or another session's stamped reading). Every consumer
keeps its own fail-open behaviour on `None`.

The `session_id` field is optional (an older writer may not stamp it), so a
reading that names no session is used as before — only a reading that names
ANOTHER session is refused.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

BUDGET_NAME = "context-budget.json"
SESSIONS_DIRNAME = "sessions"


def _is_path_segment(sid) -> bool:
    """True when sid is a string that can name one directory under sessions/."""
    if not sid or not isinstance(sid, str):
        return False
    return not (any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid)


def resolve_budget_path(agent_dir, sid=None) -> Path | None:
    """The path of this session's budget reading, or None when there is none.

    Prefers the per-session copy when the session has one; falls back to the
    agent-wide file only when the session has no copy of its own. A caller that
    passes no sid (and has no `$MIND_SID`) gets the agent-wide path unchanged.
    """
    if agent_dir is None:
        return None
    base = Path(agent_dir)
    sid = sid if sid is not None else os.environ.get("MIND_SID", "")
    sid = sid.strip() if isinstance(sid, str) else ""
    if sid and _is_path_segment(sid):
        per_session = base / SESSIONS_DIRNAME / sid / BUDGET_NAME
        if per_session.is_file():
            return per_session
    return base / "session" / BUDGET_NAME


def read_budget(agent_dir, sid=None) -> dict | None:
    """This session's budget reading as a dict, or None when there is none.

    Returns None when: no path resolves; the file is missing or unreadable; or
    the resolved file is the agent-wide copy stamped with ANOTHER session's id
    while a session id was supplied. A reading with no `session_id` stamp is
    returned as-is (an older writer that names no session).
    """
    path = resolve_budget_path(agent_dir, sid)
    if path is None or not path.is_file():
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except Exception:
        return None
    if not isinstance(doc, dict):
        return None
    sid = sid if sid is not None else os.environ.get("MIND_SID", "")
    sid = sid.strip() if isinstance(sid, str) else ""
    if sid and _is_path_segment(sid):
        theirs = doc.get("session_id")
        if theirs and theirs != sid:
            # The agent-wide copy holds another session's reading; refuse it.
            return None
    return doc


def read_zone(agent_dir, sid=None) -> str | None:
    """This session's budget `zone`, or None when there is no usable reading."""
    doc = read_budget(agent_dir, sid)
    if doc is None:
        return None
    zone = doc.get("zone")
    return zone if isinstance(zone, str) and zone else None