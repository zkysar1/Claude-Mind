"""aspirations-state-update Step 1 hands a recurring goal's close to complete-by.

Step 1 used to tell the model to compute the elapsed hours, hand-write lastAchievedAt
with `$(date ...)` and then derive and write currentStreak and longestStreak itself.
aspirations-verify forbids exactly those writes (guard-1604): the daemon's complete-by
reads lastAchievedAt as its input, so a hand-write before it collapses the elapsed time
to about zero and the streak never breaks. These tests keep the two skills agreeing and
pin the daemon's derivation the skill now points at.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[3]
STATE = (ROOT / ".claude/skills/aspirations-state-update/SKILL.md").read_text(encoding="utf-8")
VERIFY = (ROOT / ".claude/skills/aspirations-verify/SKILL.md").read_text(encoding="utf-8")
WRITE = (ROOT / "mind_api/src/endpoints/aspirations_write.py").read_text(encoding="utf-8")


def _step1(text):
    start = text.index("1. UPDATE goal status via Bash")
    return text[start:text.index("1.1. CLEAR iteration-checkpoint", start)]


def test_step1_no_longer_hand_writes_recurring_fields():
    step = _step1(STATE)
    assert "lastAchievedAt \"$(date" not in step
    assert "new_streak" not in step
    assert not re.search(r"update-goal\.sh[^\n]*\b(lastAchievedAt|currentStreak|longestStreak)\b", step)


def test_step1_names_the_one_writer_and_the_guard():
    step = _step1(STATE)
    assert "aspirations-complete-by.sh <goal-id> $MIND_AGENT --source {source}" in step
    assert "guard-1604" in step
    assert "never run it twice" in step


def test_verify_still_forbids_the_same_hand_writes():
    assert "DO NOT WRITE ANY OF THESE FIELDS BY HAND (guard-1604)" in VERIFY


def test_complete_by_derives_the_streak_from_elapsed_before_the_stamp():
    # The skill's pointer is only safe while the daemon reads the old stamp first.
    elapsed = WRITE.index('la_str = goal.get("lastAchievedAt")')
    stamp = WRITE.index('goal["lastAchievedAt"] = now', elapsed)
    streak = WRITE.index("elapsed > streak_mult * interval", stamp)
    assert elapsed < stamp < streak
    assert 'goal["achievedCount"] = goal.get("achievedCount", 0) + 1' in WRITE[stamp:streak]
