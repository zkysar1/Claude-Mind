"""aspirations-precheck's on-demand mode bodies must stay reachable.

LLM-reduction item 70 (research) moved two bodies word for word out of
aspirations-precheck SKILL.md into core/config/precheck-modes/:

- curriculum-dispatch.md: Phase 0.5e's curriculum cadence dispatch (the
  curriculum-cadence.sh call and its /curriculum-gates routing; main had
  already moved the evaluate call's response shapes, the stamp and the
  terminal_stage branch into curriculum-cadence.py, g-115-3607)
- cnc-drain-disposition.md: Phase 0.5g.7's per-row CLOSE / RELEASE / HOLD
  protocol

Item 448 added a third, phase-0-medium-lanes.md: the prose of Phase 0's
Recurring Goal Safety Net and Monitor Stale Check, whose commands stay in the
skill as fallbacks for a medium battery that did not run.

Item 502 added a fourth, always-run-battery-fallback.md: Phase 0-pre.0e's
reading of the always-run battery's blind, finding and wrapper_failed output,
read only when the model ran that battery itself. The call, its --apply
warning and the "all 5 lanes clean" line stay in the skill.

The skill keeps a one-line "Read <path>" pointer where each body was. The
failure this guards is silent: drop a file or reword a pointer and the loop
reaches a fire or a slate row with no body to follow. So each pointer must
name a file that exists, and each file must still carry the strings the
moved body is for, so the move cannot be emptied by a later edit.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"
MODES = ROOT / "core" / "config" / "precheck-modes"

# file -> strings the moved body must still hold
BODIES = {
    "curriculum-dispatch.md": [
        "curriculum-evaluate.sh",
        "/curriculum-gates",
        # main moved the terminal_stage branch into curriculum-cadence.py, so
        # the body now dispatches through the wrapper that runs it.
        "curriculum-cadence.sh",
    ],
    "cnc-drain-disposition.md": [
        "CLOSE",
        "RELEASE",
        "HOLD",
        "completed-not-closed-slate.sh --show",
    ],
    # LLM-reduction item 448: Phase 0's two medium-lane bodies, read only when
    # iteration-open's medium battery did not run this entry.
    "phase-0-medium-lanes.md": [
        "aspirations-recover-recurring",
        "processor-run.sh check-complete",
    ],
    # LLM-reduction item 502: Phase 0-pre.0e's reading of the always-run
    # battery's output, read only when the model ran that call itself.
    "always-run-battery-fallback.md": [
        "NO FINDINGS REACHED",
        "the finding line IS the dispatch",
        "0.5g.7 is the exception",
        "wrapper_failed",
    ],
}


def test_each_pointer_names_an_existing_file() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    for name in BODIES:
        rel = f"core/config/precheck-modes/{name}"
        assert rel in skill, f"precheck SKILL.md no longer points at {rel}"
        assert (MODES / name).is_file(), f"{rel} is pointed at but missing"


def test_each_body_keeps_its_moved_content() -> None:
    for name, needles in BODIES.items():
        text = (MODES / name).read_text(encoding="utf-8")
        missing = [n for n in needles if n not in text]
        assert not missing, f"{name} lost moved content: {missing}"


def test_guard_33_stays_in_the_skill() -> None:
    # The invariant must be readable where the fire is dispatched, not only in
    # the on-demand file the loop may never open.
    assert "NEVER call curriculum-promote.sh directly" in SKILL.read_text(encoding="utf-8")


def test_always_run_clean_line_stays_in_the_skill() -> None:
    # Item 502 kept this line inline: it may be read for iteration-open's own
    # always-run stage too, and dropping it would make Phase 0.5g.7 re-run its
    # slate on clean entries.
    skill = SKILL.read_text(encoding="utf-8")
    phase = skill[skill.index("## Phase 0-pre.0e:"):skill.index("## Phase 0-pre:")]
    assert "precheck-always-run-battery.sh --apply" in phase
    assert "treat 0.5g.7's drain as satisfied-empty this iteration" in phase
