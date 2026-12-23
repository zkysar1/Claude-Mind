"""aspirations-select Phase 2.95's anchor is one command, not hand-built JSON.

research LLM-reduction item 71 moved two things the model used to do at
every selection into `loop-state-save.sh init --goal-id`:

  1. the cross-agent source translation (g-115-978 Option 3): the selector
     stamps source='cross-agent:<sib>', the checkpoint's `source` stays strict
     world/agent, so the command writes source='agent' +
     cross_agent_owner='<sib>' (Phase 4 reads the owner back to env-prefix
     the sibling's writes);
  2. the JSON assembly: --aspiration-id, --score and --skill fill the richer
     anchor fields the claim chokepoint cannot know.

These tests pin both, plus the two ways a template-filled flag can go wrong:
a missing score ("None") must not cost the anchor, and a malformed owner must
be refused, not written into a field that drives subprocess env injection.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
ROOT = CORE_SCRIPTS.parent.parent
SAVE = CORE_SCRIPTS / "loop-state-save.py"
SELECT = ROOT / ".claude" / "skills" / "aspirations-select" / "SKILL.md"


def _init(tmp_path, *flags):
    cp = tmp_path / "iteration-checkpoint.json"
    env = dict(os.environ, MIND_CHECKPOINT_PATH=str(cp), MIND_AGENT="alpha")
    env.pop("MIND_SID", None)
    res = subprocess.run(
        [sys.executable, str(SAVE), "init", *flags],
        capture_output=True, text=True, env=env, timeout=60,
    )
    data = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else None
    return res, data


def test_cross_agent_source_is_split_into_agent_plus_owner(tmp_path):
    res, data = _init(tmp_path, "--goal-id", "g-115-12", "--aspiration-id", "asp-115",
                      "--source", "cross-agent:bravo", "--score", "4.5", "--skill", "tree")
    assert res.returncode == 0, res.stderr
    assert data["source"] == "agent"
    assert data["cross_agent_owner"] == "bravo"
    assert data["selector_score"] == 4.5
    assert data["skill"] == "tree"
    assert data["aspiration_id"] == "asp-115"
    assert "source=agent cross_agent_owner=bravo" in res.stdout


def test_world_source_writes_no_owner(tmp_path):
    res, data = _init(tmp_path, "--goal-id", "g-115-12", "--source", "world",
                      "--score", "1", "--skill", "")
    assert res.returncode == 0, res.stderr
    assert data["source"] == "world"
    assert "cross_agent_owner" not in data
    assert "skill" not in data  # empty skill is omitted, not written as ""


def test_missing_score_keeps_the_anchor(tmp_path):
    for raw in ("None", "", "null"):
        res, data = _init(tmp_path, "--goal-id", "g-115-12", "--score", raw)
        assert res.returncode == 0, (raw, res.stderr)
        assert "selector_score" not in data


def test_malformed_owner_is_refused_and_nothing_written(tmp_path):
    res, data = _init(tmp_path, "--goal-id", "g-115-12", "--source", "cross-agent:Bad")
    assert res.returncode == 1
    assert "REFUSED" in res.stderr and "cross_agent_owner" in res.stderr
    assert data is None


def test_unknown_plain_source_is_refused(tmp_path):
    res, data = _init(tmp_path, "--goal-id", "g-115-12", "--source", "elsewhere")
    assert res.returncode == 1
    assert "REFUSED" in res.stderr
    assert data is None


def test_select_phase_2_95_uses_the_command_not_a_printf():
    text = SELECT.read_text(encoding="utf-8")
    body = text[text.index("## Phase 2.95"):text.index("## Chaining")]
    assert "loop-state-save.sh init --goal-id" in body
    assert '--source "{goal.source}"' in body
    assert "printf" not in body
