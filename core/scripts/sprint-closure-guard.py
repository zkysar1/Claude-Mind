#!/usr/bin/env python3
"""sprint-closure-guard — /sprint-planning Phase 4 step 2's closure guards as one read.

Before a sprint pass skips or expires a goal, the skill refuses the close when
the target is in-progress, is already terminal, is absent from the live set, or
is named in any live goal's blocked_by (guard-1690: closing it would strand that
dependent on an edge nobody will clear by completing the work). A recurring
goal is never skipped: it is retired as recurring=false + status=expired + an
outcome_note (guard-1031). The skill had the model run those checks by hand for
each proposed close, including a search of every live goal's blocked_by.

USAGE
    sprint-closure-guard.sh --action skip|expire|retire --goal g-12-3 [--goal ...]

For each goal it reads the rows with `aspirations-query.sh --goal-field id <g>
--full` (a superseded stub is dropped; two live rows are AMBIGUOUS, never
guessed) and the dependents with `--goal-field blocked_by <g> --full` (the
endpoint matches a list that contains the id, and a bare-string field equal to
it). A dependent counts when it is not terminal.

VERDICTS: ALLOW, or REFUSE with every reason that applies; UNREADABLE when a
read failed. `retire` is for a recurring goal only, and skip/expire refuse one.

Exit: 0 every goal ALLOW; 1 at least one REFUSE; 2 usage; 3 at least one goal
UNREADABLE (wins over 1: a close that was not checked is not allowed).
Reads only: the write stays with aspirations-update-goal.sh.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _goal_census import TERMINAL_STATUSES  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

GOAL_ID_RE = re.compile(r"^g-\d+-\d+[a-z0-9-]*$")


class Unreadable(Exception):
    """A store read failed."""


def _query(field, value):
    """Rows from aspirations-query.sh --goal-field <field> <value> --full; raises Unreadable."""
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", field, value, "--full"),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except Exception as e:  # noqa: BLE001
        raise Unreadable(str(e))
    if proc.returncode != 0:
        raise Unreadable("%s query rc=%d: %s" % (field, proc.returncode,
                                                 (proc.stderr or proc.stdout).strip()[:200]))
    try:
        rows = json.loads(proc.stdout) if proc.stdout.strip() else []
    except ValueError as e:
        raise Unreadable("%s query output is not JSON: %s" % (field, e))
    if not isinstance(rows, list):
        raise Unreadable("%s query output is not a list" % field)
    return [r for r in rows if isinstance(r, dict)]


def _gid(row):
    return row.get("id") or row.get("goal_id") or "?"


def check(goal_id, action, query=None):
    """{goal, verdict, reasons, status} for one proposed close."""
    query = query or _query
    try:
        rows = query("id", goal_id)
        live = [r for r in rows if r.get("status") != "superseded"]
        reasons = []
        status = None
        if not live:
            reasons.append("absent from the live set (no live row in either queue)")
        elif len(live) > 1:
            reasons.append("%d live rows: settle which is the goal before closing it" % len(live))
        else:
            row = live[0]
            status = row.get("status")
            if status == "in-progress":
                reasons.append("in-progress%s" % (
                    " (claimed by %s)" % row["claimed_by"] if row.get("claimed_by") else ""))
            elif status in TERMINAL_STATUSES:
                reasons.append("already terminal (%s)" % status)
            recurring = row.get("recurring") is True
            if recurring and action != "retire":
                reasons.append("recurring: retire it (recurring=false + status=expired + "
                               "outcome_note, guard-1031), never a bare %s" % action)
            if action == "retire" and not recurring:
                reasons.append("not recurring: skip or expire it instead of retire")
        dependents = [r for r in query("blocked_by", goal_id)
                      if r.get("status") not in TERMINAL_STATUSES and _gid(r) != goal_id]
        if dependents:
            names = sorted({"%s (%s)" % (_gid(r), r.get("status")) for r in dependents})
            reasons.append("named in the blocked_by of live goal%s %s (guard-1690)" % (
                "s" if len(names) > 1 else "", ", ".join(names)))
    except Unreadable as e:
        return {"goal": goal_id, "verdict": "UNREADABLE", "reasons": [str(e)], "status": None}
    return {"goal": goal_id, "verdict": "REFUSE" if reasons else "ALLOW",
            "reasons": reasons, "status": status}


def exit_code(results):
    verdicts = {r["verdict"] for r in results}
    if "UNREADABLE" in verdicts:
        return 3
    return 1 if "REFUSE" in verdicts else 0


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="sprint-closure-guard.sh",
        description="Refuse a sprint skip, expire or retire whose target is in-progress, terminal, "
                    "absent, ambiguous, the wrong kind for the action, or named in a live goal's "
                    "blocked_by. Reads only.")
    p.add_argument("--action", required=True, choices=("skip", "expire", "retire"))
    p.add_argument("--goal", required=True, action="append", help="a goal id; repeat for several")
    p.add_argument("--json", action="store_true", help="print the results as JSON")
    args = p.parse_args(argv)
    bad = [g for g in args.goal if not GOAL_ID_RE.match(g)]
    if bad:
        print("sprint-closure-guard: not a goal id: %s" % ", ".join(bad), file=sys.stderr)
        return 2
    results = [check(g, args.action) for g in dict.fromkeys(args.goal)]
    code = exit_code(results)
    if args.json:
        print(json.dumps({"action": args.action, "results": results, "exit": code}, indent=2))
        return code
    for r in results:
        line = "%-10s %s" % (r["verdict"], r["goal"])
        if r["status"]:
            line += " [%s]" % r["status"]
        if r["reasons"]:
            line += ": " + "; ".join(r["reasons"])
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
