"""The lock-lease renewal loop on its own () — no store, no AWS.

``core/scripts/lock_lease.py`` keeps one held lock alive while its holder is still inside
the critical section. This file pins the loop's contract with a fake ``renew_fn`` so every
branch is driven deterministically (Events and a 20 ms interval, no sleeping past a
deadline): renew while held, stop on release, surface a refusal exactly once, retry what a
retry can fix, give up out loud, cap a stuck holder, and never read a renewal that raced
the release as a lost lock.

The same loop wired into the own-cloud backend, against moto's real conditional-write
semantics, is test_owncloud_lock_lease_g115_11695.py.
"""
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


class Recorder:
    """A log sink that keeps what the lease said."""

    def __init__(self):
        self.lines = []

    def __call__(self, message):
        self.lines.append(message)


def wait_until(predicate, timeout=PATIENCE):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def make_lease(renew_fn, **kw):
    log = kw.pop("log", None) or Recorder()
    lease = LockLease(label="unit/test.lock", stale_seconds=1, renew_fn=renew_fn,
                      interval=kw.pop("interval", FAST), log=log, **kw)
    return lease, log


def finished_thread():
    """A thread that has already ended: an owner that left without releasing."""
    thread = threading.Thread(target=lambda: None)
    thread.start()
    thread.join()
    return thread


def parked_thread():
    """A live thread the test can end on demand: (thread, the event that ends it)."""
    end = threading.Event()
    thread = threading.Thread(target=end.wait, daemon=True)
    thread.start()
    return thread, end


# --- the loop while the lock is held -----------------------------------------

def test_renews_repeatedly_while_held_and_stays_silent():
    calls = []
    lease, log = make_lease(lambda: calls.append(1) or True)
    lease.start()
    try:
        assert wait_until(lambda: lease.renewals >= 3), "the lease never renewed"
    finally:
        lease.stop()
    assert lease.join(PATIENCE)
    assert not (lease.lost or lease.capped or lease.gave_up)
    assert log.lines == [], "a healthy lease must not speak"


def test_stop_ends_the_thread_and_no_renewal_follows():
    calls = []
    lease, _ = make_lease(lambda: calls.append(1) or True)
    lease.start()
    assert wait_until(lambda: len(calls) >= 1)
    lease.stop()
    assert lease.join(PATIENCE), "the lease thread outlived stop()"
    seen = len(calls)
    time.sleep(8 * FAST)
    assert len(calls) == seen, "a renewal fired after the release"
    assert lease.stopped


def test_stop_is_idempotent_and_safe_before_start():
    lease, _ = make_lease(lambda: True)
    lease.stop()
    lease.stop()
    assert lease.join(0.1)            # never started: nothing to wait for
    assert lease.stopped


def test_thread_is_a_named_daemon():
    lease, _ = make_lease(lambda: True)
    lease.start()
    try:
        thread = lease._thread
        assert thread.daemon, "a non-daemon lease would hold the interpreter open"
        assert thread.name.startswith("lock-lease:")
    finally:
        lease.stop()
        lease.join(PATIENCE)


# --- a renewal that races the release (the one that must not be misread) -----

def test_stop_does_not_wait_for_a_stuck_renewal_and_its_late_answer_is_dropped():
    entered, gate = threading.Event(), threading.Event()

    def stuck_then_refused():
        entered.set()
        gate.wait(PATIENCE)
        return False                 # would read as "lost" if the loop believed it

    lease, log = make_lease(stuck_then_refused)
    lease.start()
    assert entered.wait(PATIENCE), "the renewal never started"
    began = time.monotonic()
    lease.stop()
    assert time.monotonic() - began < 0.25, "stop() waited for the in-flight renewal"
    gate.set()
    assert lease.join(PATIENCE)
    assert not lease.lost, "a renewal racing the release was read as a lost lock"
    assert log.lines == [], "a release-race must not be reported"


def test_stop_during_a_failing_renewal_is_not_reported_as_an_error():
    entered, gate = threading.Event(), threading.Event()

    def stuck_then_raises():
        entered.set()
        gate.wait(PATIENCE)
        raise RuntimeError("the release deleted the row under us")

    lease, log = make_lease(stuck_then_raises)
    lease.start()
    assert entered.wait(PATIENCE)
    lease.stop()
    gate.set()
    assert lease.join(PATIENCE)
    assert lease.errors == 0 and log.lines == []


# --- refusal: the lock is someone else's now ---------------------------------

def test_a_refusal_is_surfaced_once_and_ends_the_lease():
    calls = []

    def second_call_refused():
        calls.append(1)
        return len(calls) < 2

    lease, log = make_lease(second_call_refused)
    lease.start()
    assert wait_until(lambda: lease.lost), "a refusal was not detected"
    assert lease.join(PATIENCE), "the lease kept running after a refusal"
    time.sleep(6 * FAST)
    assert len(calls) == 2, "the lease kept asking after a refusal that never heals"
    assert lease.renewals == 1
    assert len(log.lines) == 1 and "lost" in log.lines[0]
    assert "unit/test.lock" in log.lines[0]


