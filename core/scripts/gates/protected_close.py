"""Protected-close gate (, Runway Plan v4 step 4): a goal tagged protect_class is not closed MOOT by
anyone but its own executor.

The protect_class field marks a goal the plan keeps through the cleanup (PROD health and promotion gates, recurring
monitors, money-path correctness, member privacy promises, and so on). The selector lifts it (goal-selector.py,
apply_protect_floor); this gate is the other half: a bulk or class close (groom-verdict close-moot / merge / rb-route,
a field-keyed class close script, any status write that is not from the goal's own claim holder) must not take it
out of the queue.

WHAT IS REFUSED: a status write of skipped, superseded or expired on a goal that carries a non-blank protect_class,
unless the writer's session is the goal's own claim holder (claimed_by_sid or executed_by_sid). completed, blocked,
in-progress and every other status are not this gate's business: a goal's own work finishing is not a cleanup.

THE ONLY WAY OUT is the field itself: clear or change protect_class on the goal first. That is a visible, audited
write of its own, so there is no second override header to reach for.

Fail OPEN on a malformed goal or session (a gate that cannot read its input must not wedge a close).
"""
from __future__ import annotations

CLOSE_STATUSES = ("skipped", "superseded", "expired")


def protect_class_of(goal) -> str | None:
    """The goal's protect_class as a stripped non-empty string, else None."""
    value = goal.get("protect_class") if isinstance(goal, dict) else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def evaluate(goal, new_status, caller_sid=None):
    """Return a refusal dict when this write must be refused, else None."""
    try:
        if new_status not in CLOSE_STATUSES:
            return None
        cls = protect_class_of(goal)
        if not cls:
            return None
        sid = (caller_sid or "").strip()
        if sid and sid in {str(goal.get("claimed_by_sid") or "").strip(),
                           str(goal.get("executed_by_sid") or "").strip()}:
            return None
        return {
            "refuse": True,
            "protect_class": cls,
            "status": new_status,
            "message": (
                f"{goal.get('id')} carries protect_class={cls!r}: a {new_status} close from anyone but its own "
                f"executor is refused (Runway Plan v4). To close it deliberately, clear or change protect_class "
                f"first (aspirations-update-goal.sh --source world {goal.get('id')} protect_class <value>), "
                f"which is its own visible write."),
        }
    except Exception:                                   # noqa: BLE001 - fail open
        return None
