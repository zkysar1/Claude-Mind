"""test_stall_goal_filer_outcome_template.py - regression test for .

Pins the verification-outcome TEMPLATE that stall-goal-filer.py emits with
every auto-filed stall goal. The old template (pre-g-115-15149) carried three
outcomes that were already true the instant the goal was filed:

  1. "Root cause skill identified and fix committed (text-ending → tool call)"
     — names no place the identification must be recorded and no diff to quote,
     so a closing note satisfies it with prose (g-115-15021 closed completed
     on it with the stall root cause unnamed; REJECT verdict 2026-11-17).
  2. "skill-branch-terminator-audit.sh reports FAIL=0 after fix"
     — the audit already read FAIL=0 on the PRE-stall tree f9e7a74d2a and on
     origin/main, so it showed no fix.
  3. "loop-stall-warnings.jsonl entry marked goal_filed=true"
     — the filer sets w["goal_filed"] = True itself right after file_goal
     returns (its own bookkeeping, not a result).

An auto-filed goal's outcomes are its filer's template, not an assessment of
the event; an outcome that already holds before any work verifies nothing
(guard-7935). This test asserts the EMITTED outcome list against the new
template: no outcome holds at filing, outcome 1 names a skill file and a step
with a quoted source record, outcome 2 demands the audit's pre-change FAIL
count beside the post-change count.

The three old strings are kept below as OLD_* constants: the mutation run
restores them (build_goal patched to emit the old list) and this file must go
RED, with the failing assertion quoted (g-375-05 / guard-3111 faithful-mutation
discipline: reproduce pre-fix behavior, read the per-assertion result).

Run: py -3 -m pytest core/scripts/tests/test_stall_goal_filer_outcome_template.py -v
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load_filer_module():
    """Load stall-goal-filer.py by spec because the filename has hyphens."""
    spec = importlib.util.spec_from_file_location(
        "stall_goal_filer",
        CORE_SCRIPTS / "stall-goal-filer.py",
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load stall-goal-filer.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The pre-fix template, quoted verbatim from the pre- filer. The
# mutation run restores exactly these strings; the test must go red on them.
OLD_OUTCOME_1 = (
    "Root cause skill identified and fix committed (text-ending → tool call)"
)
OLD_OUTCOME_2 = "skill-branch-terminator-audit.sh reports FAIL=0 after fix"
OLD_OUTCOME_3 = "loop-stall-warnings.jsonl entry marked goal_filed=true"
OLD_TEMPLATE = [OLD_OUTCOME_1, OLD_OUTCOME_2, OLD_OUTCOME_3]


def _warning() -> dict:
    return {
        "detected_at": "2026-12-18T23:00:00",
        "consecutive_blocks": 5,
        "threshold": 3,
        "window_sec": 600,
        "first_block_ts": "2026-12-18T22:55:00",
        "last_block_ts": "2026-12-18T23:00:00",
        "sid": "deadbeefcafe1234567890abcdef1234567890ab",
    }


def _build(mod):
    goal = mod.build_goal("alpha", _warning(), None, datetime(2026, 12, 18, 23, 0, 0))
    return goal["verification"]["outcomes"]


def test_no_outcome_holds_at_filing() -> None:
    """No emitted outcome may be the filer's own bookkeeping.

    The old outcome 3 ('loop-stall-warnings.jsonl entry marked goal_filed=true')
    held at the instant of filing because the filer sets that flag itself right
    after file_goal returns (its own bookkeeping, not a result). A template
    outcome that holds before any work verifies nothing (guard-7935).
    """
    mod = _load_filer_module()
    outcomes = _build(mod)
    offenders = [o for o in outcomes if "goal_filed" in o]
    assert offenders == [], (
        f"emitted outcomes must not contain goal_filed (filer's own bookkeeping); "
        f"found: {offenders}"
    )


def test_first_outcome_names_skill_file_and_step_with_quoted_record() -> None:
    """Outcome 1 must fail until the closing note NAMES the evidence.

    It must name the skill file and the step that ended a turn with text, and
    require that to be quoted from the stall warning (sid + first_block_ts) or
    the stop-hook record — or shown unrecoverable with the probe. The old
    outcome named no place the identification must be recorded, so prose
    satisfied it (g-115-15021 closed completed on it with the root cause
    unnamed).
    """
    mod = _load_filer_module()
    outcomes = _build(mod)
    assert len(outcomes) >= 1, "at least one outcome must be emitted"
    first = outcomes[0]
    lowered = first.lower()
    assert "skill file" in lowered, (
        f"first outcome must name the skill file the identification rests on; got: {first!r}"
    )
    assert "step" in lowered, (
        f"first outcome must name the step that ended the turn with text; got: {first!r}"
    )
    # The warning's own identifiers must be reachable from the emitted text,
    # so the quoted-record requirement is checkable against the filed goal.
    assert "sid" in lowered or "first_block_ts" in lowered, (
        f"first outcome must cite the stall warning's record (sid / first_block_ts); got: {first!r}"
    )
    assert "unrecoverable" in lowered, (
        f"first outcome must carry the unrecoverable-record fallback with its probe; got: {first!r}"
    )


def test_audit_outcome_demands_pre_change_count() -> None:
    """Outcome 2 must demand the audit's PRE-change FAIL count beside the post.

    The old outcome read 'FAIL=0 after fix' — but the audit already read
    FAIL=0 on the pre-stall tree and on origin/main, so it could not fail and
    showed no fix. The new outcome quotes the pre-change count beside the
    post-change count, and FAIL=0 on both sides is reported as no evidence.
    """
    mod = _load_filer_module()
    outcomes = _build(mod)
    audit = [o for o in outcomes if "terminator-audit" in o]
    assert audit, (
        f"an outcome must cite skill-branch-terminator-audit.sh; outcomes: {outcomes}"
    )
    lowered = audit[0].lower()
    assert "pre-change" in lowered, (
        f"audit outcome must demand the pre-change FAIL count; got: {audit[0]!r}"
    )
    assert "no evidence" in lowered, (
        f"audit outcome must report FAIL=0 on both sides as no evidence; got: {audit[0]!r}"
    )


def test_old_strings_are_quoted_verbatim_in_this_file() -> None:
    """The OLD_* constants ARE the pre-fix template, quoted verbatim.

    The mutation proof for this file runs OUTSIDE it: a baseline copy of
    stall-goal-filer.py with the old strings restored, this test pointed at
    that copy, must go red per-assertion (g-115-15149 verification outcome 3,
    guard-3111 faithful-mutation discipline). This test keeps the red run
    honest by pinning the old strings themselves: if someone edits them, the
    mutation copy no longer reproduces the pre-fix template.
    """
    assert OLD_TEMPLATE == [
        "Root cause skill identified and fix committed (text-ending → tool call)",
        "skill-branch-terminator-audit.sh reports FAIL=0 after fix",
        "loop-stall-warnings.jsonl entry marked goal_filed=true",
    ], "OLD_* constants drifted from the verbatim pre-fix template"