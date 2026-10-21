"""productivity_gate_ratios.py — single source of truth for the productivity
stop-gate's ratio terms (g-115-11414).

WHY THIS MODULE EXISTS
----------------------
productivity-stop-gate.sh computes a composite score from three ratios. Its
routine term used to divide a PER-CLOSE numerator (signals.routine_count_total,
advanced on EVERY routine close) by a DISTINCT-GOAL denominator
(loop_state.goals_completed, bumped at most ONCE per goal_id per session by
loop-state-bump-counters.py's idempotency gate). In a session where recurring
goals re-fire, closes exceed distinct goals and the distinct denominator
inflates the ratio toward its clamp: at zeta's measured values (2026-09-28,
cc-02: routine 21, distinct 25, closes 60) the term read 21/25 = 0.84 where the
per-close reading is 21/60 = 0.35 — a 0.064 composite-score error against a
0.25 stop_threshold.

The gate itself cannot be fixture-tested end to end: it reads the agent's live
working-memory.yaml through the name-based agent_dir() (which does NOT honour
the MIND_AGENT_DIR test override — guard-2985) and, on a sub-threshold read,
persists loop_state through wm.py and appends to the shared
world/productivity-snapshots.jsonl. So the ratio math lives HERE as pure
functions, the gate imports and consumes them, and the fixture test
(test_productivity_gate_ratios.py) pins the UNITS against this module — where
a denominator revert is visible and fails.

UNITS CONTRACT (stated beside each term, per g-115-11414's requirement)
-----------------------------------------------------------------------
A "close" is one goal-completion event; loop_state.goals_completed_this_session
is advanced on every close (both loop-state-bump-counters.py and
recurring-loop-state-mutate.py own it), while loop_state.goals_completed
counts DISTINCT goals (once per goal_id per session).

  routine_ratio  = min(1, routine_count_total / closes)
      numerator: PER-CLOSE (every routine close)   denominator: CLOSES
      g-115-11414: was distinct — the fix. The sibling
      recurring-loop-state-mutate.py Block C (routine_count_total /
      goals_completed_this_session > 0.80) already used this unit; the gate
      now agrees with it.
  encoding_ratio = min(1, weighted_artifacts / closes)
      numerator: SESSION-scoped (session_artifacts_count.py counts artifacts
      created/updated since session_start)  denominator: CLOSES
      DECISION (g-115-11414): switched from distinct to per-close. The
      numerator is session-scoped, so dividing it by distinct goals had the
      same unit-mismatch bias in the OPPOSITE direction: re-fires that
      produce no new artifacts inflated the term and suppressed the stop
      signal. Per-close is the matching unit.
  deep_ratio     = min(1, productive_goals / distinct)
      numerator: DISTINCT (productive_goals, distinct-goal counter)
      denominator: DISTINCT — consistent by construction; UNCHANGED.

  stop_threshold: DECISION (g-115-11414): KEPT at 0.25. The denominator
  change only RAISES scores, and only in sessions with re-fires (closes ==
  distinct elsewhere), and only in the direction this goal argues was wrong —
  no re-calibration is required for the gate to remain as sensitive as before.

DENOMINATOR FALLBACK
--------------------
closes falls back to distinct goals when goals_completed_this_session is
missing/zero. Both writers have bumped the field on every close for well over
a year, so the fallback exists only for legacy loop_state snapshots that predate
it; there, distinct is the best available close count (it is a lower bound on
closes), and the gate's fail-open posture applies anyway.

PURE BY CONTRACT: stdlib only, no _paths import, no I/O — so a test can import
it without a daemon, a world root, or an agent binding.
"""

from __future__ import annotations

__all__ = ["productivity_ratios"]


def _clamp01(x: float) -> float:
    return min(1.0, max(0.0, x))


def productivity_ratios(
    routine_count_total: int,
    weighted_artifacts: float,
    productive_goals: int,
    goals_completed: int,
    goals_completed_this_session: int = 0,
) -> dict:
    """Compute the gate's three ratio terms over the RIGHT unit each.

    Args (all read by the gate from loop_state / the artifact counter):
      routine_count_total          signals.routine_count_total (per-close)
      weighted_artifacts           sum(count[k] * weight[k]) (session-scoped)
      productive_goals             loop_state.productive_goals (distinct)
      goals_completed              loop_state.goals_completed (distinct)
      goals_completed_this_session loop_state.goals_completed_this_session
                                   (per-close; 0/absent = legacy fallback)

    Returns a dict with the three ratios (each clamped to [0, 1]), the
    denominator actually used, and which branch chose it. Caller contract:
    the gate invokes this only behind its min_iterations check (distinct
    goals >= 1); the zero-close guard below is the fail-open terminus for
    any other caller.
    """
    closes = (
        goals_completed_this_session
        if goals_completed_this_session > 0
        else goals_completed
    )
    denominator = "goals_completed_this_session" if goals_completed_this_session > 0 else "goals_completed"
    if closes <= 0:
        # No closes observed at all: nothing to divide by. Return zero ratios
        # (the fail-open direction — zero score contribution from each ratio,
        # no crash) rather than raising on a division by zero.
        return {
            "routine_ratio": 0.0,
            "encoding_ratio": 0.0,
            "deep_ratio": 0.0,
            "closes": 0,
            "denominator": "none",
        }
    return {
        # PER-CLOSE numerator / CLOSES — the  fix (was distinct).
        "routine_ratio": _clamp01(routine_count_total / closes),
        # SESSION-scoped numerator / CLOSES —  decision (was distinct).
        "encoding_ratio": _clamp01(weighted_artifacts / closes),
        # DISTINCT numerator / DISTINCT — consistent by construction; unchanged.
        "deep_ratio": _clamp01(productive_goals / goals_completed) if goals_completed > 0 else 0.0,
        "closes": closes,
        "denominator": denominator,
    }
