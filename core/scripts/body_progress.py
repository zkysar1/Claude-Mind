#!/usr/bin/env python3
"""A Body's progress stamp ().

WHAT IT RECORDS. The last time THIS Body changed the state of a unit by its own
act: it CLAIMED a goal, RELEASED one, CLOSED one, or RESUMED from a park. One
line in `agents/<agent>/sessions/<sid>/body-progress`:

    <naive ISO timestamp> <kind>

WHY IT EXISTS. heartbeat-tick.sh proves a Body is TICKING, not that it is
WORKING. interruptible-sleep.sh ticks it every minute through every pause, so a
Body that idled a day with no claim kept a fresh carrier and no peer could tell.
The tick publishes this stamp in the carrier as `last_progress_at`, and
worker_stall.classify_body reads the two together. The design and the false
alerts it is built to avoid: core/config/rationale/worker-progress-stamp.md.

ONE WRITER. Every seam calls stamp(); nothing else writes the file, so the
format has one definition. The tick only READS it, in bash (`read -r ts kind`),
and test_body_progress.py has the tick read what this module wrote, so the two
cannot drift apart unseen.

THE CLAIM LEDGER (g-115-14325). A claim stamped with a goal id also appends that
id to `sessions/<sid>/body-claims`, one id per line, so the file lists every goal
this Body has claimed: in flight, released with progress, or completed. wm.py and
the daemon's wm_write.py read it when a full capture lane must pick a victim, and
protect the unflagged captures of those goals (the reducer reads them at close and
they exist nowhere else). Before it, only the goals in `goals_completed_this_session`
were protected, a list written AFTER a close, so the first capture of a unit in
flight and every capture of a unit released with progress were the first to go.
Same writer, same fail-open contract; the readers inline the few lines that parse
it, as the stamp's reader does in bash.

NEVER CREATES THE SESSION DIR. /start owns it, and inventing one for an unbound
SID is what path-resolution.md L1 refuses. No dir means no stamp, and the tick
then falls back to the manifest's `started_at`, which is the fail-open
direction: an unstamped Body is judged from its start, never from nothing.

FAIL-OPEN, LOUDLY. A stamp failure must never fail the claim, release or close
that called it (each already committed), but it prints why on stderr, because a
silent miss would leave a working Body looking idle.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _session_binding import (  # noqa: E402
    _SESSIONS_DIRNAME,
    _agent_dir,
    _valid_agent_name,
    _valid_sid_shape,
)

STAMP_FILENAME = "body-progress"

# The claim ledger beside the stamp (module docstring). Mirrored as
# BODY_CLAIMS_LEDGER in wm.py and mind_api/src/endpoints/wm_write.py, the readers;
# test_capture_eviction_protects_completed_goals.py pins the three names equal.
CLAIMS_FILENAME = "body-claims"

# A goal id as the ledger stores it: one whitespace-free token, so one line. Nothing
# narrower: a refusal here would also drop the progress stamp the claim is owed.
_GOAL_ID_SHAPE = re.compile(r"\S{1,128}")

# The four acts, and why each is progress:
#   claim   -- the Body took a goal.
#   release -- the Body handed one back (any typed reason). Without it a unit held
#              for hours and then released would leave the claim's stamp old and
#              the Body, now claimless, would read idle until its next claim.
#   close   -- the Body finished a unit (completed, blocked or skipped).
#   resume  -- a parked Body came back. Resuming clears `parked_at`, so nothing
#              else survives to say the Body is no longer asleep.
KINDS = ("claim", "release", "close", "resume")


def _project_root() -> Path:
    # core/scripts/<this>.py -> core/scripts -> core -> project root
    return SCRIPT_DIR.parent.parent


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def stamp_path(agent: str, sid: str, project_root: Optional[Path] = None) -> Path:
    """Where this Body's stamp lives. Validates both names, creates nothing."""
    if not _valid_agent_name(agent):
        raise ValueError(f"invalid agent name: {agent!r}")
    if not _valid_sid_shape(sid):
        raise ValueError(f"invalid SID shape: {sid!r}")
    pr = Path(project_root) if project_root is not None else _project_root()
    return _agent_dir(pr, agent) / _SESSIONS_DIRNAME / sid / STAMP_FILENAME


def stamp(agent: str, sid: str, kind: str, *, now: Optional[str] = None,
          goal: Optional[str] = None, project_root: Optional[Path] = None) -> str:
    """Record that this Body just did `kind`. Returns 'stamped' or 'no-session-dir'.

    Atomic (write a per-process tmp, then rename), so the tick never reads half a
    line, and two writers never share a tmp name. `goal` (a claim only) also adds
    that goal to the claim ledger; it is checked before anything is written, so a
    refused call leaves no half-recorded act.
    """
    if kind not in KINDS:
        raise ValueError(f"invalid progress kind {kind!r}; expected one of {KINDS}")
    if goal is not None:
        if kind != "claim":
            raise ValueError(f"a goal id goes with a claim, not {kind!r}")
        if not _GOAL_ID_SHAPE.fullmatch(goal):
            raise ValueError(f"invalid goal id: {goal!r}")
    target = stamp_path(agent, sid, project_root)
    if not target.parent.is_dir():
        return "no-session-dir"
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    try:
        # Bytes, not write_text: text mode writes CRLF on Windows, and the tick's
        # `read -r` then keeps a trailing CR on the kind and publishes it empty ().
        tmp.write_bytes(f"{now or _now_iso()} {kind}\n".encode("utf-8"))
        os.replace(tmp, target)
    except OSError:
        # Remove only our own tmp (guard-2474), then let the caller see why.
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if goal is not None:
        # One short line in append mode, so a reader racing this write sees whole
        # lines. The ledger only ever grows: a Body's claims are its session's record.
        with open(target.with_name(CLAIMS_FILENAME), "a", encoding="utf-8") as fh:
            fh.write(goal + "\n")
    return "stamped"


def read(agent: str, sid: str,
         project_root: Optional[Path] = None) -> Optional[Tuple[str, str]]:
    """(timestamp, kind), or None when there is no readable stamp."""
    try:
        line = stamp_path(agent, sid, project_root).read_text(
            encoding="utf-8").splitlines()[0]
    except (OSError, IndexError, ValueError):
        return None
    parts = line.split()
    if len(parts) < 2 or parts[1] not in KINDS:
        return None
    return parts[0], parts[1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Stamp or read this Body's progress.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("stamp", help="record a progress act for the bound Body")
    st.add_argument("kind", choices=KINDS)
    st.add_argument("--goal", default=None,
                    help="with kind=claim: also add this goal to the claim ledger")
    sub.add_parser("read", help="print '<timestamp> <kind>', rc=1 when none")
    args = ap.parse_args(argv)

    agent = os.environ.get("MIND_AGENT", "")
    sid = os.environ.get("MIND_SID", "")
    if not agent or not sid:
        # An unbound caller has no Body to stamp. Not a failure of the caller.
        print("[body-progress] no stamp: MIND_AGENT/MIND_SID unset (unbound caller)",
              file=sys.stderr)
        return 0 if args.cmd == "stamp" else 1
    try:
        if args.cmd == "stamp":
            outcome = stamp(agent, sid, args.kind, goal=args.goal)
            if outcome == "no-session-dir":
                print(f"[body-progress] no stamp: the bound session dir for {sid} is "
                      "missing (a runner must run /start Step 0 first)", file=sys.stderr)
            return 0
        got = read(agent, sid)
        if got is None:
            return 1
        print(f"{got[0]} {got[1]}")
        return 0
    except (OSError, ValueError) as exc:
        print(f"[body-progress] {args.cmd} failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
