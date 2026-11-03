"""Bounded shutdown drain tests ().

A stopping daemon used to stop its accept loop and let interpreter exit kill every
handler thread mid-call, so a write in flight at a recycle reached its caller as a
connection reset (curl 56, WRITE OUTCOME UNKNOWN; rb-12219). Server.start()'s
finally now closes the listening socket, waits up to drain_seconds() for the
connections it is already serving, THEN clears the discovery files.

Three layers, each pinned where it can fail on its own:
  - _BackloggedHTTPServer counts a connection when the accept loop hands it off,
    releases it on every exit of its handler thread, and drain() reports how many
    are still running;
  - drain_seconds() parses MIND_API_DRAIN_SECONDS (the shell twin is pinned in
    core/scripts/tests/test_daemon_drain_wait.py);
  - the REAL Server.start() finally: the in-flight request completes, a new caller is
    refused outright meanwhile, the files stay until it has, the log names it. The
    timeout and the off switch are the controls that prove the first one is the drain
    and not an accident of timing.
"""
from __future__ import annotations

import http.client
import json
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

from mind_api.src import lifecycle
from mind_api.src.server import (
    DEFAULT_DRAIN_SECONDS,
    MAX_DRAIN_SECONDS,
    Response,
    Server,
    _BackloggedHTTPServer,
    drain_seconds,
)


# --- drain_seconds() ---------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    (None, DEFAULT_DRAIN_SECONDS),      # unset
    ("", DEFAULT_DRAIN_SECONDS),
    ("0", 0),                           # the off switch
    ("7", 7),
    (" 7 ", 7),
    ("007", 7),
    (str(MAX_DRAIN_SECONDS), MAX_DRAIN_SECONDS),
    (str(MAX_DRAIN_SECONDS + 1), MAX_DRAIN_SECONDS),
    ("99999999999999999999", MAX_DRAIN_SECONDS),
    ("-5", DEFAULT_DRAIN_SECONDS),      # signed, fractional or text: the default,
    ("+5", DEFAULT_DRAIN_SECONDS),      # never a silent 0 that would switch the
    ("2.5", DEFAULT_DRAIN_SECONDS),     # drain off by a typo
    ("abc", DEFAULT_DRAIN_SECONDS),
    ("٣", DEFAULT_DRAIN_SECONDS),  # a non-ASCII digit
])
def test_drain_seconds_reads_the_env_var(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("MIND_API_DRAIN_SECONDS", raising=False)
    else:
        monkeypatch.setenv("MIND_API_DRAIN_SECONDS", raw)
    assert drain_seconds() == expected


def test_default_and_cap_fit_inside_the_spawn_lock_stale_ttl():
    """The restart holds the wrapper-side spawn lock through the drain, and that lock is
    declared stale at 45 s. A cap that reached it would let a waiter break a live lock."""
    assert 0 < DEFAULT_DRAIN_SECONDS <= MAX_DRAIN_SECONDS
    assert MAX_DRAIN_SECONDS + 5 < 45


# --- the counter on _BackloggedHTTPServer -----------------------------------

class _GatedHandler(BaseHTTPRequestHandler):
    """Answers 200 'ok' once its server's release event is set."""

    def do_GET(self):  # noqa: N802 - stdlib API
        self.server.entered.set()
        self.server.release.wait(10.0)
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A003 - stdlib API
        return


def _gated_server():
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _GatedHandler)
    httpd.entered = threading.Event()
    httpd.release = threading.Event()
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, t


def _get_in_thread(port, result):
    def _run():
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
            conn.request("GET", "/")
            resp = conn.getresponse()
            result["status"] = resp.status
            result["body"] = resp.read()
        except Exception as e:  # noqa: BLE001 - the assertion reads it
            result["error"] = repr(e)

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    return th


def test_drain_waits_for_the_request_being_served():
    httpd, serve = _gated_server()
    result: dict = {}
    client = _get_in_thread(httpd.server_address[1], result)
    try:
        assert httpd.entered.wait(5.0), "handler never started"
        assert httpd.in_flight() == 1

        httpd.shutdown()          # the accept loop stops ...
        httpd.server_close()      # ... and the socket is released, as in start()'s finally

        # THE TIMEOUT PATH: still running, so drain reports 1 and returns on time.
        t0 = time.monotonic()
        assert httpd.drain(0.2) == 1
        assert 0.15 <= time.monotonic() - t0 < 4.0

        httpd.release.set()
        t1 = time.monotonic()
        assert httpd.drain(30.0) == 0
        # Woken by the handler finishing, not by the 30 s running out.
        assert time.monotonic() - t1 < 15.0
        client.join(5.0)
        assert result == {"status": 200, "body": b"ok"}, result
    finally:
        httpd.release.set()
        serve.join(2.0)


def test_drain_with_nothing_in_flight_returns_at_once():
    httpd, serve = _gated_server()
    try:
        httpd.shutdown()
        httpd.server_close()
        t0 = time.monotonic()
        assert httpd.drain(30.0) == 0
        assert time.monotonic() - t0 < 15.0
    finally:
        serve.join(2.0)


