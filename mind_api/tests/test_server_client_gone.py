"""A client that gave up is logged as 499 client_gone, not as a 500 internal_error ().

On a vessel, 3 of 30 hook calls answered 500 internal_error with a BrokenPipeError detail after ~2.7-3.5 s: the hook client's
curl --max-time 2 had closed the socket, the reply write raised, and the handler's `except Exception` built a 500, called
_log_internal_error and logged the 500 in the access log. The client's timeout is not a server fault.

Pinned:
  * a client that resets the connection before the reply is written is logged status 499 with client_gone, its duration kept,
    and _log_internal_error is NOT called;
  * control: a handler that raises still answers and logs 500 internal_error and calls _log_internal_error;
  * control: a client that stays is logged with its real status and no client_gone marker.

The server is a throwaway in-process one on a loopback port with two test routes; nothing touches a live daemon.
"""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from mind_api.src import server as server_mod
from mind_api.src.server import Response, _Handler

SLOW_S = 0.6


def _slow(ctx):
    time.sleep(SLOW_S)
    return Response.json({"ok": True})


def _boom(ctx):
    raise RuntimeError("handler failed")


def _fast(ctx):
    return Response.json({"ok": True})


@pytest.fixture
def served(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(server_mod, "_log_internal_error", lambda method, path: calls.append((method, path)))
    log = tmp_path / "access.jsonl"
    handler_cls = type("_Bound", (_Handler,), {
        "routes": {("GET", "/t/slow"): _slow, ("GET", "/t/boom"): _boom, ("GET", "/t/fast"): _fast},
        "resolver": None, "access_log_path": log, "pid": 0, "port": 0})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield httpd.server_address[1], log, calls
    finally:
        httpd.shutdown()
        httpd.server_close()


def _rows(log: Path, path: str, wait: float = 5.0) -> list:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if log.exists():
            rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]
            hit = [r for r in rows if r["path"] == path]
            if hit:
                return hit
        time.sleep(0.02)
    return []


def _call_and_reset(port: int, path: str) -> None:
    """Send the request, then close with RST (SO_LINGER 0) before the handler has replied."""
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    time.sleep(0.1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()


def test_a_client_that_reset_before_the_reply_is_logged_499_and_no_internal_error(served):
    port, log, internal = served
    _call_and_reset(port, "/t/slow")
    rows = _rows(log, "/t/slow")
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["status"] == 499 and row["client_gone"] is True and row["error"] == "client_gone", row
    assert row["duration_ms"] >= SLOW_S * 1000 * 0.8, "the duration is kept"
    assert internal == [], "a gone client is not a server fault"


def test_a_handler_that_raises_is_still_a_500_internal_error(served):
    port, log, internal = served
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"GET /t/boom HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    data = b""
    while chunk := s.recv(4096):
        data += chunk
    s.close()
    assert data.startswith(b"HTTP/1.0 500") or data.startswith(b"HTTP/1.1 500"), data[:40]
    rows = _rows(log, "/t/boom")
    assert rows and rows[0]["status"] == 500 and rows[0]["error"] == "internal_error" and "client_gone" not in rows[0], rows
    assert len(internal) == 1


def test_a_client_that_stays_is_logged_with_its_real_status(served):
    port, log, internal = served
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(b"GET /t/fast HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    while s.recv(4096):
        pass
    s.close()
    rows = _rows(log, "/t/fast")
    assert rows and rows[0]["status"] == 200 and "client_gone" not in rows[0], rows
    assert internal == []
