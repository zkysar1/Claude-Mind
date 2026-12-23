#!/usr/bin/env python3
"""sprint-plan-store-check — Phase 5 step 1 of /sprint-planning as one read.

Before the plan is published, every goal it names as a top item must read in
the store the way the plan says: priority, intended_agent, status, and no live
defer_reason. The selector also offers a goal whose free-form hold passed
120 h, so a named pick is judged by its store row and never by the selector
order (2 of 15 named picks failed this on 2026-11-24). This is also the second
read of every Phase 4 write: a read-back straight after a write shows it
landed, not that it survives a stale whole-body write minutes later
(g-378-13859). So run it after the delay guard-7724 names.

The skill had the model re-read each named goal with --full and compare the
fields by eye. This command does that comparison.

INPUT: --plan FILE, a JSON list. Each entry names a goal and the fields the plan
says it has:

    [{"goal": "g-12-3", "priority": "HIGH", "intended_agent": "alpha"},
     {"goal": "g-40-1", "status": "pending"}]

Any field may be named; only the named fields are compared, as strings. A live
defer_reason (non-empty) fails the entry unless the entry names defer_reason
itself.

ROWS: aspirations-query.sh --goal-field id <goal> --full. The query reads both
queues, so a re-homed goal can match twice (the live row and the superseded
stub). The stub is dropped; two live rows are reported as AMBIGUOUS, not
guessed.

Exit: 0 every entry reads as planned; 1 at least one FAIL, MISSING or
AMBIGUOUS; 2 usage (an unreadable or malformed plan file); 3 at least one
goal's rows could not be read (the query failed), which wins over 1 because
an unread entry is not a passed one.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"


class Unreadable(Exception):
    """The store could not be read for one goal."""


def _query(goal_id):
    """The goal's rows from the per-goal --full query; raises Unreadable."""
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except Exception as e:  # noqa: BLE001
        raise Unreadable(str(e))
    if proc.returncode != 0:
        raise Unreadable("query rc=%d: %s" % (proc.returncode, (proc.stderr or proc.stdout).strip()[:200]))
    try:
        rows = json.loads(proc.stdout) if proc.stdout.strip() else []
    except ValueError as e:
        raise Unreadable("query output is not JSON: %s" % e)
    if not isinstance(rows, list):
        raise Unreadable("query output is not a list")
    return rows


def _text(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True)
    return str(v)


def load_plan(path):
    """The plan entries; raises ValueError with the reason on a malformed file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("the plan must be a non-empty JSON list")
    for i, e in enumerate(data):
        if not isinstance(e, dict) or not isinstance(e.get("goal"), str) or not e["goal"].strip():
            raise ValueError("entry %d has no \"goal\" id" % i)
        if len(e) < 2:
            raise ValueError("entry %d (%s) names no field to check" % (i, e["goal"]))
    return data


def check_entry(entry, rows):
    """(verdict, problems, row) for one plan entry against its store rows."""
    live = [r for r in rows if isinstance(r, dict) and r.get("status") != "superseded"]
    if not live:
        return "MISSING", ["no live row in either queue"], None
    if len(live) > 1:
        sources = ", ".join(sorted(_text(r.get("source") or r.get("_source") or "?") for r in live))
        return "AMBIGUOUS", ["%d live rows (%s)" % (len(live), sources)], None
    row = live[0]
    problems = []
    for field, want in entry.items():
        if field == "goal":
            continue
        got = row.get(field)
        if _text(got) != _text(want):
            problems.append("%s is %s (plan: %s)" % (field, _text(got) or "unset", _text(want) or "unset"))
    if "defer_reason" not in entry and _text(row.get("defer_reason")).strip():
        problems.append("defer_reason is live: %s" % _text(row.get("defer_reason"))[:120])
    return ("FAIL" if problems else "OK"), problems, row


def run(plan, query=None):
    query = query or _query
    results = []
    for entry in plan:
        gid = entry["goal"].strip()
        try:
            rows = query(gid)
        except Unreadable as e:
            results.append({"goal": gid, "verdict": "UNREADABLE", "problems": [str(e)]})
            continue
        verdict, problems, _row = check_entry(entry, rows)
        results.append({"goal": gid, "verdict": verdict, "problems": problems})
    return results


def summarize(results):
    count = {}
    for r in results:
        count[r["verdict"]] = count.get(r["verdict"], 0) + 1
    if count.get("UNREADABLE"):
        code = 3
    elif any(v != "OK" for v in count):
        code = 1
    else:
        code = 0
    return count, code


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="sprint-plan-store-check.sh",
        description="Read every goal a sprint plan names back from the store and report each "
                    "named field that does not read as planned, and any live defer_reason. "
                    "Reads only.")
    p.add_argument("--plan", required=True,
                   help='JSON list: [{"goal": "g-12-3", "priority": "HIGH", "intended_agent": "alpha"}, ...]')
    p.add_argument("--json", action="store_true", help="print the results as JSON")
    args = p.parse_args(argv)
    try:
        plan = load_plan(args.plan)
    except (OSError, ValueError) as e:
        print("sprint-plan-store-check: %s" % e, file=sys.stderr)
        return 2
    read_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    results = run(plan)
    count, code = summarize(results)
    if args.json:
        print(json.dumps({"read_at": read_at, "results": results, "counts": count, "exit": code}, indent=2))
        return code
    for r in results:
        line = "%-10s %s" % (r["verdict"], r["goal"])
        if r["problems"]:
            line += ": " + "; ".join(r["problems"])
        print(line)
    print("PLAN-VS-STORE (read %s): %d named, %s" % (
        read_at, len(results), ", ".join("%d %s" % (n, v) for v, n in sorted(count.items()))))
    return code


if __name__ == "__main__":
    sys.exit(main())
