"""verify-pseudocode-scripts.py: a framework text may not tell an agent to run a script that is not there."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "verify-pseudocode-scripts.py"


def _load():
    spec = importlib.util.spec_from_file_location("verify_pseudocode_scripts", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A small framework tree whose one real script is core/scripts/real.sh."""
    mod = _load()
    for name, text in {
        "core/scripts/real.sh": "# usage: bash core/scripts/real.sh\n",
        ".claude/skills/demo/SKILL.md": "Bash: bash core/scripts/real.sh\n",
        "CLAUDE.md": "bash core/scripts/foo.sh and py -3 core/scripts/X.py are examples\n",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mod, "SKILLS_DIR", tmp_path / ".claude" / "skills")
    monkeypatch.setattr(mod, "SCRIPTS_DIR", tmp_path / "core" / "scripts")
    return mod, tmp_path


def test_clean_tree_and_example_names_pass(repo, capsys):
    mod, _ = repo
    assert mod.main(["--scripts-only"]) == 0
    assert "2 other framework texts" in capsys.readouterr().out


@pytest.mark.parametrize("where", [
    ".claude/skills/demo/SKILL.md", ".claude/skills/demo/steps.md", ".claude/rules/some-rule.md",
    "core/config/digest.md", "core/config/deep/er/note.md", "core/config/gates.yaml", "CLAUDE.md",
    "core/scripts/other.py", "core/scripts/gates/gate_one.py", "mind_api/src/endpoints/thing.py",
])
def test_a_planted_missing_script_is_found_in_every_kind_of_text(repo, capsys, where):
    mod, root = repo
    path = root / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("intro\npy -3 core/scripts/not-there.py --x\n", encoding="utf-8")
    assert mod.main(["--scripts-only", "--json"]) == 1
    hits = json.loads(capsys.readouterr().out)["phantom_scripts"]
    assert [(h["file"], h["line"], h["script"]) for h in hits] == [(where, 2, "not-there.py")]


def test_a_dir_argument_keeps_the_check_to_that_directory(repo):
    mod, root = repo
    (root / "core" / "config").mkdir(parents=True)
    (root / "core/config/digest.md").write_text("bash core/scripts/not-there.sh\n", encoding="utf-8")
    assert mod.main(["--scripts-only", "--dir", str(root / ".claude" / "skills")]) == 0


def test_the_framework_itself_is_clean(capsys):
    assert _load().main(["--scripts-only"]) == 0, capsys.readouterr().out
