#!/usr/bin/env python3
"""Decide reflect-on-outcome Step 0.75 (depth calibration) in code instead of in prose.

Step 0.75 compares a goal's pre-execution depth estimate (aspirations-execute
Phase 3.95) with the class its close earned, and logs a mismatch to
`meta/depth-calibration.jsonl`. Every part of that is decidable: a tier lookup,
a subtraction and one appended line. Until this script the model evaluated it
by hand on every notable outcome and built the JSON line itself.

The prose also had the model, at every tenth logged mismatch, read the last 30
lines, find each category's dominant direction and write it under
`depth_bias_advisories:` in `meta/goal-selection-strategy.yaml`. Nothing reads
that key: no script in core/, mind_api/ or the skills, and no reader in
the sibling repos either (searched 2026-12-18). That step is dropped. The ledger
keeps every mismatch, so a reader added later can compute the bias from it.

Input (JSON on stdin):
  goal_id, category        from the goal
  estimated_depth          routine | standard | deep | null
  estimated_seconds        number | null
  outcome_class            routine_spark | routine | standard | deep
  actual_seconds           number | null
  date                     optional ISO date, for tests; default is today (UTC)

Output (JSON on stdout):
  verdict   "skipped" (no estimate or an unknown tier) | "on_target" |
            "under_estimated_depth" | "over_estimated_depth"
  estimated, actual        the two tiers compared (null when skipped)
  logged    true when a line was appended to the ledger

The ledger is `$META_DIR/depth-calibration.jsonl` (MIND_META or META_PATH,
via _paths), or the path given with --ledger. An unresolvable meta dir with no
--ledger prints the verdict and logs nothing (logged=false), never a crash.

--goal <id> --outcome-class <class> [--source <world|agent>]: Step 0.75's call.
  The script builds the input itself instead of the model copying Phase 3.95's
  line (or re-reading the goal) and timing Phase 4 from the diary by hand:
  - goal_id, category, estimated_depth, estimated_seconds from the goal record,
    read as depth-estimate.py --apply reads it (`aspirations-query.sh
    --goal-field id <id> --full`, the one live row; --source picks the queue
    when the id is live in both, and without it two rows is unreadable);
  - actual_seconds from `execution-diary.sh read --goal <id> --json`: the newest
    `phase_start phase-4-execute` and the first `phase_end phase-4-execute`
    after it. No such pair, an unreadable diary, or a duration that is not
    positive gives null, never a guessed or zero time.
  The output adds `notes`, naming each input it lacked (no estimate on the goal,
  no elapsed time). The ledger rules are the stdin path's.

Usage:
  printf '%s' "$INPUT_JSON" | bash core/scripts/depth-calibration.sh
  bash core/scripts/depth-calibration.sh --goal <id> --outcome-class <class> [--source <world|agent>]
Exit 2 means the input was not a JSON object, or bad arguments.
Exit 3 (--goal): the goal record is unreadable (no live row, more than one, a
  failed query); it prints "depth-calibration: goal <id> unreadable (<reason>)"
  and logs nothing, never a `skipped` that reads as "no estimate".
"""

from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

TIERS = ("routine", "standard", "deep")
OUTCOME_CLASSES = ("routine_spark",) + TIERS
LEDGER_NAME = "depth-calibration.jsonl"
PHASE_4 = "phase-4-execute"


def compare(record: dict) -> dict:
    """The Step 0.75 verdict for one closed goal; touches no file."""
    estimated = record.get("estimated_depth")
    actual = record.get("outcome_class")
    if actual == "routine_spark":
        actual = "routine"
    if estimated not in TIERS or actual not in TIERS:
        return {"verdict": "skipped", "estimated": None, "actual": None}
    diff = TIERS.index(actual) - TIERS.index(estimated)
    if diff == 0:
        verdict = "on_target"
    elif diff > 0:
        verdict = "under_estimated_depth"
    else:
        verdict = "over_estimated_depth"
    return {"verdict": verdict, "estimated": estimated, "actual": actual}


def ledger_line(record: dict, result: dict) -> dict:
    """The ledger entry, in the shape the prose wrote."""
    date = record.get("date") or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    return {
        "goal_id": record.get("goal_id"),
        "category": record.get("category"),
        "estimated": result["estimated"],
        "actual": result["actual"],
        "estimated_seconds": record.get("estimated_seconds"),
        "actual_seconds": record.get("actual_seconds"),
        "error_direction": result["verdict"],
        "date": date,
    }


def _default_ledger() -> Path | None:
    try:
        from _paths import META_DIR  # noqa: PLC0415
    except Exception:  # noqa: BLE001 — unresolvable meta logs nothing, never crashes
        return None
    return Path(META_DIR) / LEDGER_NAME if META_DIR else None


