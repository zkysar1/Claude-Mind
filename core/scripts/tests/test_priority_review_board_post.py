"""priority-review posts its decision as plain text: board-post.sh refuses a JSON body.

board-post.sh reads the message TEXT on stdin and refuses (rc 1) a body that is a JSON
object with text/subject/body/message keys unless --allow-json-body is passed. The
skill's Phase 5 step 2 piped such an object, so the post never landed.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude/skills/priority-review/SKILL.md"


def _board_post_lines():
    return [ln for ln in SKILL.read_text(encoding="utf-8").splitlines()
            if "board-post.sh" in ln and ln.strip().startswith("Bash:")]


def test_every_board_post_call_pipes_text_not_a_json_object():
    lines = _board_post_lines()
    assert lines, "priority-review no longer posts to the board"
    for ln in lines:
        assert not re.search(r"echo\s+'\{", ln), ln
        assert "--allow-json-body" not in ln, ln
        assert "--channel decisions" in ln and "--tags priority-review" in ln, ln
