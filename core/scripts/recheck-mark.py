#!/usr/bin/env python3
"""Write one 0.5k recheck marker line on an open, unclaimed owner goal ().

When a precheck 0.5k detector re-fires on a finding whose owner goal is open
and unclaimed, the disposal (aspirations-precheck SKILL.md, digest § Phase 0.5k)
is ONE short line in the owner's progress_note, never a paragraph:

    <lane> re-fired [recheck:<agent> <YYYY-MM-DD>]: <one clause>

The model used to check the owner, build the sentinel and the line by hand,
remember that the line must open with a word (goal-field-append refuses a
leading "[" on an empty note, guard-6075; refused rc 5 on g-115-11975) and that
the sentinel is a bare token, and had no read-back of the lift. This does those
steps. Re-deriving the number and deciding whether it is new, which the clause
carries, stay with the model: no ratchet calls this on its own.

  1. reads the owner with recheck_marker._query_goal; refuses (exit 3) unless it
     is pending, in-progress or candidate AND unclaimed: a claimed owner is out
     of scope, the claimer reads its own note
  2. appends through goal-field-append.sh with the sentinel
     recheck-<agent>-<YYYYMMDD>, so one line per agent per day
  3. reads the note back and reports recheck_marker.lift_for: the distinct
     agents in the window and whether the owned-redetection lift is live

Prints JSON. Exit 0 appended (or already appended today), 3 not eligible,
2 a failed read or append.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import recheck_marker  # noqa: E402  the marker parser and lift predicate (SSOT)

OPEN = ("pending", "in-progress", "candidate")


def _append(source, goal_id, sentinel, line):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    args = (["--source", source] if source else []) + [goal_id, "progress_note", sentinel, line]
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / "goal-field-append.sh", *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def build_line(lane, agent, clause, today):
    lane = " ".join(str(lane).split())
    clause = " ".join(str(clause).split())
    if not lane or not clause:
        raise ValueError("--lane and --clause must be non-empty")
    if lane[0] in "[{":
        raise ValueError("the lane must open with a word (guard-6075)")
    return f"{lane} re-fired [recheck:{agent} {today.isoformat()}]: {clause}"


def mark(goal_id, lane, clause, *, source=None, agent=None, today=None, dry_run=False,
         query=None, append=None):
    agent = agent or os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT")
    if not agent:
        raise ValueError("no agent bound (MIND_AGENT)")
    today = today or date.today()
    query = query or recheck_marker._query_goal
    row = query(goal_id, source)
    if row is None:
        return {"goal_id": goal_id, "appended": False, "reason": "owner goal not found"}
    if row.get("status") not in OPEN:
        return {"goal_id": goal_id, "appended": False, "reason": f"owner status={row.get('status')}"}
    if row.get("claimed_by"):
        return {"goal_id": goal_id, "appended": False, "reason": f"owner claimed_by={row.get('claimed_by')}"}
    sentinel = f"recheck-{agent}-{today.strftime('%Y%m%d')}"
    line = build_line(lane, agent, clause, today)
    res = {"goal_id": goal_id, "appended": False, "sentinel": sentinel, "line": line}
    if dry_run:
        res["dry_run"] = True
        return res
    rc, out, err = (append or _append)(source or row.get("source"), goal_id, sentinel, line)
    if rc != 0:
        raise RuntimeError(f"goal-field-append failed, rc={rc}: {(err or out or '').strip()[:200]}")
    res["appended"] = True
    after = query(goal_id, source) or {}
    lift = recheck_marker.lift_for(after.get("progress_note") or "", now=today)
    res.update(agents_in_window=lift["agents_in_window"],
               lift_eligible=bool(lift["lift"]) and not after.get("claimed_by"),
               marker_seen=lift["latest"].get(agent) == today.isoformat())
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True, help="the owner goal id")
    ap.add_argument("--lane", required=True, help="the 0.5k lane that re-fired, e.g. unchecked-write-ratchet")
    ap.add_argument("--clause", required=True, help="one clause: what re-fired, nothing new or the delta")
    ap.add_argument("--source", choices=("world", "agent"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = mark(a.goal, a.lane, a.clause, source=a.source, dry_run=a.dry_run)
    except (ValueError, RuntimeError) as e:
        print(json.dumps({"goal_id": a.goal, "appended": False, "error": str(e)}))
        return 2
    print(json.dumps(res, indent=2))
    return 0 if res["appended"] or res.get("dry_run") else 3


if __name__ == "__main__":
    sys.exit(main())
