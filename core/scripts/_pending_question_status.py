"""Single source of truth for the PENDING-QUESTION status vocabulary.

g-115-3746, the designated survivor of a 9-goal / 6-agent duplicate cluster.

THE TWO SETS BELOW ARE DELIBERATELY DIFFERENT, AND THAT IS THE WHOLE POINT.
The original defect was NOT that two scripts disagreed -- it is that they
disagreed BY ACCIDENT, with nothing naming the difference or pinning it, so
every reader who found it reasonably concluded one side was a bug. Six agents
did, over eleven days. This module makes the difference explicit and testable
instead of removing it.

    CLOSED_STATUSES     -- "this question is finished; stop asking."
    SETTLED             -- "this question needs no further TRANSITION."

The gap between them is exactly TRANSITION_PENDING = {answered, agent_answered}:
states that are finished from the asker's point of view but still owe a
canonicalisation pass.

WHY THAT IS CORRECT, AND WHY THE OBVIOUS "FIX" IS A REGRESSION. The obvious
reading -- close.py:121 writes `answered`, so `answered` must be terminal
everywhere -- was this goal's own recommendation in 2026-07. It has since been
OVERTAKEN by sibling goals g-115-3753 / g-115-5025, which built the executor the
cluster asked for: the migration lane (`pending_questions_migrate.py`) discharges
an `answered` entry to `resolved`. So the transition the goal called "a state
transition nothing currently consumes" now HAS a consumer. Adding `answered` to
SETTLED would make that discharge unreachable and hide the backlog it works
through -- silently deleting a working, tested mechanism. (The sweep that once
reported that backlog as `needs_transition` was deleted by g-115-13149 u7b-1c;
the argument holds for the migration lane alone.)

u7b-2 (g-115-13149) removed the closer's YAML branch, the only writer of `answered`.
The statuses stay in this vocabulary because entries written before then still carry
them until the migration lane resolves them; read "the closer writes / re-closes" in this
module and its tests as what it did while it edited the YAML.

`retired` WAS THE REAL SHARED GAP (g-115-4276, confirmed 2026-08-03 on
foxtrot's pq-fox-wsl-relay-restart, which carries status=retired WITH a
resolved_at). It was in NEITHER set: not closed, so the closer would re-close
it; not settled, so the (since deleted) sweep kept it eligible for staleness flagging forever.
It belongs in BOTH, and it is not part of the transition backlog -- a retired
question is not awaiting canonicalisation, it is abandoned.

THIS IS *NOT* THE GOAL-STATUS VOCABULARY, AND THE TWO MUST NOT BE MERGED.
Goal statuses are {completed, archived, skipped, expired, ...}. A pending
question is never "completed" and a goal is never "answered". guard-1127 is
explicit: a constant serving two subsystems is DECOUPLED at the consumer, never
widened into one shared value. A reader handling both kinds of referent must
select by REFERENT KIND -- see blocked-signal-resolution-check.py, whose pq
branch used the GOAL set until this goal, so an `answered` pending question read
as unresolved forever and a blocked signal citing one could never discharge.

TOTAL FUNCTIONS ON PURPOSE (rb-1915): the predicates normalise case and
whitespace and accept None, so a caller never gets a spurious False from a
stray " Resolved".
"""

from __future__ import annotations

# States that still owe a canonicalisation pass: finished for the asker, not yet
# settled. The migration lane discharges them to `resolved`.
TRANSITION_PENDING = frozenset({
    "answered",        # what pending-questions-close.sh WRITES (close.py:121)
    "agent_answered",  # closer variant: answered by the agent, not the user
})

# States needing no further transition: no pass owes an entry here a canonicalisation.
SETTLED = frozenset({
    "resolved",    # the canonical settled state
    "superseded",
    "closed",
    "done",
    "retired",     # the  gap -- was in neither set
})

# "This question is finished; stop asking." Strict superset of SETTLED. (Until
# u7b-2 removed the YAML closer, it refused to re-close anything here.)
CLOSED_STATUSES = SETTLED | TRANSITION_PENDING

# "This question was actually ANSWERED, so a blocker citing it is discharged."
# CLOSED_STATUSES minus `retired`, and the exclusion is load-bearing rather than
# fastidious: `retired` means the question was WITHDRAWN, which KILLS a defer's
# clearing path instead of satisfying it. Treating it as a discharge silently
# unblocks a goal whose blocking question was never answered.
#
# NOT invented here -- this repo already carries the distinction, measured and
# documented, in human-blocked-defer-join.py:83-87, whose ANSWERED_STATUSES and
# RETIRED_STATUSES are deliberately separate because "both are deterministic and
# both are actionable, but they call for opposite actions". That file is a FIFTH
# definition of this vocabulary and is CORRECTLY divergent; do not fold it in.
DISCHARGES_A_BLOCKER = CLOSED_STATUSES - {"retired"}

# What the YAML closer emitted until u7b-2 (existing entries still carry it), and what
# the migration lane canonicalises toward.
CLOSER_WRITES = "answered"
CANONICAL_SETTLED = "resolved"


def normalize(status) -> str:
    """Lower-case and strip a status; None becomes the empty string."""
    if status is None:
        return ""
    return str(status).strip().lower()


def is_closed(status) -> bool:
    """True iff the question is finished — the "stop asking" notion of terminal.

    Use this to decide "is this question still open?" — for referent
    resolution, blocked-signal discharge, and anything asking whether someone
    is still owed an answer. An absent status is NOT closed, which is the
    fail-safe direction: an unknown entry stays visible.
    """
    return normalize(status) in CLOSED_STATUSES


def discharges_a_blocker(status) -> bool:
    """True iff a blocker citing this question is discharged.

    is_closed minus `retired`. Use this for blocked-signal / defer resolution —
    NOT is_closed, which would count a withdrawn question as an answer.
    """
    return normalize(status) in DISCHARGES_A_BLOCKER


def is_settled(status) -> bool:
    """True iff the question needs no further TRANSITION — the settled notion.

    Narrower than is_closed by exactly TRANSITION_PENDING. Use this only to ask
    whether a canonicalisation pass is still owed; using it for "is this question
    open?" is the bug that made a blocked signal citing an answered question
    undischargeable.
    """
    return normalize(status) in SETTLED
