"""Tests for the description_length check in core/scripts/skill-structure-gate.py ().

The Agent Skills format caps a skill's description at 1024 characters, and the harness's
skill list cuts a longer one, so the words past the cut never reach the model choosing a
skill. The check reports a description over the limit unless HEAD already held one at least
as long (an old overrun may stay while it does not grow). When git cannot answer, it passes,
as the gate's other checks fail open.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_HERE = Path(__file__).resolve().parent
_SCRIPTS = _HERE.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "skill_structure_gate", _SCRIPTS / "skill-structure-gate.py")
ssg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ssg)

LIMIT = ssg.DESCRIPTION_MAX


def _fm(n):
    return {"description": "x" * n}


def _never():
    raise AssertionError("HEAD must not be asked about a description within the limit")


def _git(*args):
    return subprocess.run(["git", *args], cwd=str(ssg.PROJECT_ROOT), capture_output=True,
                          encoding="utf-8", errors="replace", timeout=60)


def _needs_git():
    if _git("rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        pytest.skip("the project root is not a git checkout with a HEAD")


def test_limit_is_the_agent_skills_limit():
    assert LIMIT == 1024


def test_check_runs_by_default():
    assert "description_length" in ssg.ALL_CHECKS


@pytest.mark.parametrize("n", [0, 1, LIMIT])
def test_within_the_limit_passes_without_asking_head(n):
    assert ssg._check_description_length("s", _fm(n), _never) == []


@pytest.mark.parametrize("fm", [{}, {"description": None}, {"description": 12}])
def test_missing_or_non_text_description_passes(fm):
    assert ssg._check_description_length("s", fm, _never) == []


def test_a_new_skill_over_the_limit_is_reported():
    found = ssg._check_description_length("s", _fm(LIMIT + 1), lambda: 0)
    assert len(found) == 1
    assert found[0]["skill"] == "s" and found[0]["check"] == "description_length"
    assert f"{LIMIT + 1} characters" in found[0]["detail"]
    assert f"the limit is {LIMIT}" in found[0]["detail"]
    assert "in HEAD" not in found[0]["detail"]


def test_an_overrun_that_did_not_grow_passes():
    assert ssg._check_description_length("s", _fm(1500), lambda: 1500) == []
    assert ssg._check_description_length("s", _fm(1400), lambda: 1500) == []


def test_an_overrun_that_grew_is_reported_with_the_head_length():
    found = ssg._check_description_length("s", _fm(1501), lambda: 1500)
    assert len(found) == 1
    assert "1501 characters" in found[0]["detail"] and "the 1500 in HEAD" in found[0]["detail"]


def test_head_unknown_fails_open():
    assert ssg._check_description_length("s", _fm(5000), lambda: None) == []


def test_head_length_reads_the_committed_copy():
    # Positive control for the HEAD read, against a second route to the same number.
    _needs_git()
    skill_md = ssg.SKILLS_DIR / "prime" / "SKILL.md"
    shown = _git("show", "HEAD:.claude/skills/prime/SKILL.md")
    if shown.returncode != 0:
        pytest.skip("HEAD holds no prime skill")
    _, front, _ = shown.stdout.split("---", 2)
    expected = len(yaml.safe_load(front)["description"])
    assert expected > 0
    assert ssg._head_description_len(skill_md) == expected


def test_head_length_of_a_file_head_lacks_is_zero():
    _needs_git()
    assert ssg._head_description_len(ssg.SKILLS_DIR / "no-such-skill-g306795" / "SKILL.md") == 0


def test_head_length_outside_the_project_is_unknown(tmp_path):
    f = tmp_path / "SKILL.md"
    f.write_text("---\ndescription: x\n---\n", encoding="utf-8")
    assert ssg._head_description_len(f) is None


def test_the_live_tree_passes():
    # Every project skill: within the limit, or no longer than HEAD's copy.
    r = subprocess.run([sys.executable, str(_SCRIPTS / "skill-structure-gate.py"), "--all",
                        "--check", "description_length"], capture_output=True, text=True,
                       timeout=600, cwd=str(ssg.PROJECT_ROOT))
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
