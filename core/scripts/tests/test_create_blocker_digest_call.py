"""The CREATE_BLOCKER digest sends the model to create-blocker.sh, not a hand-run copy.

The digest (core/config/create-blocker-protocol-digest.md) is what
load-create-blocker-protocol.sh hands the model at Phase 4.1e, 4.0 and 0.5b.
It used to walk the model through every store write by hand -- the
known_blockers read and dedup, the Unblock goal JSON, the blocker entry, the
wm-set -- while create-blocker.py already did all of it. These tests pin the
repoint: the digest calls the script, every flag it names exists in the
script's parser, every exit code it branches on is one the script uses, and the
hand-run writes are gone.
"""
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
DIGEST = REPO / "core" / "config" / "create-blocker-protocol-digest.md"
SCRIPT = SCRIPTS / "create-blocker.py"


def _protocol():
    text = DIGEST.read_text(encoding="utf-8")
    return text[text.index("## Protocol"):]


def test_digest_calls_the_script():
    assert "bash core/scripts/create-blocker.sh" in _protocol()


def test_every_flag_the_digest_names_exists_in_the_parser():
    parser_flags = set(re.findall(r'add_argument\("(--[a-z-]+)"', SCRIPT.read_text(encoding="utf-8")))
    named = set(re.findall(r"(--[a-z][a-z-]+)", _protocol()))
    # --category/--depth belong to retrieve.sh; --evidence is the capability gate's own
    # flag name, quoted in the "Prefer --evidence over" guidance (verify-learning 5720).
    named -= {"--category", "--depth", "--evidence"} - parser_flags
    assert named <= parser_flags, sorted(named - parser_flags)


def test_branched_exit_codes_are_the_scripts():
    src = SCRIPT.read_text(encoding="utf-8")
    for code in ("1", "2", "3", "4"):
        assert ("sys.exit(%s)" % code) in src
    proto = _protocol()
    for label in ("1 → STRUCTURAL GATE", "2 → CAPABILITY GATE", "3 → input error"):
        assert label in proto


def test_hand_run_writes_are_gone_and_the_pinned_guidance_stays():
    proto = _protocol()
    assert "wm-set.sh known_blockers" not in proto
    assert "wm-read.sh known_blockers" not in proto
    assert "aspirations-add-goal.sh --source {source} <aspiration_id>" not in proto
    assert "Prefer --evidence over" in proto
    for step in ("2.1.", "2.5.", "2.55."):
        assert step in proto  # rules cite these step numbers
