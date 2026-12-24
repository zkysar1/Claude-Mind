"""The store service runs before a new home has its data folders, and works once they are there.

Found 2026-12-24 by walking through the first start of a new home with the framework's own hooks. The
SessionStart hook starts the service. The next Bash call's hook asks it something as the new agent before
step B3 of core/config/start-uninitialized-ceremony.md has made the world folder. The dispatcher's error
path (mind_api/src/server.py) then called get_backend(), and _bootstrap_env_defaults in
core/scripts/storage_backend.py put str(None) into the service's own environment: MIND_WORLD="None".
Every later request was refused ("world root <home>/None does not exist"), so init-mind.sh ended with rc 1
and no lesson could be written or read until somebody restarted the service.

Pinned on a real process running main(), because the bootstrap is skipped under pytest, and on the
function itself: a folder that was found is still exported (g-115-2297), one that was not is left out.
"""
from __future__ import annotations

import importlib
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "core" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

START_BOUND_S = 60  # a few seconds on a quiet box: imports and the route table

DRIVER = """
import pathlib, sys
sys.path.insert(0, __REPO__)
sys.path.insert(0, __SCRIPTS__)
import _paths
_paths.WORLD_DIR = _paths.META_DIR = None  # what _paths finds in a home without data folders
from mind_api.src import __main__ as m

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._start_owncloud_sync_thread = lambda *a, **k: None
sys.exit(m.main([]))
"""

_ROOT_KEYS = ("MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH")
_DROP = _ROOT_KEYS + ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND", "OWNCLOUD_SWEEP_OWNER",
                      "ENVIRONMENT_ID", "PYTEST_CURRENT_TEST", "ENV_BOOTSTRAP_ALLOW_PYTEST")


@pytest.fixture
def new_home(tmp_path):
    """A home as step A2 of the first start leaves it, its service running. Yields (home, port)."""
    home = tmp_path / "home"
    (home / "agents" / "alpha").mkdir(parents=True)
    (home / "agents" / "alpha" / "local-paths.conf").touch()
    (home / "mind_api" / "state").mkdir(parents=True)
    driver, err = tmp_path / "driver.py", tmp_path / "service.err"
    driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO))).replace("__SCRIPTS__", repr(str(SCRIPTS))),
                      encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env["STORAGE_BACKEND"] = "local"
    port_file = home / "mind_api" / "state" / "daemon.port"
    with err.open("wb") as fh:
        proc = subprocess.Popen([sys.executable, str(driver), str(home)], cwd=str(home), env=env,
                                stdout=subprocess.DEVNULL, stderr=fh)
        try:
            deadline = time.monotonic() + START_BOUND_S
            while not (port_file.is_file() and port_file.read_text(encoding="utf-8").strip()):
                assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]
                assert time.monotonic() < deadline, "the service never started"
                time.sleep(0.05)
            yield home, int(port_file.read_text(encoding="utf-8"))
        finally:
            proc.kill()
            proc.wait(10)


def _lessons(port):
    """(status, text) of the request behind reasoning-bank-read.sh, asked as the new agent."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/rb/read?active=true",
                                 headers={"X-Mind-Agent": "alpha"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_a_request_before_the_folders_exist_does_not_spoil_the_service(new_home):
    home, port = new_home
    status, text = _lessons(port)
    assert status == 500 and "WORLD_PATH unresolved" in text, (status, text)  # the refusal that did the harm
    (home / ".mind-data" / "world").mkdir(parents=True)
    (home / ".mind-data" / "meta").mkdir()
    status, text = _lessons(port)
    assert status == 200, (status, text)
    assert not (home / "None").exists()


@pytest.mark.parametrize("world, meta", [(None, None), ("w", None), (None, "m"), ("w", "m")])
def test_only_a_folder_that_was_found_is_exported(monkeypatch, tmp_path, world, meta):
    for key in _ROOT_KEYS + ("ENVIRONMENT_ID",):
        monkeypatch.setenv(key, "x")  # set first, so that what the function adds is undone too
        monkeypatch.delenv(key)
    monkeypatch.setenv("ENV_BOOTSTRAP_ALLOW_PYTEST", "1")
    paths = importlib.import_module("_paths")
    world, meta = world and tmp_path / world, meta and tmp_path / meta
    monkeypatch.setattr(paths, "WORLD_DIR", world)
    monkeypatch.setattr(paths, "META_DIR", meta)
    importlib.import_module("storage_backend")._bootstrap_env_defaults(root=tmp_path)
    exported = [os.environ.get(key) for key in ("MIND_WORLD", "MIND_META")]  # a failure prints no more of the env
    assert exported == [world and str(world), meta and str(meta)]
