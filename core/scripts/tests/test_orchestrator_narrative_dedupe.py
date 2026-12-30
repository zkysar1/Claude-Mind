"""The orchestrator skill keeps its three loop rules inline and drops narrative held elsewhere.

LLM-reduction item 419. `/aspirations` is read on every iteration, and five passages in
it restated what the loop digest, recurring-close.sh's header, the orchestrator phase
notes and the deadman rationale already say: the recurring shortcut's step list and its
Magic Wand history, the Phase 6 placement explanation, a "Single-Iteration Body" section
repeating the SINGLE ITERATION block, an "Auto-Session Continuation Protocol" section,
and the deadman pair's incident, replace-slot and Q5 narrative. Those passages went.

Three rules the model acts on every iteration stay in the skill, word for word:
do not patch the bash-owned counters, follow the close script's printed imperative,
and emit the deadman pair (ScheduleWakeup sentinel, then Skill last), re-arming first
on a wakeup or an autocompact resume. These tests pin those rules in the skill, pin each
removed fact in the file that now holds it, and pin that the narrative stays out.

Item 536 moved the loop digest's loop_state writer table and its Phase 8.0.5/8.0.6/8.1
notes to the digest's phase notes; the last two tests pin what the digest keeps.

Static reads of the repo only: no subprocess, no daemon, no agent state.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent.parent
SKILL = REPO / ".claude" / "skills" / "aspirations" / "SKILL.md"
PHASE_NOTES = REPO / "core" / "config" / "rationale" / "aspirations-loop-digest-phase-notes.md"
ARM = ('ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>", delaySeconds=600, '
       'noop=false, reason="deadman resurrection net")')


def _flat(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def _section(start, end=None):
    text = SKILL.read_text(encoding="utf-8")
    i = text.index(start)
    j = text.index(end, i + 1) if end else len(text)
    return " ".join(text[i:j].split())


def test_the_counter_rule_stays_inline():
    obligations = _section("## ═══ PER-ITERATION OBLIGATIONS", "\n## Loop Continuation Protocol")
    assert "**The LLM MUST NOT also patch these fields** (it double-counts streaks)" in obligations
    for field in ("routine_streaks[goal.id]", "signals.routine_streak_global",
                  "signals.routine_count_total", "signals.productive_streak",
                  "signals.consecutive_blocked_sleeps", "goals_completed_this_session",
                  "productive_goals_this_session"):
        assert f"`{field}`" in obligations, field
    assert "recurring-close.sh" in obligations
    assert "Step 3 still runs separately around the wrapper" in obligations


def test_the_close_imperative_rule_stays_inline():
    obligations = _section("## ═══ PER-ITERATION OBLIGATIONS", "\n## Loop Continuation Protocol")
    assert "**Phase 6 spark is NOT wrapped by recurring-close.sh**" in obligations
    assert "terminal imperative verbatim" in obligations
    assert "`Skill(aspirations-spark)` FIRST" in obligations
    assert "DO NOT skip Phase 6 on deep recurring closes, and DO NOT fire it on routine closes" in obligations
    assert "if it fails, fix the script" in obligations


def test_the_deadman_pair_and_the_re_arm_rule_stay_inline():
    ret = _section("## Return Protocol")
    assert ARM in ret
    assert ret.index(ARM) < ret.index("`Skill(aspirations)` with `args='loop'` — the PRIMARY re-entry, the LAST call")
    assert "BOTH calls are mandatory EVERY iteration" in ret
    assert "the net covering iteration N+1 is the wakeup armed at iteration N's terminal" in ret
    assert "`agents/<agent>/session/deadman-disabled`" in ret
    assert ("On a `<<autonomous-loop-dynamic>>` wakeup firing, or on an autocompact resume that "
            "re-enters the loop body mid-iteration, that turn's FIRST tool call MUST be the sentinel "
            "re-arm") in ret
    assert "THEN Phase -1.5" in ret
    assert "core/config/rationale/deadman-switch.md" in ret
    # The skill's arm is the one the rule files name, so the two cannot drift apart.
    assert ARM in _flat(REPO / ".claude" / "rules" / "schedule-wakeup-correctness.md")


def test_each_removed_fact_still_has_its_home():
    digest = _flat(REPO / "core" / "config" / "aspirations-loop-digest.md")
    # Item 536 moved the writer table and the both-paths paragraph to the digest's phase notes.
    phase_notes = _flat(PHASE_NOTES)
    assert "Signal mutation is FULLY bash-owned on BOTH paths" in phase_notes
    assert "invokes `recurring-loop-state-mutate.sh` BEFORE the four iteration-close phases" in phase_notes
    assert "| `signals.routine_count_total` | `recurring-loop-state-mutate.py`" in phase_notes
    assert "RECURRING SHORTCUT NOTE (g-115-977)" in digest and "but NOT Phase 6" in digest
    header = (REPO / "core" / "scripts" / "recurring-close.sh").read_text(encoding="utf-8").split("set -uo pipefail")[0]
    for step in ("lastAchievedAt", "consecutive_routine", "cargo-cult-detector.py"):
        assert step in header, step
    close = _flat(REPO / "core" / "scripts" / "iteration-close.sh")
    assert "recurring goal re-selects forever at high score because lastAchievedAt" in close
    deadman = _flat(REPO / "core" / "config" / "rationale" / "deadman-switch.md")
    for fact in ("5 of 6 fleet agents died", "single replace-slot net", "ARMED-OK: 23/23",
                 "The worst case is a slow loop, never a dead one"):
        assert fact in deadman, fact
    notes = _flat(REPO / "core" / "config" / "rationale" / "aspirations-orchestrator-phase-notes.md")
    assert "The single-iteration body itself is NOT here" in notes and "Do not re-inline it" in notes
    claude = _flat(REPO / "CLAUDE.md")
    assert "handled by the stop hook (unconditional BLOCK + LOOP_CONTINUE)" in claude


def test_the_narrative_stays_out():
    text = SKILL.read_text(encoding="utf-8")
    for gone in ("Magic Wand", "23/23", "Q5", "DEFAULT-ON since", "## Single-Iteration Body",
                 "### Auto-Session Continuation Protocol", "re-select forever"):
        assert gone not in text, gone
    # Positive control: the sections around the removed ones are still found.
    assert "### Session-End Consolidation Pass" in text and "## Reference Docs" in text
    boot = (REPO / ".claude" / "skills" / "boot" / "SKILL.md").read_text(encoding="utf-8")
    assert "Auto-Session Continuation Protocol" not in boot  # no pointer to the removed section


def test_the_loop_state_move_leaves_pointers_and_the_overlay_rule():
    """Item 536: what the digest keeps after its loop_state tables moved to the phase notes."""
    digest = _flat(REPO / "core" / "config" / "aspirations-loop-digest.md")
    notes = PHASE_NOTES.read_text(encoding="utf-8")
    for heading in ("## Iteration state and its writers", "## Phase 8.0.5/8.0.6/8.1"):
        assert heading in notes, heading
    assert ("`core/config/rationale/aspirations-loop-digest-phase-notes.md` § Iteration state and its writers"
            in digest)
    assert "core/config/rationale/aspirations-loop-digest-phase-notes.md § Phase 8.0.5/8.0.6/8.1" in digest
    # The model writes no loop_state field: the last one, the all-blocked path's fallback counter,
    # went on 2026-12-26 with the goal it counted.
    assert "The LLM writes no field of it by hand, on any path" in digest
    assert "idle_fallback_created" not in digest
    skill = (REPO / ".claude" / "skills" / "aspirations-all-blocked" / "SKILL.md").read_text(encoding="utf-8")
    assert "wm-set.sh loop_state" not in skill and "idle_fallback" not in skill
    # The phase names the orchestrator lists as digest phases are still there.
    assert "Phase 8.0.5 / 8.0.6 / 8.1 BASH-OWNED" in digest
    # The retired increment and the 13-row table are gone from the digest.
    assert "goals_completed_this_session += 1" not in digest
    assert "| Field | Single writer (recurring / non-recurring) | Trigger |" not in digest


def test_the_signal_inventory_stays_in_the_digest():
    """signal-lifecycle-gate.py reads its signal list from the digest's Iteration State Variables.

    An empty parse would pass that gate vacuously, so the list must not follow the tables out."""
    import importlib.util
    import sys
    scripts = REPO / "core" / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        spec = importlib.util.spec_from_file_location("signal_lifecycle_gate", scripts / "signal-lifecycle-gate.py")
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
    finally:
        sys.path.remove(str(scripts))
    iter_vars, subkeys = gate.discover_signals_from_digest(gate.DIGEST)
    assert gate.DIGEST == REPO / "core" / "config" / "aspirations-loop-digest.md"
    assert iter_vars == ["goals_completed_this_session", "productive_goals_this_session",
                         "evolutions_this_session", "last_evolution_goal_count",
                         "goals_since_last_alignment_check", "aspirations_touched_this_session",
                         "session_signals", "routine_streaks"]
    assert subkeys == ["routine_streak_global", "productive_streak", "routine_count_total",
                       "goals_since_last_tree_update", "consecutive_goal_failures",
                       "last_failed_goal_id", "consecutive_blocked_sleeps"]
