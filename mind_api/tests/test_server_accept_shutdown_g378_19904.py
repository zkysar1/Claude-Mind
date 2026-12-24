""": neither a wait in accept nor a shutdown may last without a limit.

A listening socket is blocking. When the connection that made it readable is reset before
accept() runs, accept() waits for the next connection, the accept loop never returns to its
stop check, and BaseServer.shutdown() (which has no limit) waits for it for good.
"""
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler

from mind_api.src import server as server_mod
from mind_api.src.server import Server, _BackloggedHTTPServer, shutdown_bounded


class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass


def test_accept_with_no_connection_waiting_returns():
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _Quiet)
    try:
        # The state of the incident: the loop is past its poll and nothing is waiting.
        t = threading.Thread(target=httpd._handle_request_noblock, daemon=True)
        t.start()
        t.join(3.0)
        stuck = t.is_alive()
        if stuck:  # free the thread so a failing run does not leak a blocked accept
            socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=1).close()
            t.join(2.0)
        assert not stuck, "accept() stood waiting with no connection to take"
    finally:
        httpd.server_close()


def test_accepted_connection_is_still_served_blocking():
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _Quiet)
    try:
        port = httpd.server_address[1]
        client = socket.create_connection(("127.0.0.1", port), timeout=2)
        conn, _addr = httpd.get_request()
        assert conn.gettimeout() is None  # blocking, as a handler expects
        conn.close()
        client.close()
    finally:
        httpd.server_close()


def test_shutdown_bounded_gives_up_on_a_loop_that_never_returns():
    release = threading.Event()

    class _Stuck:
        def shutdown(self):
            release.wait(10)

    started = time.monotonic()
    try:
        assert shutdown_bounded(_Stuck(), 0.2) is False
        assert time.monotonic() - started < 3.0
    finally:
        release.set()


def test_shutdown_bounded_reports_a_loop_that_stopped():
    httpd = _BackloggedHTTPServer(("127.0.0.1", 0), _Quiet)
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        assert shutdown_bounded(httpd, 5.0) is True
    finally:
        httpd.server_close()


def test_server_stop_does_not_wait_without_a_limit(monkeypatch):
    release = threading.Event()
    closed = []

    class _Stuck:
        def shutdown(self):
            release.wait(10)

        def server_close(self):
            closed.append(True)

    logged = []
    srv = object.__new__(Server)
    srv._http = _Stuck()
    monkeypatch.setattr(server_mod, "SHUTDOWN_LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(Server, "_log_lifecycle", lambda self, event, **kw: logged.append(event))
    started = time.monotonic()
    try:
        srv.stop()
        assert time.monotonic() - started < 3.0
        assert closed == [True]
        assert logged == ["shutdown_timeout"]
        assert srv._http is None
    finally:
        release.set()
