#!/usr/bin/env python3
"""execution-feedback-post.py: post a cross-agent execution-feedback rating (state-update Step 8.11).

After a deep world-queue goal, the executing agent rates the goal for the agent
that wrote it (core/config/conventions/board.md, Execution Feedback Schema).
The four ratings are the model's judgment. Everything around them was model
bookkeeping: read the goal, find its author (`filed_by_agent`, then
`created_by`; never `discovered_by`, which holds a goal id), skip when the
author is this agent or unknown, assemble the feedback JSON, build the tags,
and post to the feedback channel. This script does that part.

Usage:
  execution-feedback-post.sh --goal-id G --clarity N --scope N --verify N
      --friction low|medium|high [--notes TEXT] [--dry-run]

Prints one JSON object on stdout and exits 0 (state-update must not stall):
  {"action": "posted"|"skip"|"dry-run"|"error", "reason": ..., "created_by": ...,
   "line": "▸ Execution feedback: clarity=.. scope=.. verify=.. friction=.."}
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


class PostError(Exception):
    pass


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def agent_name():
    for var in ("MIND_AGENT", "MIND_AGENT"):
        v = os.environ.get(var, "").strip()
        if v:
            return v
    raise PostError("no agent bound (MIND_AGENT / MIND_AGENT unset)")


def world_goal(goal_id, run):
    rc, out, err = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    if rc != 0:
        raise PostError("aspirations-query.sh exit %s: %s" % (rc, (err or "").strip()[:160]))
    try:
        rows = json.loads(out or "")
    except ValueError:
        raise PostError("aspirations-query.sh: not JSON (%d bytes)" % len(out or ""))
    rows = [r for r in rows if isinstance(r, dict) and r.get("source") == "world"]
    if not rows:
        raise PostError("goal %s not found in the world queue" % goal_id)
    return rows[0]


def author(goal):
    """filed_by_agent carries the creating agent; created_by is the legacy field.
    discovered_by holds the DISCOVERING goal's id, never an agent, so it is not read."""
    return goal.get("filed_by_agent") or goal.get("created_by") or "unknown"


def build(goal_id, created_by, executed_by, clarity, scope, verify, friction, notes):
    return {"goal_id": goal_id, "created_by": created_by, "executed_by": executed_by,
            "clarity": clarity, "scope_accuracy": scope, "verification_quality": verify,
            "friction": friction, "notes": notes or ""}


def post(args, run=_run):
    me = agent_name()
    goal = world_goal(args.goal_id, run)
    by = author(goal)
    if by == "unknown":
        return {"action": "skip", "reason": "author unknown", "created_by": by}
    if by == me:
        return {"action": "skip", "reason": "own goal", "created_by": by}
    fb = build(args.goal_id, by, me, args.clarity, args.scope, args.verify,
               args.friction, args.notes)
    line = ("▸ Execution feedback: clarity=%d scope=%d verify=%d friction=%s"
            % (args.clarity, args.scope, args.verify, args.friction))
    if args.dry_run:
        return {"action": "dry-run", "created_by": by, "feedback": fb, "line": line}
    rc, out, err = run("board-post.sh", "--channel", "feedback", "--type", "execution-feedback",
                       "--tags", "%s,created_by:%s" % (args.goal_id, by), stdin=json.dumps(fb))
    if rc != 0:
        raise PostError("board-post.sh exit %s: %s" % (rc, (err or out or "").strip()[:160]))
    return {"action": "posted", "created_by": by, "line": line}


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal-id", required=True)
    rating = lambda s: _rating(ap, s)  # noqa: E731
    ap.add_argument("--clarity", required=True, type=rating,
                    help="1-5: was the description clear and actionable?")
    ap.add_argument("--scope", required=True, type=rating,
                    help="1-5: was the effort estimate right? 1=wildly off, 5=spot on")
    ap.add_argument("--verify", required=True, type=rating,
                    help="1-5: were the verification checks testable and sufficient?")
    ap.add_argument("--friction", required=True, choices=["low", "medium", "high"])
    ap.add_argument("--notes", default="", help="what was missing or wrong (friction medium/high)")
    ap.add_argument("--dry-run", action="store_true", help="print the feedback; post nothing")
    args = ap.parse_args(argv)
    try:
        res = post(args, run)
    except PostError as e:
        res = {"action": "error", "reason": str(e)}
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _rating(ap, s):
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError("rating must be an integer 1-5, got %r" % s)
    if not 1 <= n <= 5:
        raise argparse.ArgumentTypeError("rating must be 1-5, got %d" % n)
    return n


if __name__ == "__main__":
    sys.exit(main())
