#!/usr/bin/env python3
"""test_productivity_gate_ratios.py —  fixture: routine_ratio over CLOSES.

THE BUG THIS PINS
-----------------
productivity-stop-gate.sh divided a PER-CLOSE numerator
(signals.routine_count_total, advanced on EVERY routine close) by a
DISTINCT-GOAL denominator (loop_state.goals_completed, bumped at most once per
goal_id per session). When recurring goals re-fire, closes exceed distinct
goals and the ratio inflates toward its clamp: at zeta's measured values
(2026-09-28, cc-02: routine 21, distinct 25, closes 60) the term read 21/25 =
0.84 where the per-close reading is 21/60 = 0.35 — a 0.064 composite-score
error against the 0.25 stop_threshold.

WHERE THE FIX LIVES
-------------------
core/scripts/productivity_gate_ratios.py (pure functions, stdlib only). The
gate's shell wrapper cannot be fixture-tested end to end: it reads the agent's
LIVE working-memory.yaml through the name-based agent_dir() (which ignores the
MIND_AGENT_DIR test override — guard-2985) and, on a sub-threshold read,
persists loop_state through wm.py and appends to the shared
world/productivity-snapshots.jsonl. So the UNITS are pinned here against the
module, and test_gate_wiring_is_not_reverted pins the GATE's consumption of it
(so a revert on either side fails a test here).

MUTATION CHECK (the goal's check, verbatim): reverting the denominator to
loop_state.goals_completed — i.e. making productivity_ratios divide routine by
`goals_completed` — makes test_goal_fixture_recurring_refire_yield_075 fail:
the module would compute 30/12 = 2.5 -> clamped 1.0 instead of 30/40 = 0.75.
"""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import productivity_gate_ratios as pgr  # noqa: E402

GATE = SCRIPTS / "productivity-stop-gate.sh"


def test_goal_fixture_recurring_refire_yield_075() -> None:
    """THE LOAD-BEARING ASSERTION (the goal's fixture, verbatim): 12 distinct
    goals, 40 closes, 30 routine -> routine_ratio 0.75, NOT the clamped 1.0 the
    distinct denominator produced (30/12 = 2.5 -> clamp 1.0)."""
    r = pgr.productivity_ratios(
        routine_count_total=30,
        weighted_artifacts=0,
        productive_goals=0,
        goals_completed=12,          # DISTINCT goals
        goals_completed_this_session=40,  # CLOSES
    )
    assert abs(r["routine_ratio"] - 0.75) < 1e-9, (
        f"routine_ratio must be 30/40 = 0.75 (per-close), got {r['routine_ratio']}. "
        f"A value of 1.0 means the denominator reverted to the 12 distinct goals "
        f"(30/12 = 2.5 clamped) — the g-115-11414 bug."
    )
    assert r["denominator"] == "goals_completed_this_session"


def test_zeta_measured_values() -> None:
    """zeta 2026-09-28 measured session: routine 21, distinct 25, closes 60.
    Per-close 21/60 = 0.35 vs the old distinct 21/25 = 0.84."""
    r = pgr.productivity_ratios(
        routine_count_total=21,
        weighted_artifacts=0,
        productive_goals=0,
        goals_completed=25,
        goals_completed_this_session=60,
    )
    assert abs(r["routine_ratio"] - 0.35) < 1e-9, (
        f"zeta session must read 21/60 = 0.35, got {r['routine_ratio']} "
        f"(0.84 = the distinct-denominator reading the goal measured)"
    )


def test_composite_bias_direction_matches_the_goal() -> None:
    """The goal: at zeta's values the composite was 0.196 LOWER than the
    per-close reading (routine term weight 0.4: (0.84-0.35)*0.4 = 0.196). The
    gate's score weights are (0.4, 0.3, 0.3) — see productivity-stop-gate.sh
    header. With the other two terms held at 1.0 the routine term alone moves
    the composite by exactly that amount."""
    per_close = (1 - pgr.productivity_ratios(
        21, 0, 0, goals_completed=25, goals_completed_this_session=60)["routine_ratio"]) * 0.4
    distinct = (1 - pgr.productivity_ratios(
        21, 0, 0, goals_completed=25, goals_completed_this_session=0)["routine_ratio"]) * 0.4
    assert abs((per_close - distinct) - 0.196) < 1e-9, (
        f"per-close must beat the distinct reading by (0.84-0.35)*0.4 = 0.196, "
        f"got {per_close - distinct}"
    )


def test_encoding_term_uses_closes_too() -> None:
    """ decision: encoding_ratio (session-scoped numerator) divides
    by CLOSES, not distinct goals. 15 weighted artifacts, 40 closes, 12
    distinct -> 0.375, not 15/12 = 1.25 -> clamped 1.0."""
    r = pgr.productivity_ratios(
        routine_count_total=0,
        weighted_artifacts=15,
        productive_goals=0,
        goals_completed=12,
        goals_completed_this_session=40,
    )
    assert abs(r["encoding_ratio"] - 0.375) < 1e-9, (
        f"encoding_ratio must be 15/40 = 0.375, got {r['encoding_ratio']} "
        f"(1.0 = the distinct-denominator clamp)"
    )


