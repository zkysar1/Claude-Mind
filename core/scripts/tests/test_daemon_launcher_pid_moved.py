"""test_daemon_launcher_pid_moved.py —  regression test.

Two launchers can recycle the daemon at once: a post-merge hook runs
`mind-api-start.sh --restart`, and every wrapper call whose shell sees stale code runs
the _runtime.sh restart. They share one mutex with a 45 s stale window, and the
--restart gates read the store, so under a slow store the hook outlived the window, a
wrapper broke the mutex and recycled the daemon, and the hook then acted on the
daemon.pid it had read BEFORE that: it signalled a pid already gone and deleted the new
daemon's files. The new daemon kept serving with nothing naming it, and every later
spawn refused (start-refused unreferenced-daemon-alive). Measured 2026-11-23 on the fleet
manager's box (spawn.log 00:53:59: "daemon healthy (PID=246206 ...)" 25 s after 246206
exited and 23 s after 439209 published on the same pinned port) and on four worker boxes.

Pinned, each against a successor that is a live local process:
  1. --restart whose daemon.pid moves while it decides kills nothing and cleans nothing
  2. --restart whose daemon.pid moves during its kill keeps the successor's files
  3. rt_daemon_kill keeps a pid file published during its drain wait
Controls: with no move, the launcher and rt_daemon_kill still kill and clean, so a
harness that cannot see a clean proves nothing.

Harness as in test_daemon_foreign_host_hold.py: a python3 PATH shim whose --version
fails stops the launcher after its kill/clean decisions and before any spawn.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
START_SH = CORE_SCRIPTS / "mind-api-start.sh"
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="drives the POSIX kill path of the launcher with a python3 PATH shim",
)

# A live process standing in for a daemon, by its last argument for whoever looks at the command line. With a
# target path it becomes the OLD daemon
# whose SIGTERM coincides with another launcher publishing a successor: the handler writes
# the successor's pid into the target (atomically, as lifecycle does) and exits.
_SLEEPER = r"""
import os, signal, sys, time
target, successor = (sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 else (None, None)
def _on_term(*_):
    if target:
        tmp = target + ".tmp"
        with open(tmp, "w") as f:
            f.write(successor + "\n")
        os.replace(tmp, target)
    os._exit(0)
signal.signal(signal.SIGTERM, _on_term)
print("ready", flush=True)
time.sleep(120)
"""


def _env(**overrides) -> dict:
    env = dict(os.environ)
    for k in ("RT_DIR", "RUNTIME_DIR", "RT_PID_FILE", "RT_PORT_FILE", "RT_SPAWN_LOG",
              "RT_PARENT_PID_FILE", "MIND_ALLOW_SHARED_DAEMON_FROM_TEST"):
        env.pop(k, None)
    env.update({k: str(v) for k, v in overrides.items()})
    return env


def _restart_env(tmp_path: Path) -> dict:
    """python3 --version fails (no spawn); the claim-liveness and rate gates are off."""
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    real = shutil.which("python3") or sys.executable
    (shim / "python3").write_text(
        f'#!/bin/sh\n[ "$1" = "--version" ] && exit 1\nexec "{real}" "$@"\n', encoding="utf-8")
    (shim / "python3").chmod(0o755)
    env = _env(RUNTIME_DIR=tmp_path, MIND_RESTART_FORCE_STALE_CLAIM=1, MIND_RESTART_FORCE_RATE=1)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    return env


class _Proc:
    def __init__(self, *argv):
        self.argv = argv

    def __enter__(self):
        self.proc = subprocess.Popen([sys.executable, "-c", _SLEEPER, *self.argv, "mind_api.src"],
                                     stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "ready"  # handler installed
        return self.proc

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


class _Responder:
    """Answers every GET with 200, as a healthy daemon's /v1/admin/health does. With
    on_locked_get, the first probe made while the launcher holds its mutex also runs it:
    the launcher reads daemon.pid right after taking the mutex and probes health next, so
    this is another launcher publishing a successor right after that read (the lock-free
    fast path probes earlier, before any in-lock read)."""

    def __init__(self, rt: Path | None = None, on_locked_get=None):
        self.lock_file = rt / "daemon.wrapper.lock" if rt else None
        self.on_locked_get = on_locked_get

    def __enter__(self):
        import http.server
        fire, lock, lock_file = [self.on_locked_get], threading.Lock(), self.lock_file

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                with lock:
                    hook = fire[0] if lock_file is not None and lock_file.exists() else None
                    if hook:
                        fire[0] = None
                if hook:
                    hook()
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def _publish(rt: Path, pid: int, port: int) -> None:
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "daemon.pid").write_text(f"{pid}\n", encoding="utf-8")
    (rt / "daemon.port").write_text(f"{port}\n", encoding="utf-8")


def _write_pid(rt: Path, pid: int) -> None:
    tmp = rt / "daemon.pid.tmp"
    tmp.write_text(f"{pid}\n", encoding="utf-8")
    os.replace(tmp, rt / "daemon.pid")


def _alive(proc: subprocess.Popen, seconds: float = 1.0) -> bool:
    try:
        proc.wait(timeout=seconds)
        return False
    except subprocess.TimeoutExpired:
        return True


def _restart(tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(START_SH), "--restart"], capture_output=True, text=True,
                          timeout=90, cwd=str(PROJECT_ROOT), env=_restart_env(tmp_path))


def _spawn_log(rt: Path) -> str:
    p = rt / "spawn.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _pid_file(rt: Path) -> str:
    p = rt / "daemon.pid"
    return p.read_text(encoding="utf-8").strip() if p.exists() else "<absent>"


# ── mind-api-start.sh --restart ─────────────────────────────────────────────

def test_restart_leaves_a_daemon_published_while_it_decided(tmp_path):
    with _Proc() as old, _Proc() as new, \
            _Responder(tmp_path, on_locked_get=lambda: _write_pid(tmp_path, new.pid)) as daemon:
        _publish(tmp_path, old.pid, daemon.port)

        proc = _restart(tmp_path)

        log = _spawn_log(tmp_path)
        assert _pid_file(tmp_path) == str(new.pid), f"the successor's daemon.pid was not kept: {log[-700:]}"
        assert (tmp_path / "daemon.port").read_text(encoding="utf-8").strip() == str(daemon.port)
        assert _alive(new), "the successor was signalled"
        assert _alive(old), "the launcher signalled the pid it read before the move"
        assert proc.returncode == 0, f"stderr={proc.stderr[-500:]} log={log[-700:]}"
        assert "moved while this launcher decided" in log, log[-700:]
        assert "daemon ready via concurrent spawn" in log, log[-700:]


def test_restart_keeps_the_files_of_a_daemon_published_during_its_kill(tmp_path):
    # the old daemon publishes the successor's pid the moment it is signalled
    with _Proc() as new, _Proc(str(tmp_path / "daemon.pid"), str(new.pid)) as old, \
            _Responder() as daemon:
        _publish(tmp_path, old.pid, daemon.port)

        proc = _restart(tmp_path)

        log = _spawn_log(tmp_path)
        assert not _alive(old, 5.0), f"the recycle never signalled the old daemon: {log[-700:]}"
        assert _pid_file(tmp_path) == str(new.pid), f"the successor's daemon.pid was deleted: {log[-700:]}"
        assert (tmp_path / "daemon.port").exists(), "the successor's daemon.port was deleted"
        assert _alive(new), "the successor was signalled"
        assert proc.returncode == 0, f"stderr={proc.stderr[-500:]} log={log[-700:]}"
        assert "during the recycle of" in log, log[-700:]


def test_control_restart_with_no_move_kills_and_cleans(tmp_path):
    """POSITIVE CONTROL: the same healthy layout with nothing moving is still recycled."""
    with _Proc() as old, _Responder() as daemon:
        _publish(tmp_path, old.pid, daemon.port)

        proc = _restart(tmp_path)

        assert not _alive(old, 10.0), "the control layout was not recycled: harness cannot see a kill"
    assert "no usable Python launcher" in proc.stderr, f"did not reach the spawn step: {proc.stderr[-500:]}"
    for name in ("daemon.pid", "daemon.port"):
        assert not (tmp_path / name).exists(), f"{name} survived a plain recycle: harness cannot see a clean"


# ── _runtime.sh rt_daemon_kill ──────────────────────────────────────────────

def _rt_daemon_kill(tmp_path: Path) -> subprocess.CompletedProcess:
    script = f'set -u\nsource "{RUNTIME_SH.as_posix()}"\nrt_daemon_kill\necho "RC=$?"\n'
    return subprocess.run(
        [BASH, "-c", script], capture_output=True, text=True, timeout=60, cwd=str(PROJECT_ROOT),
        env=_env(RT_DIR=tmp_path, RT_PID_FILE=tmp_path / "daemon.pid",
                 RT_PORT_FILE=tmp_path / "daemon.port", RT_SPAWN_LOG=tmp_path / "spawn.log"),
    )


def _closed_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_rt_daemon_kill_keeps_a_pid_file_published_during_its_drain(tmp_path):
    with _Proc() as new, _Proc(str(tmp_path / "daemon.pid"), str(new.pid)) as old:
        _publish(tmp_path, old.pid, _closed_port())

        proc = _rt_daemon_kill(tmp_path)

        assert "RC=0" in proc.stdout, proc.stderr[-500:]
        assert not _alive(old, 5.0), "rt_daemon_kill never signalled the old daemon"
        assert _pid_file(tmp_path) == str(new.pid), f"the successor's daemon.pid was deleted: {_spawn_log(tmp_path)[-500:]}"
        assert _alive(new), "the successor was signalled"
        assert "daemon.pid moved to" in _spawn_log(tmp_path)


def test_control_rt_daemon_kill_with_no_move_removes_the_pid_file(tmp_path):
    """POSITIVE CONTROL: the reaped daemon's own pid file still goes."""
    with _Proc() as old:
        _publish(tmp_path, old.pid, _closed_port())

        proc = _rt_daemon_kill(tmp_path)

        assert "RC=0" in proc.stdout, proc.stderr[-500:]
        assert not _alive(old, 5.0), "the control daemon was not reaped"
    assert not (tmp_path / "daemon.pid").exists(), "a reaped daemon's pid file survived: harness cannot see the rm"
