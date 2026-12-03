"""A daemon that does not own its mirror's sweep stops: at start, and while serving (guard-7940).

Found 2026-12-02 (rb-102369): a linked worktree holding a copy of local-paths.conf and no
.env.local started a local-backend daemon beside the box's own-cloud daemon on the same world
and meta mirror. The start check asked only own-cloud daemons, and only about their own store,
so nothing stopped the second daemon.

Pinned here on a real process running main(), against a throwaway project root whose runtime
files live in a throwaway directory, so nothing touches the live daemon. The child's env names
no world or meta root: the roots come from the project root's local-paths.conf through the
daemon's own resolver (rb-12123), as they do for a daemon spawned by a shell that exported none.
  * a local-backend daemon whose meta root carries a live sweep-owner lock refuses to start
    (exit 2, start-refused reason=live-sweep-owner in daemon.log) and starts no sweep;
  * a local-backend daemon already serving when such a lock appears in its world root yields:
    yielded reason=live-sweep-owner in daemon.log, exit 0, its sweep thread told to stop;
  * the control: with no lock it keeps serving through about ten checks.

The lock is written by the real SweepOwnerGate in this test process, so its pid is alive, is not
the child's, and its host is this host.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import owncloud_sweep_owner  # noqa: E402

# A healthy child takes a few seconds (imports and the route table); generous on a loaded box.
EXIT_BOUND_S = 30

DRIVER = """
import pathlib, sys, threading
sys.path.insert(0, __REPO__)
sys.path.insert(0, __SCRIPTS__)
from mind_api.src import __main__ as m

root = pathlib.Path(sys.argv[1])
marks = pathlib.Path(sys.argv[2])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._SUPERSEDE_CHECK_SECONDS = 0.1
m._YIELD_CHECK_SECONDS = 0.1


def _sweep_starter(project_root, shutdown):
    def run():
        (marks / "sweep-started").write_text("1")
        shutdown.wait()
        (marks / "sweep-ended").write_text("1")
    t = threading.Thread(target=run, name="stand-in-sweep", daemon=True)
    t.start()
    return t


m._start_owncloud_sync_thread = _sweep_starter
rc = m.main([])
(marks / "main-returned").write_text(str(rc))
sys.exit(rc)
"""

_DROP = ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND", "OWNCLOUD_SWEEP_OWNER",
         "MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH")


def _start(project_root: Path, tmp_path: Path):
    marks = tmp_path / "marks"
    marks.mkdir()
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO))).replace("__SCRIPTS__", repr(str(SCRIPTS))),
                      encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _DROP}
    env["STORAGE_BACKEND"] = "local"
    env["RUNTIME_DIR"] = str(tmp_path / "runtime")
    err = tmp_path / "child.err"
    fh = err.open("wb")
    proc = subprocess.Popen([sys.executable, str(driver), str(project_root), str(marks)],
                            cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=fh)
    return proc, fh, err, marks


def _finish(proc, fh, timeout=EXIT_BOUND_S):
    """The child's exit code, or None when it was still running at the bound (then it is killed)."""
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(10)
        return None
    finally:
        fh.close()


def _events(tmp_path: Path, event: str) -> list:
    log = tmp_path / "runtime" / "daemon.log"
    if not log.exists():
        return []
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("event") == event]


def _owner(root: Path):
    gate = owncloud_sweep_owner.SweepOwnerGate(store="test-owner-store", interval_s=60.0,
                                               clone="test-owner", machine="test")
    verdict = gate.check(root)
    assert verdict.owned, verdict  # premise: this process now holds a live lock on root
    return gate


def test_a_local_daemon_refuses_to_start_beside_a_live_sweep_owner(project_root, tmp_path):
    gate = _owner(project_root / "meta")
    try:
        proc, fh, err, marks = _start(project_root, tmp_path)
        rc = _finish(proc, fh)
    finally:
        gate.release()
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 2, f"rc={rc}\n{text[-1500:]}"
    assert "refusing to start" in text, text[-1500:]
    assert not (marks / "sweep-started").exists(), "a refused daemon started its sweep"
    refused = _events(tmp_path, "start-refused")
    assert refused and refused[-1]["reason"] == "live-sweep-owner", refused
    assert os.path.samefile(refused[-1]["root"], project_root / "meta")
    assert refused[-1]["owner_pid"] == os.getpid()


def test_a_serving_daemon_yields_once_a_live_sweep_owner_appears(project_root, tmp_path):
    proc, fh, err, marks = _start(project_root, tmp_path)
    gate = None
    try:
        deadline = time.monotonic() + EXIT_BOUND_S
        while not (marks / "sweep-started").exists():
            assert proc.poll() is None, err.read_text(encoding="utf-8", errors="replace")[-1500:]
            assert time.monotonic() < deadline, "the daemon never started serving"
            time.sleep(0.05)
        time.sleep(1.0)  # about ten yield checks with no owner on either root
        assert proc.poll() is None, "the daemon stopped while no sweep owner existed"
        gate = _owner(project_root / "world")
        rc = _finish(proc, fh)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
        if not fh.closed:
            fh.close()
        if gate is not None:
            gate.release()
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 0, f"rc={rc} (None = still serving {EXIT_BOUND_S} s after the owner appeared)\n{text[-1500:]}"
    assert "yielding to the sweep owner" in text, text[-1500:]
    assert (marks / "main-returned").read_text() == "0"
    assert (marks / "sweep-ended").exists(), "the sweep thread was still running after the yield"
    yielded = _events(tmp_path, "yielded")
    assert yielded and yielded[-1]["reason"] == "live-sweep-owner", yielded
    assert os.path.samefile(yielded[-1]["root"], project_root / "world")
