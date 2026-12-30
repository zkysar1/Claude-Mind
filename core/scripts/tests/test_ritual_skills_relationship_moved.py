"""LLM-reduction item 573: the three ritual skills' reference sections live in rationale.

felt-sense-checkin, fresh-eyes-program and fresh-eyes-tree each loaded a
"Relationship to Existing Mechanisms" table on every fire that no step acts on;
felt-sense also loaded Phase 5b's note on what the staleness scanner exempts,
which the scanner applies itself. Each moved word for word to a rationale file
(item 462's pattern for fresh-eyes-review), and each skill's Chaining list keeps
a pointer line.
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SKILLS = ROOT / ".claude" / "skills"
RATIONALE = ROOT / "core" / "config" / "rationale"

# skill, rationale file, section heading there, the table's first data row
CASES = (
    ("felt-sense-checkin", "felt-sense-phase2-readings.md",
     "## Relationship to Existing Mechanisms (felt-sense)",
     "| `sq-012` | Single-outcome self-purpose | Post-goal | Only on material change | Yes (Self) |"),
    ("fresh-eyes-program", "fresh-eyes-review-signal-history.md",
     "## fresh-eyes-program: Relationship to Existing Mechanisms",
     "| `sq-012` | Per-agent single-outcome self-purpose check | Post-goal | Only for material changes |"),
    ("fresh-eyes-tree", "fresh-eyes-review-signal-history.md",
     "## fresh-eyes-tree: Relationship to Existing Mechanisms",
     "| `/tree maintain` | Per-node structural ops (decompose, distill, etc.) | Autonomous + manual | No |"),
)


def _section(text: str, heading: str) -> str:
    body = text.split(heading + "\n", 1)[1]
    return body.split("\n## ", 1)[0]


@pytest.mark.parametrize("skill,rationale,heading,first_row", CASES)
def test_table_moved_and_chaining_points_at_it(skill, rationale, heading, first_row):
    text = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
    assert "## Relationship to Existing Mechanisms" not in text
    assert first_row not in text
    chaining = text.split("## Chaining\n", 1)[1].split("\n## ", 1)[0]
    pointer = " ".join(chaining.split())
    assert "`core/config/rationale/%s` § %s." % (rationale, heading[3:]) in pointer
    assert text.index("## Chaining") < text.index("## Return Protocol")
    moved = _section((RATIONALE / rationale).read_text(encoding="utf-8"), heading)
    assert first_row in moved and "item 573" in moved


def test_felt_sense_phase_5b_note_moved_and_the_lanes_stay():
    skill = (SKILLS / "felt-sense-checkin" / "SKILL.md").read_text(encoding="utf-8")
    p5b = skill.split("### Phase 5b", 1)[1].split("## Phase 6", 1)[0]
    assert "excluded from L1 by design" not in skill
    for kept in ("`L1_path`", "`L2_phase`", "`L3_grep`", "For each stale finding:",
                 "intentionally-future-tense", "felt-sense-phase2-readings.md` § Phase 5b"):
        assert kept in p5b, kept
    why = _section((RATIONALE / "felt-sense-phase2-readings.md").read_text(encoding="utf-8"),
                   "## Phase 5b: why --all-skills")
    assert "Note: meta/ and world/ paths are excluded from L1 by design" in why
    assert '("MUST NOT exist", "test ! -f", "Phase X absent")' in why
