"""The owner's own messages in a session (P7, 2026-12-01; in every mode since 2026-12-26).

An owner head on a goal is the owner's ask only when something proves it
(_goal_source.owner_ask_provenance). When the owner types a message straight into a session,
the UserPromptSubmit hook (user-prompt-retrieval-inject.sh) records it here, in that
session's own directory. A session that runs the loop is told the record's id, and a goal it
files for the message cites it as owner_cites "prompt:<id>". A session the owner is talking
to cites nothing: the add path looks for the quote itself (quotes_any). Both ways the record
is in the FILING session's log, is at most MAX_AGE old, and the goal quotes the owner's
words: QUOTE_CHARS characters in a row, compared with whitespace collapsed. What the owner
pastes is part of the message. A record past MAX_AGE proves nothing and is what a person wrote, so
it goes: with the session's next record, and else with the sweep of quiet sessions
(cleanup-stale-bindings.sh, at a session's start and at most every 15 minutes at a turn's end),
which also covers a folder that sweep has moved aside.

The hook also runs on what a session schedules for itself (a wakeup, a cron job), and is not
told who sent a message: 54 of the 55 records read on 2026-12-27 were such texts. Claude Code's
transcript says it, so the quoted words must stand there too, in a message a person sent within
MAX_AGE (sender_miss). It is read when the goal is filed, because it can lag behind the hook.

The hook is the log's only writer: tool writes to it are refused (bash-store-write-guard,
path-resolution-hook). goal-schemas.md names what this leaves open.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

#: the log's file name, in agents/<agent>/sessions/<SID>/
LOG_NAME = "owner-prompts.jsonl"
#: how many characters in a row a goal quotes; a shorter message (the hook's own floor) ties no
#: goal to itself. It was 40 until 2026-12-27, when a goal that quoted the owner word for word in
#: 39 was judged unproven. Of 132 owner goals with a quote, 105 hold one of 40 and 122 one of 24;
#: of 21,210 pairs of a typed message and a goal, 13 share 24, 11 of them one habitual phrase
QUOTE_CHARS = 24
MAX_AGE = timedelta(hours=24)
#: openings of a text a machine sends as a prompt: the vessel's perception frames, the line an
#: operator script types into a session it relaunched (the transcript has it as a person's, and the
#: app may frame it as a paste), and a worker's own wakeups, stopped or parked (a test holds them to
#: the texts in use)
MACHINE_OPENINGS = ("[perception", "[operator relaunch",
                    "Your worker Body loop may have stopped", "Parked worker Body:")
#: the lines Claude Code puts around what a person pastes; the text between them is the message
_PASTE_FRAME = re.compile(r"</?pasted_content\b[^>]*>")
#: how far before the place a record names the message's row can start: the row may be written
#: before the hook runs, and with its pictures it is no longer than one request to the API may be
_ROW_BYTES = 32 * 1024 * 1024
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


def _norm(text) -> str:
    return " ".join(str(text or "").split())


def _utc(moment):
    if moment is None:
        return datetime.now(timezone.utc)
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def typed_words(prompt) -> str:
    """What a person can have typed or pasted, whitespace collapsed: "" for a machine's text and for
    one too short to tie a goal to itself. A loop sentinel or another frame opens with "<" and a
    command with "/"; of a person's messages only a pasted one may."""
    text = _norm(prompt)
    if text.startswith(("<", "/")) and not _PASTE_FRAME.match(text):
        return ""
    words = _norm(_PASTE_FRAME.sub(" ", text))
    return words if len(words) >= QUOTE_CHARS and not words.startswith(MACHINE_OPENINGS) else ""


def record(session_dir, text, now=None, transcript=None):
    """Append the message to the session's log and return its id, or None for one that can prove
    nothing (typed_words). `transcript` is the path Claude Code hands the hook, and its length
    now tells sender_miss where the message stands. An OSError from the write propagates; the
    hook treats it as no record."""
    words = typed_words(text)
    if not words:
        return None
    try:
        size = os.path.getsize(transcript)
    except (OSError, TypeError):                 # a session's first message: no file yet
        size = 0
    ts = _utc(now).astimezone(timezone.utc).strftime(TS_FORMAT)
    digest = hashlib.sha256(f"{Path(session_dir).name}\n{ts}\n{words}".encode("utf-8"))
    pid = "p-" + digest.hexdigest()[:12]
    log = Path(session_dir) / LOG_NAME
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": pid, "ts": ts, "text": words, "transcript": transcript,
                            "size": size}, ensure_ascii=False) + "\n")
    _drop_old(log, now)
    return pid


