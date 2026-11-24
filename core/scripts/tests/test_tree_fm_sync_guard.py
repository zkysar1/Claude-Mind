"""test_tree_fm_sync_guard.py — .

tree-front-matter-sync.py prepends a YAML block, so a target that is not a
tree-node .md must be refused with the file BYTE-UNCHANGED: advisory, exit 0,
no write. Each case runs the real script as the hook does, on a throwaway
world, so the pre-fix corruption (YAML above a shebang) is the thing proven
absent.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "tree-front-matter-sync.py"
SHEBANG_SH = b"#!/usr/bin/env bash\necho hi\n"
NODE_MD = "---\nlast_updated: '2020-01-01'\nlast_update_trigger:\n  type: edit\n---\n# body\n"


def _run(world, target, virtual):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "STORAGE_BACKEND": "local",
                "MIND_SID": "", "MIND_AGENT": ""})
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--file", str(target), "--virtual-path", virtual],
        capture_output=True, text=True, env=env, timeout=120)


def _world(tmp_path):
    world = tmp_path / "world"
    tree = world / "knowledge" / "tree"
    tree.mkdir(parents=True)
    (tree / "_tree.yaml").write_text("nodes: {}\n", encoding="utf-8")
    return world, tree


def test_sh_file_under_tree_root_is_refused_and_byte_unchanged(tmp_path):
    world, tree = _world(tmp_path)
    f = tree / "tool.sh"
    f.write_bytes(SHEBANG_SH)
    r = _run(world, f, "world/knowledge/tree/tool.sh")
    assert r.returncode == 0
    assert "REFUSED" in r.stderr and ".md" in r.stderr
    assert f.read_bytes() == SHEBANG_SH


def test_md_outside_tree_root_is_refused_and_byte_unchanged(tmp_path):
    world, _ = _world(tmp_path)
    f = tmp_path / "notes.md"
    f.write_text(NODE_MD, encoding="utf-8")
    before = f.read_bytes()
    r = _run(world, f, "world/knowledge/tree/notes.md")
    assert r.returncode == 0
    assert "REFUSED" in r.stderr and "tree root" in r.stderr
    assert f.read_bytes() == before


def test_sh_file_outside_tree_root_is_byte_unchanged(tmp_path):
    world, _ = _world(tmp_path)
    f = tmp_path / "x.sh"
    f.write_bytes(SHEBANG_SH)
    r = _run(world, f, "world/scripts/x.sh")
    assert r.returncode == 0
    assert f.read_bytes() == SHEBANG_SH


def test_legitimate_node_still_gets_last_updated_synced(tmp_path):
    """Positive control: the guard must not have disabled the script's real job."""
    world, tree = _world(tmp_path)
    f = tree / "node.md"
    f.write_text(NODE_MD, encoding="utf-8")
    r = _run(world, f, "world/knowledge/tree/node.md")
    assert r.returncode == 0
    assert "REFUSED" not in r.stderr
    out = f.read_text(encoding="utf-8")
    assert "last_updated: '2020-01-01'" not in out
    assert out.endswith("# body\n")
