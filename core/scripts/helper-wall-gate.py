#!/usr/bin/env python3
"""PreToolUse[Bash] ADVISORY: a helper sub-agent has run long while the Body that started it waits.

A worker Body that calls the task tool is blocked until its helper returns, and a helper has no time or turn limit
and no sign that anyone is waiting. Measured over the 24 h to 2026-11-26 03:53Z on an 11-Body worker fleet: 35 waits,
median 53 min, 22 past 40 min, ~15 Body-hours a day past that mark. Helper turns were no slower than the Bodies' own,
so the length is the number of calls. The harness sends agent_id only on a helper's own calls (Claude Code does the
same), so the dispatcher's needle "agent_id" keeps a Body's own calls from starting this hook at all.

What it does: one line per helper shell call in a per-helper log under core/logs/hook-fires/helper-wall/; silent until
the helper is WALL_MIN minutes old or at shell call WALL_CALLS, whichever comes first; then one note on that call's
result, and again every REPEAT_CALLS shell calls. Shell calls only, because the Bash block is the one block whose gates
may declare needles, and helpers do nearly all their work there; the time wall does not depend on which tools a helper
uses. ADVISORY, NEVER BLOCKING, NEVER REWRITING: a helper may be running a heavy sub-skill handed to it on purpose, and
the Body that reads its answer decides what is still needed.

A helper's age runs from the first entry of its own transcript (the payload's transcript_path, read once and cached in
its log as an "s" line), else from its first logged call. The first logged call can come long after the Body started
waiting: a gate switched on mid-helper, or a helper whose early calls were not shell calls, would otherwise start a
fresh 40-minute clock.

The note also names the fast way back. A helper that answers with open plan steps is held by the harness's plan gate,
and one that closes every step trips the fresh-eyes review of a finished plan, which judges a deliberate partial
hand-back against the whole task and adds a step. Each round is one more reply, and a reply deep into a long run takes
minutes: on the trial pair (2026-11-26) a helper that tried to return at its wall was held 18 min by those rounds. An
empty update_plan clears the plan, which neither gate holds; the harness still records the steps it dropped.

TRIAL-GATED: acts only while a helper-wall-trial marker exists in some agent's session directory on this box.

SAFETY: fail open on ANY error (guard-591 body contract). A hook that breaks must never break the tool.
"""

import datetime
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, stdin_json_or_approve
except Exception:
    sys.exit(0)

WALL_MIN = 40
WALL_CALLS = 60
REPEAT_CALLS = 15
MARKER = "helper-wall-trial"
KEEP_S = 24 * 3600
FIRST_LINE_MAX = 4 * 1024 * 1024  # a transcript's first line carries the helper's whole task
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def project_root():
    return os.environ.get("PROJECT_ROOT") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def trial_on():
    """True while any agent's session directory on this box holds the marker."""
    from _paths import agents_root
    return bool(glob.glob(os.path.join(str(agents_root()), "*", "session", MARKER)))


def log_dir(root):
    return os.path.join(root, "core", "logs", "hook-fires", "helper-wall")


def sweep(directory, now):
    """Drop helper logs untouched for KEEP_S (this hook's own files); run only when a new helper starts."""
    for name in os.listdir(directory):
        p = os.path.join(directory, name)
        try:
            if name.endswith(".log") and now - os.path.getmtime(p) > KEEP_S:
                os.remove(p)
        except OSError:
            pass


def transcript_start(path, now):
    """Epoch of the first entry of the helper's transcript, or None when it is unreadable or implausible.

    A helper's transcript opens with the task it was handed, so its first timestamp is when the Body began waiting.
    The timestamp follows the message in each row, so the whole first line is read, up to FIRST_LINE_MAX bytes; a
    longer line, a stamp in the future or one older than KEEP_S reads as None, and the caller falls back.
    """
    if not isinstance(path, str):  # an int would open as a file descriptor
        return None
    try:
        with open(path, "rb") as fh:
            row = json.loads(fh.readline(FIRST_LINE_MAX).decode("utf-8", "replace"))
        t = datetime.datetime.fromisoformat(str(row.get("timestamp")).replace("Z", "+00:00"))
    except Exception:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    start = t.timestamp()
    return start if now - KEEP_S <= start <= now else None


def decide(lines, now):
    """(calls, minutes since the helper started, whether this call carries a note) from the log, this call included.

    A line is "c <epoch>" per call, "n <epoch> <call index>" per note, or "s <epoch>" once, the start read from the
    helper's transcript. The helper started at the earlier of that and its first call. The first note goes on the
    first call at or past the wall; the next one REPEAT_CALLS calls after the last note.
    """
    calls, notes, starts = [], [], []
    for x in lines:  # a torn line is skipped, so one bad write cannot silence the rest of the helper's run
        f = x.split()
        try:
            if f[0] == "c" and len(f) == 2:
                calls.append(float(f[1]))
            elif f[0] == "n" and len(f) == 3:
                notes.append(int(f[2]))
            elif f[0] == "s" and len(f) == 2:
                starts.append(float(f[1]))
        except (IndexError, ValueError):
            continue
    if not calls:
        return 0, 0.0, False
    n, mins = len(calls), (now - min([calls[0]] + starts[:1])) / 60.0
    if n < WALL_CALLS and mins < WALL_MIN:
        return n, mins, False
    return n, mins, (not notes) or n - max(notes) >= REPEAT_CALLS


def note_text(mins):
    return ("[helper wall] You are a helper. The Body that started you has been waiting about %d min, and it can do "
            "nothing else until you return. Finish the step you are on, then return: what you found, what is still "
            "unchecked, and the next call you would make. The Body decides what happens next. The fast way back is "
            "two replies: update_plan with an empty task list (tasks: []), then your answer as plain text with no "
            "tool call. Leave unchecked items in the answer: a plan left open, or closed step by step, holds you for "
            "another review round, and this far into a run each reply takes minutes." % int(mins))


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        approve_no_mutation()
    if not trial_on():
        approve_no_mutation()
    directory = log_dir(project_root())
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, _UNSAFE.sub("_", agent_id.strip())[:80] + ".log")
    now = time.time()
    new = not os.path.exists(path)
    if new:
        sweep(directory, now)
    start = transcript_start(payload.get("transcript_path"), now) if new else None
    with open(path, "a+", encoding="utf-8") as fh:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
        except Exception:
            pass
        if start is not None:
            fh.write("s %.3f\n" % start)
        fh.write("c %.3f\n" % now)
        fh.flush()
        fh.seek(0)
        n, mins, note = decide(fh.read().splitlines(), now)
        if note:
            fh.write("n %.3f %d\n" % (now, n))
    if not note:
        approve_no_mutation()
    emit_advisory(note_text(mins))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
