"""A daemon whose server thread dies does not outlive it ().

Found 2026-10-29: a daemon logged "server thread exited unexpectedly; shutting down" and then stayed
alive for an hour, its own-cloud sweep thread running and its listen socket still bound, beside the
live daemon. A second sweeper on one mirror can make the live daemon erase acknowledged writes
(guard-7940), so a found orphan is urgent.

The mechanism, measured here on the unfixed code: Server.start() binds the listen socket and THEN
publishes daemon.port, daemon.pid and the rest. When the publish raises (a PermissionError replacing
daemon.port while another process holds it open), start() leaves before serve_forever() is ever
entered, with the socket still bound. The supervisor loop in __main__.main() sees the dead thread and
calls Server.stop(), which called BaseServer.shutdown(). That waits on an Event only serve_forever()
sets, so with serve_forever() never run it waits forever: main() never reached its return, the
shutdown event the sweep thread waits on was never set, and the socket was never closed.

Pinned, each by its own test:
  * a start() that fails to publish releases the listen socket it bound;
  * Server.stop() after such a start returns, instead of waiting for a serve loop that never ran;
  * the same holds when the `started` log that follows the publish is what raises, not the publish;
  * a real process in that state exits, and its sweep thread is told to stop (main() sets the shutdown
    event on every way out of its supervisor loop, not only on a signal);
  * Server.stop() on a server that IS serving still ends the serve loop (the positive twin).

The process test runs main() in a child process against a throwaway project root, with its runtime
files in a throwaway directory. Nothing here touches the live daemon, and the child never starts a real
sweep: the sweep starter is replaced by a thread that only waits on the shutdown event.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mind_api.src import lifecycle
from mind_api.src import server as server_mod
from mind_api.src.server import Server

REPO = Path(__file__).resolve().parents[2]

# The bound on "the process exits": a healthy child takes a few seconds (imports and the route table),
# so this is generous on a loaded box and still short enough to read as a hang.
EXIT_BOUND_S = 30


@pytest.fixture(autouse=True)
def _own_runtime_dir(tmp_path, monkeypatch):
    """Give every test its own runtime directory ().

    lifecycle.runtime_dir() honours RUNTIME_DIR, so with it set in the caller's environment every project_root
    shares one daemon.port/daemon.pid pair. The test that fails after publishing leaves that pair behind on
    purpose, and the serving test then reads its port instead of its own: 37 of 45 whole-file runs red with
    RUNTIME_DIR set, 0 of 45 with it unset. A per-test directory makes the files these tests read their own.
    """
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "runtime-own"))

DRIVER = """
import pathlib, sys, threading
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m
from mind_api.src import lifecycle

root = pathlib.Path(sys.argv[1])
marks = pathlib.Path(sys.argv[2])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._SUPERSEDE_CHECK_SECONDS = 0.2
publish_tried = threading.Event()
_real_publish = lifecycle.write_pid_and_port_atomic


def _publish_refused(*a, **k):
    # : publish OUR pair first, then fail. The readiness gate now names this
    # process (owns_published_pair), so a start that never published its own pair is
    # refused at the gate (exit 2, no sweep) — pinned by
    # test_readiness_gate_names_this_daemon_g115_16131.py. The scenario THIS test exists
    # for is the supervisor loop noticing a server thread that died AFTER publishing:
    # shutdown.set(), the sweep told to stop, main() returns 0.
    _real_publish(*a, **k)
    publish_tried.set()  # not before: main() would look for a pair that is not on disk yet, and exit 1
    raise PermissionError("simulated: daemon.port is held open by another process")


lifecycle.write_pid_and_port_atomic = _publish_refused
# The real publish lands our own pair, so is_daemon_alive is True for OUR files; the
# stub keeps the probe honest for the pre-publish window, as it did in the incident.
lifecycle.is_daemon_alive = lambda *a, **k: publish_tried.is_set()
sweeps = []


def _sweep_starter(project_root, shutdown):
    def run():
        (marks / "sweep-started").write_text("1")
        shutdown.wait()
    t = threading.Thread(target=run, name="stand-in-sweep", daemon=True)
    t.start()
    sweeps.append(t)
    return t


