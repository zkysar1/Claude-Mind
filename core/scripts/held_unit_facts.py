#!/usr/bin/env python3
"""held_unit_facts -- after a compaction, tell a session how long it has held its goal (2026-11-19).

WHY. A compaction removes what a session has read, and with it the session's sense of how long it has been on its
unit. Measured 2026-11-19 on a zakcode worker Body with a 131k context: it held g-335-09 from 02:12 to
10:36Z, 8.4 h through 7 compactions, and after each one it read the 72.8 KB record again. It never reached the
goal's first measurement (the sweep ledger stayed at 153 records). The claim banner had warned it at 02:12 that
the record was over the 62.5 KB cap, but nothing repeated that after a compaction, and the session could not count
its own compactions because each one erased the count. It released the goal 11 minutes after a fleet-manager note
gave it these numbers.

WHAT. sessionstart-orchestrator.sh calls this on source=compact only. It appends this compaction's time to the
session's compactions.log. When the session has held one goal for HOLD_HOURS or more, the goal record has not
changed since the claim, and MIN_COMPACTIONS or more compactions came after the claim, it prints a short note with
those numbers and the rule for a goal that will not fit. It releases nothing: the session decides, and work it has
saved for the goal is a reason to keep it.

COST. The goal store is read only when the session's last claim (the mtime of sessions/<SID>/body-claims, which
every Body claim appends to) is HOLD_HOURS old or more. A session that claimed recently pays a stat and an append.
Any error prints nothing and exits 0: a hook step must never cost the resume.

TRIAL. Until the trial is read, only the hosts listed in the world-owned file conventions/held-unit-trial-hosts.txt
(one host per line, '#' comments; env HELD_UNIT_TRIAL_HOSTS_FILE overrides the path) print. An absent file means
every host prints, so deleting the file ends the trial; an unreadable one prints nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
HOLD_HOURS = 3.0
MIN_COMPACTIONS = 3
UNTOUCHED_SLACK_S = 60  # the claim itself stamps last_modified within a second or two of claimed_at
QUERY_TIMEOUT_S = 25
TRIAL_HOSTS_ENV = "HELD_UNIT_TRIAL_HOSTS_FILE"
TRIAL_HOSTS_REL = "conventions/held-unit-trial-hosts.txt"  # under the world path
LOG_NAME = "compactions.log"
CLAIMS_NAME = "body-claims"


def _trial_hosts() -> tuple:
    """Hosts allowed to print during the trial; () = every host. Raises when the file exists but cannot be read."""
    override = os.environ.get(TRIAL_HOSTS_ENV)
    if override:
        path = Path(override)
    else:
        sys.path.insert(0, str(SCRIPT_DIR))
        from _paths import WORLD_DIR
        path = Path(WORLD_DIR) / TRIAL_HOSTS_REL
    if not path.exists():
        return ()
    lines = (ln.split("#", 1)[0].strip() for ln in path.read_text(encoding="utf-8").splitlines())
    return tuple(ln for ln in lines if ln)


def _ts(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


def _held_goals(sid: str, agent: str, query_cmd: str | None) -> list:
    """The goals the store says this session holds, each a full record. Raises on any failure."""
    if query_cmd:
        # Route through the resolved bash (guard-580): on Windows shell=True is cmd.exe,
        # where ';' does not chain commands and a stub like 'touch X; cat Y' silently
        # fails (). [BASH, "-c", cmd] works on both POSIX and Windows.
        from _runtime_bash import BASH
        out = subprocess.run([BASH, "-c", query_cmd], capture_output=True, text=True, timeout=QUERY_TIMEOUT_S)
    else:
        from _runtime_bash import bash_cmd  # never a bare "bash" argv (guard-580); imported here so a failure fails open
        env = dict(os.environ, MIND_AGENT=agent, MIND_SID=sid)
        out = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "claimed_by_sid", sid, "--full"),
            capture_output=True, text=True, timeout=QUERY_TIMEOUT_S, env=env)
    if out.returncode != 0:
        raise RuntimeError(f"query rc {out.returncode}")
    rows = json.loads(out.stdout)
    if not isinstance(rows, list):
        raise ValueError("query did not return a list")
    return [g for g in rows if isinstance(g, dict)]


def notes(session_dir: Path, sid: str, agent: str, now: datetime, query_cmd: str | None = None) -> list[str]:
    """Record this compaction; return the note lines to print (usually none)."""
    session_dir.mkdir(parents=True, exist_ok=True)
    log = session_dir / LOG_NAME
    with log.open("a", encoding="utf-8") as fh:
        fh.write(now.strftime("%Y-%m-%dT%H:%M:%S") + "\n")
    claims = session_dir / CLAIMS_NAME
    if not claims.exists():
        return []  # this session never claimed through the Body path
    last_claim = datetime.fromtimestamp(claims.stat().st_mtime, timezone.utc).replace(tzinfo=None)
    if now - last_claim < timedelta(hours=HOLD_HOURS):
        return []  # the latest claim is too fresh for any hold to qualify: skip the store read
    stamps = [t for t in (_ts(x) for x in log.read_text(encoding="utf-8").split()) if t is not None]
    out = []
    for goal in _held_goals(sid, agent, query_cmd):
        claimed = _ts(goal.get("claimed_at"))
        if claimed is None:
            continue
        held_h = (now - claimed).total_seconds() / 3600.0
        modified = _ts(goal.get("last_modified"))
        untouched = modified is None or (modified - claimed).total_seconds() <= UNTOUCHED_SLACK_S
        compactions = sum(1 for t in stamps if t >= claimed)
        if held_h < HOLD_HOURS or not untouched or compactions < MIN_COMPACTIONS:
            continue
        gid = goal.get("goal_id") or goal.get("id") or "?"
        size = sum(len((goal.get(f) or "").encode("utf-8")) for f in ("description", "progress_note", "outcome_note"))
        out.append(
            f"[held-unit] You hold {gid}, claimed at {claimed:%Y-%m-%dT%H:%M:%S}Z: {held_h:.1f} h ago, and this is "
            f"compaction {compactions} since that claim. Its record ({size / 1024:.1f} KB) has not changed since you "
            "claimed it. A compaction removes what you have read, so after each one the record can look new and you "
            "may be reading it again. If you have saved work for it (a commit, a changed file, a test run, a note), "
            "keep going and write a progress note soon. If you have only been reading, the worker loop's step for a "
            "goal that will not fit applies: release it unstarted with reason kind other, naming these numbers, "
            "verify that it reads pending, and select your next unit. To see what you hold (read-only): bash "
            f"core/scripts/aspirations-query.sh --goal-field claimed_by_sid {sid}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--sid", required=True)
    ap.add_argument("--session-dir", help="tests: the session folder (default: the agent's sessions/<SID>)")
    ap.add_argument("--now", help="tests: naive UTC ISO time")
    ap.add_argument("--query-cmd", help="tests: a shell command printing the held-goal JSON list")
    ap.add_argument("--host", help="tests: the host name the trial gate reads")
    args = ap.parse_args(argv)
    try:
        host = args.host or socket.gethostname()
        trial = _trial_hosts()
        if trial and host not in trial:
            return 0
        if args.session_dir:
            session_dir = Path(args.session_dir)
        else:
            sys.path.insert(0, str(SCRIPT_DIR))
            from _paths import agent_session_dir
            session_dir = agent_session_dir(args.agent, args.sid)
        now = _ts(args.now) if args.now else datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        for line in notes(session_dir, args.sid, args.agent, now, args.query_cmd):
            print(line)
    except Exception:  # noqa: BLE001 -- a hook step must never cost the resume
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
