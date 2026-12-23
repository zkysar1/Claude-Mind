"""Shared hypothesis time gate -- SSOT for its readers.

A goal carrying ``resolves_no_earlier_than`` tests a hypothesis that cannot resolve
before that time, so the selector holds it out of every selection until then. Its
readers must agree on what "still gated" means, so they share this one module:

  - ``goal-selector.py`` ``collect_candidates`` and ``collect_blocked`` (as
    ``_hypothesis_gate_until``): the first skips a gated goal, the second lists it
    with block_reason ``hypothesis_gate``. The two must stay complements.
  - ``goal-selector.py`` (as ``_parse_rne_dt``) for the expiry of the blocker ref it
    synthesizes for a gated goal (its path (c)).

It is a module and not a selector function so that a reader outside the selector can
ask the same question. goal-selector.py is hyphenated and cannot be imported, so the
shared home is this module (the ``_deferred_until.py`` pattern), not another inline
copy. The first such reader is the world's day-plan report, which listed a gated goal
as ready: on 2026-12-19 all 4 open gated goals in the seven boosted lanes read ready
there (msg-20261219-120908-bravo-543).

Semantics, moved verbatim from the selector:

  - absent / None / "" / unparseable          -> no gate (None)
  - a date-only value ("2026-07-20")          -> gated until that midnight
  - a datetime at or before ``now``           -> no gate (None)
  - a datetime after ``now``                  -> gated until it (that datetime)
  - a tz-AWARE value                          -> comparing it with the naive ``now``
    raises TypeError, exactly as the inline selector code did. Live values are
    naive UTC; if that changes, make the readers tz-tolerant HERE, once.

``now`` is injectable so a test can pin the clock.
"""

from datetime import datetime

__all__ = ["parse_rne_dt", "hypothesis_gate_until"]


def parse_rne_dt(rne):
    """Parse resolves_no_earlier_than into a datetime, or None on failure.

    The field arrives in TWO shapes: date-only ("2026-07-20") from older
    records, and full datetime ("2026-07-20T00:00:00") from the sq-009
    hypothesis template. date.fromisoformat RAISES on the datetime shape
    (verified Python 3.12.3), so the prior per-site try/except silently
    no-opped the hypothesis time gate for every template-filed goal —
    g-115-2507 incident: a 3-days-future hypothesis goal top-ranked at 8.57.
    Same inert-gate class as rb-3830/rb-3834 (swallowed-parse gates).
    """
    if not rne:
        return None
    s = str(rne)
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        pass
    try:
        return datetime.fromisoformat(f"{s}T00:00:00")
    except (ValueError, TypeError):
        return None


def hypothesis_gate_until(goal, now=None):
    """The time the goal's hypothesis gate holds it until, or None when no gate holds it now.

    The one predicate the selector's collect_candidates and collect_blocked use, so a
    goal one of them skips is a goal the other lists as hypothesis_gate.
    """
    rne_dt = parse_rne_dt(goal.get("resolves_no_earlier_than"))
    if rne_dt is not None and (datetime.now() if now is None else now) < rne_dt:
        return rne_dt
    return None
