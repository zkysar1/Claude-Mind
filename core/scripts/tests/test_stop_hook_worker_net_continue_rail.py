"""The worker-net BLOCK answers a Zak-Code text-only end with a continue rail ().

WHAT THIS PINS
--------------
A worker-net BLOCK whose reason names ``Skill('worker-loop')`` makes Zak-Code
deliver that skill's whole body (63,590 chars on 2026-10-28) and the model start
the pass over at Phase -0; Zak-Code drops an ended skill body only at turn end,
so every mid-turn BLOCK left another copy in context. So:

(1) Zak-Code input (``iterations`` present) with ``stop_reason: completed`` gets
    a rail that names NO skill call: no ``Skill(`` and no ``use_skill(``, the
    two spellings Zak-Code's re-entry parser keys on (its ADR-0187/0190). The
    log line carries ``rail=continue`` and the iteration count is recorded.
(2) The rail is BOUNDED: when this sid's previous BLOCK was at most one model
    call earlier (the reply to the rail was text again), the old skill reason
    comes back. Progress since then, or a new turn (a lower count), keeps the
    rail.
(3) Everything else keeps the old skill reason: any other degraded stop reason,
    an unreadable state file, a state file that cannot be written, and Claude
    Code input, which has no ``iterations`` and writes no state at all.
(4) A stop by Zak-Code's repeat guards (``doom_loop``, ``stuck``) gets a repeat
    rail that names no skill call either, and the state file marks it
    (``rail=repeat``). Its bound is the mark: a guard stop within 10 model calls
    of a repeat rail gets the skill, and clears the mark. A guard needs 3 or more
    calls to fire, so the one-call test of (2) could never bound it.

HARNESS REUSE from test_stop_hook_in_flight_integration: the same tmp
PROJECT_ROOT, daemon fixture and production shape (MIND_SID / MIND_AGENT
scrubbed, guard-1742). ``_drive`` builds its root at ``<tmp>/hookroot`` before
calling ``mutate``, so ``mutate`` is where a test stages the state file.
"""
from __future__ import annotations

import pathlib

import pytest

from test_stop_hook_in_flight_integration import (  # noqa: E402
    AGENT,
    BODY_SID,
    _blocked,
    _drive,
    _hook_log,
)

SKILL_REASON = "Your FIRST action MUST be: Skill('worker-loop')"
RAIL_MARK = "Worker Body turn ended on a text reply instead of a tool call."
STATE_NAME = "worker-net-last-block"
STATE_ASSIGN = '_WN_STATE="$HOOK_AGENT_DIR/sessions/$HOOK_SID/worker-net-last-block"'
ESCALATE_TEST = "[ $((_WN_ITER - _WN_PREV)) -gt 1 ]"
REPEAT_MARK = "Worker Body turn was ended by the harness because your calls repeated without progress"
REPEAT_BOUND = '[ "$_WN_PREV_RAIL" = "repeat" ]'


def _zakcode(iterations=42, stop_reason="completed"):
    return {"session_id": BODY_SID, "iterations": iterations,
            "stop_reason": stop_reason, "last_assistant_message": "Claimed it."}


def _state_path(root: pathlib.Path) -> pathlib.Path:
    return root / "agents" / AGENT / "sessions" / BODY_SID / STATE_NAME


def _stage(tmp_path, state=None, edit=None):
    """A `mutate` for _drive: write the state file into the root it just built,
    and optionally edit the hook source."""
    def mutate(src: str) -> str:
        root = tmp_path / "hookroot"
        assert (root / "core" / "scripts" / "stop-hook.sh").is_file(), (
            "_drive no longer builds its root at <tmp>/hookroot")
        if state is not None:
            _state_path(root).write_text(state, encoding="utf-8")
        return edit(src) if edit else src
    return mutate


def _run(tmp_path, payload, state=None, edit=None):
    proc, _shard, root = _drive(tmp_path, closing=False, scrub_env=True,
                                stdin_payload=payload,
                                mutate=_stage(tmp_path, state, edit))
    assert proc.returncode == 0, f"hook must fail-open: {proc.stderr[-2000:]}"
    assert _blocked(proc), (
        f"a worker turn-end was not BLOCKED.\nstdout:\n{proc.stdout}\n"
        f"log:\n{_hook_log(root)}")
    return proc, root


def _last_worker_net_line(root) -> str:
    lines = [ln for ln in _hook_log(root).splitlines() if " BLOCK gate=worker-net " in ln]
    assert lines, f"no worker-net BLOCK was logged:\n{_hook_log(root)}"
    return lines[-1]


