"""research-topic's Entity Extraction writes only where something reads.

The step used to load all of `_tree.yaml` for its `entity_index` and then
"write updated entity_index back to _tree.yaml". No script or endpoint writes
that index (direct edits to `_tree.yaml` are refused), so the write never
landed; reflect-on-outcome retired its copy of the same step (g-115-2047).
What a node's entities can still do is sit in its front matter, where
tree_match's concept index reads them. The step now normalizes with
`reflect-bookkeeping.sh entity-normalize` and edits only that list.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "research-topic" / "SKILL.md"
SCRIPTS = ROOT / "core" / "scripts"


def _step() -> str:
    text = SKILL.read_text(encoding="utf-8")
    return text.split("### Entity Extraction", 1)[1].split("### Return to Caller", 1)[0]


def test_step_has_no_tree_read_or_index_write():
    step = _step()
    assert "world-cat.sh knowledge/tree/_tree.yaml" not in step
    assert "Write updated entity_index" not in step
    assert "mention_count" not in step


def test_step_normalizes_with_the_script_and_edits_front_matter():
    step = _step()
    assert "reflect-bookkeeping.sh entity-normalize" in step
    assert "front matter" in step and "`entities`" in step


def test_the_front_matter_list_is_what_the_concept_index_reads():
    # If tree_match stopped reading front-matter entities, the step would be
    # writing to nothing again.
    src = (SCRIPTS / "tree_match.py").read_text(encoding="utf-8")
    assert 'fm.get("entities", [])' in src


def test_entity_normalize_emits_the_tokens_the_step_names():
    env = {**os.environ, "STORAGE_BACKEND": "local"}
    p = subprocess.run(
        [BASH, (SCRIPTS / "reflect-bookkeeping.sh").as_posix(), "entity-normalize"],
        input="Foo Bar\nACME, Inc.\n\n", capture_output=True, text=True,
        timeout=120, cwd=ROOT, env=env)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert [e["normalized"] for e in out["entities"]] == ["foo-bar", "acme-inc"]
