"""test_asap_on_demand.py — LLM-reduction item 420.

aspirations/SKILL.md used to carry the whole Autonomous Solution Attempt
Protocol (ASAP) on every loop iteration, though it runs only before an owner
question is filed (`pending-questions-add.sh`). The protocol moved word for
word to core/config/orchestrator-branches/asap.md; the skill keeps its ASAP
heading and one pointer that says when to read the file (before filing any
owner question, from any skill) and keeps the four verbs inline (search, check
the standing-grant table first, attempt, file only on failure).

These tests pin that split: the skill points at the file under its ASAP
heading and keeps the trigger inline; the file holds the protocol (the four
stores, the grant-table read, the 720 h board read, the materialize step, the
attempt/file steps, the guard-1066 line and the rationale pointer); the skill
no longer holds the protocol; the file fits its hot-path set's new-file cap.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "aspirations" / "SKILL.md"
BRANCH_REL = "core/config/orchestrator-branches/asap.md"
BRANCH = REPO / BRANCH_REL

# Literals that moved word for word from the skill to the branch file.
MOVED = (
    "bash core/scripts/world-cat.sh conventions/capability-routing.md",
    "bash core/scripts/board-read.sh --channel decisions --since 720h",
    "`--tag` owner-directive, user-directive, owner-go",
    "materialize it into",
    "2. If found: ATTEMPT it. If succeeds: skip pq-XXX",
    "`autonomous_search_done: true` in `--context`",
    "Sibling gate at report time: `guard-1066`",
)


def _asap_section(body):
    start = body.index("## Autonomous Solution Attempt Protocol (ASAP)")
    end = body.index("\n## ", start + 1)
    return body[start:end]


def test_skill_points_at_branch_file_under_its_asap_heading():
    section = _asap_section(SKILL.read_text(encoding="utf-8"))
    flat = " ".join(section.split())
    assert BRANCH_REL in flat
    # When to read it, for every caller, without opening the file.
    assert "Before filing ANY owner question (`pending-questions-add.sh`, from any skill)" in flat
    # The four verbs stay inline, so an unread file still leaves the order.
    for verb in ("search", "check the standing-grant table", "FIRST", "attempt",
                 "file only when the attempt fails"):
        assert verb in flat, verb


def test_branch_file_holds_the_protocol():
    text = BRANCH.read_text(encoding="utf-8")
    assert "Before filing ANY owner question (`pending-questions-add.sh`):" in text
    for literal in MOVED + (
        "1. Search knowledge tree, reasoning bank, guardrails, experience archive",
        "**Check the standing-grant table FIRST**",
        "core/config/rationale/aspirations-orchestrator-phase-notes.md § Autonomous Solution Attempt Protocol",
    ):
        assert literal in text, literal
    assert ".claude/skills/aspirations/SKILL.md" in text  # names its caller
    assert "from any skill" in text


def test_skill_no_longer_carries_the_protocol():
    body = SKILL.read_text(encoding="utf-8")
    for literal in MOVED:
        assert literal not in body, literal


def test_branch_file_fits_its_new_file_cap():
    assert len(BRANCH.read_bytes()) <= 8192
