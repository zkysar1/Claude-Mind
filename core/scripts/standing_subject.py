"""standing_subject.py: the one goal a member's home exists for, and who may ask about it ().

A Mind born into a home gets one aspiration from its bootstrap, tagged `birth` and `resident`. Its
recurring goal is the home's STANDING SUBJECT GOAL: the next question about the member's subject. The
fleet's detectors read it as one more recurring goal, and in a home that cost more than it bought: two
measured Starts spent 10.9 and 17.3 minutes on goals ABOUT its clock (world/audit-reports/g-374-17716).

Two facts make the case, and both are read, never configured:
  home      body_manners.body_present(), the framework's one predicate for a Mind that has a body.
  standing  the goal is recurring at the pace of a run (MAX_PACE_HOURS) and its aspiration carries both birth
            tags. A daily goal under the same tags (a home that follows a field gets a daily brief) is NOT the
            standing goal: it is owed once a day, so its alarms stay as they are.
            The rule reads the tags and the pace, not the id. Any other recurring goal under both birth tags that comes
            round within MAX_PACE_HOURS is read as standing too: its starvation and streak-break alarms file no goal,
            it can be called back early, and its close can be asked for a finding. No such goal is known today.
A fleet agent has no body, so in_home() is False there and every caller keeps its old path.
"""
from __future__ import annotations

import body_manners
from _recurring_due import get_interval_hours

BIRTH_TAGS = frozenset(("birth", "resident"))
MAX_PACE_HOURS = 1.0


def is_standing(asp: dict, goal: dict) -> bool:
    """True when `goal` is the birth aspiration's recurring goal that comes round within a run.

    LIMIT TO NAME (g-374-17761 item 4): this reads the tags and the pace, not the goal's id. Any
    OTHER goal under both birth tags that recurs within MAX_PACE_HOURS counts as standing too, so
    it loses the two alarms (the starvation check and the streak-break reflector both answer a LATE
    line instead of filing for it). No such goal is known today; if a home ever grows a second
    hourly birth-tagged goal, decide deliberately whether it should share the alarms."""
    tags = asp.get("tags")
    if not goal.get("recurring") or not isinstance(tags, list) or not BIRTH_TAGS <= {str(t) for t in tags}:
        return False
    try:
        return float(get_interval_hours(goal)) <= MAX_PACE_HOURS
    except (TypeError, ValueError):
        return False


def in_home(asp: dict, goal: dict, root=None) -> bool:
    """True when this is a home AND `goal` is its standing subject goal."""
    return is_standing(asp, goal) and body_manners.body_present(root)