def _assert_rail(proc, root):
    assert RAIL_MARK in proc.stdout, f"expected the continue rail:\n{proc.stdout}"
    for spelling in ("Skill(", "use_skill("):
        assert spelling not in proc.stdout, (
            f"the rail contains {spelling!r}, so Zak-Code would parse it as a skill "
            f"re-entry and deliver the whole body anyway:\n{proc.stdout}")
    assert " rail=continue " in _last_worker_net_line(root) + " "


def _assert_skill(proc, root):
    assert SKILL_REASON in proc.stdout, f"expected the skill reason:\n{proc.stdout}"
    assert RAIL_MARK not in proc.stdout
    assert REPEAT_MARK not in proc.stdout
    assert " rail=skill " in _last_worker_net_line(root) + " "


def _assert_repeat(proc, root, stop_reason="doom_loop"):
    assert REPEAT_MARK in proc.stdout, f"expected the repeat rail:\n{proc.stdout}"
    assert f"(stop: {stop_reason})" in proc.stdout
    assert RAIL_MARK not in proc.stdout
    for spelling in ("Skill(", "use_skill("):
        assert spelling not in proc.stdout, (
            f"the repeat rail contains {spelling!r}, so Zak-Code would deliver the whole "
            f"skill body anyway:\n{proc.stdout}")
    assert " rail=repeat " in _last_worker_net_line(root) + " "


# ── (1) the rail ─────────────────────────────────────────────────────────────

def test_a_zakcode_text_end_gets_the_continue_rail_and_is_recorded(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42))
    _assert_rail(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"
    # the fence still counts it: the line keeps the shape its matcher reads
    assert f" BLOCK gate=worker-net sid={BODY_SID} agent={AGENT} " in _last_worker_net_line(root)


def test_the_block_row_carries_the_stop_reason_and_the_call_delta(tmp_path):
    #  step 0: the row says what ended the turn and how many model calls passed since
    # the previous BLOCK (None on the first), so a hold or a rail can be explained from the log.
    _proc, root = _run(tmp_path, _zakcode(42, "completed"), state="iterations=40\n")
    assert _last_worker_net_line(root).endswith(" stop=completed delta=2")
    (tmp_path / "first").mkdir()
    _proc, root = _run(tmp_path / "first", _zakcode(7, "length"))
    assert _last_worker_net_line(root).endswith(" stop=length delta=-")


# ── (2) the bound ────────────────────────────────────────────────────────────

def test_the_rail_names_a_no_op_call_and_gives_a_way_out(tmp_path):
    # A served Body answered "make your next action a tool call" with 149 bare echoes in a row
    # (): a model with no step it can take needs the exit named, and the no-op ruled out.
    proc, root = _run(tmp_path, _zakcode(42))
    _assert_rail(proc, root)
    assert "a tool call that does the work; an echo is not a step" in proc.stdout
    assert "if it has none you can take, release the claim" in proc.stdout


def test_a_rail_answered_by_text_again_gets_the_skill(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42), state="iterations=41\n")
    _assert_skill(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_the_same_count_again_gets_the_skill(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42), state="iterations=42\n")
    _assert_skill(proc, root)


def test_progress_since_the_last_block_keeps_the_rail(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42), state="iterations=40\n")
    _assert_rail(proc, root)


