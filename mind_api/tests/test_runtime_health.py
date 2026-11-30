"""GET /v1/admin/health returns ok and an integer uptime in seconds.

Tests the request lifecycle end-to-end against a real HTTP listener (the
conftest fixture spawns a Server-bound ThreadingHTTPServer on a free port).
"""
from __future__ import annotations

import json
import urllib.request

import pytest


def _get(port: int, path: str, *, agent: str = "") -> tuple[int, dict]:
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url)
    if agent:
        req.add_header("X-Mind-Agent", agent)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_health_ok(running_daemon):
    _, port = running_daemon
    status, body = _get(port, "/v1/admin/health")
    assert status == 200
    assert body["ok"] is True
    assert isinstance(body["uptime_s"], (int, float))
    assert body["uptime_s"] >= 0.0
    assert isinstance(body["version"], str)
    # Self-published object-store target (): both keys are always
    # present. Under the suite's local pin the backend is LocalBackend or not
    # yet built, and neither carries an endpoint override.
    assert "storage_backend" in body and "storage_endpoint" in body
    assert body["storage_backend"] in (None, "LocalBackend")
    assert body["storage_endpoint"] is None
    # git_head_sha is None when not in a git repo (test fixtures), or a 40-char
    # hex string when the daemon is running inside a git checkout. Both shapes
    # are valid — wrappers treat None as "no comparison possible."
    assert "git_head_sha" in body
    sha = body["git_head_sha"]
    assert sha is None or (isinstance(sha, str) and len(sha) == 40)


@pytest.mark.parametrize("value,expected", [("1", True), (None, False)])
def test_health_reports_the_spool_switches(running_daemon, monkeypatch, value, expected):
    # The fixture serves in this process, so the env set here is the daemon's.
    for name in ("UTILIZATION_COUNTERS_SPOOLED", "TREE_RETRIEVAL_SPOOLED"):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    _, port = running_daemon
    _, body = _get(port, "/v1/admin/health")
    assert body["tree_retrieval_spooled"] is expected
    assert body["utilization_spooled"] is expected


def test_unknown_route_404(running_daemon):
    _, port = running_daemon
    try:
        _get(port, "/nope")
    except urllib.error.HTTPError as e:
        assert e.code == 404
        body = json.loads(e.read().decode("utf-8"))
        assert body["error"] == "not_found"
    else:
        raise AssertionError("expected 404")


