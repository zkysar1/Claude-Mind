"""/replay Step 1: the experience candidates come ranked from the read, not by hand.

Step 1 used to read every goal_execution and hypothesis_formation record
(2.2-4.2 MB of goal_execution rows per agent) and ask the model to pick the
ones with a high retrieval_count from whatever preview it saw, which was the
OLDEST records, not the most retrieved. The endpoint already filters by type
and then ranks by retrieval_stats.retrieval_count (g-115-5730), so each read
now carries --most-retrieved. These tests pin the skill's call; the endpoint
side (type + most_retrieved ranks within the type, an unreadable store is an
error and not []) is pinned in mind_api/tests/test_experience_read_flag_composition.py.
"""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[2] / ".claude" / "skills" / "replay" / "SKILL.md"


def _step1():
    text = SKILL.read_text(encoding="utf-8")
    return text[text.index("## Step 1: Select Replay Candidates"):text.index("## Step 1.5")]


def _experience_reads(step):
    return re.findall(r"Bash: (experience-read\.sh[^\n]*)", step)


def test_both_type_reads_are_ranked_by_retrieval_count():
    reads = _experience_reads(_step1())
    assert reads == [
        "experience-read.sh --type goal_execution --most-retrieved 10 --summary",
        "experience-read.sh --type hypothesis_formation --most-retrieved 10 --summary",
    ], reads


def test_a_picked_record_is_read_whole_by_id():
    # Ten whole goal_execution records are 37,000 to 67,500 characters on the
    # five running agents, past the 30,000 a Bash output shows. A --summary
    # entry starts with the record's id, which is what the later steps take.
    assert "`experience-read.sh --id <id>`" in _step1()


def test_model_keeps_the_choice_and_a_failed_read_is_not_empty():
    step = _step1()
    assert "Judge which to replay beside the pipeline picks" in step
    # The old existence test is gone: the read prints nothing for an absent
    # store, and a non-zero exit is the unreadable case, never "none".
    assert "experience.jsonl exists" not in step
    assert 'non-zero\n   exit = store unreadable, never "no candidates"' in step