# --- errors: retry what a retry can fix, give up loudly on the rest ----------

def test_one_transient_error_is_retried_and_reported_once():
    calls = []

    def first_call_fails():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("throttled")
        return True

    lease, log = make_lease(first_call_fails)
    lease.start()
    try:
        assert wait_until(lambda: lease.renewals >= 3), "the lease did not recover"
    finally:
        lease.stop()
    assert lease.join(PATIENCE)
    assert lease.errors == 1
    assert not (lease.lost or lease.gave_up)
    assert len(log.lines) == 1 and "renewal error" in log.lines[0]
    assert "throttled" in log.lines[0]


def test_persistent_errors_give_up_out_loud():
    calls = []

    def always_fails():
        calls.append(1)
        raise RuntimeError("endpoint unreachable")

    lease, log = make_lease(always_fails, max_consecutive_errors=3)
    lease.start()
    assert wait_until(lambda: lease.gave_up), "the lease retried forever"
    assert lease.join(PATIENCE)
    assert len(calls) == 3, "gave up at the wrong count"
    assert lease.errors == 3
    joined = "\n".join(log.lines)
    assert "renewal error" in joined and "giving up after 3" in joined
    assert not lease.lost


def test_an_error_run_is_reset_by_a_success():
    """Two failures, a success, two failures: never three in a row, so it must not give up."""
    script = iter([False, False, True, False, False])   # False = raise
    calls = []

    def scripted():
        calls.append(1)
        try:
            ok = next(script)
        except StopIteration:
            return True
        if not ok:
            raise RuntimeError("blip")
        return True

    lease, _ = make_lease(scripted, max_consecutive_errors=3)
    lease.start()
    try:
        assert wait_until(lambda: len(calls) >= 8)
    finally:
        lease.stop()
    assert lease.join(PATIENCE)
    assert not lease.gave_up, "non-consecutive errors were counted as consecutive"
    assert lease.errors == 4


# --- the cap: a stuck holder must not own the lock forever -------------------

def test_cap_stops_renewals_of_a_holder_that_is_stuck_not_slow():
    calls = []
    lease, log = make_lease(lambda: calls.append(1) or True, interval=0.03, max_hold=0.2)
    lease.start()
    assert wait_until(lambda: lease.capped), "the cap never fired"
    assert lease.join(PATIENCE)
    seen = len(calls)
    assert seen >= 1, "it should have renewed until the cap"
    time.sleep(0.15)
    assert len(calls) == seen, "renewals continued past the cap"
    assert len(log.lines) == 1 and "renewal stopped" in log.lines[0]


def test_a_cap_shorter_than_the_interval_never_renews():
    """The long-TTL lease-style lock (a store pass holding 30 minutes) has an interval
    far above the cap: it must be left exactly as it was, never renewed."""
    calls = []
    lease, _ = make_lease(lambda: calls.append(1) or True, interval=0.15, max_hold=0.05)
    lease.start()
    assert wait_until(lambda: lease.capped)
    assert lease.join(PATIENCE)
    assert calls == []


# --- the owner: a holder that is gone must not keep the lock to the cap -------

def test_a_live_owner_does_not_stop_the_renewals():
    owner, end = parked_thread()
    try:
        lease, log = make_lease(lambda: True, owner=owner)
        lease.start()
        try:
            assert wait_until(lambda: lease.renewals >= 3), "a live owner was not renewed for"
        finally:
            lease.stop()
        assert lease.join(PATIENCE)
        assert not lease.orphaned and log.lines == []
    finally:
        end.set()


def test_an_owner_gone_before_the_first_renewal_is_never_renewed_for():
    calls = []
    lease, log = make_lease(lambda: calls.append(1) or True, owner=finished_thread())
    lease.start()
    assert wait_until(lambda: lease.orphaned), "an owner that had ended was not noticed"
    assert lease.join(PATIENCE)
    assert calls == [] and lease.renewals == 0, "renewed for a holder that no longer exists"
    assert len(log.lines) == 1 and "owner thread ended" in log.lines[0]
    assert "unit/test.lock" in log.lines[0]
    assert not (lease.lost or lease.gave_up or lease.capped)


def test_an_owner_that_ends_mid_hold_stops_the_renewals():
    owner, end = parked_thread()
    calls = []
    lease, log = make_lease(lambda: calls.append(1) or True, owner=owner)
    lease.start()
    assert wait_until(lambda: len(calls) >= 3), "it never renewed while the owner lived"
    end.set()
    owner.join(PATIENCE)
    assert wait_until(lambda: lease.orphaned), "the owner's end was not noticed"
    assert lease.join(PATIENCE)
    seen = len(calls)
    time.sleep(6 * FAST)
    assert len(calls) == seen, "the lease kept renewing for a holder that had ended"
    assert len(log.lines) == 1 and "owner thread ended" in log.lines[0]


