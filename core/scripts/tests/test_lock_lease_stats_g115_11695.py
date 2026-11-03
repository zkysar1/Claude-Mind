"""The lease counters (, outcome 3): a healthy lease is silent, so it needs a counter.

A lease logs when it fails and never otherwise, so a log with no lease lines reads the same
whether leases are working, switched off, or never reached. ``lock_lease.stats()`` is the
positive evidence: process-memory counters the daemon publishes on its health endpoint.

These tests drive the real ``LockLease`` loop with a fake ``renew_fn`` and read the counters as
DIFFERENCES between two readings: the counters are process-wide, and a test process can hold
leases of other tests.
"""
import builtins
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lock_lease  # noqa: E402
from lock_lease import LockLease  # noqa: E402

FAST = 0.02          # renewal interval for the loop under test, seconds
PATIENCE = 3.0       # how long a test waits for a thing that must happen

COUNTERS = ("started", "renewals", "errors", "lost", "capped", "orphaned", "gave_up",
            "start_failures")
ENDINGS = ("lost", "capped", "orphaned", "gave_up")


def wait_until(predicate, timeout=PATIENCE):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def moved(before, after):
    """How far each counter went between two readings."""
    return {name: after[name] - before[name] for name in COUNTERS}


def make_lease(renew_fn, **kw):
    return LockLease(label="unit/stats.lock", stale_seconds=1, renew_fn=renew_fn,
                     interval=kw.pop("interval", FAST), log=lambda message: None, **kw)


def run_to_the_end(lease):
    """Start the lease and wait for its thread to end on its own."""
    lease.start()
    assert lease.join(PATIENCE), "the lease thread did not end by itself"


def finished_thread():
    """A thread that has already ended: an owner that left without releasing."""
    thread = threading.Thread(target=lambda: None)
    thread.start()
    thread.join()
    return thread


def test_stats_names_every_counter_and_the_kill_switch():
    reading = lock_lease.stats()
    assert set(reading) == set(COUNTERS) | {"active", "enabled"}
    assert all(isinstance(reading[name], int) for name in COUNTERS + ("active",))
    assert isinstance(reading["enabled"], bool)


def test_enabled_follows_the_kill_switch(monkeypatch):
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "0")
    assert lock_lease.stats()["enabled"] is False
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "1")
    assert lock_lease.stats()["enabled"] is True
    monkeypatch.delenv(lock_lease.ENV_ENABLE)
    assert lock_lease.stats()["enabled"] is True      # unset means on


def test_a_lease_that_renews_is_counted_while_it_runs_and_clears_when_it_ends():
    before = lock_lease.stats()
    lease = make_lease(lambda: True).start()
    try:
        assert wait_until(lambda: lock_lease.stats()["renewals"] - before["renewals"] >= 2)
        during = lock_lease.stats()
        assert during["started"] - before["started"] == 1
        assert during["active"] - before["active"] == 1
    finally:
        lease.stop()
        assert lease.join(PATIENCE)
    after = lock_lease.stats()
    assert after["active"] == before["active"]        # the thread ended, so it left the live set
    delta = moved(before, after)
    assert delta["started"] == 1
    assert delta["renewals"] >= lease.renewals >= 2
    # a release is not an early end, and a renewal that worked is not an error
    assert [delta[name] for name in ENDINGS + ("errors", "start_failures")] == [0] * 6


@pytest.mark.parametrize("ending, build", [
    ("lost", lambda: make_lease(lambda: False)),
    ("capped", lambda: make_lease(lambda: True, max_hold=0.05)),
    ("orphaned", lambda: make_lease(lambda: True, owner=finished_thread())),
])
def test_each_early_end_moves_its_own_counter_and_no_other(ending, build):
    before = lock_lease.stats()
    lease = build()
    run_to_the_end(lease)
    after = lock_lease.stats()
    delta = moved(before, after)
    assert getattr(lease, ending) is True
    assert delta[ending] == 1
    assert [delta[name] for name in ENDINGS if name != ending] == [0, 0, 0]
    assert delta["started"] == 1
    assert after["active"] == before["active"]


def test_giving_up_counts_the_errors_that_led_to_it():
    def renewal_that_always_fails():
        raise ConnectionError("the store did not answer")

    before = lock_lease.stats()
    lease = make_lease(renewal_that_always_fails, max_consecutive_errors=3)
    run_to_the_end(lease)
    delta = moved(before, lock_lease.stats())
    assert lease.gave_up is True and lease.errors == 3
    assert delta["gave_up"] == 1
    assert delta["errors"] == 3
    assert [delta[name] for name in ENDINGS if name != "gave_up"] == [0, 0, 0]


def test_an_error_that_recovers_counts_once_per_error_and_ends_nothing():
    calls = {"n": 0}

    def renewal_that_fails_twice():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ConnectionError("the store did not answer")
        return True

    before = lock_lease.stats()
    lease = make_lease(renewal_that_fails_twice).start()
    try:
        assert wait_until(lambda: lock_lease.stats()["renewals"] - before["renewals"] >= 1)
    finally:
        lease.stop()
        assert lease.join(PATIENCE)
    delta = moved(before, lock_lease.stats())
    assert delta["errors"] == 2
    assert [delta[name] for name in ENDINGS] == [0, 0, 0, 0]


def test_a_thread_that_cannot_start_leaves_no_trace(monkeypatch):
    def no_thread(self):
        raise RuntimeError("can't start new thread")

    before = lock_lease.stats()
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", no_thread)
        with pytest.raises(RuntimeError):
            make_lease(lambda: True).start()
    after = lock_lease.stats()
    assert moved(before, after) == {name: 0 for name in COUNTERS}
    assert after["active"] == before["active"]


def test_a_start_failure_the_caller_reports_is_counted():
    before = lock_lease.stats()
    lock_lease.note_start_failure()
    assert moved(before, lock_lease.stats())["start_failures"] == 1


def test_counters_do_not_lose_updates_across_threads():
    before = lock_lease.stats()

    def hammer():
        for _ in range(250):
            lock_lease.note_start_failure()

    workers = [threading.Thread(target=hammer) for _ in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert moved(before, lock_lease.stats())["start_failures"] == 8 * 250


def test_reading_the_counters_does_no_io():
    """The health endpoint publishes these and must stay free of store and file I/O (its
    contract: a cold start under a degraded store is unaffected). The positive control shows
    the instrument fires, so a zero means something."""
    me = threading.get_ident()
    counts = {"open": 0, "stat": 0, "socket": 0}
    real_open, real_stat, real_socket = builtins.open, os.stat, socket.socket

    def watch(name, fn):
        def inner(*a, **k):
            if threading.get_ident() == me:
                counts[name] += 1
            return fn(*a, **k)
        return inner

    builtins.open = watch("open", real_open)
    os.stat = watch("stat", real_stat)
    socket.socket = watch("socket", real_socket)
    try:
        for _ in range(50):
            lock_lease.stats()
        observed = dict(counts)
        counts.update(open=0, stat=0, socket=0)
        with builtins.open(__file__, "r", encoding="utf-8") as fh:
            fh.read(1)
        os.stat(__file__)
        control = dict(counts)
    finally:
        builtins.open, os.stat, socket.socket = real_open, real_stat, real_socket
    assert observed == {"open": 0, "stat": 0, "socket": 0}
    assert control["open"] >= 1 and control["stat"] >= 1
