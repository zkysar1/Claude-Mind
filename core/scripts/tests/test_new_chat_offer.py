"""What a new chat in this checkout offers stands in .zakcode/settings.json ().

The runtime shows the lines a workspace declares under conversationStarters and knows nothing of
agents: the folder, the words and the command are this framework's. A settings file cannot use
the layout constant or see the start skill change, so these tests hold the three together.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from _paths import AGENTS_PARENT_DIR  # noqa: E402

OFFER = json.loads((ROOT / ".zakcode" / "settings.json").read_text(encoding="utf-8"))[
    "conversationStarters"]


def test_one_line_is_offered_for_every_agent_of_this_layout():
    (line,) = OFFER["starters"]
    assert line["each"] == f"{AGENTS_PARENT_DIR}/*/self.md"
    assert "{name}" in line["label"] and "{name}" in line["prompt"]


def test_the_line_is_a_start_command_that_the_start_skill_takes():
    (line,) = OFFER["starters"]
    command, name, *rest = line["prompt"].split(" ", 2)
    skill = (ROOT / ".claude" / "skills" / command.lstrip("/") / "SKILL.md").read_text(encoding="utf-8")
    assert name == "{name}" and rest == ["--mode assistant"]
    assert re.search(rf"^{command} <agent-name> --mode assistant\b", skill, re.M)
