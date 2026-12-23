#!/usr/bin/env python3
"""team-state-session-end — the mechanical half of /aspirations-consolidate Step 8.87.

At session end the agent publishes its row to team-state and refreshes the
shared critical_blockers list. The skill had the model write three nested
leaves one by one, re-read the row and check by eye that `beliefs` and
`last_fresh_eyes_run` survived (guard-2769: a whole-row write once destroyed
them), parse `goal-selector.sh blocked`, and build the top-3 critical_blockers
JSON field by field. This command does that. What stays with the model is the
recovery when a key WAS lost (history-list / history-diff, then re-set only the
lost leaves), and Step 9's use of the blocked data, which this prints.

Writes, all nested leaves (never the bare row path, guard-2769):
  agent_status.<agent>.last_active             = now (naive UTC)
  agent_status.<agent>.current_focus           = "session ended"
  agent_status.<agent>.session_goals_completed = --goals (the PARAMETER, never
                                                 the working-memory list of the
                                                 same name -- g-115-4935)
and, when goal-selector reports bottlenecks, critical_blockers = the top 3
(goal_id, title, cause, downstream_count, updated_by, updated_at).

The row is read before and after the writes. `lost` names every key that was
present before and is gone after; `beliefs` and `last_fresh_eyes_run` are
always reported, since those are the two the incident destroyed.

Exit: 0 written and nothing lost; 1 a write failed or a key was lost (the
model recovers); 3 the row could not be read; 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

WATCHED = ("beliefs", "last_fresh_eyes_run")


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _row(agent, run):
    rc, out, err = run("team-state-read.sh", "--field", "agent_status.%s" % agent, "--json")
    if rc != 0:
        raise RuntimeError("team-state-read.sh exit %s: %s" % (rc, (err or out).strip()[:160]))
    out = (out or "").strip()
    data = json.loads(out) if out and out != "null" else {}
    return data if isinstance(data, dict) else {}


def _set(field, value, run):
    rc, out, err = run("team-state-update.sh", "--field", field, "--value-stdin", stdin=json.dumps(value))
    return rc == 0, (err or out).strip()[:160]


def top_blockers(blocked, agent, now):
    rows = []
    for b in (blocked or {}).get("bottlenecks") or []:
        if isinstance(b, dict):
            rows.append({"goal_id": b.get("goal_id"), "title": b.get("title"), "cause": b.get("cause"),
                         "downstream_count": b.get("downstream_count"), "updated_by": agent, "updated_at": now})
    return rows[:3]


def session_end(agent, goals, run=None, now=None):
    """(rc, result)."""
    run = run or _run
    now = now or datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        before = _row(agent, run)
    except (RuntimeError, ValueError) as e:
        return 3, {"error": "row unreadable before the write: %s" % e}
    failed = []
    for leaf, value in (("last_active", now), ("current_focus", "session ended"),
                        ("session_goals_completed", goals)):
        ok, said = _set("agent_status.%s.%s" % (agent, leaf), value, run)
        if not ok:
            failed.append("%s: %s" % (leaf, said))
    try:
        after = _row(agent, run)
    except (RuntimeError, ValueError) as e:
        return 3, {"error": "row unreadable after the write, so loss cannot be ruled out: %s" % e,
                   "failed_writes": failed}
    lost = sorted(k for k in before if k not in after)
    result = {"agent": agent, "goals": goals, "failed_writes": failed, "lost": lost,
              "watched": {k: k in after for k in WATCHED}}
    rc, out, err = run("goal-selector.sh", "blocked")
    try:
        blocked = json.loads(out) if rc == 0 and out.strip() else None
    except ValueError:
        blocked = None
    if blocked is None:
        result["blocked_error"] = "goal-selector.sh blocked exit %s" % rc
    else:
        result["blocked"] = blocked
        cb = top_blockers(blocked, agent, now)
        if cb:
            ok, said = _set("critical_blockers", cb, run)
            result["critical_blockers"] = len(cb) if ok else "FAILED: %s" % said
            if not ok:
                failed.append("critical_blockers: %s" % said)
    return (1 if failed or lost else 0), result


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(
        prog="team-state-session-end.sh",
        description="Publish the session-end team-state row (three nested leaves), check no key was lost, "
                    "and refresh critical_blockers from goal-selector's bottlenecks.")
    ap.add_argument("--goals", type=int, required=True, help="the goals_completed_this_session parameter")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT"))
    args = ap.parse_args(argv)
    if not args.agent:
        print("team-state-session-end: no agent (MIND_AGENT unset; pass --agent)", file=sys.stderr)
        return 2
    rc, result = session_end(args.agent, args.goals, run=run)
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
