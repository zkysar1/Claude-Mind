"""A message as a session gets it: the record the UserPromptSubmit hook makes (_owner_prompt.record),
and the row Claude Code then writes in the session's transcript, which alone says who sent it."""
import json
from datetime import timezone
from pathlib import Path

import _owner_prompt

PERSON = {"kind": "human"}


def row(text, origin=PERSON, midturn=False, when=None, **fields) -> str:
    """One transcript line, cut to the fields that tell who sent `text` and when (read from sessions
    of December 2026). A text the session scheduled for itself has no origin; what a person types
    while the session works is an attachment."""
    sent = {"origin": origin} if origin else {"isMeta": True, "promptSource": "system"}
    if midturn:
        sent = {"type": "attachment",
                "attachment": {"type": "queued_command", "prompt": text, "humanTurn": True, **sent}}
    else:
        sent = {"type": "user", "message": {"role": "user", "content": text}, **sent}
    at = _owner_prompt._utc(when).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return json.dumps({**sent, "timestamp": at, **fields}, ensure_ascii=False, separators=(",", ":")) + "\n"


def typed(session_dir, text, now=None, **how):
    """The owner's message `text` in this session: recorded, then in the transcript. Returns the
    record's id. `how` goes to row(): origin=None is a text the session scheduled for itself, and
    `when` a row of another time than the record's."""
    transcript = Path(session_dir) / "transcript.jsonl"
    pid = _owner_prompt.record(session_dir, text, now=now, transcript=str(transcript))
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with open(transcript, "a", encoding="utf-8") as f:
        f.write(row(text, **{"when": now, **how}))
    return pid
