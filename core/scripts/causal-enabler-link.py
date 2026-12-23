#!/usr/bin/env python3
"""causal-enabler-link -- record which earlier experience enabled this goal (Phase 4.27).

aspirations-execute Phase 4.27 (Causal Enabler Scan) used to have the model do
every step of this by hand, for each helpful retrieved item that names a source
goal:
  - read that goal's experience records and pick the one whose `created` most
    closely precedes this execution (g-115-4924: resolve, never construct);
  - "count goals completed between then and now" for `temporal_distance`, a
    number nothing in context held;
  - append {experience_id, relationship, temporal_distance} to `enabled_by` on
    "exp-{goal.id}-*", a glob that experience-update-field.sh does not expand.

`state-update-audit.py cmd_temporal_credit` is the only reader of these edges:
it credits each enabler `learning_value * gamma ** temporal_distance`. So a
guessed distance is a guessed credit.

Usage:
    causal-enabler-link.py --goal GOAL_ID --source-goal SOURCE_GOAL_ID [--dry-run]

Rules:
  - This execution's record is the newest experience record of --goal (Phase
    4.25 has just written it). None -> skip.
  - The enabler is the record of --source-goal with the latest `created` that
    is still before this execution's `created`. None -> skip (the documented
    skip: an absent edge is visibly a gap, a dangling one reads as coverage).
  - temporal_distance = how many other goals have a goal_execution experience
    record created strictly between the two (distinct goal ids; the source and
    this goal are not counted). Only deep closes write one, and only the live
    store is read, so this counts deep closes in the window.
  - An `enabled_by` entry already naming the enabler -> skip (idempotent).
    Existing entries are kept as they are.
  - Otherwise write the list back with experience-update-field.sh, unless
    --dry-run.

Output: one JSON line, {linked, reason, experience_id, enabler_id,
temporal_distance}. Exit 0 whether linked or skipped; 1 when a read or the
write failed.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

RELATIONSHIP = "provided_foundation"
SUBPROCESS_TIMEOUT = 120


class ReadError(Exception):
    pass


def _run(script, *args):
    from _runtime_bash import bash_cmd
    try:
        return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                              text=True, timeout=SUBPROCESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess([script, *args], 124, "", "timed out")


def read_list(*args):
    """experience-read.sh with a filter: always a list, or ReadError."""
    proc = _run("experience-read.sh", *args)
    if proc.returncode != 0:
        raise ReadError(f"experience-read.sh {' '.join(args)} exit {proc.returncode}")
    try:
        rows = json.loads(proc.stdout or "[]")
    except ValueError:
        raise ReadError(f"experience-read.sh {' '.join(args)} printed no JSON")
    if not isinstance(rows, list):
        raise ReadError(f"experience-read.sh {' '.join(args)} did not return a list")
    return [r for r in rows if isinstance(r, dict)]


def _when(rec):
    raw = rec.get("created")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        ts = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts.replace(tzinfo=None) if ts.tzinfo else ts


def plan(goal_id, source_goal, own, source, executions):
    """Pure decision: the edge to append, or why not. Returns (result, new_list)."""
    out = {"linked": False, "reason": "", "experience_id": None, "enabler_id": None,
           "temporal_distance": None}
    dated_own = [(r, _when(r)) for r in own if _when(r) is not None and r.get("id")]
    if not dated_own:
        out["reason"] = f"no dated experience record for {goal_id}"
        return out, None
    current, at = max(dated_own, key=lambda p: p[1])
    out["experience_id"] = current["id"]
    before = [(r, _when(r)) for r in source
              if _when(r) is not None and _when(r) < at and r.get("id") and r.get("id") != current["id"]]
    if not before:
        out["reason"] = f"no record of {source_goal} precedes this execution"
        return out, None
    enabler, since = max(before, key=lambda p: p[1])
    out["enabler_id"] = enabler["id"]
    between = set()
    for r in executions:
        w = _when(r)
        g = r.get("goal_id") or r.get("id")
        if w is not None and since < w < at and g not in (goal_id, source_goal):
            between.add(g)
    out["temporal_distance"] = len(between)
    existing = current.get("enabled_by")
    existing = list(existing) if isinstance(existing, list) else []
    if any(isinstance(e, dict) and e.get("experience_id") == enabler["id"] for e in existing):
        out["reason"] = "already linked"
        return out, None
    edge = {"experience_id": enabler["id"], "relationship": RELATIONSHIP,
            "temporal_distance": len(between)}
    return out, existing + [edge]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True, help="the goal being closed")
    ap.add_argument("--source-goal", required=True, help="the goal that produced the helpful item")
    ap.add_argument("--dry-run", action="store_true", help="decide, but write nothing")
    args = ap.parse_args(argv)
    try:
        own = read_list("--goal", args.goal)
        source = read_list("--goal", args.source_goal)
        executions = read_list("--type", "goal_execution")
    except ReadError as e:
        print(json.dumps({"linked": False, "reason": str(e)}))
        return 1
    out, new_list = plan(args.goal, args.source_goal, own, source, executions)
    if new_list is not None:
        if args.dry_run:
            out["reason"] = "dry run: would link"
        else:
            proc = _run("experience-update-field.sh", out["experience_id"], "enabled_by",
                        json.dumps(new_list))
            if proc.returncode != 0:
                out["reason"] = f"write failed: {(proc.stderr or proc.stdout).strip()[:200]}"
                print(json.dumps(out))
                return 1
            out.update(linked=True, reason="linked")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
