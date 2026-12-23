#!/usr/bin/env python3
"""self-abstain.py: the writes of aspirations-select Phase 2.55 (self-abstention), in one call.

The model judges whether a goal needs a capability outside its self.md "What I Do"
(and, under the directive and cross-agent-routed exemptions, whether it may abstain
at all). Once it has, the rest was bookkeeping it ran by hand: read the goal, work
out the locus gate, pick one of three branches, two timestamped
aspirations-update-goal.sh writes, and a coordination board post.

Usage:
  self-abstain.sh --goal G --gap "<specific gap>" [--gap-kind skill|locus] [--source world|agent]

Locus gate (g-115-9179): the gap is a LOCUS gap when --gap-kind locus (a host,
machine or live-session gap), or the goal has a non-empty requires_capability, or
its intended_agent is set and is not "either". A skill-gap defer is right; a locus
gap must not be deferred, or N-1 correct abstentions read as impossibility.

Branches, as the skill had them:
  double_skill_defer  another agent already abstained, and the gap is a skill gap:
                      defer_reason "Both agents abstained — needs user attention or
                      capability expansion" + defer_reason_set_at.
  locus_gated         another agent already abstained, and the gap is a locus gap:
                      no defer_reason and no abstained_by write (scalar field), so the
                      goal stays visible to the locus holder.
  first_abstain       otherwise: abstained_by <this agent> + abstained_at.
Every branch posts "Abstaining: <goal> — capability mismatch: <gap>" to the
coordination channel (type status, tags abstain,<goal>,<category>).

Prints {"goal_id", "branch", "locus_gated", "writes", "posted", "errors"}. Exit 0;
exit 2 when the agent name or the goal cannot be read (nothing written).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

DOUBLE_REASON = "Both agents abstained — needs user attention or capability expansion"


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def read_goal(run, goal_id, source=None):
    rc, out, err = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    try:
        rows = json.loads(out or "")
    except ValueError:
        rows = None
    if rc != 0 or rows is None:
        raise LookupError("aspirations-query.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    rows = [r for r in (rows if isinstance(rows, list) else [rows])
            if isinstance(r, dict) and r.get("id") == goal_id
            and (source is None or r.get("source") in (None, source))]
    if not rows:
        raise LookupError("goal %s not found%s" % (goal_id, " in %s" % source if source else ""))
    return rows[0]


def is_locus_gated(goal, gap_kind):
    intended = (goal.get("intended_agent") or "").strip()
    return (gap_kind == "locus" or bool(goal.get("requires_capability"))
            or bool(intended and intended != "either"))


def abstain(goal, agent, gap, gap_kind="skill", source=None, run=_run, now=None):
    gid = goal["id"]
    src = source or goal.get("source") or "world"
    stamp = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    locus = is_locus_gated(goal, gap_kind)
    other = goal.get("abstained_by")
    res = {"goal_id": gid, "branch": None, "locus_gated": locus, "writes": [],
           "posted": False, "errors": []}
    if other and other != agent and not locus:
        res["branch"] = "double_skill_defer"
        writes = [("defer_reason", DOUBLE_REASON), ("defer_reason_set_at", stamp)]
    elif other and other != agent:
        res["branch"] = "locus_gated"
        writes = []
    else:
        res["branch"] = "first_abstain"
        writes = [("abstained_by", agent), ("abstained_at", stamp)]
    for field, value in writes:
        rc, out, err = run("aspirations-update-goal.sh", "--source", src, gid, field, value)
        if rc == 0:
            res["writes"].append(field)
        else:
            res["errors"].append("update-goal %s rc=%s: %s" % (field, rc, (err or out or "").strip()[:160]))
            break  # the pair is one fact; never leave a timestamp without its field
    tags = ",".join(t for t in ("abstain", gid, goal.get("category") or "") if t)
    rc, out, err = run("board-post.sh", "--channel", "coordination", "--type", "status",
                       "--tags", tags,
                       stdin="Abstaining: %s — capability mismatch: %s" % (gid, gap))
    if rc == 0:
        res["posted"] = True
    else:
        res["errors"].append("board-post.sh rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
    return res


def main(argv=None, run=_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--gap", required=True, help="the specific capability gap, one line")
    ap.add_argument("--gap-kind", default="skill", choices=("skill", "locus"))
    ap.add_argument("--source", default=None, choices=("world", "agent"))
    a = ap.parse_args(argv)
    agent = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    if not agent:
        print(json.dumps({"goal_id": a.goal, "errors": ["no bound agent (MIND_AGENT / MIND_AGENT unset)"]}))
        return 2
    try:
        goal = read_goal(run, a.goal, a.source)
    except LookupError as exc:
        print(json.dumps({"goal_id": a.goal, "errors": [str(exc)]}))
        return 2
    print(json.dumps(abstain(goal, agent, a.gap, a.gap_kind, a.source, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
