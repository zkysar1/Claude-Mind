"""The worker loop must CALL the completed-elsewhere check before it spends a unit's close ().

This pins a CALL SITE, not a function. test_goal_store_resolve.py proves the helper's verdict
on the g-369-369 record and test_iteration_close_completed_elsewhere.py proves the close-side
refusal; both stay green while the worker loop never asks, because the loop is prose a model
executes. g-369-369 (2026-10-16): a Body that had taken the goal over worked it for over 4 h after
the original holder completed it, and nothing in the loop read the goal's own status.

The assertions read the SKILL text on purpose (guard-1943: a test that ran the helper would
have passed throughout the defect). Phase 3.4 is the point where execution is done and the
capture lanes and the closure narrative, the expensive part of a unit, have not started.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
WORKER_LOOP = REPO / ".claude" / "skills" / "worker-loop" / "SKILL.md"
HELPER = REPO / "core" / "scripts" / "goal-store-resolve.py"
CONVENTION = REPO / "core" / "config" / "conventions" / "aspirations.md"

# `py -3`, like every other Bash line in this file: a bare `python3` is the Microsoft Store stub on
# Windows (exit 49), which Phase 3.4 reads as "continue", so the check would be a silent no-op there
# (python-invocation.md).
_CALL = re.compile(
    r'^\s*Bash:\s*py\s+-3\s+core/scripts/goal-store-resolve\.py\s+--goal\s+<goal-id>\s+'
    r'--source\s+<source>\s+--sid\s+"\$MIND_SID"\s+--completed-elsewhere\s*$', re.M)


def _loop_block() -> str:
    body = WORKER_LOOP.read_text(encoding="utf-8")
    at = body.find("## The loop")
    assert at != -1, "could not locate the '## The loop' block"
    return body[at:]


def test_the_loop_asks_whether_the_goal_is_still_its_own():
    assert _CALL.search(_loop_block()), (
        "worker-loop/SKILL.md has no `Bash: py -3 core/scripts/goal-store-resolve.py --goal "
        '<goal-id> --source <source> --sid "$MIND_SID" --completed-elsewhere` inside the loop block. '
        "A Body that took a goal over then has nothing that tells it the original holder finished it.")


def test_the_check_sits_between_execution_and_the_capture_lanes():
    """After the work is done and before the first capture lane: a check placed later spends the
    lanes and the closure narrative on a goal that is already closed, and one placed earlier runs
    before there is anything to protect."""
    block = _loop_block()
    call = _CALL.search(block)
    assert call, "no completed-elsewhere call (see the previous test)"
    execute = block.find("# Phase 3 — EXECUTE")
    capture = block.find("# Phase 3.5 — SPARK CAPTURE")
    assert execute != -1 and capture != -1, "re-pin: the Phase 3 / Phase 3.5 headers moved"
    assert execute < call.start() < capture, (
        "the completed-elsewhere call must sit after `Phase 3 — EXECUTE` and before `Phase 3.5 — "
        "SPARK CAPTURE`")


def test_the_stop_branch_skips_the_close_and_writes_nothing_on_the_record():
    block = _loop_block()
    call = _CALL.search(block)
    assert call
    after = block[call.end():call.end() + 1200]
    stop = after[:after.find("\n\n")] if "\n\n" in after else after
    for needle in ("rc 0", "STOP", "Skip 3.5-4a", "outcome_note", "unit claim", "Phase 1"):
        assert needle in stop, (
            f"the stop branch under the call lost {needle!r}; it must say what a Body does on rc 0: "
            f"stop, skip the capture lanes and the close, write nothing on that record, release a unit "
            f"claim, and select the next goal. Got:\n{stop}")


def test_no_worker_local_reimplementation_of_the_status_read():
    """No-transcription contract (guard-2676 / ): the check is a scoped CALL into the
    shared helper. A Bash line here that reads completed_by_sid itself is a second copy of the
    comparison, and it drifts the next time the stamp changes."""
    for line in WORKER_LOOP.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("Bash:"):
            assert "completed_by_sid" not in line, line


def test_every_flag_the_skill_passes_is_one_the_helper_parses():
    """Two ends agreeing on a name: a rename in the helper must fail here, not at 3 a.m. as a
    flag the helper silently ignores (it falls through to its store-resolve mode and exits 0)."""
    call = _CALL.search(_loop_block())
    assert call
    src = HELPER.read_text(encoding="utf-8")
    for flag in re.findall(r"--[a-z][a-z-]*", call.group(0)):
        assert f'"{flag}"' in src, f"goal-store-resolve.py no longer parses {flag}, which worker-loop passes"


def test_the_rationale_pointer_resolves():
    block = _loop_block()
    call = _CALL.search(block)
    assert call
    pointer = re.search(r'Rationale \(WHY\): (core/\S+) § "([^"]+)"', block[call.end():call.end() + 1200])
    assert pointer, "Phase 3.4 lost its `Rationale (WHY): <path> § \"<heading>\"` pointer"
    path, heading = pointer.groups()
    assert (REPO / path).is_file(), f"{path} does not exist"
    assert path == "core/config/conventions/aspirations.md"
    assert heading in CONVENTION.read_text(encoding="utf-8"), f"{heading!r} is not in {path}"
