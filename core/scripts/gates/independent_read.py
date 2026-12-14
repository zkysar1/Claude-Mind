"""Independent-read claim gate ().

A goal tagged ``independent-read`` is an independent, non-author read of work
the author lane produced — a PR review, a code read, a second opinion. The
point of the marker is that the reader is NOT the lane that authored the work.
When the author lane claims its own review goal, the read is no longer
independent and the artifact it produces has no evidentiary value.

This gate fires at goal CLAIM time in the daemon claim endpoint and REFUSES a
claim by ``alpha`` on a goal carrying the ``independent-read`` tag. It is the
identity-specific, marker-keyed refusal the goal calls for; it is deliberately
NOT the generic ``intended_agent`` routing refusal (``_routes_away_from``),
which returns False for an unset / ``either`` / self / off-roster
``intended_agent`` and so cannot catch an independent-read goal left open to
every agent.

DELIBERATELY NARROW — ALPHA ONLY
--------------------------------
The rule as stated refuses ALPHA (the author lane that has been claiming
independent-review goals). A non-alpha claim on the same goal PASSES. The gate
does NOT try to generalise to "any author claiming its own work" because that
predicate is not decidable from the goal record: the goal carries a marker that
says "this is an independent read", not a machine-readable author field, and a
general rule would have to guess the author. Guessing wrong in the refusal
direction wedges a legitimate claim, so the refusal is keyed to the one identity
the goal names by convention: ``alpha``.

Fail-open posture (guard-142), same as gates.lane_pin:

  * A false REFUSAL wedges a legitimate claim and trains the caller to reach for
    an override — the exact escape a gate should not force.
  * A false ALLOW merely leaves the status quo ante (alpha could claim the goal
    before this gate existed).

So the gate refuses ONLY when the agent is alpha AND the goal carries the
``independent-read`` tag. Everything else — non-alpha agent, untagged goal,
missing tags field, non-dict goal, malformed tag list — returns a no-op ALLOW.
A broken gate must never wedge the fleet's claims.

WHY A TAG AND NOT TITLE WORDS
-----------------------------
The reliable marker is the tag ``independent-read``, measured over the live
population (g-378-18062): all goals carrying it include two ``Fix:`` goals whose
titles do NOT contain the phrase "independent non-alpha". Title wording is a
strict subset of the tagged set, so the rule reads the TAG, not the title.

Public API:
    AUTHOR = "alpha"
    TAG = "independent-read"
    evaluate(agent, goal, *, meta_dir=None, caller="aspirations-claim",
             telemetry=True) -> dict

Return shape (mirrors sibling blocking gates — gates.lane_pin):
    {"would_block": bool, "fired": bool, "reason": str,
     "verdict": "no-tag"|"out-of-independence"|"author",
     "evidence": list[str]}

Daemon safety: no env reads, no file reads. Every input comes through
evaluate() args. Telemetry via _gate_log is best-effort and never raises.
"""
from __future__ import annotations

from _gate_log import log as _gate_log  # type: ignore

GATE_ID = "independent-read-gate"

# The one identity this rule refuses, and the tag that marks a goal as an
# independent, non-author read. Both are module constants so a test (or a future
# widening) can pin them in one place.
AUTHOR = "alpha"
TAG = "independent-read"


def _norm(text) -> str:
    """Lowercase + collapse whitespace. Non-str input yields ''."""
    if not isinstance(text, str):
        return ""
    import re
    return re.sub(r"\s+", " ", text.lower()).strip()


def _tags(goal) -> list:
    """The goal's tags, normalised to a lowercase list.

    Accepts a list/tuple of strings (the store's shape) or a comma/semicolon-
    separated string, so the field is readable however a writer stamped it.
    Anything else — missing, None, a scalar — yields ``[]`` and the gate allows.
    """
    if not isinstance(goal, dict):
        return []
    raw = goal.get("tags")
    if isinstance(raw, str):
        import re
        items = re.split(r"[,;]+", raw)
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        return []
    out = []
    for item in items:
        s = _norm(item)
        if s and s not in out:
            out.append(s)
    return out


def _block_message(agent, goal_id) -> str:
    return (
        f"independent-read: agent '{agent}' is the author lane and this goal is "
        f"tagged '{TAG}' — an independent, NON-AUTHOR read. Claiming your own "
        f"read is not independent, so the claim is refused at claim time.\n"
        f"Marker: the goal's 'tags' carry '{TAG}' (the reliable marker; title "
        f"wording is only a subset of the tagged set).\n"
        f"CORRECT ALTERNATIVE: leave this goal for a non-author agent — the "
        f"independent read must come from someone other than the author lane. "
        f"Claim a different goal instead.\n"
        f"Genuine edge case: an author who must re-read its own work is NOT the "
        f"intended use of this marker; file a new review goal intended for a "
        f"non-author agent rather than overriding this refusal."
    )


def evaluate(agent, goal, *, meta_dir=None, caller: str = "aspirations-claim",
             telemetry: bool = True) -> dict:
    """Run the gate. See module docstring for the contract.

    Refuses ONLY an ``alpha`` claim on a goal carrying the ``independent-read``
    tag. Everything else is a no-op ALLOW (fail-open, guard-142).

    `caller` labels this call's gate-firing telemetry. It defaults to the claim
    site; a caller that is not a claim passes its own label so its evaluations
    are not counted as claim attempts.

    `telemetry=False` writes no firing record at all (same contract as
    gates.lane_pin — a caller probing MANY goals would otherwise flood the
    retirement evaluator's input). The verdict returned is identical either way.
    """
    allow = {"would_block": False, "fired": False, "reason": "no-tag",
             "verdict": "no-tag", "evidence": []}
    _log = _gate_log if telemetry else (lambda *a, **k: None)
    try:
        agent_name = _norm(agent)
        goal_id = goal.get("id") if isinstance(goal, dict) else None

        tags = _tags(goal)
        if not tags:
            # Hot path: no tags, or nothing we can read as tags. Not a gate event.
            return allow

        if TAG not in tags:
            return allow  # goal is not marked as an independent read -> allow

        if agent_name != AUTHOR:
            # The rule is alpha-only. A non-author claim is exactly the read the
            # marker wants. Not a gate event.
            return allow

        # alpha + independent-read tag -> refuse. This is the ONE blocking path.
        _log(GATE_ID, "block", caller=caller,
             payload={"agent": agent_name, "goal_id": goal_id,
                      "verdict": "out-of-independence"},
             meta_dir=meta_dir, agent_name=agent_name)
        return {"would_block": True, "fired": True,
                "reason": _block_message(agent_name, goal_id),
                "verdict": "out-of-independence",
                "evidence": [TAG]}
    except Exception:
        # A broken gate must NEVER wedge the fleet's claims. Fail open.
        return allow
