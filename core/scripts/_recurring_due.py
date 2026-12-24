"""When is a recurring goal due? Shared by goal-selector and the daemon claim gate ().

Closing a recurring goal resets it to pending, so the claim endpoint's goal_terminal
refusal cannot fire for it: a claim made seconds after another agent's close
succeeded, and the same unit ran twice. The selector already drops a not-due
recurring goal, but its verdict is a snapshot; the claim is the write that reads
the record last.

goal-selector.py is hyphenated and cannot be imported by name, so the shared half
lives here (the same reason pull_signal_producer holds live_age_hours).
"""
from datetime import datetime

from pull_signal_producer import SKEW_TOLERANCE_H, live_age_hours


def get_interval_hours(goal):
    """Get the recurring interval in hours for a goal.

    Reads interval_hours first, falls back to remind_days * 24, defaults to 24.
    A cleared one (None) reads as absent (g-115-11591).
    """
    if goal.get("interval_hours") is not None:
        return goal["interval_hours"]
    if goal.get("remind_days") is not None:
        return goal["remind_days"] * 24
    return 24


def not_due_yet(goal, now=None, pull_enabled=True, pull_max_age_hours=24.0):
    """(age_hours, interval_hours) when a claim of ``goal`` would be early, else None.

    None means "let the claim through": not recurring; a cadence_signal goal (its
    signal, not the clock, decides, and the selector evaluates it); no readable
    lastAchievedAt or interval; the interval has elapsed; or a live pull_signal
    (the selector's event-keyed bypass of its hour gate). A lastAchievedAt a little
    in the future is another box's clock on a close that just happened, so it
    counts as early; one further ahead than the skew tolerance is unreadable.
    """
    if not goal.get("recurring") or goal.get("cadence_signal"):
        return None
    now = now or datetime.now()
    try:
        last = datetime.fromisoformat(str(goal.get("lastAchievedAt") or ""))
        interval = float(get_interval_hours(goal))
        age = (now - last).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return None
    if age >= interval or age < -SKEW_TOLERANCE_H:
        return None
    if pull_enabled and live_age_hours(goal.get("pull_signal"), now, pull_max_age_hours) is not None:
        return None
    return age, interval
