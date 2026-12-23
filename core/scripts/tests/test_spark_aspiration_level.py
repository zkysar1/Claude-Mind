"""aspirations-spark reads its aspiration-level spark on demand (LLM-reduction item 428).

The aspiration-level spark runs only when aspirations-complete-review finds an
aspiration functionally or fully complete, yet its four questions loaded on every
spark pass. They moved word for word to core/config/spark-aspiration-level.md.
The skill keeps the `run_aspiration_spark()` trigger and the step heading, and
the step is one line naming the file, so recognising the case never depends on
the file. The file sits beside the other on-demand spark digests rather than in
core/config/spark-handlers/, which holds only files the question table (or the
Program-Alignment step) names (test_spark_handlers_table.py). This pins the
pointer both ways, so it cannot rot silently, and pins that the moved text is
in the file and not back in the always-loaded skill.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
CALLER = ROOT / ".claude" / "skills" / "aspirations-complete-review" / "SKILL.md"
BRANCH_REL = "core/config/spark-aspiration-level.md"
BRANCH = ROOT / BRANCH_REL
HEAD = "### Aspiration-Level Spark (when entire aspiration completes)"
POINTER = "`run_aspiration_spark()`: Read `%s` and follow it." % BRANCH_REL
MOVED = ("What did we learn from completing this entire aspiration?",
         "Does this completion unlock a new strategic direction?",
         "Should the system's self-model update?",
         "teach us something about HOW we generate aspirations?",
         "curriculum-contract-check.sh --action allow_meta_edits",
         '"event":"aspiration_meta_learning"',
         "Do NOT duplicate generation here.")


def step(text):
    """The skill's aspiration-level step: its heading up to the next heading."""
    assert text.count(HEAD) == 1, "the aspiration-level step heading is missing or doubled"
    body = text[text.index(HEAD) + len(HEAD):]
    return body[: re.search(r"^#{2,3} ", body, re.M).start()]


def named_files(text):
    return re.findall(r"Read `(core/config/[^`]+\.md)` and follow it\.", step(text))


def test_trigger_and_heading_stay_and_the_step_names_the_file():
    text = SKILL.read_text(encoding="utf-8")
    front = text.split("---", 2)[1]
    assert '- "run_aspiration_spark()"' in front, "the trigger left the front matter"
    assert step(text).strip() == POINTER
    assert named_files(text) == [BRANCH_REL] and BRANCH.is_file()
    caller = CALLER.read_text(encoding="utf-8")
    assert caller.count("run_aspiration_spark(goal.aspiration)") == 2


def test_moved_text_lives_in_the_file_and_not_in_the_skill():
    text, branch = SKILL.read_text(encoding="utf-8"), BRANCH.read_text(encoding="utf-8")
    for token in MOVED:
        assert token in branch, f"the aspiration-level file lost {token}"
        assert token not in text, f"{token} is back in spark's always-loaded text"
    # verification-checklist AY5 items 25 and 27: no second generation site
    assert "/create-aspiration" not in branch
    assert "handled by Phase 7 archival" in branch


def test_pointer_check_can_fail():
    """Positive control: a step naming a missing file, or carrying text, is caught."""
    text = SKILL.read_text(encoding="utf-8")
    broken = text.replace(BRANCH_REL, "core/config/spark-aspiration-levelx.md")
    assert not all((ROOT / p).is_file() for p in named_files(broken))
    grown = text.replace(POINTER, POINTER + "\nAsk these 3 questions:")
    assert step(grown).strip() != POINTER
