"""Small prose corrections from scout 60's "Quick prose fixes" (LLM-reduction item 575)."""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILLS = REPO / ".claude" / "skills"
CONFIG = REPO / "core" / "config"


def _read(path):
    return path.read_text(encoding="utf-8")


def test_digest_orders_the_multiplier_before_the_precision_bonus_like_the_script():
    digest = " ".join(_read(CONFIG / "encoding-protocol-digest.md").split())
    assert "is applied BEFORE precision bonus and threshold compare." in digest
    assert "AFTER precision bonus" not in digest
    assert "applied to the weighted score BEFORE the precision\n" in _read(CONFIG / "memory-pipeline.yaml")
    src = _read(REPO / "core" / "scripts" / "reflect-bookkeeping.py")
    assert src.index("after_multiplier = base_score * multiplier") < src.index(
        "final_score = min(1.0, after_multiplier + precision_bonus)")


def test_replay_names_the_selective_condition_first():
    text = _read(SKILLS / "replay" / "SKILL.md")
    assert "--selective only: Bash: wm-read.sh encoding_queue --json, and replay those instead\n" in text
    assert "(if --selective mode: replay those instead)" not in text


def test_respond_step_7_6_drops_the_other_skills_reset_note():
    text = _read(SKILLS / "respond" / "SKILL.md")
    step = text[text.index("## Step 7.6"):text.index("## Return Protocol")]
    assert "Counter reset on /encode-session" not in step
    assert "Bash: bash core/scripts/assistant-turn-tick.sh" in step
    assert 'Bash: echo "respond phase complete"' in step
    # the reset itself is encode-session's terminal call, unchanged
    assert 'echo "0" | bash core/scripts/wm-set.sh assistant_turn_count' in _read(
        SKILLS / "encode-session" / "SKILL.md")


def test_encode_session_keeps_the_mirror_exception_as_a_pointer():
    text = _read(SKILLS / "encode-session" / "SKILL.md")
    flat = " ".join(text.split())
    assert ("**Not mirrored to `/aspirations-spark`** (nor Phase 1 step 1b, nor the Lane 1.5 NO_CLAIM "
            "BRANCH), despite the header rule.") in flat
    heading = "Why Final.5 and the NO_CLAIM branch are not mirrored into /aspirations-spark"
    assert "`core/config/rationale/encode-session.md` § " + heading + "." in flat
    why = _read(CONFIG / "rationale" / "encode-session.md")
    assert "## " + heading + "\n" in why
    assert "would double-commit every\niteration" in why


def test_fresh_eyes_close_tests_moved_to_rationale():
    text = _read(SKILLS / "fresh-eyes-close" / "SKILL.md")
    assert "## Verification" not in text and "py -3 -m pytest" not in text
    chaining = text[text.index("## Chaining"):text.index("## Return Protocol")]
    assert "`core/config/rationale/fresh-eyes-close-tests.md`" in chaining
    why = _read(CONFIG / "rationale" / "fresh-eyes-close-tests.md")
    for cmd in ("STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_close_review_verdict_producer.py",
                "py -3 -m pytest core/scripts/tests/test_fresh_eyes_close_delivery.py",
                "py -3 -m pytest core/scripts/tests/test_close_review_inputs.py"):
        assert cmd in why, cmd
        assert (REPO / cmd.split()[-1]).is_file(), cmd
