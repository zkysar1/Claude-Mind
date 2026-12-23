"""Tests for framework-update-preflight.py (LLM-usage reduction).

The script is the read-only half of /update-framework: one call returns the
verdict the model used to reach with six or more hand-run Bash calls. Each case
builds a real origin repo and clone, because every verdict is a fact about git
state: tags, HEAD, the working tree and the fetch.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "framework-update-preflight.py"
ENV = "test-env"


def load():
    spec = importlib.util.spec_from_file_location("fup_under_test", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def g(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True, text=True)


def write(repo, rel, text):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "main")
    write(origin, f"core/config/environments/{ENV}.yaml", "id: test-env\n")
    write(origin, "core/x.txt", "one\n")
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.0"\n')
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "first")
    g(origin, "tag", "v2.0.0")
    write(origin, "core/y.txt", "new in 2.0.1\n")
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.1"\n')
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "second")
    g(origin, "tag", "v2.0.1")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    g(clone, "reset", "-q", "--hard", "v2.0.0")  # installed release is the older one
    world = tmp_path / "world"
    world.mkdir()
    return origin, clone, world


def run(mod, clone, world, env_id=ENV, env_rc=0, fetch=True):
    return mod.preflight(clone, world, env_rc, env_id, fetch=fetch)


def test_dev_origin_refuses(repos):
    _, clone, world = repos
    assert run(load(), clone, world, env_id="ayoai-mind")["verdict"] == "refuse"


@pytest.mark.parametrize("env_id,env_rc", [("", 1), ("not-registered", 0), (ENV, 1)])
def test_unidentified_checkout_refuses(repos, env_id, env_rc):
    _, clone, world = repos
    assert run(load(), clone, world, env_id=env_id, env_rc=env_rc)["verdict"] == "refuse"


def test_no_tags_is_transplant(repos):
    _, clone, world = repos
    for t in ("v2.0.0", "v2.0.1"):
        g(clone, "tag", "-d", t)
    d = run(load(), clone, world, fetch=False)
    assert (d["verdict"], d["shape"]) == ("transplant", "transplant")


def test_older_install_is_adopt(repos):
    _, clone, world = repos
    d = run(load(), clone, world)
    assert d["verdict"] == "adopt"
    assert (d["installed"], d["newest"], d["installed_source"]) == ("v2.0.0", "v2.0.1",
                                                                   "git describe")
    assert d["push_hop_unfinished"] is False


def test_current_install_is_noop(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    assert run(load(), clone, world)["verdict"] == "noop"


def test_installed_release_file_wins_over_describe(repos):
    _, clone, world = repos
    (world / "installed-release.yaml").write_text("installed_tag: v2.0.1\n", encoding="utf-8")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed_source"]) == ("noop", "installed-release.yaml")


def test_dirty_incoming_path_blocks(repos):
    _, clone, world = repos
    write(clone, "core/y.txt", "local file in the way\n")  # untracked, and incoming
    d = run(load(), clone, world)
    assert d["verdict"] == "blocked"
    assert d["overlap"] == ["core/y.txt"]


def test_dirty_framework_paths_are_listed(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    write(clone, "core/x.txt", "edited locally\n")
    d = run(load(), clone, world)
    assert d["verdict"] == "noop"
    assert d["dirty_framework"] == ["core/x.txt"]


def test_untagged_version_on_main_flags_unfinished_push_hop(repos):
    origin, clone, world = repos
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.2"\n')
    g(origin, "commit", "-qam", "bumped but never tagged")
    d = run(load(), clone, world)
    assert d["push_hop_unfinished"] is True
    assert (d["origin_main_version"], d["newest"]) == ("2.0.2", "v2.0.1")


def test_failed_fetch_is_an_error_not_a_noop(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    g(clone, "remote", "set-url", "origin", str(clone.parent / "gone"))
    assert run(load(), clone, world)["verdict"] == "error"


def test_cli_prints_a_verdict():
    """The real CLI, as the skill calls it: exit 0 and a JSON verdict."""
    p = subprocess.run([sys.executable, str(SCRIPT), "--no-fetch"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-400:]
    assert json.loads(p.stdout)["verdict"] in (
        "refuse", "transplant", "error", "noop", "blocked", "adopt")
