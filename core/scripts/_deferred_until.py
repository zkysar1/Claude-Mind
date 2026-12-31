"""Shared "is deferred_until still in the future?" predicate -- SSOT for its readers.

A goal's `deferred_until` is a structural time gate, but ONLY while it is in the
future. Once the date has passed the field holds nothing: a live `defer_reason`
(a text defer) is all that is left holding the goal, and it ends either on its own
clock (`defer_reason_timeout_hours`) or when a sweep clears it because the gate it
names is satisfied.

Its readers must agree on that precedence, so they share this one function:

  - ``goal-selector.py`` ``collect_candidates`` / ``collect_blocked`` (as
    ``_has_future_deferred_until``): a future date supersedes ``defer_reason``;
    anything else hands the goal to the ``defer_reason`` arm (g-115-3150).
  - ``precondition-defer-recheck.py``: skips a goal only while the date is in the
    future; otherwise it evaluates the structured predicates (g-115-14202).
  - ``defer-recheck.py``: the same, for dependency-type defers (g-115-14202).
  - ``recurring-starvation-check.py``: a recurring goal whose date is still in the future
    is parked, not starved, because the selector never offers it; counted as
    ``deferred_parked`` so the suppression stays visible (g-001-183).
  - ``groom.py``: a promote of a candidate whose date is still ahead is refused, and the bite
    leaves it out of ``promote_order`` (g-353-13519).
  - ``_wake_timers.py``: a deferred goal wakes at the date while it is ahead, else when its defer
    text ends (g-353-13847).

Before g-115-14202 both sweeps skipped any goal that carried the field, past or
future. A goal whose date had passed was then held by its defer text for up to the
120 h fail-open, and the one machine that clears a satisfied defer never looked at
it (g-374-720, g-318-113). A reclaim predicate must not be narrower than the gate
that created the hold (reclaim-routed-work.md rule 7). goal-selector.py is
hyphenated and cannot be imported, so the shared home is this module, not a third
inline copy.

Semantics, moved verbatim from the selector:

  - absent / None / "" / unparseable            -> False (no structural gate)
  - a date or datetime at or before ``now``     -> False
  - a datetime after ``now``                    -> True
  - a tz-AWARE value                            -> False: comparing it with the naive
    ``now`` raises TypeError. Live values are naive UTC (g-115-2546), so this is
    theoretical today; making the readers tz-tolerant is a change to make HERE, once,
    for all of them.

``now`` is injectable so a test can pin the clock.
"""

from datetime import datetime

__all__ = ["has_future_deferred_until"]


def has_future_deferred_until(goal, now=None):
    """True only when deferred_until is present AND still in the future.

    The single predicate the selector's collect_candidates and collect_blocked
    use to decide whether a goal's structural time gate SUPERSEDES its
    defer_reason, and the one both defer sweeps use to decide whether the date
    still holds the goal. It must be one helper, not inline checks: the
    selector's two call sites are required to stay logical complements, and the
    defect this closes (g-115-3150) was precisely the two of them agreeing on a
    WRONG shared precedence -- `if not goal.get("deferred_until")`, which treats
    a PAST date the same as a FUTURE one and hands the goal to a time gate that
    clears past dates unconditionally. A live defer_reason was therefore never
    evaluated, and the goal fell out of BOTH lists. Both defer sweeps repeated
    the same precedence in another shape (g-115-14202).

    Corrupt/unparseable values return False (no structural gate) so the
    defer_reason arm -- which carries its own fail-open expiry -- decides,
    rather than a garbage timestamp silently releasing the goal.
    """
    raw = goal.get("deferred_until")
    if not raw:
        return False
    try:
        return datetime.fromisoformat(str(raw)) > (datetime.now() if now is None else now)
    except (ValueError, TypeError):
        return False
