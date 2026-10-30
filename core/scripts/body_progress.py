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
          project_root: Optional[Path] = None) -> str:
    """Record that this Body just did `kind`. Returns 'stamped' or 'no-session-dir'.

    Atomic (write a per-process tmp, then rename), so the tick never reads half a
    line, and two writers never share a tmp name.
    """
    if kind not in KINDS:
        raise ValueError(f"invalid progress kind {kind!r}; expected one of {KINDS}")
    target = stamp_path(agent, sid, project_root)
    if not target.parent.is_dir():
        return "no-session-dir"
    tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(f"{now or _now_iso()} {kind}\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        # Remove only our own tmp (guard-2474), then let the caller see why.
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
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
            outcome = stamp(agent, sid, args.kind)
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
