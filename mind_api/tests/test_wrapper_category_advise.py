"""A write whose category label is not in the registry is advised, and it still lands ().

Full shell-wrapper -> daemon -> file cycle through the test daemon, as test_wrapper_rbguard.py.
The helper the wrapper runs reads the registry of the test world: MIND_WORLD names it. The run
keeps MSYS_NO_PATHCONV=1, the setting under which a helper handed a /c/... path is never opened.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ("schema_version: 1\ncategories:\n- id: cat-00000001\n  label: release-notes\n"
            "  definition: What each release changed and who has to know about it\n")
ADVISED = "is not in the category registry"
REGISTER = 'category-registry.sh add --label release-note --definition "'


def _run_wrapper(project_root: Path, script_name: str, args: list, *, stdin_data: str = ""):
    env = os.environ.copy()
    env.update(MSYS_NO_PATHCONV="1", RT_DIR=str(project_root / "mind_api" / "state"), MIND_AGENT="alpha",
               MIND_RUNTIME_DISABLE_SPAWN="1", MIND_WORLD=(project_root / "world").as_posix(),
               MIND_META=(project_root / "meta").as_posix())
    script = REPO_ROOT / "core" / "scripts" / script_name
    return subprocess.run([shutil.which("bash") or "bash", script.as_posix()] + args, capture_output=True,
                          text=True, timeout=60, input=stdin_data or None, env=env)


@pytest.fixture
def world_root(running_daemon):
    """The test daemon's project root, with a one-row registry in its world."""
    project_root, _ = running_daemon
    path = project_root / "world" / "config" / "categories.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REGISTRY, encoding="utf-8")
    return project_root


def _rb(category: str) -> dict:
    return {"title": "Category advisory test", "type": "success", "category": category,
            "content": "A wrapper test rb entry.", "applies_to": "framework", "tags": ["g-395-04"]}


def _goal(category: str) -> dict:
    return {"title": "Write the notes for the next release", "status": "pending", "origin_signal": "user_directive",
            "description": "Collect what the next release changes and who has to know about it, then write "
                           "the notes and link them from the release record.", "category": category}


def _stored(path: Path) -> list:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_rb_add_with_an_unregistered_category_is_advised_and_lands(world_root):
    r = _run_wrapper(world_root, "reasoning-bank-add.sh", [], stdin_data=json.dumps(_rb("release-note")))
    assert r.returncode == 0, r.stderr
    assert ADVISED in r.stderr and "NOT blocked" in r.stderr
    assert "share most of its words: release-notes." in r.stderr
    assert REGISTER in r.stderr
    assert json.loads(r.stdout)["category"] == "release-note"
    stored = _stored(world_root / "world" / "reasoning-bank.jsonl")
    assert [rec["category"] for rec in stored if rec["title"] == "Category advisory test"] == ["release-note"]


def test_rb_add_with_a_registered_category_is_not_advised(world_root):
    r = _run_wrapper(world_root, "reasoning-bank-add.sh", [], stdin_data=json.dumps(_rb("release-notes")))
    assert r.returncode == 0, r.stderr
    assert ADVISED not in r.stderr
    assert json.loads(r.stdout)["category"] == "release-notes"


def test_goal_add_and_category_update_are_advised_and_land(world_root):
    added = _run_wrapper(world_root, "aspirations-add-goal.sh", ["asp-001"],
                         stdin_data=json.dumps(_goal("release-note")))
    assert added.returncode == 0, added.stderr
    assert ADVISED in added.stderr and REGISTER in added.stderr
    goal = json.loads(added.stdout)
    assert goal["category"] == "release-note"

    quiet = _run_wrapper(world_root, "aspirations-update-goal.sh", [goal["id"], "category", "release-notes"])
    assert quiet.returncode == 0, quiet.stderr
    assert ADVISED not in quiet.stderr

    changed = _run_wrapper(world_root, "aspirations-update-goal.sh", [goal["id"], "category", "release-note"])
    assert changed.returncode == 0, changed.stderr
    assert ADVISED in changed.stderr and REGISTER in changed.stderr
    asps = _stored(world_root / "world" / "aspirations.jsonl")
    assert [g["category"] for asp in asps for g in asp.get("goals") or [] if g["id"] == goal["id"]] == ["release-note"]
