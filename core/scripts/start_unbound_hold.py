#!/usr/bin/env python3
"""Stop-hook helper: hold an UNBOUND session whose /start turn ended early? ()

stop-hook.sh calls this on its no-agent branch: the session has no binding,
so no gate below it can hold the session, and the turn-end is ALLOWed. That is
right for a terminal that never ran /start. It is wrong for a worker Body whose
/start turn ended before it wrote its binding: nothing holds that session again,
so the Body stops after every turn (measured 2026-11-04 and 11-05: four relaunches
whose /start turn ended before the binding write, each stop hook line
`ALLOW gate=no-agent`). Since g-375-253 it also calls this at Gate 0-start, for a
session that IS bound (mode autonomous) but has not joined, and holds there only
when the agent printed is the session's own.

Reads the Stop input on stdin. Prints `hold <agent>` when ALL of these hold, and
nothing otherwise:

  1. the Stop input carries an integer `iterations`. The harness that serves
     worker Bodies sends it and Claude Code's Stop input has none (the same
     discriminator the worker-net rail in stop-hook.sh reads), so an interactive
     terminal is never held here;
  2. the newest slash-command user line in the transcript is `/start <agent>`,
     typed raw or in the expansion frame, stamped within MAX_AGE_S of now;
  3. `<agent>` has the shape of an agent name.

The caller checks that the agent directory exists and bounds the holds per
session from its own log. Fail-open: any error prints nothing, and the caller
then ALLOWs exactly as before.

With `--asked-mode [TRANSCRIPT]` (g-374-17946) it prints instead the mode the
session's newest `/start` asked for: its `--mode`, or `autonomous` when it named
none. The transcript is the argument, or the Stop input's. The hold's text names
that mode, and start-state-writes.sh refuses to finish the start in another one.
Nothing printed means it cannot be told.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys

# A /start turn that ends early ends within minutes of its prompt; an hour keeps
# a long-idle unbound session from being held by a /start from long ago.
MAX_AGE_S = 3600
# Enough for a /start turn's own lines: its prompt, the skill body the harness
# composes into it, and the tool results of the steps it ran.
TAIL_BYTES = 8 * 1024 * 1024

# One word after the slash, then whitespace or the end, as in parked-body-gate.py:
# a prompt that opens with a pasted path ("/opt/...") is not a command.
_RAW = re.compile(r"\A\s*/(?P<name>[A-Za-z][\w:-]*)(?=\s|\Z)(?P<args>[^\n]*)")
_FRAME = re.compile(r"\A\s*<command-message>[^\n]*</command-message>\s*<command-name>/")
_FRAME_NAME = re.compile(r"<command-name>/(?P<name>[^<\s]+)</command-name>")
_FRAME_ARGS = re.compile(r"<command-args>(?P<args>[^<]*)</command-args>")
_AGENT = re.compile(r"\A[a-z0-9][a-z0-9-]*\Z")
_MODE = re.compile(r"--mode[\s=]+(\S+)")
MODES = ("reader", "assistant", "autonomous")


def _user_text(event: dict) -> str | None:
    """A user line's prompt text, or None when the line is not a prompt."""
    if event.get("type") != "user":
        return None
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return None
    return "".join(b.get("text") or "" for b in content
                   if isinstance(b, dict) and b.get("type") == "text")


def _slash_command(text: str) -> tuple[str, str] | None:
    """(name, args) when the text is a typed slash command, else None."""
    match = _RAW.match(text)
    if match:
        return match.group("name"), match.group("args").strip()
    if _FRAME.match(text):
        name = _FRAME_NAME.search(text)
        args = _FRAME_ARGS.search(text)
        if name:
            return name.group("name"), (args.group("args").strip() if args else "")
    return None


def _age_s(stamp) -> float | None:
    try:
        ts = datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()


def _tail_lines(path: str) -> list[bytes]:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        lines = fh.read().splitlines()
    return lines[1:] if size > TAIL_BYTES else lines


def _commands(path: str):
    """(name, args, timestamp) of each slash command in the transcript, newest first."""
    for raw in reversed(_tail_lines(path)):
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        text = _user_text(event) if isinstance(event, dict) else None
        command = _slash_command(text) if text else None
        if command is not None:
            yield (*command, event.get("timestamp"))


def asked_mode(path: str, agent: str = "") -> str:
    """The mode the newest `/start` asked for, or "" when it cannot be told or was for another agent."""
    for name, args, _ in _commands(path):
        if name != "start":
            continue
        first = args.split()[0] if args else ""
        if agent and _AGENT.match(first) and first != agent:
            return ""
        match = _MODE.search(args)
        mode = match.group(1) if match else "autonomous"
        return mode if mode in MODES else ""
    return ""


def held_agent(payload: dict) -> str:
    """The agent to hold this session for, or "" (see the module docstring)."""
    iterations = payload.get("iterations")
    if type(iterations) is not int or iterations < 0:
        return ""
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path or not os.path.isfile(path):
        return ""
    for name, args, stamp in _commands(path):
        agent = args.split()[0] if args else ""
        age = _age_s(stamp)
        if name != "start" or not _AGENT.match(agent) or age is None or not 0 <= age <= MAX_AGE_S:
            return ""
        return agent
    return ""


def _print_asked_mode(args: list[str]) -> None:
    try:
        path = args[0] if args else json.loads(sys.stdin.read() or "{}").get("transcript_path")
        mode = asked_mode(path, args[1] if len(args) > 1 else "")
    except Exception:  # fail-open: nothing printed
        mode = ""
    if mode:
        print(mode)


def main() -> None:
    if sys.argv[1:2] == ["--asked-mode"]:
        _print_asked_mode(sys.argv[2:])
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        agent = held_agent(payload) if isinstance(payload, dict) else ""
    except Exception:  # fail-open: the caller ALLOWs as before
        agent = ""
    if agent:
        print(f"hold {agent}")


if __name__ == "__main__":
    main()