# --- the log sink must never be able to kill the lease -----------------------

def test_a_failing_log_sink_does_not_kill_the_lease():
    """The first error is the one the lease reports, so a sink that raises there would
    end the thread if it were not swallowed: the proof is that renewals CONTINUE."""
    def bad_log(_message):
        raise OSError("stderr is closed")

    calls = []

    def first_call_fails():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("throttled")
        return True

    lease = LockLease(label="unit/test.lock", stale_seconds=1, renew_fn=first_call_fails,
                      interval=FAST, log=bad_log).start()
    try:
        assert wait_until(lambda: lease.renewals >= 3), \
            "the lease thread died with the log sink"
    finally:
        lease.stop()
    assert lease.join(PATIENCE)


def test_default_sink_is_stderr(capsys):
    lease = LockLease(label="unit/test.lock", stale_seconds=1, renew_fn=lambda: False,
                      interval=FAST).start()
    assert wait_until(lambda: lease.lost)
    assert lease.join(PATIENCE)
    err = capsys.readouterr().err
    assert "[lock-lease]" in err and "lost" in err and "unit/test.lock" in err


# --- the arithmetic the TTL relies on ----------------------------------------

@pytest.mark.parametrize("stale,expected", [(30, 10.0), (10, 10 / 3.0), (60, 20.0), (120, 40.0)])
def test_interval_is_a_third_of_the_ttl(stale, expected):
    assert lock_lease.renew_interval(stale) == pytest.approx(expected)


@pytest.mark.parametrize("stale", [1, 5, 10, 30, 60, 600])
def test_two_renewals_fit_before_the_lock_can_be_taken(stale):
    """A late or failed first renewal still leaves a second chance inside the TTL."""
    assert 2 * lock_lease.renew_interval(stale) < stale


def test_interval_has_a_floor_so_a_tiny_ttl_cannot_spin():
    assert lock_lease.renew_interval(0.3) == lock_lease.MIN_INTERVAL_SECONDS


@pytest.mark.parametrize("value,expected", [
    (None, True), ("1", True), ("yes", True), ("", True),
    ("0", False), ("off", False), ("False", False), ("NO", False), (" 0 ", False),
])
def test_kill_switch(value, expected):
    env = {} if value is None else {lock_lease.ENV_ENABLE: value}
    assert lock_lease.enabled(env) is expected


@pytest.mark.parametrize("stale,env,expected", [
    (30, {}, True), (10, {}, True), (1, {}, True), (120, {}, True), (239, {}, True),
    (240, {}, False), (600, {}, False), (1800, {}, False),       # reaches the cap: needs none
    (0, {}, False), (-5, {}, False),                              # nothing to extend
    (30, {lock_lease.ENV_ENABLE: "0"}, False),                    # kill switch
    (59, {lock_lease.ENV_MAX_HOLD: "60"}, True),
    (60, {lock_lease.ENV_MAX_HOLD: "60"}, False),
    (100, {lock_lease.ENV_MAX_HOLD: "abc"}, True),                # malformed cap = default cap
    (300, {lock_lease.ENV_MAX_HOLD: "abc"}, False),
])
def test_worth_leasing(stale, env, expected):
    assert lock_lease.worth_leasing(stale, env) is expected


@pytest.mark.parametrize("value,expected", [
    (None, 240.0), ("30", 30.0), ("0.5", 0.5),
    ("abc", 240.0), ("0", 240.0), ("-5", 240.0), ("", 240.0),
])
def test_max_hold_override_never_disables_the_cap(value, expected):
    env = {} if value is None else {lock_lease.ENV_MAX_HOLD: value}
    assert lock_lease.max_hold_seconds(env) == expected


def test_the_hermetic_suites_pin_the_name_the_kill_switch_really_has():
    """conftest.py (pytest half) and run-invisible-suites.sh (the rest) switch the lease off
    for every hermetic test, by NAME: conftest keeps product imports out of collection, so
    it cannot take the name from ``ENV_ENABLE``. A rename here would leave both pinning
    nothing, and every test that walks away from a lock would again leave a renewer to touch
    (and print into) the next test, with nothing red to say why."""
    tests = Path(__file__).resolve().parent
    name = lock_lease.ENV_ENABLE
    assert f'os.environ["{name}"] = "0"' in (tests / "conftest.py").read_text(encoding="utf-8")
    assert f"export {name}=0" in (tests / "run-invisible-suites.sh").read_text(encoding="utf-8")
