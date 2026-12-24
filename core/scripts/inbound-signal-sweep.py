#!/usr/bin/env python3
"""inbound-signal-sweep — the mechanical half of /aspirations-execute Phase 3.97.

Between claiming a goal and executing it, a partner may have posted on the
coordination board or claimed overlapping work. The skill had the model read
30 minutes of coordination posts and keep the ones another agent wrote, read
team-state and look for a partner claim that overlaps this goal, build a
retrieval query from the first 200 characters of the signals, run it, and
write a diary line. This command does all of that. What stays with the model
is the decision: defer, or release and reclaim, or carry on.

Partner claims come from BOTH team-state surfaces, `in_flight` and
`in_flight_bodies.<sid>` (coordination.md, "in_flight Field": reading only
`in_flight` misses every worker-executed claim, which is most of them).
A claim overlaps this goal when it is this goal, one of its blocked_by goals,
or a goal of the same aspiration (g-<asp>-<n>).

Fail-open by contract: a probe that errors adds a note under `errors` and the
sweep carries on; it never blocks execution. Writes only the diary line, and
only when a signal fired. Exit 0 always (2 on usage).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

GOAL_RE = re.compile(r"^g-(\d+)-\d+$")


def _run(script, *args, stdin=None):
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _author(a):
    return str(a or "").partition("@")[0]


def _asp(goal_id):
    m = GOAL_RE.match(str(goal_id or ""))
    return m.group(1) if m else None


def board_signals(rows, me):
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and _author(r.get("author")) not in ("", me):
            out.append({"type": "board_post", "id": r.get("id"), "author": r.get("author"),
                        "text": str(r.get("text") or "")})
    return out


def claims(agent_status, me):
    """[(agent, goal_id, surface)] from in_flight and in_flight_bodies, self excluded."""
    out = []
    for agent, row in (agent_status or {}).items():
        if agent == me or not isinstance(row, dict):
            continue
        inf = row.get("in_flight")
        if isinstance(inf, dict) and inf.get("goal_id"):
            out.append((agent, inf["goal_id"], "in_flight"))
        for sid, body in (row.get("in_flight_bodies") or {}).items():
            if isinstance(body, dict) and body.get("goal_id"):
                out.append((agent, body["goal_id"], "in_flight_bodies.%s" % sid))
    return out


def overlaps(claim_list, goal, blocked_by):
    out = []
    for agent, gid, surface in claim_list:
        if gid == goal:
            why = "claims this same goal"
        elif gid in blocked_by:
            why = "claims %s, which this goal is blocked by" % gid
        elif _asp(gid) and _asp(gid) == _asp(goal):
            why = "claims %s in the same aspiration" % gid
        else:
            continue
        out.append({"type": "partner_overlap", "agent": agent, "goal_id": gid, "surface": surface,
                    "text": "%s %s" % (agent, why)})
    return out


def sweep(goal, category, blocked_by, me, run=None):
    run = run or _run
    errors, signals = [], []
    rc, out, err = run("board-read.sh", "--channel", "coordination", "--since", "30m", "--json")
    try:
        if rc != 0:
            raise ValueError("exit %s: %s" % (rc, (err or "").strip()[:120]))
        # board-read.sh --json prints JSONL, one object per line (guard-726).
        signals += board_signals([json.loads(line) for line in out.splitlines() if line.strip()], me)
    except ValueError as e:
        errors.append("board-read.sh: %s" % e)
    rc, out, err = run("team-state-read.sh", "--field", "agent_status", "--json")
    try:
        if rc != 0:
            raise ValueError("exit %s: %s" % (rc, (err or "").strip()[:120]))
        status = json.loads(out) if out.strip() else {}
        signals += overlaps(claims(status if isinstance(status, dict) else {}, me), goal, blocked_by)
    except ValueError as e:
        errors.append("team-state-read.sh: %s" % e)
    result = {"goal": goal, "signals": signals, "count": len(signals), "errors": errors}
    if not signals:
        return result
    summary = " ".join(s["text"][:200] for s in signals)[:200]
    query = ("%s %s" % (category or "", summary)).strip()
    result["query"] = query
    rc, out, err = run("retrieve.sh", "--category", query, "--depth", "shallow", "--read-only")
    if rc == 0:
        try:
            result["retrieved"] = json.loads(out)
        except ValueError:
            result["retrieved"] = out.strip()[:4000]
    else:
        errors.append("retrieve.sh: exit %s" % rc)
    line = {"entry_type": "observation", "goal_id": goal,
            "content": "Inbound signal sweep: %d signals, retrieved context" % len(signals)}
    rc, _, err = run("execution-diary.sh", "append", stdin=json.dumps(line))
    if rc != 0:
        errors.append("execution-diary.sh: exit %s" % rc)
    return result


def main(argv=None, run=None):
    ap = argparse.ArgumentParser(
        prog="inbound-signal-sweep.sh",
        description="Coordination posts from other agents (last 30m) and partner claims overlapping this goal; "
                    "when any fired, the retrieval for them and a diary line. Fail-open, exit 0.")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--category", default="")
    ap.add_argument("--blocked-by", default="", help="comma-separated goal ids")
    args = ap.parse_args(argv)
    me = os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""
    blocked = [b.strip() for b in args.blocked_by.split(",") if b.strip()]
    try:
        result = sweep(args.goal, args.category, blocked, me, run=run)
    except Exception as e:  # noqa: BLE001  # fail-open: the sweep never blocks execution
        result = {"goal": args.goal, "signals": [], "count": 0, "errors": ["sweep: %s" % e]}
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