def test_connection_is_counted_before_its_handler_thread_starts(monkeypatch):
    """The count must already include a connection when the thread that serves it is
    started. Counted inside the thread, the loop could exit and drain() read zero while
    that thread was still starting: the request the drain exists to save."""
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _GatedHandler)
    release = threading.Event()
    seen_at_start = []
    real_start = threading.Thread.start

    def spy_start(self, *a, **kw):
        seen_at_start.append(httpd.in_flight())
        return real_start(self, *a, **kw)

    monkeypatch.setattr(threading.Thread, "start", spy_start)
    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request_thread",
                        lambda self, request, client_address: release.wait(5.0))
    try:
        httpd.process_request(object(), ("127.0.0.1", 1))
        assert seen_at_start == [1], seen_at_start
        assert httpd.in_flight() == 1
        release.set()
        t1 = time.monotonic()
        assert httpd.drain(30.0) == 0
        assert time.monotonic() - t1 < 15.0
    finally:
        release.set()
        httpd.server_close()


def test_count_is_released_when_the_thread_cannot_start(monkeypatch):
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _GatedHandler)

    def no_thread(self, *a, **kw):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", no_thread)
    try:
        with pytest.raises(RuntimeError):
            httpd.process_request(object(), ("127.0.0.1", 1))
        assert httpd.in_flight() == 0
    finally:
        httpd.server_close()


def test_count_is_released_when_the_handler_raises(monkeypatch):
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _GatedHandler)

    def boom(self, request, client_address):
        raise ValueError("handler blew up")

    monkeypatch.setattr(socketserver.ThreadingMixIn, "process_request_thread", boom)
    try:
        with httpd._in_flight_cv:
            httpd._in_flight = 1          # what process_request did for this connection
        with pytest.raises(ValueError):
            httpd.process_request_thread(object(), ("127.0.0.1", 1))
        assert httpd.in_flight() == 0
    finally:
        httpd.server_close()


# --- the real Server.start() finally ----------------------------------------

def _wait_published(project_root, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lifecycle.is_daemon_alive(project_root):
            return True
        time.sleep(0.01)
    return False


def _events(project_root):
    path = lifecycle.daemon_log(project_root)
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue    # the server thread is mid-append on the last line
    return out


def _start_with_blocking_route(project_root):
    srv = Server(project_root=project_root, port=0)
    entered = threading.Event()
    release = threading.Event()

    def blocking(ctx):
        entered.set()
        release.wait(15.0)
        return Response.text("finished")

    srv.routes[("GET", "/v1/test/blocking")] = blocking
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root), "daemon never published pid/port"
    port = lifecycle.read_port(project_root)
    result: dict = {}

    def _call():
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            conn.request("GET", "/v1/test/blocking")
            resp = conn.getresponse()
            result["status"] = resp.status
            result["body"] = resp.read()
        except Exception as e:  # noqa: BLE001 - the assertion reads it
            result["error"] = repr(e)

    caller = threading.Thread(target=_call, daemon=True)
    caller.start()
    assert entered.wait(5.0), "the request never reached its handler"
    return srv, t, port, release, caller, result


def _refused(port):
    """True once a new caller gets ECONNREFUSED. A connect that merely TIMES OUT is not a
    refusal: it is the accept backlog of a socket that is still listening, and counting
    it as one let the 'drain before the socket is closed' mutant through."""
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


