"""validate-paths.sh at a session's start: a folder `world/` or `meta/` beside core/ that is not the configured store is
named as a stray, and a link that leads to the configured store is not.

A character's home keeps its store in knowledge/ and has the link `world -> knowledge` beside it, made by its vessel at
every boot. Read as a stray, it told the character at each start that its own store is invisible and has to be moved and
removed.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402


def _home(tmp_path: Path) -> Path:
    """A home whose store is knowledge/ and whose strategies are meta/, as a character's home has them."""
    root = tmp_path / "home"
    (root / "core/scripts").mkdir(parents=True)
    for name in ("validate-paths.sh", "_paths.sh"):
        shutil.copy(SCRIPTS / name, root / "core/scripts" / name)
    for d in ("knowledge/knowledge/tree", "meta", "agents/rowan"):
        (root / d).mkdir(parents=True)
    for made_by_the_setup in ("knowledge/knowledge/tree/_tree.yaml", "meta/strategy-archive.yaml"):
        (root / made_by_the_setup).write_text("", encoding="utf-8")
    (root / "agents/rowan/local-paths.conf").write_text(
        f"WORLD_PATH={(root / 'knowledge').as_posix()}\nMETA_PATH={(root / 'meta').as_posix()}\n", encoding="utf-8", newline="\n")
    return root


def _validate(root: Path) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "MIND_")) and k not in ("WORLD_PATH", "META_PATH")}
    r = subprocess.run([BASH, str(root / "core/scripts/validate-paths.sh")], cwd=root, env={**env, "MIND_AGENT": "rowan"},
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    assert f"WORLD_DIR: {(root / 'knowledge').as_posix()}" in r.stderr, r.stderr
    return r.stderr


def _link(at: Path, to: str) -> None:
    try:
        at.symlink_to(to, target_is_directory=True)
    except OSError as e:
        pytest.skip(f"no links here: {e}")


def test_a_link_to_the_configured_store_is_no_stray(tmp_path):
    root = _home(tmp_path)
    _link(root / "world", "knowledge")
    said = _validate(root)
    assert "STRAY" not in said, said
    assert "L3 PATH VALIDATOR: ok" in said, said


def test_a_folder_of_its_own_beside_the_store_is_a_stray(tmp_path):
    root = _home(tmp_path)
    (root / "world").mkdir()
    said = _validate(root)
    assert "STRAY world/ AT REPO ROOT" in said, said
    assert "1 warning(s)" in said, said


def test_a_link_that_leads_elsewhere_is_a_stray(tmp_path):
    root = _home(tmp_path)
    (root / "old-store").mkdir()
    _link(root / "world", "old-store")
    assert "STRAY world/ AT REPO ROOT" in _validate(root)


def test_a_folder_meta_that_is_not_the_configured_one_is_a_stray(tmp_path):
    root = _home(tmp_path)
    conf = root / "agents/rowan/local-paths.conf"
    (root / "meta").rename(root / "strategies")
    (root / "meta").mkdir()
    conf.write_text(conf.read_text(encoding="utf-8").replace((root / "meta").as_posix(), (root / "strategies").as_posix()),
                    encoding="utf-8", newline="\n")
    assert "STRAY meta/ AT REPO ROOT" in _validate(root)
