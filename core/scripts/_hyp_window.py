"""_hyp_window.py -- place a resolved hypothesis inside or outside a report window.

ONE copy of the rule, shared by the two readers that count "hypotheses resolved
since X": the completion digest (core/scripts/completion_digest.py) and the
pipeline read endpoint's `resolved_since=` selector (mind_api/src/world/pipeline.py),
which the completion report's Phase 2 Step 4 calls instead of hand-filtering two
full-store dumps. Two copies of one window rule diverge in their matching
semantics, not their inputs (guard-4015), so both import this.

The rule (g-115-10706, core/config/conventions/pipeline.md "Resolution
Timestamps", guard-6828): the window is resolved_at >= since, with no widening.
resolved_at is writer-stamped to the second. outcome_date is date-only and
caller-supplied, so it is only the fallback, and a date-only key is placed only
when its whole day is on one side of `since`. A record the window cannot place
(since's own day on a date-only key, or no date at all) is "unplaceable" and is
counted apart, never folded into either side.
"""
from __future__ import annotations

from datetime import datetime, timedelta


def parse_ts(value):
    """Naive datetime from an ISO date or timestamp; None when unparseable."""
    try:
        return datetime.fromisoformat(str(value)[:19])
    except Exception:
        return None


def place(rec, since):
    """("in" | "out" | "unplaceable", key_used) for one record against `since`.

    key_used is "resolved_at", "outcome_date", or None when neither parses.
    With no `since` (a lifetime read) every record is "in".
    """
    key_name = "resolved_at"
    key = rec.get("resolved_at")
    od = parse_ts(key) if key else None
    if not od:
        key_name = "outcome_date"
        key = rec.get("outcome_date")
        od = parse_ts(key) if key else None
    if not od:
        key_name = None
    if since is None:
        return "in", key_name
    if not od:
        return "unplaceable", key_name
    if od < since:
        if len(str(key)) > 10 or od + timedelta(days=1) <= since:
            return "out", key_name
        return "unplaceable", key_name
    return "in", key_name