def _wait_event(project_root, name, timeout=5.0):
    """Block until the daemon log carries `name`. The mid-drain assertions wait for
    drain_started, which is logged after the socket closes and before the files are
    cleared: asserted any earlier they would race the very ordering they check."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(e["event"] == name for e in _events(project_root)):
            return True
        time.sleep(0.02)
    return False


def test_start_drains_the_request_before_clearing_the_files(project_root, monkeypatch):
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "10")
    srv, t, port, release, caller, result = _start_with_blocking_route(project_root)
    pid_p, port_p = lifecycle.pid_file(project_root), lifecycle.port_file(project_root)
    try:
        srv._http.shutdown()       # serve_forever() returns -> the finally runs
        assert _wait_event(project_root, "drain_started"), "the drain never started"

        # MID-DRAIN: a new caller is refused outright (a definite answer), the process
        # is still there, and the files that make it findable are still there.
        assert _refused(port), "the listening socket was not released"
        assert t.is_alive(), "the server thread left before its request finished"
        assert pid_p.exists() and port_p.exists(), "files cleared while still draining"
        assert "stopped" not in [e["event"] for e in _events(project_root)]

        release.set()
        t.join(5.0)
        assert not t.is_alive(), "server thread did not exit after the drain"
        caller.join(5.0)
        assert result == {"status": 200, "body": b"finished"}, result
        assert not pid_p.exists() and not port_p.exists()

        names = [e["event"] for e in _events(project_root)]
        assert names.index("drain_started") < names.index("drain_finished") < names.index("stopped"), names
        started = next(e for e in _events(project_root) if e["event"] == "drain_started")
        assert started["in_flight"] == 1 and started["bound_s"] == 10
        done = next(e for e in _events(project_root) if e["event"] == "drain_finished")
        assert done["still_running"] == 0 and done["in_flight_at_start"] == 1
    finally:
        release.set()


def test_stop_path_drains_even_though_stop_clears_the_server(project_root, monkeypatch):
    """__main__ stops the daemon with Server.stop(), which sets self._http to None while
    the server thread's finally is still running. The drain must use the server object
    that finally captured, not the attribute stop() has just cleared. The adverse
    interleaving is FORCED (the server thread is held inside its own server_close() until
    stop() has returned): left to chance the thread usually reads the attribute first and
    a regression to self._http would pass."""
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "10")
    stop_returned = threading.Event()
    holder: dict = {}
    real_close = _BackloggedHTTPServer.server_close

    def held_close(self):
        if threading.current_thread() is holder.get("serve"):
            stop_returned.wait(5.0)
        return real_close(self)

    monkeypatch.setattr(_BackloggedHTTPServer, "server_close", held_close)
    srv, t, _port, release, caller, result = _start_with_blocking_route(project_root)
    holder["serve"] = t
    try:
        srv.stop()                       # the SIGTERM path in __main__
        assert srv._http is None, "premise: stop() cleared the attribute"
        stop_returned.set()

        assert _wait_event(project_root, "drain_started"), \
            [e["event"] for e in _events(project_root)]
        assert t.is_alive(), "the server thread left before its request finished"
        assert "stopped" not in [e["event"] for e in _events(project_root)]

        release.set()
        t.join(5.0)
        assert not t.is_alive(), "server thread did not exit after the drain"
        caller.join(5.0)
        assert result == {"status": 200, "body": b"finished"}, result
        names = [e["event"] for e in _events(project_root)]
        assert names.index("drain_started") < names.index("drain_finished") < names.index("stopped"), names
    finally:
        stop_returned.set()
        release.set()


def test_a_failing_drain_never_blocks_the_exit(project_root, monkeypatch):
    """_drain_in_flight is documented as never raising: a drain that blows up must be
    logged and the exit must still clear the files and say 'stopped'. Raised out of the
    finally, it would skip clear_runtime_files and leave a dead process's files behind."""
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "10")

    def boom(self, timeout):
        raise RuntimeError("drain exploded")

    monkeypatch.setattr(_BackloggedHTTPServer, "drain", boom)
    srv, t, _port, release, _caller, _result = _start_with_blocking_route(project_root)
    try:
        srv._http.shutdown()
        t.join(5.0)
        assert not t.is_alive()
        events = _events(project_root)
        failed = next(e for e in events if e["event"] == "drain_failed")
        assert "drain exploded" in failed["error"]
        assert events[-1]["event"] == "stopped"
        assert not lifecycle.pid_file(project_root).exists()
    finally:
        release.set()


def test_start_gives_up_at_the_bound(project_root, monkeypatch):
    """THE CONTROL for the test above: a request that outlives the bound is cut, the
    thread still exits, and the log says so. A drain with no bound would hang here."""
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "1")
    srv, t, _port, release, _caller, _result = _start_with_blocking_route(project_root)
    try:
        t0 = time.monotonic()
        srv._http.shutdown()
        t.join(8.0)
        waited = time.monotonic() - t0
        assert not t.is_alive(), "server thread did not exit at the bound"
        assert 0.9 <= waited < 6.0, waited

        events = _events(project_root)
        timeout = next(e for e in events if e["event"] == "drain_timeout")
        assert timeout["still_running"] == 1 and timeout["bound_s"] == 1
        assert not any(e["event"] == "drain_finished" for e in events)
        assert not lifecycle.pid_file(project_root).exists()
    finally:
        release.set()


def test_start_does_not_wait_when_the_drain_is_switched_off(project_root, monkeypatch):
    """MIND_API_DRAIN_SECONDS=0 restores the old behaviour exactly: nothing waited for,
    nothing logged, the files cleared while the request is still running."""
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "0")
    srv, t, _port, release, _caller, _result = _start_with_blocking_route(project_root)
    try:
        srv._http.shutdown()
        t.join(5.0)
        assert not t.is_alive()     # a drain left on would hold it for the 10 s default
        names = [e["event"] for e in _events(project_root)]
        assert not any(n.startswith("drain") for n in names), names
        assert "stopped" in names
        assert not lifecycle.pid_file(project_root).exists()
    finally:
        release.set()


def test_start_logs_nothing_when_nothing_was_in_flight(project_root, monkeypatch):
    """An idle recycle is the common case; it must not write drain events."""
    monkeypatch.setenv("MIND_API_DRAIN_SECONDS", "10")
    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root)
    srv._http.shutdown()
    t.join(5.0)
    assert not t.is_alive()
    names = [e["event"] for e in _events(project_root)]
    assert not any(n.startswith("drain") for n in names), names
    assert names[-1] == "stopped"
