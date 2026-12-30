"""The write hook judges a path by the innermost root that holds it ().

The world and meta stores can lie INSIDE the checkout: the default layout keeps them in
<root>/.mind-data/ (external-paths.md), and a conf may name <root>/knowledge and <root>/meta.
The hook matched PROJECT_ROOT first there and approved, so none of its world or meta checks
ran, and a configured <root>/meta was refused as a hand-derived path. Measured 2026-12-26:
a Write to .mind-data/world/<new>/x.md was approved.

Every refusal is pinned beside a write the hook must still admit.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK_PY = Path(__file__).resolve().parent.parent / "path-resolution-hook.py"
AGENT = "testagent"

# name -> (world, meta), from the checkout
LAYOUTS = {
    "mind-data": (".mind-data/world", ".mind-data/meta"),
    "in-the-checkout": ("knowledge", "meta"),
    "outside": ("../stores/w", "../stores/m"),
}


class Layout:
    def __init__(self, tmp_path, world, meta, extra=""):
        self.root = tmp_path / "checkout"
        self.world = Path(os.path.normpath(self.root / world))
        self.meta = Path(os.path.normpath(self.root / meta))
        for d in (self.world / "conventions", self.world / "knowledge" / "tree",
                  self.world / "tree-notes", self.meta / "experiments",
                  self.meta / "tree", self.root / "core"):
            d.mkdir(parents=True)
        agent_dir = self.root / "agents" / AGENT
        agent_dir.mkdir(parents=True)
        lines = [f"WORLD_PATH={self.world.as_posix()}", f"META_PATH={self.meta.as_posix()}"]
        if extra:
            lines.append(f'AGENT_WRITE_PATH="{(self.root / extra).as_posix()}"')
        (agent_dir / "local-paths.conf").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def ask(self, path, tool="Write"):
        """(decision, text) of the hook for one call; an approval without a word is ("allow", "")."""
        env = dict(os.environ, PROJECT_ROOT=self.root.as_posix(), MIND_AGENT=AGENT)
        done = subprocess.run(
            [sys.executable, str(HOOK_PY)], capture_output=True, text=True, env=env,
            cwd=str(self.root), input=json.dumps({
                "tool_name": tool, "tool_input": {"file_path": str(path)},
                "session_id": "test-session"}))
        assert done.returncode == 0, done.stderr
        if not done.stdout.strip():
            return "allow", ""
        said = json.loads(done.stdout)["hookSpecificOutput"]
        return said["permissionDecision"], said["permissionDecisionReason"]


@pytest.fixture(params=sorted(LAYOUTS))
def layout(request, tmp_path):
    return Layout(tmp_path, *LAYOUTS[request.param])


@pytest.mark.parametrize("entry", ["zz-new/x.md", "zz-new.md"])
@pytest.mark.parametrize("store", ["world", "meta"])
def test_a_new_top_level_entry_is_refused(layout, store, entry):
    decision, text = layout.ask(getattr(layout, store) / entry)
    assert decision == "deny"
    assert f"new top-level entry under {store.upper()}_PATH" in text


@pytest.mark.parametrize("store, below", [
    ("world", "conventions/new.md"),
    ("world", "knowledge/tree/area/note.md"),
    ("world", "tree-notes/x.md"),
    ("meta", "experiments/new.yaml"),
    ("meta", "tree/x.md"),
])
def test_an_entry_that_exists_takes_writes(layout, store, below):
    assert layout.ask(getattr(layout, store) / below) == ("allow", "")


@pytest.mark.parametrize("made", [True, False], ids=["folder-there", "no-folder"])
def test_a_note_one_folder_too_high_is_refused_and_told_where(layout, made):
    if made:
        (layout.world / "tree").mkdir()
    decision, text = layout.ask(layout.world / "tree" / "area" / "note.md")
    assert decision == "deny"
    assert f"{layout.world.as_posix()}/knowledge/tree/area/note.md" in text


def test_a_note_already_there_can_be_edited(layout):
    (layout.world / "tree").mkdir()
    (layout.world / "tree" / "old.md").write_text("old\n", encoding="utf-8")
    assert layout.ask(layout.world / "tree" / "old.md", tool="Edit") == ("allow", "")


def test_the_hand_derived_world_path_is_still_refused(layout):
    decision, text = layout.ask(layout.root / "world" / "conventions" / "x.md")
    assert decision == "deny"
    assert f"Configured WORLD_PATH: {layout.world.as_posix()}" in text


def test_a_path_the_fleet_deleted_is_named_in_every_layout(layout):
    (layout.world / "deletions.jsonl").write_text(json.dumps({
        "id": "del-1", "ts": "2026-10-23T00:00:00", "op": "delete", "by": "alpha@box",
        "path": "conventions/old.md", "reason": "moved", "successor": None,
        "archive": {}}) + "\n", encoding="utf-8")
    decision, text = layout.ask(layout.world / "conventions" / "old.md")
    assert decision == "allow"
    assert "DELETED ON PURPOSE: world/conventions/old.md" in text


def test_an_extra_write_root_lifts_no_check(tmp_path):
    layout = Layout(tmp_path, *LAYOUTS["mind-data"], extra="agents")
    decision, text = layout.ask(layout.root / "agents" / AGENT / "reports" / "x.md")
    assert decision == "deny"
    assert "write-surface allowlist" in text
