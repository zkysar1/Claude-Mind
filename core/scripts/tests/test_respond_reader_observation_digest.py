"""respond Step 4b's reader-mode observation note loads only in reader mode.

The note's body (what to notice, the one-line form, at most one per turn, no writes)
moved word for word from respond's Step 4b into core/config/, beside respond's other
on-demand digests. The skill keeps the heading, the rationale pointer and a gate on
Step 1's Mode, with no State condition, so an observer session (RUNNING plus reader)
reads the note as an IDLE reader session does. These tests read the checked-in text only.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "respond" / "SKILL.md"
DIGEST = REPO / "core" / "config" / "respond-reader-observation-digest.md"
POINTER = "`core/config/respond-reader-observation-digest.md`"

MOVED = (
    "MODE = Step 1's Mode",
    'IF MODE != "reader": SKIP this section (other modes handle the',
    "observation via Step 6/6.5/7.5e directly).",
    "Two retrieved nodes contradict each other on the same fact",
    "Tier-2 (codebase) result contradicts Tier-1 (tree) on a specific value",
    "A node's `confidence` field is stale-looking",
    '"(reader-mode observation: <node_key> / <what\'s odd>. To capture this,',
    "switch to assistant via `/start <agent> --mode assistant` then run",
    "Surface AT MOST ONE observation per turn",
    "Pick the highest-impact one.",
    "IF no observation noticed: omit the note",
    "This is conversational only; no scripts called, no files written. Reader",
    "mode's no-write contract is preserved.",
)


def _read(p):
    return p.read_text(encoding="utf-8")


def _note(text):
    return text[text.index("### Reader-Mode Observation Surfacing (E5)"):
                text.index("### Priority Review Surfacing")]


def test_digest_names_its_caller_and_holds_the_moved_note():
    digest = _read(DIGEST)
    assert "`.claude/skills/respond/SKILL.md` Step 4b" in digest
    for lit in MOVED:
        assert lit in digest, lit
    body = digest[digest.index("```\nMODE = Step 1's Mode"):]
    assert body.count("```") == 2


def test_skill_keeps_heading_rationale_and_a_reader_mode_gate():
    note = _note(_read(SKILL))
    assert "Rationale (why in the reply): `core/config/rationale/respond.md`" in note
    flat = " ".join(note.split())
    assert ("Step 1's Mode `reader` (any State, so observer sessions too): Read "
            + POINTER + " and follow it") in flat
    assert "Any other Mode: skip (Steps 6/6.5/7.5e handle it)." in flat
    for word in ("RUNNING", "IDLE", "session-mode-get.sh"):
        assert word not in note, word


def test_moved_text_lives_only_in_the_digest():
    skill = _read(SKILL)
    for lit in MOVED:
        assert lit not in skill, lit


def test_both_states_that_can_be_reader_reach_step_4b():
    """RUNNING (observer sessions) and IDLE both run Step 4b, where the gate sits."""
    skill = _read(SKILL)
    s3a = skill[skill.index("## Step 3a"):skill.index("## Step 3b")]
    s3b = skill[skill.index("## Step 3b"):skill.index("## Step 3c")]
    assert "(Step 4b)" in s3a and "(Step 4b)" in s3b
    assert skill.index("## Step 4b: Surfacing") < skill.index("### Reader-Mode Observation Surfacing (E5)")
    assert skill.index("### Reader-Mode Observation Surfacing (E5)") < skill.index("### Mode Gate")
