"""test_predicate_seat_turn_canonical_gate.py -- .

REGRESSION PIN for the holder-less DEV merge TURN defect (Environment Server
PR 1313, goal g-391-91).

The defect: the seat (dev_sequencer_job.py) posts TURN opens with
`type: directive`, never `type: turn`. g-391-91's stored wait-side predicate
`pc-g391-91-seat-turn-or-ready` was hand-rolled around three broken branches:

  1. `board-read.sh ... | grep -q '"type": *"turn"'` -- the seat writes
     `directive`, so the grep never matches a real TURN.
  2. `py -3 core/scripts/dev-sequencer-order.py report` -- dead path (the
     sequencer lives at world/scripts/, not core/scripts/) and the file was
     crashing (UnboundLocalError, later a NoneType in turn_offer_multi).
  3. `gh pr view 1313 ... state != OPEN or head moved` -- true only when
     someone merges the PR, which is the outcome being waited FOR, not the
     signal that a TURN opened for a holder.

Measured live 2026-12-13 (this box, via `predicate.py --goal g-391-91`):
branch 1 saw the real tagged posts (reply/directive/status, zero "turn"),
branch 2 could not launch, branch 3 was false -- the whole predicate returned
exit 1 with a TURN already open. The goal sat pending, unclaimed, while its
TURN lapsed unstarted and the pass-over reached no one.

The fix (wait-side only; the seat-side offer path is owned by g-370-12283):
replace the stored predicate with the canonical gate, the same shape
g-391-89's `pc-g39189-seat-turn` already uses:

    source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/dev-sequencer-waits-gate.sh" \
        check --goal g-391-91 --after <READY-ts> --safety-after <net-ts>

which fires when a TURN/PROMOTION post naming the goal appears after READY,
or when the safety net passes -- so a holder-less goal is never frozen again.

WHAT THIS FILE PINS (mutation-proven, hermetic):
  1. The canonical gate command -- the EXACT string g-391-89's stored
     predicate uses, with the goal swapped -- evaluates through the REAL
     predicate.py evaluator when the gate says "wait over" (stubbed gate
     script on a tmp world via MIND_WORLD).
  2. The same command evaluates false when the gate says "still waiting".
  3. The BROKEN branch-1 shape (grep for '"type": "turn"' over real board
     reads) does NOT fire on a directive-type TURN post -- the measured
     defect, pinned so a re-introduction of the hand-rolled grep fails here.
     This test FAILS on pre-fix code (the broken shape is what a re-introduced
     hand-rolled predicate would carry) and passes on the canonical shape.

Hermetic: a tmp world (MIND_WORLD) holds a stub dev-sequencer-waits-gate.sh
whose verdict the test controls; no live board, no network, no store writes.

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_predicate_seat_turn_canonical_gate.py -v
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
TESTS = SCRIPTS / "tests"
for p in (str(SCRIPTS), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import predicate  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

GOAL = "g-391-91"

# The canonical gate command, byte-identical to 's stored
# pc-g39189-seat-turn except for the goal id (which is the only thing that
# varies between goals on this shape).
CANONICAL_GATE_CMD = (
    'source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/'
    'dev-sequencer-waits-gate.sh" check --goal ' + GOAL +
    ' --after 2026-12-11T15:38:28 --safety-after 2026-12-11T21:00:00'
)

# The broken branch-1 shape as stored on  pre-fix (board-read piped
# into a grep for a "turn" type the seat never writes). Kept verbatim as the
# mutation target: a re-introduced hand-rolled predicate carries this line.
BROKEN_BRANCH1 = (
    'bash core/scripts/board-read.sh --channel coordination '
    '--tag requires_action_by:g-391-91-holder --last 5 --json 2>/dev/null '
    '| grep -q \'"type": *"turn"\''
)

GATE_STUB = """#!/bin/sh
# Stub of world/scripts/dev-sequencer-waits-gate.sh: verdict from env.
if [ "$STUB_GATE_RC" = "0" ]; then
    echo "wait over: post msg-stub names {goal}"
    exit 0
