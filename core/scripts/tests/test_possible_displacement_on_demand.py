"""test_possible_displacement_on_demand.py — LLM-reduction item 417.

aspirations/SKILL.md Phase -0.5c.1 used to carry the whole reading of the
stranded-claim sweep's `possible-displacement` verdict (g-306-142) on every
loop iteration. The reading moved word for word to
core/config/orchestrator-branches/possible-displacement.md; the skill keeps
one pointer that names the verdict, says it is a prompt to check and never a
conclusion, and says not to act on it before reading the file.

These tests pin that split: the skill points at the file on the verdict line
and keeps the safety property inline; the file holds the protocol (the board
read, abort-without-release, the ordinary-peer branch, the design note and the
rationale pointer); the skill no longer holds the protocol; the file fits its
hot-path set's new-file cap.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "aspirations" / "SKILL.md"
BRANCH_REL = "core/config/orchestrator-branches/possible-displacement.md"
BRANCH = REPO / BRANCH_REL


def _phase_c1(body):
    start = body.index("# Phase -0.5c.1: Stranded-Claim Sweep")
    end = body.index("# Phase -0.5c.2:", start)
    return body[start:end]


def test_skill_points_at_branch_file_on_the_verdict():
    section = _phase_c1(SKILL.read_text(encoding="utf-8"))
    pointer = section[section.index("# `possible-displacement` (g-306-142)"):]
    flat = " ".join(line.lstrip("# ").strip() for line in pointer.splitlines())
    assert "possible-displacement" in flat
    assert "a prompt to check, never a conclusion" in flat
    assert "Do not abort, release or skip that goal on the verdict" in flat
    assert BRANCH_REL in flat
    # The pointer comes after the sweep call it reads the output of.
    assert section.index("stranded-claim-sweep.sh --apply") < section.index(BRANCH_REL)


def test_branch_file_holds_the_reading_protocol():
    text = BRANCH.read_text(encoding="utf-8")
    for literal in (
        'verdict == "possible-displacement"',
        "board-read.sh --channel coordination --since 24h",
        "Do NOT release the claim",
        "Ordinary peer-claim case. Continue the iteration unchanged.",
        "NEVER wire an automatic abort onto this verdict",
        "g-306-143 owns finding a sound per-session discriminator",
        "# Rationale: core/config/rationale/possible-displacement-verdict.md",
    ):
        assert literal in text, literal
    assert ".claude/skills/aspirations/SKILL.md" in text  # names its caller


def test_skill_no_longer_carries_the_protocol():
    body = SKILL.read_text(encoding="utf-8")
    for literal in (
        "board-read.sh --channel coordination --since 24h",
        "displacement_seen",
        "NEVER wire an automatic abort",
        "You were displaced",
    ):
        assert literal not in body, literal


def test_branch_file_fits_its_new_file_cap():
    assert len(BRANCH.read_bytes()) <= 8192