def _depth_estimate():
    """depth-estimate.py as a module: its goal reader and runner are the --goal read."""
    spec = importlib.util.spec_from_file_location("depth_estimate", _HERE / "depth-estimate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _number(value):
    """A stored number (the store may hand it back as a string), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        f = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


def phase_4_seconds(goal_id: str, run) -> tuple:
    """(seconds, None) for the goal's newest closed phase-4 pair, else (None, note)."""
    from _dt import parse_naive_iso  # noqa: PLC0415 - the stdin path never needs it

    try:
        proc = run("execution-diary.sh", "read", "--goal", goal_id, "--json")
    except Exception as exc:  # noqa: BLE001 - an unreadable diary is a null, never a time
        return None, f"execution diary read failed ({str(exc)[:200]}): actual_seconds null"
    try:
        entries = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (TypeError, ValueError):
        entries = None
    if not isinstance(entries, list):
        return None, f"execution diary unreadable (exit {proc.returncode}): actual_seconds null"
    marks = [e for e in entries if isinstance(e, dict) and e.get("phase") == PHASE_4
             and e.get("goal_id") == goal_id]
    starts = [i for i, e in enumerate(marks) if e.get("entry_type") == "phase_start"]
    if not starts:
        return None, f"no {PHASE_4} start in the diary for {goal_id}: actual_seconds null"
    start = marks[starts[-1]]
    end = next((e for e in marks[starts[-1] + 1:] if e.get("entry_type") == "phase_end"), None)
    if end is None:
        return None, f"{PHASE_4} start {start.get('timestamp')} has no end: actual_seconds null"
    t0, t1 = parse_naive_iso(start.get("timestamp")), parse_naive_iso(end.get("timestamp"))
    seconds = round((t1 - t0).total_seconds()) if t0 and t1 else None
    if seconds is None or seconds <= 0:
        return None, (f"{PHASE_4} pair {start.get('timestamp')} -> {end.get('timestamp')} "
                      "has no positive duration: actual_seconds null")
    return seconds, None


def from_goal(goal_id: str, source, outcome_class: str, run=None) -> tuple:
    """(record, notes, None) built from the goal and the diary, or (None, None, reason)."""
    de = _depth_estimate()
    run = run or de._run
    goal, why = de.read_goal(goal_id, source, run)
    if goal is None:
        return None, None, why
    notes = []
    depth = goal.get("estimated_depth")
    if depth not in TIERS:
        notes.append("no estimated_depth on the goal record: nothing to calibrate"
                     if depth in (None, "") else f"estimated_depth {depth!r} is not a tier")
    est_seconds = _number(goal.get("estimated_seconds"))
    if est_seconds is None and goal.get("estimated_seconds") not in (None, ""):
        notes.append(f"estimated_seconds {goal.get('estimated_seconds')!r} is not a number: null")
    actual_seconds, note = phase_4_seconds(goal_id, run)
    if note:
        notes.append(note)
    record = {"goal_id": goal_id, "category": goal.get("category"),
              "estimated_depth": depth, "estimated_seconds": est_seconds,
              "outcome_class": outcome_class, "actual_seconds": actual_seconds}
    return record, notes, None


def main(argv: list[str] | None = None, run=None) -> int:
    parser = argparse.ArgumentParser(description="Step 0.75 depth calibration")
    parser.add_argument("--ledger", help="ledger path (default: $META_DIR/depth-calibration.jsonl)")
    parser.add_argument("--goal", help="build the input from this goal and the diary")
    parser.add_argument("--source", choices=["world", "agent"])
    parser.add_argument("--outcome-class", choices=OUTCOME_CLASSES)
    args = parser.parse_args(argv)
    notes = None
    if args.goal:
        if not args.outcome_class:
            print("depth-calibration: --goal needs --outcome-class", file=sys.stderr)
            return 2
        record, notes, why = from_goal(args.goal, args.source, args.outcome_class, run)
        if record is None:
            print(f"depth-calibration: goal {args.goal} unreadable ({why})")
            return 3
    elif args.source or args.outcome_class:
        print("depth-calibration: --source and --outcome-class need --goal", file=sys.stderr)
        return 2
    else:
        try:
            record = json.loads(sys.stdin.read())
        except ValueError:
            record = None
        if not isinstance(record, dict):
            print("depth-calibration: input is not a JSON object", file=sys.stderr)
            return 2
    result = compare(record)
    result["logged"] = False
    if result["verdict"] in ("under_estimated_depth", "over_estimated_depth"):
        ledger = Path(args.ledger) if args.ledger else _default_ledger()
        if ledger is not None:
            ledger.parent.mkdir(parents=True, exist_ok=True)
            with ledger.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ledger_line(record, result)) + "\n")
            result["logged"] = True
    if notes is not None:
        result["notes"] = notes
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
