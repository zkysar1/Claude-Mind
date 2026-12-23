#!/usr/bin/env python3
"""goal-run-number.py — the run ordinal a per-run record is keyed on ().

A shared-ledger row keyed on the goal id alone is first-writer-wins per agent and
goal, so a recurring goal records ONE result ever. Qualifying the key with the run
number, `<goal>-r<run>`, gives every run its own row. The draw seam (retrieve.sh)
and the close seam (iteration-close.sh do_verify) both export this number to the
world's hook as MIND_GOAL_RUN, so a hook never re-derives it and the two seams
cannot disagree about which run a record belongs to.

  one-off goal                         1
  recurring goal, drawing or blocked   achievedCount + 1   (the run in progress)
  recurring goal, completed close      achievedCount       (complete-by already bumped it)

Limits worth knowing: a one-off goal that is blocked and later completed stays
run 1 both times, and a blocked recurring run shares its number with the retry
that follows it. A ledger that keeps the first writer then keeps the first of
the two; the world's hook is the place that notices a replay.

Fail-open by contract: any failure prints a WARN to stderr and NOTHING to stdout,
exit 0. A caller exports the variable only when stdout is a positive integer.

--print-title (item 370): print `<number>TAB<title>` from the SAME record read, so
retrieve.sh's commons draw gets the goal's title without the model copying it into
a `--goal-title` argument. The number may be empty (a WARN says why) while the
title still prints, since the record was read; a failed read still prints nothing.
Tabs, newlines and other control characters in the title become single spaces.

Goal ids are allocated per queue, so the query can answer one id with a world row and an
agent row that are two different goals (guard-5887). --source picks the queue; without it
two such rows are a failed read (the WARN names them), never the first row's number.

Usage: goal-run-number.sh --goal <id> --at draw|close [--status completed|blocked]
                          [--source world|agent] [--print-title]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

ALL_STATUSES = ("pending,in-progress,completed,blocked,skipped,expired,"
                "decomposed,superseded,candidate")


def run_number(goal: dict, at: str, status: str = "") -> "int | None":
    """The run ordinal for a full goal record, or None when it cannot be known.

    `at` is "draw" (a run is starting or in progress) or "close" (the close's
    status says whether complete-by has already bumped achievedCount).
    """
    if at not in ("draw", "close") or not isinstance(goal, dict):
        return None
    if not goal.get("recurring"):
        return 1
    count = goal.get("achievedCount")
    # `type(...) is int` on purpose: a bool is an int in Python, and a count
    # that is missing or mistyped must read as unknown, never as zero.
    if type(count) is not int or count < 0:
        return None
    if at == "close" and status == "completed":
        return max(count, 1)
    return count + 1


def read_goal(goal_id: str, source: str = "") -> dict:
    """The goal's full record, read through the query script (never the file). The query has no
    source filter, so a named queue is picked here, and an id both queues hold is refused."""
    from _runtime_bash import bash_cmd
    argv = bash_cmd(SCRIPTS / "aspirations-query.sh", "--goal-field", "id", goal_id,
                    "--full", "--goal-status", ALL_STATUSES)
    r = subprocess.run(argv, cwd=str(SCRIPTS.parent.parent), capture_output=True,
                       text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("goal record read rc=%d: %s" % (r.returncode, r.stderr.strip()[:160]))
    try:
        rows = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("goal record read is not JSON (%d bytes)" % len(r.stdout))
    found = [row for row in (rows if isinstance(rows, list) else [])
             if isinstance(row, dict) and (row.get("id") or row.get("goal_id")) == goal_id
             and (not source or row.get("source") == source)]
    if not found:
        raise RuntimeError("goal %s is not in the %s" % (
            goal_id, "%s queue" % source if source else "store"))
    if len({row.get("source") for row in found}) > 1:
        raise RuntimeError("two goals carry the id %s, one in each queue: pass --source" % goal_id)
    return found[0]


def one_line_title(goal: dict) -> str:
    """The record's title on one line: control characters (a TAB would split the
    `--print-title` line, a newline would end it) become spaces. Not a string ⇒ ""."""
    title = goal.get("title") if isinstance(goal, dict) else None
    if not isinstance(title, str):
        return ""
    return " ".join("".join(" " if ord(c) < 32 or ord(c) == 127 else c
                            for c in title).split())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Print the run ordinal for a goal.")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--at", choices=("draw", "close"), required=True)
    ap.add_argument("--status", default="", help="the close status (close only)")
    ap.add_argument("--source", choices=("world", "agent", ""), default="",
                    help="the queue the goal lives in (needed only when both hold the id)")
    ap.add_argument("--print-title", action="store_true",
                    help="print '<number>TAB<title>' from the same record read")
    args = ap.parse_args(argv)
    try:
        goal = read_goal(args.goal, args.source)
        number = run_number(goal, args.at, args.status)
    except Exception as e:  # fail-open: no number, the caller exports nothing
        print("[goal-run-number] WARN: %s for %s: %s" % (type(e).__name__, args.goal, e),
              file=sys.stderr)
        return 0
    if number is None:
        print("[goal-run-number] WARN: no run number for %s (recurring goal with an "
              "unreadable achievedCount, or an unknown --at)" % args.goal, file=sys.stderr)
        if not args.print_title:
            return 0
    if args.print_title:
        print("%s\t%s" % ("" if number is None else number, one_line_title(goal)))
        return 0
    print(number)
    return 0


if __name__ == "__main__":
    sys.exit(main())
