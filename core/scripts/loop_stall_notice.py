#!/usr/bin/env python3
"""loop_stall_notice — carry the fence's PAUSE verdict from the stop hook's ALLOW path to the model.

WHY THIS EXISTS (g-115-11090, USER DIRECTIVE 2026-09-26: "file goals for the fleet to fix all this").

MEASURED (echo, 2026-09-26): ten consecutive turn-ends took stop-hook Gate 2.6's ALLOW (`gate=background-jobs`),
the fence's STOP rung fired at the tenth, and nothing in between told the agent anything. The ALLOW path exits
without a payload, so the pause rung's text -- the only warning the ladder has -- was computed and discarded.
Every one of those turns was re-invoked by a wakeup or a task notification; none carried a LOOP-STALL notice or
the context-sensor line. A session pacing on registered sleeps went from idle to stopped without a word.

THE CARRIER IS THE TOOL CALL, NOT THE PROMPT. A wake-time prompt hook was the lead in the goal. Delivery there cannot
be shown: the one hook on that event that injects context skips autonomous sessions and the `<<` wake sentinels by
design, and the session transcript holds no UserPromptSubmit row (0 of 110,604 lines) -- which proves little alone,
since a hook that emits nothing leaves no row (13,618 tool calls, 1,923 PostToolUse rows). What the transcript does
show is delivery at the tool-call boundary (231 `hook_additional_context` rows). Every wake reaches a tool call, and
PostToolUse[*] already delivers a pending `stop-requested` there (stop-signal-relay.py, g-373-94). This module is the
second signal that relay carries: the stop hook's ALLOW path LEAVES a notice, the relay's next tool call DELIVERS it,
once. Rationale and the measurements: core/config/rationale/loop-stall-notice-relay.md.

TWO CALL SITES, ONE SCHEMA (so this is not a single-use helper):
  writer  loop-exhaustion-fence.sh, only when stop-hook.sh sets FENCE_ALLOW_PATH=1 (Gate 2.6), via `write` below.
  reader  stop-signal-relay.py, via `take`.
The file is `agents/<agent>/session/loop-stall-notice`, JSON, one object. It lives in the singular session dir (not
`sessions/<SID>/`) so the relay wrapper's existing one-glob fast path can see it: that wrapper returns before it
starts an interpreter unless a signal file exists (g-115-12620 u11), and a notice it cannot see is never delivered.

WHAT IT ASSERTS, AND WHAT IT DOES NOT (guard-1806). Asserts: the model is told, at the first tool call after the
turn-end that wrote the notice, that the stop rung is coming and how far away it is. Does NOT: make the model act,
change a BLOCK/ALLOW decision, or write a stop signal. Compliance is still the model's.

THE TEXT NAMES THE TURN-END NUMBER. The harness de-duplicates identical hook context within a session (guard-1680),
so a repeated notice with the same words could vanish; the number changes at every turn-end.

SAFETY: every reader path fails silent and every writer path fails open. A notice nobody can read, or that has
outlived MAX_AGE_S, is deleted by whoever finds it, because a file that nothing consumes would otherwise cost every
tool call of every session of that agent an interpreter start (the fast path sees it forever).
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

NOTICE_FILENAME = "loop-stall-notice"
DIARY_FILENAME = "execution-diary.jsonl"
SCHEMA = 1

#: An undelivered notice older than this is dropped. Two hours is well past the longest sleep the pause rung
#: prescribes (600 s) plus a wake; anything older was written for a turn-end nobody is waiting on any more.
MAX_AGE_S = 7200.0


def render(verdict, ctx_line=""):
    """The model-visible text for a `pause` verdict reached on the ALLOW path.

    Built from the verdict's FIELDS, not from its `reason` string: that string ends in "pause instead of
    re-entering immediately", which is the BLOCK path's advice and the wrong advice for an agent that is
    already asleep. The cause note is the fence's own (one place states what the verdict does not establish).
    """
    from loop_exhaustion_fence import _cause_note  # same directory; imported lazily, only a pause pays for it

    streak = verdict.get("streak")
    stop_threshold = verdict.get("stop_threshold")
    stalled = verdict.get("stalled_seconds")
    stalled_txt = "%.0fs" % stalled if isinstance(stalled, (int, float)) else "an unknown time"
    # "the latest was ALLOWed": the streak counts BLOCKs and ALLOWs alike, so only the turn-end that wrote this
    # notice is known to be an ALLOW on a registered sleep.
    text = (
        "LOOP-STALL PAUSE (turn-end #%s of %s): the execution diary has been frozen %s over %s turn-ends; "
        "the latest was ALLOWed on a registered sleep. A sleep is not progress. This fence writes "
        "stop-requested at turn-end #%s; make the loop advance before then: enter it with "
        "Skill('aspirations') args='loop' and execute a goal. If you believe there is no room to work, "
        "check that belief against the measured sensor line below%s. This was decided by a script gate, "
        "not by you."
        % (streak, stop_threshold, stalled_txt, streak, stop_threshold, _cause_note(verdict.get("budget_zone")))
    )
    ctx_line = (ctx_line or "").strip()
    return text + ("\n" + ctx_line if ctx_line else "")


def write(session_dir, sid, verdict, ctx_line="", now=None):
    """Atomically leave the notice for `sid`. Returns the path. Raises on a filesystem fault (the caller is
    the fence wrapper, which reports it and carries on: the ALLOW decision never depends on this)."""
    session_dir = pathlib.Path(session_dir)
    now = time.time() if now is None else now
    record = {
        "schema": SCHEMA,
        "sid": sid,
        "written_at": now,
        "written_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
        "streak": verdict.get("streak"),
        "stop_threshold": verdict.get("stop_threshold"),
        "message": render(verdict, ctx_line),
    }
    target = session_dir / NOTICE_FILENAME
    tmp = session_dir / ("%s.tmp.%d" % (NOTICE_FILENAME, os.getpid()))
    tmp.write_text(json.dumps(record), encoding="utf-8")
    os.replace(tmp, target)
    return target


def clear(session_dir):
    """Remove a pending notice (the relay calls this for an agent that is not RUNNING). Missing is fine."""
    try:
        (pathlib.Path(session_dir) / NOTICE_FILENAME).unlink()
    except FileNotFoundError:
        pass


def _drop(path):
    try:
        path.unlink()
    except OSError:
        pass


def take(session_dir, sid, now=None):
    """The relay's side. Returns the message to deliver to session `sid`, consuming the notice, or None.

    None leaves the notice alone when it belongs to another session (an observer's tool call must not eat the
    loop's notice) and DELETES it when it can never be delivered: unreadable, past MAX_AGE_S, or obsolete
    because the execution diary advanced after it was written -- the same event that resets the fence's own
    streak, so a notice outliving it would describe a stall that has ended.
    """
    session_dir = pathlib.Path(session_dir)
    path = session_dir / NOTICE_FILENAME
    now = time.time() if now is None else now
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        written_at = float(record["written_at"])
        message = str(record["message"])
        owner = str(record["sid"])
    except (FileNotFoundError, PermissionError):  # gone, or (Windows) another call is renaming it right now: not ours to drop
        return None
    except (OSError, ValueError, KeyError, TypeError):
        _drop(path)
        return None
    if now - written_at > MAX_AGE_S:
        _drop(path)
        return None
    try:
        if (session_dir / DIARY_FILENAME).stat().st_mtime > written_at:
            _drop(path)
            return None
    except OSError:
        pass  # no diary to compare with: the fence's own anchor for that case is its first turn-end, so deliver
    if not sid or owner != sid:
        return None
    # Atomic claim: two tool calls of one turn run their hooks at once, and only one may deliver. The rename alone does
    # not decide it: on Windows, overlapping renames of one file were seen to succeed for several callers. So an exclusive
    # create picks one caller first. The marker is named for this notice, so a caller that dies holding it blocks no later one.
    marker = session_dir / ("%s.claim-%r" % (NOTICE_FILENAME, written_at))
    try:
        os.close(os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        return None
    claimed = session_dir / ("%s.taken.%d" % (NOTICE_FILENAME, os.getpid()))
    try:
        for _ in range(4):
            try:
                os.replace(path, claimed)
                break
            except PermissionError:  # Windows: a losing call still has the file open to read
                time.sleep(0.01)
        else:
            os.replace(path, claimed)
    except OSError:
        return None
    finally:
        _drop(marker)
    _drop(claimed)
    return message


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="verdict JSON on stdin; the CTX line in $LOOP_STALL_CTX_LINE")
    w.add_argument("--session-dir", required=True)
    w.add_argument("--sid", required=True)
    args = parser.parse_args(argv)
    try:
        verdict = json.loads(sys.stdin.read())
        path = write(args.session_dir, args.sid, verdict, os.environ.get("LOOP_STALL_CTX_LINE", ""))
        print(path)
        return 0
    except Exception as exc:  # fail open: the ALLOW decision never depends on this
        print("[loop_stall_notice] %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