m._start_owncloud_sync_thread = _sweep_starter
rc = m.main([])
(marks / "main-returned").write_text(str(rc))
if sweeps:
    sweeps[0].join(5)
    (marks / ("sweep-still-alive" if sweeps[0].is_alive() else "sweep-ended")).write_text("1")
sys.exit(rc)
"""

# : a driver that forces a real bind failure — main() is handed an
# explicit --port the process cannot bind (held by the parent's socket), so
# Server.start() raises OSError and the wrapper must name it on stderr.
BIND_DRIVER = """
import pathlib, sys
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._start_owncloud_sync_thread = lambda *a, **k: None
held_port = int(sys.argv[3])
rc = m.main(["--port", str(held_port)])
sys.exit(rc)
"""


def _refused(port):
    """True once a new caller gets ECONNREFUSED. A connect that merely TIMES OUT is the accept backlog of a
    socket that is still listening, so it is not a refusal."""
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        except ConnectionRefusedError:
            return True
        except OSError:
            pass
        time.sleep(0.05)
    return False


def _wait_published(project_root, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lifecycle.is_daemon_alive(project_root):
            return True
        time.sleep(0.01)
    return False


def _stop_in_a_thread(srv, bound=10.0):
    """Run Server.stop() where a hang cannot take the test with it. Returns the thread, finished or not."""
    stopper = threading.Thread(target=srv.stop, daemon=True)
    stopper.start()
    stopper.join(bound)
    return stopper


def _failed_publish(project_root, monkeypatch, fail_at="publish"):
    """Run Server.start() on a thread whose publish raises (fail_at="started": whose `started` log raises,
    after the publish landed). Once that thread is gone, return the server and the HTTP server object
    start() built. The caller keeps the second one referenced, so only an explicit close can release its
    socket, never the garbage collector."""
    errors, made = [], []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))

    class _Recording(server_mod._BackloggedHTTPServer):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)

    monkeypatch.setattr(server_mod, "_BackloggedHTTPServer", _Recording)

    if fail_at == "publish":
        injected = PermissionError

        def refuse(*a, **k):
            raise PermissionError("simulated: daemon.port is held open by another process")

        monkeypatch.setattr(lifecycle, "write_pid_and_port_atomic", refuse)
    else:
        injected = BrokenPipeError
        real_log = Server._log_lifecycle

        def log_or_break(self, event, **extra):
            if event == "started":
                raise BrokenPipeError("simulated: stderr is a pipe whose reader is gone")
            return real_log(self, event, **extra)

        monkeypatch.setattr(Server, "_log_lifecycle", log_or_break)
    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    t.join(10)
    # The path under test was reached: the socket was bound, then the thread left on the injected
    # failure, before serve_forever().
    assert not t.is_alive()
    assert any(isinstance(e, injected) for e in errors), errors
    assert srv.actual_port and len(made) == 1, "premise: the listen socket was bound before the start failed"
    if fail_at == "started":
        assert lifecycle.read_port(project_root) == srv.actual_port, "premise: the publish had landed"
    return srv, made[0]


def test_a_start_that_fails_to_publish_releases_its_listen_socket(project_root, monkeypatch):
    srv, httpd = _failed_publish(project_root, monkeypatch)
    assert httpd.socket.fileno() == -1, "start() left the listen socket it bound open"
    assert _refused(srv.actual_port), "something still listens on the port of a start() that failed to publish"


def test_stop_returns_after_a_start_that_failed_to_publish(project_root, monkeypatch):
    srv, _ = _failed_publish(project_root, monkeypatch)
    stopper = _stop_in_a_thread(srv)
    assert not stopper.is_alive(), "Server.stop() never returned: it waits for a serve loop that never ran"


def test_a_start_that_fails_after_publishing_leaves_nothing_for_stop_to_wait_on(project_root, monkeypatch):
    """The publish is not the only statement between the bind and serve_forever(): the `started` log follows
    it, and its stderr echo can raise (a pipe whose reader is gone). The thread is as dead and the socket as
    bound as after a failed publish, with the runtime files already published."""
    srv, httpd = _failed_publish(project_root, monkeypatch, fail_at="started")
    stopper = _stop_in_a_thread(srv)
    assert not stopper.is_alive(), "Server.stop() never returned: it waits for a serve loop that never ran"
    assert httpd.socket.fileno() == -1, "start() left the listen socket it bound open"


def test_a_daemon_process_exits_and_stops_its_sweep_thread_when_its_server_thread_dies(project_root, tmp_path):
    marks = tmp_path / "marks"
    marks.mkdir()
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER.replace("__REPO__", repr(str(REPO))), encoding="utf-8")
    err = tmp_path / "child.err"
    env = {k: v for k, v in os.environ.items() if k not in ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND")}
    env["STORAGE_BACKEND"] = "local"
    env["RUNTIME_DIR"] = str(tmp_path / "runtime")
    with err.open("wb") as ef:
        proc = subprocess.Popen([sys.executable, str(driver), str(project_root), str(marks)],
                                cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=ef)
        try:
            rc = proc.wait(timeout=EXIT_BOUND_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)
            seen = sorted(p.name for p in marks.iterdir())
            tail = err.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise AssertionError(f"the daemon process outlived its server thread: still running after "
                                 f"{EXIT_BOUND_S} s, marks {seen}\n{tail}")
    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 0, text[-1500:]
    # The path under test was reached, and a sweep thread was running when the server thread died.
    assert "server thread exited unexpectedly" in text, text[-1500:]
    assert (marks / "sweep-started").exists()
    assert (marks / "main-returned").read_text() == "0"
    assert (marks / "sweep-ended").exists(), "the sweep thread was still running after main() returned"


def test_a_bind_failure_names_the_exception_on_stderr(project_root, tmp_path):
    """: when the server thread cannot bind, stderr must name the exception.

    Server.start() re-raises a bind OSError; a bare thread target lets Python
    swallow it, so main() printed only the generic "failed to bind (server thread
    exited)" with no cause. The fix captures the thread exception in a wrapper and
    prints it. This test forces a real bind failure (the port is already held by a
    socket in this process) and asserts stderr names it.
    """
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    held_port = blocker.getsockname()[1]

    marks = tmp_path / "marks"
    marks.mkdir()
    driver = tmp_path / "driver.py"
    driver.write_text(BIND_DRIVER.replace("__REPO__", repr(str(REPO))), encoding="utf-8")
    err = tmp_path / "child.err"
    env = {k: v for k, v in os.environ.items()
           if k not in ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND")}
    env["STORAGE_BACKEND"] = "local"
    env["RUNTIME_DIR"] = str(tmp_path / "runtime")
    try:
        with err.open("wb") as ef:
            proc = subprocess.Popen(
                [sys.executable, str(driver), str(project_root), str(marks), str(held_port)],
                cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=ef)
            try:
                rc = proc.wait(timeout=EXIT_BOUND_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(10)
                raise AssertionError(
                    f"bind-failure child did not exit within {EXIT_BOUND_S}s; "
                    f"stderr tail: {err.read_text(errors='replace')[-1500:]}")
    finally:
        blocker.close()

    text = err.read_text(encoding="utf-8", errors="replace")
    assert rc == 1, f"bind failure should exit 1, got {rc}. stderr tail: {text[-1500:]}"
    assert "failed to bind" in text, f"no bind-failure message. stderr tail: {text[-1500:]}"
    # The named cause: the captured exception must be on stderr, not only the generic line.
    assert "server thread exited" not in text, (
        "stderr still carried only the generic message — the exception was not named. "
        f"stderr tail: {text[-1500:]}")
    assert "OSError" in text or "Errno" in text or "Address already in use" in text, (
        f"the bind exception was not named on stderr. stderr tail: {text[-1500:]}")


def test_stop_still_ends_the_serve_loop_of_a_server_that_is_serving(project_root):
    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root), "daemon never published pid/port"
    port = lifecycle.read_port(project_root)
    socket.create_connection(("127.0.0.1", port), timeout=2).close()  # premise: it is listening

    stopper = _stop_in_a_thread(srv)
    assert not stopper.is_alive(), "Server.stop() never returned"
    t.join(10)
    assert not t.is_alive(), "stop() returned but the serve loop is still running"
    assert _refused(port)
