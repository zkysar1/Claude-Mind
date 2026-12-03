"""The owner's own messages in a session that runs the loop (P7, 2026-12-01).

An owner head on a goal filed from an autonomous session is the owner's ask only when
something proves it (_goal_source.owner_ask_provenance). When the owner types a message
straight into such a session, the UserPromptSubmit hook (user-prompt-retrieval-inject.sh)
records it here, in that session's own directory, and tells the session the record's id. A
goal filed for the message cites it as owner_cites "prompt:<id>". _owner_cite accepts the
cite when the record is in the FILING session's log, is at most MAX_AGE old, and the goal
quotes the owner's words: QUOTE_CHARS characters in a row, or the whole message when it is
shorter, compared with whitespace collapsed.

The hook is the log's only writer: tool writes to it are refused (bash-store-write-guard,
path-resolution-hook). A prompt the loop scheduled for itself (ScheduleWakeup, cron) is not
told apart from a typed one; goal-schemas.md names that residual.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

#: the log's file name, in agents/<agent>/sessions/<SID>/
LOG_NAME = "owner-prompts.jsonl"
#: a message shorter than this cannot tie a goal to itself (the hook's own floor)
MIN_CHARS = 24
#: how many characters in a row a goal quotes
QUOTE_CHARS = 40
MAX_TEXT_CHARS = 8000
MAX_AGE = timedelta(hours=24)
#: openings of text the harness or the loop delivers as a prompt: loop sentinels and
#: other <...> frames, slash commands, and the vessel's perception frames
MACHINE_OPENINGS = ("<", "/", "[perception")
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _norm(text) -> str:
    return " ".join(str(text or "").split())


def _utc(moment):
    if moment is None:
        return datetime.now(timezone.utc)
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def qualifies(text) -> bool:
    """True when `text` reads as a message a person typed that can tie a goal to itself."""
    t = _norm(text)
    return len(t) >= MIN_CHARS and not t.startswith(MACHINE_OPENINGS)


def record(session_dir, text, now=None):
    """Append the message to the session's log and return its id, or None when the text
    does not qualify. An OSError from the write propagates; the hook treats it as no
    record."""
    if not qualifies(text):
        return None
    ts = _utc(now).astimezone(timezone.utc).strftime(TS_FORMAT)
    body = str(text)[:MAX_TEXT_CHARS]
    digest = hashlib.sha256(f"{Path(session_dir).name}\n{ts}\n{body}".encode("utf-8"))
    pid = "p-" + digest.hexdigest()[:12]
    log = Path(session_dir) / LOG_NAME
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": pid, "ts": ts, "text": body}, ensure_ascii=False) + "\n")
    return pid


def find(session_dir, pid):
    """The record with id `pid` in the session's log, or None."""
    if not pid:
        return None
    try:
        with open(Path(session_dir) / LOG_NAME, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if pid not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("id") == pid:
                    return rec
    except OSError:
        return None
    return None


def quoted(message, goal_text) -> bool:
    """True when goal_text holds QUOTE_CHARS characters of message in a row (the whole
    message when it is shorter), both read with whitespace collapsed."""
    m, g = _norm(message), _norm(goal_text)
    n = min(QUOTE_CHARS, len(m))
    if n == 0 or len(g) < n:
        return False
    grams = {g[i:i + n] for i in range(len(g) - n + 1)}
    return any(m[i:i + n] in grams for i in range(len(m) - n + 1))


def miss(session_dir, pid, goal, now=None):
    """Why prompt:<pid> does not prove the owner asked for `goal`, or None when it does.
    `session_dir` is the filing session's directory when that session is bound to the
    filing agent, else None."""
    if session_dir is None:
        return "no filing session bound to this agent to look it up in"
    rec = find(session_dir, pid)
    if rec is None:
        return "no owner prompt with that id in the filing session"
    try:
        at = datetime.strptime(str(rec.get("ts") or ""), TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return "the prompt record has no readable time"
    if _utc(now) - at > MAX_AGE:
        return f"the prompt is older than {int(MAX_AGE.total_seconds() // 3600)} h"
    goal_text = f"{goal.get('title') or ''}\n{goal.get('description') or ''}"
    if not quoted(rec.get("text"), goal_text):
        return (f"the goal does not quote the owner's words ({QUOTE_CHARS} characters in "
                f"a row, or the whole message)")
    return None
