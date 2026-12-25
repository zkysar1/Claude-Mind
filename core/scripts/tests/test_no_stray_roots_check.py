"""The /verify-learning row no-stray-roots judges a world/ or meta/ at the repo
root by the folder it leads to, not by its name (g-306-892).

An install can reach a configured root under a second name, such as
"world -> knowledge" at the repo root, or keep a configured folder named meta/
there. Neither is a folder a script wrote by mistake. Each case runs the row's
own text, taken out of the check registry by extract-embedded-block.py, inside a
made-up repo root that holds _paths.sh and one agent's path file.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
EXTRACT = REPO / "core" / "scripts" / "extract-embedded-block.py"


def _home(tmp_path, world="knowledge", meta="meta") -> Path:
    """A repo root whose agent has the roots named here (None: not configured)."""
    home = tmp_path / "home"
    (home / "core" / "scripts").mkdir(parents=True)
    shutil.copy(REPO / "core" / "scripts" / "_paths.sh", home / "core" / "scripts")
    conf = []
    for var, rel in (("WORLD_PATH", world), ("META_PATH", meta)):
        if rel:
            (home / rel).mkdir(parents=True)
            conf.append(f'{var}="{(home / rel).as_posix()}"')
    (home / "agents" / "rowan").mkdir(parents=True)
    (home / "agents" / "rowan" / "local-paths.conf").write_text(
        "\n".join(conf) + "\n", encoding="utf-8")
    return home


def _link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:  # e.g. Windows without the right
        pytest.skip(f"symlinks not supported here: {exc}")


def _run(home: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "MIND_"))
           and k not in ("WORLD_PATH", "META_PATH", "WORLD_DIR", "META_DIR")}
    env["MIND_AGENT"] = "rowan"
    p = subprocess.run(
        [sys.executable, str(EXTRACT), "--name", "no-stray-roots", "--run", "--json"],
        cwd=home, env=env, capture_output=True, text=True, timeout=120)
    return json.loads(p.stdout)


def test_nothing_at_the_root_passes(tmp_path):
    assert _run(_home(tmp_path, meta="stores/meta"))["verdict"] == "PASS"


def test_link_to_the_store_and_a_configured_folder_pass(tmp_path):
    home = _home(tmp_path)  # meta/ at the root IS the configured meta root
    _link(home / "world", home / "knowledge")
    assert _run(home)["verdict"] == "PASS"


def test_link_to_the_configured_meta_store_passes(tmp_path):
    home = _home(tmp_path, meta="stores/meta")
    _link(home / "meta", home / "stores" / "meta")
    assert _run(home)["verdict"] == "PASS"


@pytest.mark.parametrize("name", ["world", "meta"])
def test_folder_of_its_own_fails(tmp_path, name):
    home = _home(tmp_path, meta="stores/meta")
    (home / name).mkdir()
    result = _run(home)
    assert result["verdict"] == "FAIL"
    assert result["stdout"].startswith("FAIL: stray world/ or meta/ at repo root")


@pytest.mark.parametrize("name", ["world", "meta"])
def test_link_leading_elsewhere_fails(tmp_path, name):
    home = _home(tmp_path, meta="stores/meta")
    (home / "elsewhere").mkdir()
    _link(home / name, home / "elsewhere")
    assert _run(home)["verdict"] == "FAIL"


@pytest.mark.parametrize("name", ["world", "meta"])
@pytest.mark.parametrize("state", ["not configured", "missing"])
def test_folder_fails_when_its_root_cannot_be_compared(tmp_path, name, state):
    roots = {"world": "knowledge", "meta": "stores/meta"}
    roots[name] = None if state == "not configured" else "gone"
    home = _home(tmp_path, **roots)
    if state == "missing":
        (home / "gone").rmdir()
    (home / name).mkdir()
    assert _run(home)["verdict"] == "FAIL"
