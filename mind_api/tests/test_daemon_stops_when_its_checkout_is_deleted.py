"""A daemon whose checkout was deleted stops, and does not bring the checkout back.

Found 2026-12-22 (rb-103423): a wrapper run in a linked worktree had started a daemon there, and
the worktree was removed. The daemon kept serving, and its idle loop created mind_api/state again
at the old path, so the next "git worktree add" there failed and the git commands after it ran in
the live checkout around it.

Pinned on a real process running main(), started in a throwaway checkout with its state folder
inside it, as a wrapper starts one:
  * the checkout is deleted: the daemon exits 0 and the path stays free;
  * another directory takes the path at once: the daemon still exits, and writes nothing there;
  * the control: while the checkout exists it keeps serving through about ten checks.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "core" / "scripts"
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from mind_api.src import lifecycle  # noqa: E402

# A healthy child takes a few seconds (imports and the route table); generous on a loaded box.
EXIT_BOUND_S = 30

DRIVER = """
import pathlib, sys, threading, time
sys.path.insert(0, __REPO__)
sys.path.insert(0, __SCRIPTS__)
from mind_api.src import __main__ as m

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._SUPERSEDE_CHECK_SECONDS = 0.1
m._start_owncloud_sync_thread = lambda *a, **k: None

# The first heartbeat comes from the serving loop, once start-up is over. The daemon then holds still
# until the test removes the file: it must not look at a checkout that is only half deleted.
_beat, serving = m.lifecycle.touch_host_marker, pathlib.Path(sys.argv[2])
def _first_beat(project_root):
    m.lifecycle.touch_host_marker = _beat
    serving.touch()
    while serving.exists():
        time.sleep(0.01)
    _beat(project_root)
m.lifecycle.touch_host_marker = _first_beat
sys.exit(m.main([]))
"""

_DROP = ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND", "OWNCLOUD_SWEEP_OWNER",
         "MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH")

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="Windows does not delete the directory of a running process")


@pytest.fixture
def daemon(project_root, tmp_path):
    """A daemon serving from project_root, its state folder inside it. Yields (process, stderr file,
    the file it waits on: it goes on when that is removed)."""
    driver, serving = tmp_path / "driver.py", tmp_path / "serving"
    driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO))).replace("__SCRIPTS__", repr(str(SCRIPTS))),
                      encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env["STORAGE_BACKEND"] = "local"
    err = tmp_path / "child.err"
    with err.open("wb") as fh:
        proc = subprocess.Popen([sys.executable, str(driver), str(project_root), str(serving)],
                                cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=fh)
        try:
            deadline = time.monotonic() + EXIT_BOUND_S
            while not serving.exists():
                assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]
                assert time.monotonic() < deadline, "the daemon never started serving"
                time.sleep(0.05)
            yield proc, err, serving
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(10)


def _exit_code(proc) -> "int | None":
    try:
        return proc.wait(timeout=EXIT_BOUND_S)
    except subprocess.TimeoutExpired:
        return None


def test_it_stops_and_the_path_stays_free(daemon, project_root):
    proc, err, serving = daemon
    shutil.rmtree(project_root)
    serving.unlink()
    rc = _exit_code(proc)
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 0, f"rc={rc} (None = still serving {EXIT_BOUND_S} s after its checkout was deleted)\n{text[-1500:]}"
    assert "was deleted; shutting down" in text, text[-1500:]
    assert not project_root.exists(), sorted(str(p) for p in project_root.rglob("*"))


def test_it_does_not_adopt_a_new_checkout_at_the_same_path(daemon, project_root):
    proc, err, serving = daemon
    shutil.rmtree(project_root)
    project_root.mkdir()
    serving.unlink()
    rc = _exit_code(proc)
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 0, f"rc={rc} (None = still serving in a checkout it was not started in)\n{text[-1500:]}"
    assert list(project_root.iterdir()) == [], sorted(str(p) for p in project_root.rglob("*"))


def test_it_keeps_serving_while_its_checkout_exists(daemon):
    proc, err, serving = daemon
    serving.unlink()
    time.sleep(1.0)  # about ten checks
    assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]


def test_only_a_missing_directory_reads_as_deleted(monkeypatch):
    def refuse():
        raise PermissionError(13, "Permission denied")
    assert lifecycle.checkout_deleted() is False
    monkeypatch.setattr(lifecycle.os, "getcwd", refuse)
    assert lifecycle.checkout_deleted() is False
