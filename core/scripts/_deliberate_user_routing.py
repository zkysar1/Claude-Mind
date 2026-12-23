#!/usr/bin/env python3
"""SSOT: the deliberate-user-routing predicate ().

ONE definition, two consumers, so they cannot drift:
  - core/scripts/audit-user-to-agent.py  _find_user_participant_goals (the origin)
  - core/scripts/precheck-eval.py        cmd_user_goals (the consumer that never
    had the predicate — its keyword lane flagged owner-kept goals every iteration
    fleet-wide while the sibling audit declined the same goals)

WHAT IT MEANS. ``origin_signal`` is PROVENANCE (who asked for the WORK), not who
the goal is assigned to (g-115-6991). A goal whose origin_signal starts with
``user_directive`` or ``user-directed`` was routed BY the user on purpose: the
owner asked for it, or explicitly kept it (e.g. the participants:[user] park
signal — asp-314 g-314-01 "DO-NOT-TOUCH: park is participants:[user] ONLY ...
Reversal = the user edits participants"). Removing the human from such a goal is
the irreversible direction (reclaim-routed-work.md anti-pattern: auto-dropping
user on a fuzzy or prose match), so the consumers REPORT such goals under a
deliberate key and never act on them — a tagged report, never a silent skip,
because a silent skip is indistinguishable from a clean sweep.

Origin: audit-user-to-agent.py's inline predicate, citing the g-115-349 audit
run of 2026-06-09 (it caught the felt-sense-checkin "lane" keyword false
positive on g-314-01). Moved here by g-115-16546 so precheck-eval's user-goals
lane honors the same routing the audit already honored.
"""

DELIBERATE_ORIGIN_PREFIXES = ("user_directive", "user-directed")


def is_deliberate_user_goal(goal: dict) -> bool:
    """True when the goal's origin_signal marks user-directed routing.

    Accepts any mapping with an optional ``origin_signal``; a missing, empty or
    non-string value is NOT deliberate (fail-open toward reporting, the safe
    direction: a missed match leaves the goal routed to the user exactly as it
    is today, while a false match would recommend removing the human).
    """
    signal = goal.get("origin_signal") or ""
    if not isinstance(signal, str):
        return False
    return signal.strip().lower().startswith(DELIBERATE_ORIGIN_PREFIXES)