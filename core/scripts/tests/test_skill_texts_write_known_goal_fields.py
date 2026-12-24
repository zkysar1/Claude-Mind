"""test_skill_texts_write_known_goal_fields.py -- every goal field a skill has the Mind write is one the store takes.

aspirations-update-goal.sh refuses a name outside _goal_fields.GOAL_KNOWN_FIELDS (g-115-6573). The list was derived from the
fields live goals carried, so a field only a rare step writes could be missing, and the step then ends in unknown_goal_field:
review_requested and review_completed did (g-115-6721), and execution_mode, which aspirations-select writes in its first full
selection of a Mind whose capability is still low.
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))
from _goal_fields import GOAL_KNOWN_FIELDS  # noqa: E402

pytestmark = [pytest.mark.tree_scanner]

# the command, an optional --source, the goal (a placeholder, a variable, a quoted word or an id), then the field
WRITE = re.compile(r"""aspirations-update-goal\.sh(?:\s+--source\s+(?:\{[^}\n]*\}|\S+))?\s+"""
                   r"""(?:<[^>\n]+>|\{[^}\n]+\}|"[^"\n]*"|\$\{?[\w.]+\}?|g-[\w-]+)\s+([A-Za-z_]\w*)(?=[ \t])""")


def test_every_goal_field_a_skill_writes_is_registered():
    texts = [*(ROOT / ".claude" / "skills").rglob("*.md"), *(ROOT / "core" / "config").glob("*.md")]
    written = {(path.relative_to(ROOT).as_posix(), field) for path in texts for field in WRITE.findall(path.read_text(encoding="utf-8"))}
    assert (".claude/skills/aspirations-select/SKILL.md", "execution_mode") in written and len(written) > 20, "the scan reads them"
    assert [row for row in sorted(written) if row[1] not in GOAL_KNOWN_FIELDS] == []
