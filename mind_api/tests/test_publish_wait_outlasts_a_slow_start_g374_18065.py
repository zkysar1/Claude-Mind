"""A daemon whose publish is slow still serves ().

Measured on a busy box (four suite runs side by side): 1 start in 48 of the start command ended with
"daemon did not become ready within 10s". The daemon had bound and written daemon.pid and daemon.port, but
main() gives its own server thread a fixed wait to publish; the wait was 2.0 s, it ran out, and main()
returned 1 with its files already on disk.

Pinned here: a start whose publish takes longer than that old wait (3.5 s, injected) keeps serving, and its
own pair stays on disk, instead of exiting 1.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SLOW_PUBLISH_S = 3.5  # longer than the 2.0 s wait main() had, shorter than the one it has now
BOUND_S = 30

DRIVER = """
import pathlib, sys, time
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m
from mind_api.src import lifecycle

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._start_owncloud_sync_thread = lambda *a, **k: None
_real_publish = lifecycle.write_pid_and_port_atomic


def _slow_publish(*a, **k):
    time.sleep(float(sys.argv[2]))
    return _real_publish(*a, **k)


lifecycle.write_pid_and_port_atomic = _slow_publish
sys.exit(m.main([]))
"""


def _run(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("RUNTIME_DIR", str(runtime))
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_API_")}
    env["RUNTIME_DIR"] = str(runtime)
    err = tmp_path / "child.err"
    with err.open("wb") as sink:
        child = subprocess.Popen(
            [sys.executable, "-c", DRIVER.replace("__REPO__", repr(str(REPO))), str(root), str(SLOW_PUBLISH_S)],
            env=env, stdout=subprocess.DEVNULL, stderr=sink)
    return child, runtime, err


def test_a_publish_slower_than_two_seconds_still_serves(tmp_path, monkeypatch):
    child, runtime, err = _run(tmp_path, monkeypatch)
    try:
        pid_file = runtime / "daemon.pid"
        deadline = time.monotonic() + BOUND_S
        while time.monotonic() < deadline:
            if child.poll() is not None:
                break
            if pid_file.is_file() and pid_file.read_text().strip() == str(child.pid):
                break
            time.sleep(0.05)
        assert child.poll() is None, "the daemon ended before it served: " + err.read_text(errors="replace")[-600:]
        assert pid_file.read_text().strip() == str(child.pid), "its own pair was not published"
        time.sleep(1.0)
        assert child.poll() is None, "the daemon ended after it published: " + err.read_text(errors="replace")[-600:]
    finally:
        child.kill()
        child.wait(10)
