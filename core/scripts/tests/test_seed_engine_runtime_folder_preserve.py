"""test_seed_engine_runtime_folder_preserve.py — what a mind keeps in the runtime's folder survives the sweep.

Background (2026-12-27, g-391-445). A host product plants skills of its own into every mind it
runs, and its recipe put them into the runtime's folder, .zakcode/skills/. A dry run of the orphan
sweep over a copy of such a home removed every one, and the saved sessions and the host's rules
beside them. That folder is gitignored and the manifest ships one file of it, so no plant could have brought any of it back. The host now
plants its skills into .claude/skills/, where a skill dir is protected by its SKILL.md. What a
mind saves in the runtime's folder itself is protected here.

MUTATION CONTRACT, stated before running (as in test_seed_engine_github_preserve.py, because
"nothing was deleted" is also what a dead sweep reports):

  removing the _RUNTIME_DIR line from _is_preserved_at_dest MUST turn RED:
      test_what_a_mind_keeps_there_survives
  removing its exception for the shipped file MUST turn RED:
      test_the_shipped_file_stays_the_frameworks
  removing _RUNTIME_DIR from the empty-dir pass MUST turn RED:
      test_an_empty_folder_there_stays
  and each MUST leave GREEN:
      test_a_genuine_orphan_is_still_removed        <-- POSITIVE CONTROL
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location("_seed_engine_runtime_t", CORE_SCRIPTS / "_seed_engine.py")
_engine = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_engine)

SHIPPED = ".zakcode/settings.json"
MANIFEST = {"include": [{"path": "core/keep.py", "type": "file"}, {"path": SHIPPED, "type": "file"}]}
KEPT = (".zakcode/sessions/s-1/turns.jsonl", ".zakcode/skills/tidy-my-notes/SKILL.md", ".zakcode/rules/house-rules.md")


def _write(root: Path, rel: str, text: str = "x\n") -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


@pytest.fixture()
def roots(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    for root in (src, dest):
        for rel in ("core/keep.py", SHIPPED):
            _write(root, rel)
    for rel in KEPT + ("core/stale_orphan.py",):
        _write(dest, rel)
    (dest / ".zakcode" / "run").mkdir()
    return src, dest


def test_what_a_mind_keeps_there_survives(roots):
    src, dest = roots
    _engine.do_remove_orphans(dest, MANIFEST, src)
    assert [rel for rel in KEPT if not (dest / rel).is_file()] == []


def test_an_empty_folder_there_stays(roots):
    src, dest = roots
    _engine.do_remove_orphans(dest, MANIFEST, src)
    assert (dest / ".zakcode" / "run").is_dir()


def test_a_genuine_orphan_is_still_removed(roots):
    src, dest = roots
    result = _engine.do_remove_orphans(dest, MANIFEST, src)
    assert "core/stale_orphan.py" in result["removed"] and not (dest / "core" / "stale_orphan.py").exists()


def test_the_shipped_file_stays_the_frameworks(roots):
    """A plant updates it at a living destination, and the sweep takes it once the framework stops shipping it."""
    src, dest = roots
    keep = _engine._living_dest_preserve_predicate(dest)
    assert not keep(SHIPPED) and all(keep(rel) for rel in KEPT)
    (src / SHIPPED).unlink()
    assert SHIPPED in _engine.do_remove_orphans(dest, {"include": MANIFEST["include"][:1]}, src)["removed"]


def test_the_manifest_ships_that_one_file_of_the_folder():
    """Another one would be frozen at every living destination: the engine's exception has to name it too."""
    manifest = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "seed-manifest.yaml").read_text(encoding="utf-8"))
    shipped = [e["path"] for e in manifest["include"] if e["path"].lstrip("/").startswith(".zakcode")]
    assert shipped == [SHIPPED] == [_engine._RUNTIME_DIR_SHIPPED]
