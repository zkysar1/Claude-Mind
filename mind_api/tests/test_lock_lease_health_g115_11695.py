"""GET /v1/admin/health publishes the lock-lease counters (, outcome 3).

A healthy lease is silent in the daemon's log, so only a counter can show leases running. The
health handler reads them from ``lock_lease.stats()``: process memory, no store round trip,
and a failing read must never turn the health probe into a 500 (the probe is how a box learns
its daemon is up).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core" / "scripts"))

import lock_lease  # noqa: E402
from lock_lease import LockLease  # noqa: E402
from mind_api.src.server import RequestContext  # noqa: E402

PATIENCE = 3.0


def _health():
    from mind_api.src.endpoints.health import health
    ctx = RequestContext(method="GET", path="/v1/admin/health", query={}, body=b"",
                         paths=None, pid=1, port=2, headers={}, tenant="default")
    resp = health(ctx)
    assert resp.status == 200
    return json.loads(resp.body.decode("utf-8"))


def _wait_until(predicate, timeout=PATIENCE):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_health_publishes_the_lease_counters():
    body = _health()
    assert body["ok"] is True
    assert set(body["lock_lease"]) == set(lock_lease.stats())


def test_a_running_lease_shows_in_health_and_leaves_it_when_it_ends():
    before = _health()["lock_lease"]
    lease = LockLease(label="unit/health.lock", stale_seconds=1, renew_fn=lambda: True,
                      interval=0.02, log=lambda message: None).start()
    try:
        assert _wait_until(lambda: _health()["lock_lease"]["renewals"] > before["renewals"])
        during = _health()["lock_lease"]
        assert during["active"] == before["active"] + 1
        assert during["started"] == before["started"] + 1
    finally:
        lease.stop()
        assert lease.join(PATIENCE)
    assert _health()["lock_lease"]["active"] == before["active"]


def test_a_failing_counter_read_does_not_fail_the_health_probe(monkeypatch):
    def broken():
        raise RuntimeError("counter read failed")

    monkeypatch.setattr(lock_lease, "stats", broken)
    body = _health()                      # _health asserts the 200
    assert body["ok"] is True
    assert body["lock_lease"] is None
    assert "write_path" in body           # the rest of the probe is untouched