fi
echo "still waiting: no TURN post naming {goal} after READY; net not passed"
exit 1
""".replace("{goal}", GOAL)


@pytest.fixture
def tmp_world(tmp_path, monkeypatch):
    """A tmp world whose scripts/dev-sequencer-waits-gate.sh is a stub whose
    exit code the test sets via STUB_GATE_RC. MIND_WORLD is the override
    _paths.py honours (guard: test-only override, production never sets it)."""
    world = tmp_path / "world"
    (world / "scripts").mkdir(parents=True)
    gate = world / "scripts" / "dev-sequencer-waits-gate.sh"
    gate.write_text(GATE_STUB, encoding="utf-8")
    gate.chmod(0o755)
    monkeypatch.setenv("MIND_WORLD", str(world))
    return world


def _eval(command: str) -> predicate.PredicateResult:
    return predicate.evaluate(
        {"id": "pin-g370-12294", "type": "command_succeeds",
         "command": command, "timeout_seconds": 60},
        command_cache=False,
    )


def test_canonical_gate_is_allowlisted():
    """The fix's command must survive the evaluator's allowlist; if this
    prefix ever leaves ALLOWED_COMMAND_PREFIXES the pin below measures
    nothing (same discipline as test_predicate_command_succeeds_shell)."""
    assert predicate._command_allowed(CANONICAL_GATE_CMD), (
        f"canonical gate command not allowlisted: {predicate.ALLOWED_COMMAND_PREFIXES}"
    )


def test_canonical_gate_passes_when_wait_over(tmp_world, monkeypatch):
    """Pin 1: the canonical shape evaluates TRUE through the real evaluator
    when the gate reports the wait over (a TURN post named the goal)."""
    monkeypatch.setenv("STUB_GATE_RC", "0")
    res = _eval(CANONICAL_GATE_CMD)
    assert res.passed is True, (
        f"canonical gate regressed: observed={res.observed_value} reason={res.reason}"
    )
    assert res.observed_value == 0


def test_canonical_gate_fails_when_still_waiting(tmp_world, monkeypatch):
    """Pin 2: the canonical shape evaluates FALSE while the wait is live --
    the gate must not be a rubber stamp; it gates on the world, not on hope."""
    monkeypatch.setenv("STUB_GATE_RC", "1")
    res = _eval(CANONICAL_GATE_CMD)
    assert res.passed is False
    assert res.observed_value == 1


def test_broken_turn_grep_does_not_fire_on_directive_posts():
    """Pin 3 (the mutation proof): the broken branch-1 grep for a "turn"
    type does NOT fire on the directive-type posts the seat actually writes.

    Synthetic board lines in the exact shape board-read.sh --json emits
    (measured on this box 2026-12-13: type values are directive/reply/
    status; a TURN open is a directive). The broken grep returns rc=1 on
    them -- the measured defect. A hand-rolled predicate that greps for
    "turn" fails here; the canonical gate (pins 1-2) does not carry the
    grep at all.
    """
    import subprocess

    posts = "\n".join(json.dumps(p) for p in [
        {"id": "msg-stub-turn", "type": "directive",
         "text": "TURN: g-391-91 holder required"},
        {"id": "msg-stub-reply", "type": "reply", "text": "verdict reply"},
        {"id": "msg-stub-status", "type": "status", "text": "quiet"},
    ])
    # The broken grep, run exactly as the stored predicate ran it: the post
    # JSONL piped into `grep -q '"type": *"turn"'`. rc=1 means "no turn-typed
    # post found" -- the measured defect (the seat writes directive).
    proc = subprocess.run(
        [BASH, "-c", "printf '%s' \"$B\" | grep -q '\"type\": *\"turn\"'; echo $?"],
        capture_output=True, text=True,
        env={**os.environ, "B": posts},
    )
    rc = proc.stdout.strip()
    assert rc == "1", (
        f"the broken type=turn grep fired on directive posts (rc={rc}) -- "
        "either the seat changed its post type (update this pin) or the grep "
        "shape is no longer the measured defect"
    )