def test_a_new_turn_keeps_the_rail(tmp_path):
    proc, root = _run(tmp_path, _zakcode(3), state="iterations=295\n")
    _assert_rail(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=3\n"


def test_mutation_removing_the_bound_turns_the_escalation_red(tmp_path):
    """Without the one-call test the delta-1 case gets a rail again: the property
    test_a_rail_answered_by_text_again_gets_the_skill pins is that predicate's."""
    def _unbound(src: str) -> str:
        assert src.count(ESCALATE_TEST) == 1, "the bound's predicate moved; update ESCALATE_TEST"
        return src.replace(ESCALATE_TEST, "true")
    proc, root = _run(tmp_path, _zakcode(42), state="iterations=41\n", edit=_unbound)
    _assert_rail(proc, root)


# ── (3) everything else keeps the skill reason ───────────────────────────────

@pytest.mark.parametrize("stop_reason", ["gave_up", "provider_error", "recipe_stalled"])
def test_a_degraded_stop_gets_the_skill_and_is_still_recorded(tmp_path, stop_reason):
    proc, root = _run(tmp_path, _zakcode(42, stop_reason=stop_reason))
    _assert_skill(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_an_unreadable_state_gets_the_skill_and_is_rewritten(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42), state="not a count\n")
    _assert_skill(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_a_state_that_cannot_be_written_gets_the_skill(tmp_path):
    """Unrecorded, the next BLOCK could not escalate. The positive control is
    test_a_zakcode_text_end_gets_the_continue_rail_and_is_recorded: the same
    input with a writable state path gets the rail."""
    def _unwritable(src: str) -> str:
        assert src.count(STATE_ASSIGN) == 1, "the state path moved; update STATE_ASSIGN"
        return src.replace(STATE_ASSIGN, STATE_ASSIGN.replace("/worker-net-last-block",
                                                              "/no-such-dir/worker-net-last-block"))
    proc, root = _run(tmp_path, _zakcode(42), edit=_unwritable)
    _assert_skill(proc, root)


def test_claude_code_input_is_unchanged_and_writes_no_state(tmp_path):
    proc, root = _run(tmp_path, {"session_id": BODY_SID})
    _assert_skill(proc, root)
    assert not _state_path(root).exists()


def test_a_non_integer_count_is_treated_as_claude_code(tmp_path):
    proc, root = _run(tmp_path, {"session_id": BODY_SID, "iterations": "42",
                                 "stop_reason": "completed"})
    _assert_skill(proc, root)
    assert not _state_path(root).exists()


# ── (4) the repeat rail ──────────────────────────────────────────────────────

@pytest.mark.parametrize("stop_reason", ["doom_loop", "stuck"])
def test_a_repeat_guard_stop_gets_the_repeat_rail_and_is_marked(tmp_path, stop_reason):
    proc, root = _run(tmp_path, _zakcode(42, stop_reason))
    _assert_repeat(proc, root, stop_reason)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\nrail=repeat\n"


def test_the_repeat_rail_rules_out_the_repeat_and_names_the_way_out(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42, "doom_loop"))
    _assert_repeat(proc, root)
    assert "Do not make the repeated call again" in proc.stdout
    assert "an echo is not a step" in proc.stdout
    assert "if that unit has no next step you can take, release the claim" in proc.stdout


def test_a_guard_stop_after_a_continue_rail_gets_the_repeat_rail(tmp_path):
    # Three calls since a BLOCK that was not a repeat rail: the episode is new.
    proc, root = _run(tmp_path, _zakcode(42, "doom_loop"), state="iterations=39\n")
    _assert_repeat(proc, root)


def test_a_guard_stop_one_call_after_a_block_gets_the_skill(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42, "stuck"), state="iterations=41\n")
    _assert_skill(proc, root)


@pytest.mark.parametrize("prev", [39, 32], ids=["three_calls", "ten_calls"])
def test_a_repeat_rail_answered_by_another_guard_stop_gets_the_skill(tmp_path, prev):
    proc, root = _run(tmp_path, _zakcode(42, "doom_loop"),
                      state=f"iterations={prev}\nrail=repeat\n")
    _assert_skill(proc, root)
    # The skill BLOCK clears the mark, so the guard stop after it starts a new episode.
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_a_guard_stop_more_than_ten_calls_after_a_repeat_rail_gets_the_rail(tmp_path):
    proc, root = _run(tmp_path, _zakcode(42, "stuck"), state="iterations=31\nrail=repeat\n")
    _assert_repeat(proc, root, "stuck")


def test_a_new_turn_after_a_repeat_rail_gets_the_rail(tmp_path):
    proc, root = _run(tmp_path, _zakcode(3, "doom_loop"), state="iterations=295\nrail=repeat\n")
    _assert_repeat(proc, root)


def test_a_text_end_after_a_repeat_rail_keeps_the_continue_rules(tmp_path):
    # The mark bounds repeat rails only: a plain text end two calls later gets the continue rail.
    proc, root = _run(tmp_path, _zakcode(42, "completed"), state="iterations=40\nrail=repeat\n")
    _assert_rail(proc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_mutation_removing_the_repeat_bound_turns_the_escalation_red(tmp_path):
    """Without the mark test a guard stop 3 calls after a repeat rail gets the rail again:
    the property test_a_repeat_rail_answered_by_another_guard_stop_gets_the_skill pins."""
    def _unbound(src: str) -> str:
        assert src.count(REPEAT_BOUND) == 1, "the repeat bound moved; update REPEAT_BOUND"
        return src.replace(REPEAT_BOUND, "false")
    proc, root = _run(tmp_path, _zakcode(42, "doom_loop"),
                      state="iterations=39\nrail=repeat\n", edit=_unbound)
    _assert_repeat(proc, root)
