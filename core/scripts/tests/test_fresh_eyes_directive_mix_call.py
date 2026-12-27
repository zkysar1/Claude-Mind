"""Fresh-eyes 2.2b measures the directive mix through directive-mix-check.sh.

The counting rules (one-offs by completed_at, recurring by lastAchievedAt, the
full store and never the compact) live in directive_mix_check.py and its tests.
This pins that the skill calls that script instead of restating the rules for a
hand count, and that the script it names is the read-only one the precheck runs.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md"


def _block_22b():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("# 2.2b STANDING USER DIRECTIVE")
    return text[start:text.index("# 2.3 ", start)]


def test_22b_calls_the_mix_script():
    block = _block_22b()
    # The read runs as a block of fresh-eyes-briefing-reads.sh --from 2.2 (2.2's call).
    assert "# block: bash core/scripts/directive-mix-check.sh" in block
    assert "count one-off closes by `completed_at`, NOT" in block


def test_22b_no_longer_hand_reads_the_store():
    block = _block_22b()
    assert "aspirations-read.sh --source world --active" not in block


def test_the_named_script_exists_and_is_read_only():
    py = (ROOT / "core" / "scripts" / "directive_mix_check.py").read_text(encoding="utf-8")
    assert (ROOT / "core" / "scripts" / "directive-mix-check.sh").is_file()
    assert "this lane is read-only" in py