def test_deep_ratio_stays_distinct_over_distinct() -> None:
    """deep_ratio is distinct over distinct — consistent by construction,
    UNCHANGED by g-115-11414. It must NOT be dragged onto closes: productive
    9 of 12 distinct -> 0.75 whether closes is 12 or 40."""
    for closes in (12, 40):
        r = pgr.productivity_ratios(
            routine_count_total=0,
            weighted_artifacts=0,
            productive_goals=9,
            goals_completed=12,
            goals_completed_this_session=closes,
        )
        assert abs(r["deep_ratio"] - 0.75) < 1e-9, (
            f"deep_ratio must stay 9/12 = 0.75 (distinct/distinct) at closes={closes}, "
            f"got {r['deep_ratio']}"
        )


def test_fallback_to_distinct_when_field_absent() -> None:
    """Legacy loop_state without goals_completed_this_session: the denominator
    falls back to distinct goals (a lower bound on closes — fail-open
    direction). The ratio is still computed, not skipped, and the snapshot
    reader can tell the branch from `denominator`."""
    r = pgr.productivity_ratios(
        routine_count_total=21,
        weighted_artifacts=0,
        productive_goals=0,
        goals_completed=25,
        goals_completed_this_session=0,
    )
    assert r["denominator"] == "goals_completed"
    assert r["closes"] == 25
    assert abs(r["routine_ratio"] - 21 / 25) < 1e-9


def test_zero_closes_fails_open_without_crashing() -> None:
    """No closes observed at all: zero ratios (fail-open), no ZeroDivisionError."""
    r = pgr.productivity_ratios(0, 0, 0, goals_completed=0, goals_completed_this_session=0)
    assert r == {
        "routine_ratio": 0.0,
        "encoding_ratio": 0.0,
        "deep_ratio": 0.0,
        "closes": 0,
        "denominator": "none",
    }


def test_clamp_still_applies_above_one() -> None:
    """The clamp is retained for legacy sessions that read >1 (the 2026-05-11
    bravo case: routine=28, completed=13). 50 routine / 40 closes = 1.25 ->
    clamped 1.0 — the score never goes negative on this term."""
    r = pgr.productivity_ratios(
        routine_count_total=50,
        weighted_artifacts=0,
        productive_goals=0,
        goals_completed=13,
        goals_completed_this_session=40,
    )
    assert r["routine_ratio"] == 1.0


def test_gate_wiring_is_not_reverted() -> None:
    """Wiring pin: the GATE must consume the module (not inline math). A
    revert that re-inlines `routine_count_total / goals_completed` in the gate
    leaves this module's fixtures green — this is the test that catches it.

    Scoped to the EXECUTABLE python heredoc, not the whole file: the header
    comment deliberately quotes the old distinct division as the bug's history
    ('g-115-11414 FIX: this term WAS routine_count_total / goals_completed'),
    and a whole-file negation would pin the comment to be deleted instead of
    the math."""
    gate_src = GATE.read_text(encoding="utf-8")
    open_marker = "python3 - <<'PYEOF'\n"
    start = gate_src.index(open_marker) + len(open_marker)  # AFTER the opening line
    py_block = gate_src[start:gate_src.rindex("PYEOF")]      # to the CLOSING marker
    assert "from productivity_gate_ratios import productivity_ratios" in py_block, (
        "productivity-stop-gate.sh no longer imports the ratio module — the "
        "units are back wherever the inline math lives (g-115-11414 regression)"
    )
    assert "routine_count_total / goals_completed" not in py_block, (
        "the distinct-denominator inline division is back in the gate's python "
        "block (g-115-11414 bug) — routine_count_total is per-close and must "
        "divide by closes"
    )
    assert "goals_completed_this_session" in py_block, (
        "the gate's python block no longer reads the per-close denominator at all"
    )


if __name__ == "__main__":
    fns = [
        test_goal_fixture_recurring_refire_yield_075,
        test_zeta_measured_values,
        test_composite_bias_direction_matches_the_goal,
        test_encoding_term_uses_closes_too,
        test_deep_ratio_stays_distinct_over_distinct,
        test_fallback_to_distinct_when_field_absent,
        test_zero_closes_fails_open_without_crashing,
        test_clamp_still_applies_above_one,
        test_gate_wiring_is_not_reverted,
    ]
    failures = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS: {fn.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL: {fn.__name__}: {e}", file=sys.stderr)
    print(f"\n{len(fns) - failures}/{len(fns)} passed")
    sys.exit(1 if failures else 0)
