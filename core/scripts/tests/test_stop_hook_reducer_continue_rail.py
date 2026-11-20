"""The reducer BLOCK answers a Zak-Code text-only end with a continue rail ().

WHAT THIS PINS
--------------
The reducer reason names ``Skill('aspirations')``, and Zak-Code answers a reason that names a skill
by delivering that skill's WHOLE body as the re-entry message (its ADR-0187/0190): 56K chars,
five times in 3 min 32 s on a member's first DEV run. The worker-net branch already answers a
Zak-Code ``completed`` end with a rail that names no skill (g-115-13484,
test_stop_hook_worker_net_continue_rail.py). The reducer gets the same, with this bound:

(1) Zak-Code input (``iterations`` an int) with ``stop_reason: completed``, a measured streak
    below STALL_THRESHOLD and no text-again signal gets a reason with neither ``Skill(`` nor
    ``use_skill(``. A ``RAIL`` log line (never a ``BLOCK`` line, which the streak counts) says
    ``rail=continue``. The deadman ``wakeup`` key and the checkpoint/agent lines are unchanged.
(2) The bound is the no-phase-advance streak the payload already computes: STALL_THRESHOLD BLOCKs
    in a row with no diary advance bring the skill reason back whatever the replies did, so a rail
    answered by tool calls that move nothing ends. (g-115-14025 asks for that bound; this is it
    for the reducer, on the predicate the hook already owns.)
(3) Everything else keeps today's reason: Claude Code input (no ``iterations``, writes no state), a
    degraded stop reason, an unreadable state file, a reply that was text again (count advanced by
    one or none), and a streak that could not be measured (no diary).

HARNESS REUSE: test_stop_hook_gate_integration's reducer fixture. ``_drive`` runs the hook once with
a Claude-Code-shaped payload and returns the built root; this file re-runs the hook in that root
with the payload each test needs.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from _bash_helpers import BASH  # noqa: E402
from test_stop_hook_gate_integration import (  # noqa: E402
    AGENT,
    RUNNER_SID,
    _agent_dir,
    _drive,
)
from test_stop_hook_in_flight_integration import _hook_log  # noqa: E402

SKILL_OPENING = "Turn ended without a Skill(aspirations) re-entry"
RAIL_MARK = "Turn ended on a text reply instead of a tool call."
STATE_NAME = "reducer-last-block"
BOUND = "streak is not None and streak < threshold and"


def _zakcode(iterations=42, stop_reason="completed"):
    return {"session_id": RUNNER_SID, "iterations": iterations, "stop_reason": stop_reason,
            "last_assistant_message": "Claimed it."}


def _state_path(root: Path) -> Path:
    return _agent_dir(root) / "sessions" / RUNNER_SID / STATE_NAME


def _fire(root: Path, payload: dict) -> dict:
    """Re-run the hook in an already-built root with `payload` on stdin; its decision document."""
    env = os.environ.copy()
    env.pop("MIND_SID", None)
    env.pop("MIND_AGENT", None)
    env["STORAGE_BACKEND"] = "local"
    proc = subprocess.run([BASH, str(root / "core" / "scripts" / "stop-hook.sh")],
                          input=json.dumps(payload), capture_output=True, text=True,
                          timeout=180, env=env)
    assert proc.returncode == 0, f"hook must fail-open: {proc.stderr[-2000:]}"
    for line in proc.stdout.splitlines():
        if line.strip().startswith("{") and '"decision"' in line:
            doc = json.loads(line)
            assert doc["decision"] == "block", doc
            return doc
    raise AssertionError(f"no decision payload: {proc.stdout!r}")


def _root(tmp_path, *, diary=True, edit=None, prior_blocks=0, state=None) -> Path:
    """A reducer root. The diary is the phase-advance signal the streak reads; it is dated an hour
    back so every log line below counts as 'since it advanced'. `prior_blocks` seeds that many
    earlier BLOCK rows for this sid."""
    _proc, root = _drive(tmp_path, mutate=edit)
    if diary:
        d = _agent_dir(root) / "session" / "execution-diary.jsonl"
        d.write_text("{}\n", encoding="utf-8")
        old = time.time() - 3600
        os.utime(d, (old, old))
    log = root / "core" / "logs" / "stop-hook.log"
    log.write_text("", encoding="utf-8")        # the setup run's own BLOCK row is not part of the case
    for _ in range(prior_blocks):
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} BLOCK sid={RUNNER_SID} "
                    f"agent={AGENT} runner_token=x\n")
    if state is not None:
        _state_path(root).parent.mkdir(parents=True, exist_ok=True)
        _state_path(root).write_text(state, encoding="utf-8")
    return root


def _last_rail_line(root: Path) -> str:
    lines = [ln for ln in _hook_log(root).splitlines() if " RAIL gate=reducer " in ln]
    assert lines, f"no RAIL line was logged:\n{_hook_log(root)}"
    return lines[-1]


def _assert_rail(doc, root):
    assert doc["reason"].startswith(RAIL_MARK), doc["reason"][:300]
    for spelling in ("Skill(", "use_skill("):
        assert spelling not in doc["reason"], (
            f"the rail contains {spelling!r}, so Zak-Code would deliver a skill body anyway")
    assert " rail=continue " in _last_rail_line(root) + " "
    assert doc["wakeup"] == {"prompt": "<<autonomous-loop-dynamic>>", "delay_seconds": 600}
    assert f"Agent: {AGENT}." in doc["reason"]


def _assert_skill(doc, root):
    assert doc["reason"].startswith(SKILL_OPENING), doc["reason"][:300]
    assert RAIL_MARK not in doc["reason"]


# ── (1) the rail ─────────────────────────────────────────────────────────────

def test_a_zakcode_text_end_gets_the_rail_and_it_is_recorded(tmp_path):
    root = _root(tmp_path)
    doc = _fire(root, _zakcode(42))
    _assert_rail(doc, root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"
    # the streak counts BLOCK rows only: the RAIL row must not be one
    assert " BLOCK " not in _last_rail_line(root)


def test_progress_since_the_last_block_keeps_the_rail(tmp_path):
    root = _root(tmp_path, state="iterations=40\n")
    _assert_rail(_fire(root, _zakcode(42)), root)


def test_a_new_turn_keeps_the_rail(tmp_path):
    root = _root(tmp_path, state="iterations=295\n")
    _assert_rail(_fire(root, _zakcode(3)), root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=3\n"


# ── (2) the bound: idle rails end ────────────────────────────────────────────

def test_a_third_block_with_no_phase_advance_gets_the_skill_though_the_replies_made_calls(tmp_path):
    """Two earlier BLOCKs plus this one is STALL_THRESHOLD (3). The count moved by 32, so the
    model-call test alone would keep the rail: the streak is what ends it."""
    root = _root(tmp_path, prior_blocks=2, state="iterations=10\n")
    doc = _fire(root, _zakcode(42))
    _assert_skill(doc, root)
    assert " rail=skill " in _last_rail_line(root) + " "


def test_one_block_below_the_bound_still_gets_the_rail(tmp_path):
    """Positive control for the test above: the same inputs, one prior BLOCK fewer."""
    root = _root(tmp_path, prior_blocks=1, state="iterations=10\n")
    _assert_rail(_fire(root, _zakcode(42)), root)


def test_mutation_removing_the_streak_bound_turns_the_idle_case_red(tmp_path):
    def _unbound(src: str) -> str:
        assert src.count(BOUND) == 1, "the bound's predicate moved; update BOUND"
        return src.replace(BOUND, "streak is not None and")
    root = _root(tmp_path, edit=_unbound, prior_blocks=2, state="iterations=10\n")
    _assert_rail(_fire(root, _zakcode(42)), root)       # unbounded, the idle case keeps its rail


# ── (3) everything else keeps today's reason ─────────────────────────────────

def test_a_rail_answered_by_text_again_gets_the_skill(tmp_path):
    root = _root(tmp_path, state="iterations=41\n")
    _assert_skill(_fire(root, _zakcode(42)), root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_a_degraded_stop_gets_the_skill_and_is_still_recorded(tmp_path):
    root = _root(tmp_path)
    _assert_skill(_fire(root, _zakcode(42, stop_reason="stuck")), root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_an_unreadable_state_gets_the_skill_and_is_rewritten(tmp_path):
    root = _root(tmp_path, state="not a count\n")
    _assert_skill(_fire(root, _zakcode(42)), root)
    assert _state_path(root).read_text(encoding="utf-8") == "iterations=42\n"


def test_a_streak_that_cannot_be_measured_gets_the_skill(tmp_path):
    root = _root(tmp_path, diary=False)
    _assert_skill(_fire(root, _zakcode(42)), root)


def test_claude_code_input_is_unchanged_and_writes_no_state(tmp_path):
    root = _root(tmp_path)
    doc = _fire(root, {"session_id": RUNNER_SID})
    _assert_skill(doc, root)
    assert not _state_path(root).exists()
    assert " RAIL gate=reducer " not in _hook_log(root)


def test_a_non_integer_count_is_treated_as_claude_code(tmp_path):
    root = _root(tmp_path)
    _assert_skill(_fire(root, {"session_id": RUNNER_SID, "iterations": "42",
                               "stop_reason": "completed"}), root)
    assert not _state_path(root).exists()
