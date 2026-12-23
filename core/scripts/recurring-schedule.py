#!/usr/bin/env python3
"""recurring-schedule -- when each open recurring goal last ran and when it is due.

/boot used to work this out by hand: Step 0 sub-step 4 ("check for recurring
goals due, interval_hours with remind_days*24 fallback, hours_since
comparison"), the Step 7 "Recurring Goals" table (interval, last done, computed
next due) and the Step 8 "Recurring goals overdue" alert. This script does the
arithmetic once, with the interval rule the selector and the claim gate share
(_recurring_due.get_interval_hours, g-115-6600).

Usage:
    recurring-schedule.py

Goals come from `aspirations-query.sh --goal-field recurring true --full` (both
queues; every row carries its `source`), keeping the open ones: pending,
in-progress and blocked.

Output: one JSON object, {count, due, rows}. Each row has id, title, source,
asp_id, status, interval_hours, lastAchievedAt, age_hours, next_due,
overdue_ratio (age over interval) and state:
    due        -- the interval has elapsed (age_hours >= interval_hours)
    not-due    -- it has not
    never-run  -- no readable lastAchievedAt
    signal     -- a cadence_signal goal: its signal, not the clock, decides
                  (the selector evaluates it), so no due time is computed
    clock-ahead -- lastAchievedAt is further in the future than the skew
                  tolerance, so it cannot be read as a time
Rows are ordered due (most overdue first), never-run, clock-ahead, signal,
then not-due by next_due. `due` counts the due rows.

Exit 0 on an answer; 2 when the goal query failed (the JSON says why).
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _recurring_due import get_interval_hours  # noqa: E402
from pull_signal_producer import SKEW_TOLERANCE_H  # noqa: E402

OPEN_STATUSES = ("pending", "in-progress", "blocked")
SUBPROCESS_TIMEOUT = 120
_ORDER = {"due": 0, "never-run": 1, "clock-ahead": 2, "signal": 3, "not-due": 4}


def fetch_recurring_goals():
    """The recurring goals from both queues, or raise RuntimeError."""
    import subprocess
    from _runtime_bash import bash_cmd
    try:
        proc = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "recurring", "true", "--full"),
            capture_output=True, text=True, timeout=SUBPROCESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"aspirations-query timed out after {SUBPROCESS_TIMEOUT}s")
    if proc.returncode != 0:
        raise RuntimeError(f"aspirations-query exit {proc.returncode}: {proc.stderr.strip()[:200]}")
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        raise RuntimeError("aspirations-query printed no JSON")
    if not isinstance(rows, list):
        raise RuntimeError("aspirations-query did not return a list")
    return rows


def schedule_row(goal, now):
    try:
        interval = float(get_interval_hours(goal))
    except (TypeError, ValueError):
        interval = None
    row = {"id": goal.get("id") or goal.get("goal_id"), "title": goal.get("title"),
           "source": goal.get("source"), "asp_id": goal.get("asp_id"),
           "status": goal.get("status"), "interval_hours": interval,
           "lastAchievedAt": goal.get("lastAchievedAt"), "age_hours": None,
           "next_due": None, "overdue_ratio": None, "state": None}
    if goal.get("cadence_signal"):
        row["state"] = "signal"
        return row
    try:
        last = datetime.fromisoformat(str(goal.get("lastAchievedAt") or ""))
    except ValueError:
        last = None
    if last is not None and last.tzinfo is not None:
        last = last.replace(tzinfo=None)
    if last is None or not interval:
        row["state"] = "never-run" if last is None else "not-due"
        return row
    age = (now - last).total_seconds() / 3600.0
    if age < -SKEW_TOLERANCE_H:
        row["state"] = "clock-ahead"
        return row
    row.update(age_hours=round(age, 2),
               next_due=(last + timedelta(hours=interval)).strftime("%Y-%m-%dT%H:%M:%S"),
               overdue_ratio=round(age / interval, 3),
               state="due" if age >= interval else "not-due")
    return row


def build(goals, now=None):
    now = now or datetime.now()
    rows = [schedule_row(g, now) for g in goals
            if isinstance(g, dict) and g.get("recurring") is True
            and g.get("status") in OPEN_STATUSES]
    rows.sort(key=lambda r: (_ORDER[r["state"]],
                             -(r["overdue_ratio"] or 0) if r["state"] == "due" else 0,
                             r["next_due"] or "", r["id"] or ""))
    return {"count": len(rows), "due": sum(1 for r in rows if r["state"] == "due"), "rows": rows}


def main(argv=None):
    try:
        goals = fetch_recurring_goals()
    except RuntimeError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(build(goals), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
