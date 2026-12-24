#!/usr/bin/env python3
"""partner-held-goals.py: which goals a partner holds, from ONE team-state read.

Two loop steps ask whether a partner is in_flight on a goal: the authoritative
claim-conflict gate (aspirations-loop-digest Phase 4, just before
aspirations-claim.sh) and the selection-time hint in aspirations-select. Each
had the model run team-state-read.sh twice per partner (`in_flight.goal_id`
and `in_flight_bodies`), union the two by hand, and apply the queue rule:
agent ids repeat per queue, so only a `world` goal or a `cross-agent:<partner>`
goal can be the partner's.

Both surfaces are read, always: `in_flight` is reducer-owned, so a partner
running as a WORKER Body shows only in `in_flight_bodies.<sid>` (g-306-276).
Staleness is body_row_reaper's job, not this script's.

Subcommands (each prints one JSON object, exit 0, except as said below):
  check --goal-id G --source S
      {"held": bool, "holder": agent|null, "surface": "in_flight"|"in_flight_bodies.<sid>"|null}
  filter        (stdin: JSON list of ranked goals, each with goal_id and source)
      {"kept": [...], "dropped": [{"goal_id", "holder"}], "partner_held_ids": [...]}
  filter --from-walk
      the same, over the rows this session's last `pace_forecast.py walk --top N`
      showed (its first N kept rows, saved by the walk), so the caller need not
      echo them back. No such walk in the last 600 s (pace_forecast.load_kept_rows)
      prints "partner-held-goals: no saved walk (<reason>); pipe ..." on stderr, nothing on
      stdout, and exits 3: never a filter over an empty list.
On an unreadable team state both add "error" and hold nothing back (held false,
every goal kept), so a broken read does not freeze selection; the
"error" key is the caller's signal to say so. The claim gate
(goal-claim-start.py pre) reads it as "cannot tell" and does not claim.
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


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def me():
    return os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or ""


def holds(agent_status, self_name):
    """{agent: [(goal_id, surface)]} from in_flight and in_flight_bodies, self excluded."""
    out = {}
    for agent, row in (agent_status or {}).items():
        if agent == self_name or not isinstance(row, dict):
            continue
        got = []
        inf = row.get("in_flight")
        if isinstance(inf, dict) and isinstance(inf.get("goal_id"), str) and inf["goal_id"]:
            got.append((inf["goal_id"], "in_flight"))
        bodies = row.get("in_flight_bodies")
        for sid, body in (bodies.items() if isinstance(bodies, dict) else []):
            if isinstance(body, dict) and isinstance(body.get("goal_id"), str) and body["goal_id"]:
                got.append((body["goal_id"], "in_flight_bodies.%s" % sid))
        if got:
            out[agent] = got
    return out


def _can_be_partners(source, agent):
    return source == "world" or source == "cross-agent:%s" % agent


def read_status(run):
    rc, out, err = run("team-state-read.sh", "--field", "agent_status", "--json")
    if rc != 0:
        raise RuntimeError("team-state-read.sh exit %s: %s" % (rc, (err or "").strip()[:160]))
    try:
        data = json.loads(out or "")
    except ValueError:
        raise RuntimeError("team-state-read.sh: not JSON (%d bytes)" % len(out or ""))
    if isinstance(data, dict) and isinstance(data.get("agent_status"), dict):
        data = data["agent_status"]
    if not isinstance(data, dict):
        raise RuntimeError("team-state-read.sh: agent_status is not a map")
    return data


def check(goal_id, source, held_map):
    for agent, rows in held_map.items():
        if not _can_be_partners(source, agent):
            continue
        for gid, surface in rows:
            if gid == goal_id:
                return {"held": True, "holder": agent, "surface": surface}
    return {"held": False, "holder": None, "surface": None}


def filter_goals(goals, held_map):
    kept, dropped = [], []
    for g in goals:
        hit = check(g.get("goal_id"), g.get("source"), held_map) if isinstance(g, dict) else {"held": False}
        if hit["held"]:
            dropped.append({"goal_id": g.get("goal_id"), "holder": hit["holder"]})
        else:
            kept.append(g)
    ids = sorted({gid for rows in held_map.values() for gid, _ in rows})
    return {"kept": kept, "dropped": dropped, "partner_held_ids": ids}


def walk_rows():
    """The rows the last walk showed: its first `top` kept rows. Raises as load_kept_rows does,
    and on a saved walk that does not say how many rows it showed."""
    from pace_forecast import load_kept_rows
    rows, top = load_kept_rows()
    if not isinstance(top, int) or top < 1:
        raise ValueError("the saved walk does not say how many rows it showed")
    return rows[:top]


def main(argv=None, run=_run, stdin=None, walk=walk_rows):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--goal-id", required=True)
    c.add_argument("--source", required=True)
    f = sub.add_parser("filter")
    f.add_argument("--from-walk", action="store_true",
                   help="filter the rows the last walk --top N showed instead of stdin")
    args = ap.parse_args(argv)
    goals = None
    if args.cmd == "filter" and args.from_walk:
        try:
            goals = walk()
        except Exception as e:  # noqa: BLE001 -- every failure is "unknown", never an empty list
            print("partner-held-goals: no saved walk (%s: %s); pipe the ranked goals in instead"
                  % (type(e).__name__, e), file=sys.stderr)
            return 3
    elif args.cmd == "filter":
        try:
            goals = json.loads(stdin if stdin is not None else sys.stdin.read())
            if not isinstance(goals, list):
                raise ValueError("not a list")
        except ValueError as e:
            # kept is null, not []: an empty list would read as "every goal is held".
            print(json.dumps({"kept": None, "dropped": [], "partner_held_ids": [],
                              "error": "stdin is not a JSON list of goals (%s)" % e}))
            return 0
    try:
        held_map = holds(read_status(run), me())
        err = None
    except RuntimeError as e:
        held_map, err = {}, str(e)
    res = check(args.goal_id, args.source, held_map) if args.cmd == "check" else filter_goals(goals, held_map)
    if err:
        res["error"] = err
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
