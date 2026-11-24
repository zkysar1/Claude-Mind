"""The worker loop must CALL the still-mine check before it spends a unit's close (, ).

This pins a CALL SITE, not a function. test_goal_store_resolve.py proves the helper's verdict
on the g-369-369 record and test_iteration_close_completed_elsewhere.py proves the close-side
refusal; both stay green while the worker loop never asks, because the loop is prose a model
executes. g-369-369 (2026-10-16): a Body that had taken the goal over worked it for over 4 h after
the original holder completed it, and nothing in the loop read the goal's own status.

The assertions read the SKILL text on purpose (guard-1943: a test that ran the helper would
have passed throughout the defect). Phase 3.4 is the point where execution is done and the
capture lanes and the closure narrative, the expensive part of a unit, have not started.

g-115-12828 widened the call from --completed-elsewhere to --still-mine: the same question plus whether
the record still carries this session's claim (five measured cases of a claim lost mid-unit, on four
goals). The skill keeps the call, the diary refresh at each milestone and one `Read:` step. The stop
branch's steps moved, verbatim, into the convention's "Claim lost mid-unit" section beside the three new
branches, and the pins on that text moved with them.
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
    r'--source\s+<source>\s+--sid\s+"\$MIND_SID"\s+--still-mine\s*$', re.M)


def _loop_block() -> str:
    body = WORKER_LOOP.read_text(encoding="utf-8")
    at = body.find("## The loop")
    assert at != -1, "could not locate the '## The loop' block"
    return body[at:]


def test_the_loop_asks_whether_the_goal_is_still_its_own():
    assert _CALL.search(_loop_block()), (
        "worker-loop/SKILL.md has no `Bash: py -3 core/scripts/goal-store-resolve.py --goal "
        '<goal-id> --source <source> --sid "$MIND_SID" --still-mine` inside the loop block. '
        "A Body that took a goal over then has nothing that tells it the original holder finished it.")


def test_the_check_sits_between_execution_and_the_capture_lanes():
    """After the work is done and before the first capture lane: a check placed later spends the
    lanes and the closure narrative on a goal that is already closed, and one placed earlier runs
    before there is anything to protect."""
    block = _loop_block()
    call = _CALL.search(block)
    assert call, "no still-mine call (see the previous test)"
    execute = block.find("# Phase 3 — EXECUTE")
    capture = block.find("# Phase 3.5 — SPARK CAPTURE")
    assert execute != -1 and capture != -1, "re-pin: the Phase 3 / Phase 3.5 headers moved"
    assert execute < call.start() < capture, (
        "the still-mine call must sit after `Phase 3 — EXECUTE` and before `Phase 3.5 — "
        "SPARK CAPTURE`")


RARE = "core/config/conventions/worker-loop-rare-branches.md"
BRANCH_NAMES = ("stop", "re-assert", "contest", "salvage")


def _section() -> dict:
    """{branch: its block} for the convention's `Claim lost mid-unit` section."""
    conv = (REPO / RARE).read_text(encoding="utf-8")
    at = conv.find("## Claim lost mid-unit")
    assert at != -1, "the convention lost its `Claim lost mid-unit` section"
    end = conv.find("\n## ", at + 1)
    body = conv[at:end if end != -1 else len(conv)]
    # A block opens at a line that starts `# branch=<name> (verdict`; a mention of a branch inside another
    # block's prose is a reference, never a header.
    marks = [(m.start(), m.group(1)) for m in re.finditer(r"^# branch=([a-z-]+) \(verdict", body, re.M)]
    assert [b for _, b in marks] == list(BRANCH_NAMES), f"the section's branch blocks changed: {marks}"
    return {b: body[i:(marks[k + 1][0] if k + 1 < len(marks) else len(body))]
            for k, (i, b) in enumerate(marks)}


def test_rc_0_is_not_yours_any_more_and_reads_the_section_that_says_how():
    """The call site keeps what holds on EVERY branch (never close, release or write on a record this
    session does not hold) and the Read step carrying the rest. The branch steps moved to the convention
    (g-115-12828), so this is the one place a Body that skips the section is still told."""
    block = _loop_block()
    call = _CALL.search(block)
    assert call
    after = block[call.end():call.end() + 1200]
    site = after[:after.find("\n\n")] if "\n\n" in after else after
    for needle in ("rc 0", "NOT YOURS ANY MORE", "never close, release or write",
                   f"Read: {RARE}", 'run its "Claim lost mid-unit" section'):
        assert needle in site, f"the call site lost {needle!r}. Got:\n{site}"


def test_the_stop_branch_skips_the_close_and_writes_nothing_on_the_record():
    """The  branch, now the `stop` block of the convention's section: another session
    COMPLETED the goal, so stop, skip the capture lanes and the close, write nothing on that record,
    release a unit claim and select the next goal."""
    stop = _section()["stop"]
    for needle in ("STOP", "Skip 3.5-4a", "outcome_note", "unit claim", "Phase 1"):
        assert needle in stop, (
            f"the stop branch lost {needle!r}; it must say what a Body does when another session "
            f"completed the goal: stop, skip the capture lanes and the close, write nothing on that "
            f"record, release a unit claim, and select the next goal. Got:\n{stop}")


def test_the_other_branches_carry_the_calls_that_make_them_what_they_are():
    """re-assert takes the claim back with Phase 2's own call and re-asks; contest posts once for the
    stamp's holder; salvage appends a handoff to the goal and posts, and skips the close. A block that
    lost its call is prose a Body cannot run."""
    sec = _section()
    for branch, needles in {
        "re-assert": ("aspirations-claim.sh <goal-id>", "--start", "Phase 3.4 again"),
        "contest": ("board-post.sh", "claim-conflict", "requires_action_by:", "salvage"),
        "salvage": ("goal-field-append.sh", "progress_note", "claim-lost", "skip 3.9-4b", "Phase 1"),
    }.items():
        for needle in needles:
            assert needle in sec[branch], f"branch={branch} lost {needle!r}. Got:\n{sec[branch]}"
    assert "never" in _section_head().lower() and "release" in _section_head()


def _section_head() -> str:
    """The text of the section before its first branch block: the rules that hold on every branch."""
    conv = (REPO / RARE).read_text(encoding="utf-8")
    at = conv.find("## Claim lost mid-unit")
    return conv[at:re.search(r"^# branch=stop \(verdict", conv[at:], re.M).start() + at]


def test_a_long_unit_refreshes_its_liveness_at_each_milestone():
    """ outcome 2: the stranded-claim sweep frees a claim whose goal has no diary entry after
    claimed_at (guard-2715), so the skill names the refresh where a unit pauses. The entry type it names
    must be one the diary accepts, or the refresh is refused at the append."""
    block = _loop_block()
    call = _CALL.search(block)
    assert call
    head = block[block.find("# Phase 3.4 "):call.start()]
    for needle in ("MILESTONE", "execution-diary.sh append", "entry_type observation", "stranded-claim sweep"):
        assert needle in head, f"Phase 3.4 lost {needle!r}. Got:\n{head}"
    diary = (REPO / "core" / "scripts" / "execution-diary.py").read_text(encoding="utf-8")
    assert re.search(r'VALID_ENTRY_TYPES\s*=\s*\{[^}]*"observation"', diary), (
        "execution-diary.py no longer accepts entry_type observation, which Phase 3.4 tells a Body to append")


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