def drop_old_in(log, now=None):
    """_drop_old for a session that may be over, and True when records went. The times of the log and
    its folder stay as they were: the sweep of quiet sessions reads both as signs of life. A log
    written in the last minute is left to its own session."""
    log = Path(log)
    try:
        had, folder = log.stat(), log.parent.stat()
        if (_utc(now).timestamp() - had.st_mtime) < 60:
            return False
        _drop_old(log, now)
        gone = log.stat().st_size != had.st_size
        if log.stat().st_size:
            os.utime(log, ns=(had.st_atime_ns, had.st_mtime_ns))
        else:
            log.unlink()
        os.utime(log.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))
        return gone
    except OSError:                              # the next sweep tries again
        return False


def _drop_old(log, now):
    """Rewrite the log without the records too old to prove anything. When it can't, the next
    record tries again."""
    recs = list(_records(log.parent))
    young = [rec for rec in recs if not age_miss(rec, now)]
    if len(young) == len(recs):
        return
    tmp = log.with_name(LOG_NAME + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(rec, ensure_ascii=False) + "\n" for rec in young)
        os.replace(tmp, log)
    except OSError:                              # on Windows, while a reader has the log open
        pass


def _records(session_dir):
    """The readable records of the session's log, oldest first; none without a log."""
    try:
        with open(Path(session_dir) / LOG_NAME, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def find(session_dir, pid):
    """The record with id `pid` in the session's log, or None."""
    return next((r for r in _records(session_dir) if r.get("id") == pid), None) if pid else None


def _runs(text):
    """Each QUOTE_CHARS characters in a row of `text`, whitespace collapsed."""
    t = _norm(text)
    return (t[i:i + QUOTE_CHARS] for i in range(len(t) - QUOTE_CHARS + 1))


def _person_said(row, since) -> str:
    """The words a person sent in one row of the transcript at `since` or later, "" for every other
    row. What they type while the session works comes as an attachment; a message in parts (a
    picture, a note the app adds) is judged part by part."""
    try:
        row = json.loads(row)
        sent = row.get("attachment") or row
        if sent["origin"]["kind"] != "human" or row["timestamp"] < since:
            return ""
        said = sent.get("prompt") or sent["message"]["content"]
        return " ".join(typed_words(part if isinstance(part, str) else part.get("text"))
                        for part in ([said] if isinstance(said, str) else said))
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""                                # a row cut short, or of another shape


def sender_miss(recs, holds, now=None):
    """Why the session's transcript shows no message a person sent within MAX_AGE that `holds` the
    quoted words, or None when it shows one. It is read once, from _ROW_BYTES before the earliest
    place the records `recs` name, since it can grow by hundreds of MB a day."""
    since = (_utc(now) - MAX_AGE).astimezone(timezone.utc).strftime(TS_FORMAT)
    try:
        start = min(int(rec.get("size") or 0) for rec in recs) - _ROW_BYTES
        with open(str(recs[-1].get("transcript") or ""), "rb") as f:    # a number would open a descriptor
            f.seek(max(0, start))
            if any(holds(_person_said(row, since)) for row in f if b'"human"' in row):
                return None
    except (OSError, TypeError, ValueError) as err:
        return f"the session's transcript, which says who sent the words, cannot be read ({type(err).__name__})"
    return "the session's transcript shows no person sending those words"


def miss(session_dir, pid, goal, now=None):
    """Why prompt:<pid> does not prove the owner asked for `goal`, or None when it does.
    `session_dir` is the filing session's directory when that session is bound to the
    filing agent, else None."""
    if session_dir is None:
        return "no filing session bound to this agent to look it up in"
    rec = find(session_dir, pid)
    if rec is None:
        return "no owner prompt with that id in the filing session"
    return _quote_miss([rec], goal, now)


def quotes_any(session_dir, goal, now=None) -> bool:
    """True when `goal` quotes a message the owner sent to this session: the test a
    prompt cite passes, against every record of the log."""
    return session_dir is not None and _quote_miss(_records(session_dir), goal, now) is None


def age_miss(rec, now=None):
    """Why a record is too old to prove anything, or None."""
    try:
        at = datetime.strptime(str(rec.get("ts") or ""), TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return "the prompt record has no readable time"
    if _utc(now) - at > MAX_AGE:
        return f"the prompt is older than {int(MAX_AGE.total_seconds() // 3600)} h"
    return None


def _quote_miss(recs, goal, now):
    """Why `goal` quotes none of the messages `recs` as a person's own, or None when it does."""
    in_goal = set(_runs(f"{goal.get('title') or ''}\n{goal.get('description') or ''}"))
    why, quoted, words = None, [], set()
    for rec in recs:
        why = age_miss(rec, now)
        shared = set() if why else in_goal.intersection(_runs(rec.get("text")))
        if shared:
            quoted.append(rec)
            words |= shared
    if quoted:
        return sender_miss(quoted, lambda said: not words.isdisjoint(_runs(said)), now)
    return why or f"the goal does not quote the owner's words ({QUOTE_CHARS} characters in a row)"


if __name__ == "__main__":                       # the sweep: one log's path per line on stdin
    for line in sys.stdin:
        if line.strip():
            drop_old_in(line.rstrip("\r\n"))
