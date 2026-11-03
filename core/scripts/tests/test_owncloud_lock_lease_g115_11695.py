"""The lock lease wired into the own-cloud backend (), against moto.

moto evaluates the same ConditionExpressions DynamoDB does, so the two properties that
matter most are judged by real semantics: a renewal never extends a lock that is not the
caller's and never re-creates one that was released.

THE CLOCK IS SCALED, AND THAT IS STATED HERE, NOT HIDDEN. The default lock TTL is 30 s and
the working-memory one 10 s, and a slow S3 call is allowed 120 s; a test that sat through
those would run for minutes. ``fast_clock(k)`` runs the clock the backend stamps TTLs with
k times faster and divides the lease's renewal cadence by the same k, so "a 30 s TTL" is
2 s of wall time and every ratio the lease depends on (interval = TTL / 3, a slow call
longer than the TTL) is unchanged. The unscaled claim, at the real default TTL, was
measured separately with ``demo`` runs recorded on g-115-11695, not asserted here.

The kill switch (``MIND_LOCK_LEASE_RENEW=0``) is the "before the fix" control: it gives
the lock exactly the behaviour it had before the lease existed, so the same scenario that
passes with the lease logs ``victim=self`` without it.

The renewal loop on its own, with a fake ``renew_fn``, is test_lock_lease_g115_11695.py.
"""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from botocore.exceptions import ClientError  # noqa: E402
from moto import mock_aws  # noqa: E402

import lock_lease  # noqa: E402
import owncloud_backend  # noqa: E402

BUCKET = "zds-data"
LOCKS = "example-lock-table"
SESSIONS = "example-sessions-table"
REGION = "us-east-2"
ENV_ID = "ayoai-mind"


@pytest.fixture(autouse=True)
def _default_machine_id(monkeypatch):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")


@pytest.fixture(autouse=True)
def _isolate_sync_manifest(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))


@pytest.fixture(autouse=True)
def _lease_env(monkeypatch):
    """Leases on and the cap at its default, whatever the box's own environment says."""
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "1")
    monkeypatch.delenv(lock_lease.ENV_MAX_HOLD, raising=False)


def _lease_threads():
    return [t for t in threading.enumerate() if t.name.startswith("lock-lease:")]


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        ddb.create_table(
            TableName=LOCKS,
            KeySchema=[{"AttributeName": "lock_key", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "lock_key", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        ddb.create_table(
            TableName=SESSIONS,
            KeySchema=[{"AttributeName": "session_key", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "session_key", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        made = []
        yield {"s3": s3, "ddb": ddb, "root": tmp_path, "made": made}
        # A test that failed before its release must not leave a renewer calling a store
        # that is about to stop existing: stop every lease the main thread still holds, and
        # wait for each to end while the mock is still up (stop() does not block).
        leases = [lease for backend in made for lease in list(backend._thread_leases().values())]
        for lease in leases:
            lease.stop()
        for lease in leases:
            lease.join(3)


def _backend(cloud, machine_id="m1", *, own_clients=False):
    """``own_clients`` gives the backend clients nobody else shares, for a test that
    wraps one of their methods."""
    from owncloud_backend import OwnCloudBackend
    s3, ddb = cloud["s3"], cloud["ddb"]
    if own_clients:
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
    backend = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, cache_root=cloud["root"],
        machine_id=machine_id, region=REGION, s3=s3, ddb=ddb)
    cloud["made"].append(backend)
    return backend


class ScaledTime:
    """The ``time`` module as owncloud_backend sees it, with ``time()`` running ``factor``
    times faster than the wall clock. Everything else passes straight through."""

    def __init__(self, factor):
        self._factor = factor
        self._t0 = time.time()

    def time(self):
        return self._t0 + (time.time() - self._t0) * self._factor

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def fast_clock(monkeypatch):
    def apply(factor):
        monkeypatch.setattr(owncloud_backend, "time", ScaledTime(factor))
        real_interval = lock_lease.renew_interval
        monkeypatch.setattr(lock_lease, "renew_interval",
                            lambda stale: real_interval(stale) / factor)
    return apply


def _wait_until(predicate, timeout=6.0, poll=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(poll)
    return predicate()


def _row(cloud, backend, lp):
    return cloud["ddb"].get_item(
        TableName=LOCKS, Key={"lock_key": {"S": backend._lock_key(lp)}}).get("Item")


def _ttl(cloud, backend, lp):
    return int(_row(cloud, backend, lp)["ttl"]["N"])


def _expire(cloud, backend, lp):
    """Make the lock's ttl look long past, with no sleeping: the stand-in for 'the holder
    stalled inside the critical section' (the recipe of test_lock_stale_break_g115_8536)."""
    cloud["ddb"].update_item(
        TableName=LOCKS, Key={"lock_key": {"S": backend._lock_key(lp)}},
        UpdateExpression="SET #t = :old", ExpressionAttributeNames={"#t": "ttl"},
        ExpressionAttributeValues={":old": {"N": str(int(time.time()) - 100)}})


def _poll_acquire(backend, lp, timeout, **kw):
    """True once ``backend`` gets the lock, trying every 50 ms for ``timeout`` wall seconds."""
    def attempt():
        try:
            backend.acquire_lock(lp, timeout=0, **kw)
            return True
        except TimeoutError:
            return False
    return _wait_until(attempt, timeout=timeout, poll=0.05)


# --- outcome 1: a slow call inside its timeout keeps the lock ----------------

def _slow_section(cloud, a, b, lp, *, stale, slow_seconds):
    """A holds ``lp`` across ONE slow S3 call of ``slow_seconds`` wall seconds while B
    probes for the lock the whole time. Returns how many times B got it."""
    gets, done = [], threading.Event()

    def probe():
        while not done.is_set():
            try:
                b.acquire_lock(lp, timeout=0)
            except TimeoutError:
                done.wait(0.1)
                continue
            gets.append(1)
            done.wait()                  # the thief keeps what it took until A is finished
            b.release_lock(lp)
            return

    real_put = a.s3.put_object

    def slow_put(**kw):
        time.sleep(slow_seconds)
        return real_put(**kw)

    a.s3.put_object = slow_put
    if stale is None:
        a.acquire_lock(lp)               # the DEFAULT ttl, as every plain caller gets it
    else:
        a.acquire_lock(lp, stale_seconds=stale)
    thief = threading.Thread(target=probe, daemon=True)
    thief.start()                        # only now: B must not win the first acquisition
    a.s3.put_object(Bucket=BUCKET, Key=f"{ENV_ID}/world/slow.dat", Body=b"payload")
    a.release_lock(lp)
    done.set()
    thief.join(10)
    return len(gets)


#: Both ttls come out at 2 s of wall time (renewals every 0.67 s), so the lease may be
#: stalled for over a second before a peer can take the lock: a margin a loaded box does
#: not eat. (At 1.2 s of wall time one run in five failed with every core oversubscribed.)
FACTOR = 15

#: (stale_seconds or None for the default, clock factor, the ttl in effect)
TTLS = [pytest.param(None, FACTOR, 30, id="default-30s-ttl"),
        pytest.param(10, 5, 10, id="working-memory-10s-ttl")]


@pytest.mark.parametrize("stale,factor,ttl", TTLS)
def test_a_slow_call_inside_its_timeout_holds_the_lock_to_completion(
        cloud, fast_clock, capsys, stale, factor, ttl):
    fast_clock(factor)
    a, b = _backend(cloud, "A", own_clients=True), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "slow.lock"

    stolen = _slow_section(cloud, a, b, lp, stale=stale, slow_seconds=1.5 * ttl / factor)

    err = capsys.readouterr().err
    assert stolen == 0, "a peer took the lock from a holder still inside its slow call"
    assert "victim=self" not in err, "the holder found its lock gone at release"
    assert "[lock-lease]" not in err, "a healthy lease must not speak"
    assert _row(cloud, a, lp) is None, "the release left the lock row behind"
    b.acquire_lock(lp, timeout=1)        # and the hand-off after the release still works
    b.release_lock(lp)


def test_the_lease_renews_under_a_policy_that_denies_update_item(cloud, fast_clock, capsys):
    """The lock table's access policy, as measured for a fleet box's principal, allows put and
    delete (what acquire and release use) and DENIES update. The first renewal was an update:
    every real renewal was refused ("renewal error ... AccessDeniedException", then "giving
    up") while every test against this fake, which allows every action, passed. So make
    update fail the way the policy does and require the slow holder to keep its lock anyway
    (g-115-11695; the lease counters found it)."""
    fast_clock(FACTOR)
    a, b = _backend(cloud, "A", own_clients=True), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "slow.lock"

    def denied(**kw):
        raise ClientError({"Error": {"Code": "AccessDeniedException",
                                     "Message": "not authorized to perform: dynamodb:UpdateItem"}},
                          "UpdateItem")

    a.ddb.update_item = denied
    stolen = _slow_section(cloud, a, b, lp, stale=None, slow_seconds=1.5 * 30 / FACTOR)

    err = capsys.readouterr().err
    assert stolen == 0, "the lease depends on an action the table's policy denies"
    assert "renewal error" not in err and "victim=self" not in err


def test_a_renewal_rewrites_the_row_it_found_and_nothing_else(cloud):
    """A renewal is a whole-row put, so it must write every attribute acquire wrote: an
    attribute added to acquire and missed here would be dropped at the first renewal."""
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    a.acquire_lock(lp)
    before = _row(cloud, a, lp)

    assert a._renew_lock_item(a._lock_key(lp), a._holder(), 30,
                              int(before["acquired_at"]["N"])) is True

    after = _row(cloud, a, lp)
    assert set(after) == set(before), "a renewal added or dropped a row attribute"
    assert after["holder"] == before["holder"] and after["acquired_at"] == before["acquired_at"]
    assert int(after["ttl"]["N"]) >= int(before["ttl"]["N"])
    a.release_lock(lp)


def test_the_lease_keeps_the_original_acquired_at_across_renewals(cloud, fast_clock, capsys):
    fast_clock(FACTOR)
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    a.acquire_lock(lp)
    first = _row(cloud, a, lp)

    assert _wait_until(lambda: _ttl(cloud, a, lp) > int(first["ttl"]["N"])), "it never renewed"
    assert _row(cloud, a, lp)["acquired_at"] == first["acquired_at"]
    a.release_lock(lp)
    capsys.readouterr()


@pytest.mark.parametrize("stale,factor,ttl", TTLS)
def test_the_same_scenario_without_the_lease_logs_the_victim_line(
        cloud, fast_clock, monkeypatch, capsys, stale, factor, ttl):
    """THE 'BEFORE THE FIX' CONTROL: with the kill switch the lock behaves as it did when
    the 82 victim lines were measured, so the scenario above must be able to fail."""
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "0")
    fast_clock(factor)
    a, b = _backend(cloud, "A", own_clients=True), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "slow.lock"

    stolen = _slow_section(cloud, a, b, lp, stale=stale, slow_seconds=1.5 * ttl / factor)

    err = capsys.readouterr().err
    assert stolen == 1, "the control never reproduced the steal, so the test above proves nothing"
    assert "[lock-stale-break] victim=self" in err
    assert not _lease_threads()


# --- a renewal is only ever the holder's own ---------------------------------

def test_a_renewal_never_extends_a_thiefs_lock_or_recreates_a_released_one(cloud, capsys):
    a, thief = _backend(cloud, "A"), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "r.lock"
    key = a._lock_key(lp)

    a.acquire_lock(lp)
    _expire(cloud, a, lp)
    thief.acquire_lock(lp, timeout=1, stale_seconds=3600)      # no lease: ttl >= the cap
    stolen = _row(cloud, thief, lp)
    assert stolen["holder"]["S"].startswith("B:")

    assert a._renew_lock_item(key, a._holder(), 30) is False, "A renewed a lock B holds"
    assert _row(cloud, thief, lp) == stolen, "an old holder changed the thief's row"

    thief.release_lock(lp)
    assert _row(cloud, thief, lp) is None
    assert a._renew_lock_item(key, a._holder(), 30) is False
    assert _row(cloud, thief, lp) is None, "a renewal re-created a lock that was released"

    a.release_lock(lp)                   # stops A's lease; the row is gone, so the delete says so
    capsys.readouterr()


def test_a_lock_stolen_anyway_is_reported_once_and_never_re_extended(cloud, fast_clock, capsys):
    """The lease cannot make a stolen lock A's again; it must say so and stop trying."""
    fast_clock(FACTOR)
    a, thief = _backend(cloud, "A"), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "r.lock"

    a.acquire_lock(lp)
    _expire(cloud, a, lp)
    thief.acquire_lock(lp, timeout=1, stale_seconds=3600)
    before = _row(cloud, thief, lp)

    seen = []

    def reported():
        seen.append(capsys.readouterr().err)
        return "lost: a peer holds the lock now" in "".join(seen)

    assert _wait_until(reported, timeout=4), "the lost lock was never reported"
    assert _wait_until(lambda: not _lease_threads()), "the lease kept running after the loss"
    assert _row(cloud, thief, lp) == before, "the old holder's lease touched the thief's row"
    assert "".join(seen).count("[lock-lease]") == 1

    a.release_lock(lp)                   # unchanged behaviour: the victim line, and B survives
    err = capsys.readouterr().err
    assert "victim=self" in err
    assert " lease=lost " in err, "the line did not say the lease had lost the lock"
    assert _row(cloud, thief, lp)["holder"]["S"].startswith("B:")


# --- release ends the lease --------------------------------------------------

def test_release_stops_the_renewals_and_nothing_follows_it(cloud, fast_clock, capsys):
    fast_clock(FACTOR)                   # a 30 s ttl is 2 s; renewals land every 0.67 s
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"

    a.acquire_lock(lp)
    first = _ttl(cloud, a, lp)
    assert _wait_until(lambda: _ttl(cloud, a, lp) > first), "the lease never renewed the ttl"
    assert len(_lease_threads()) == 1

    a.release_lock(lp)
    assert _row(cloud, a, lp) is None
    assert _wait_until(lambda: not _lease_threads()), "the lease thread outlived the release"
    time.sleep(1.5)                      # over two renewal intervals
    assert _row(cloud, a, lp) is None, "a renewal followed the release and re-created the lock"
    assert "[lock-lease]" not in capsys.readouterr().err


def test_many_short_holds_leave_no_thread_behind(cloud):
    a = _backend(cloud, "A")
    before = set(_lease_threads())
    for i in range(30):
        lp = cloud["root"] / "world" / f"burst-{i % 3}.lock"
        a.acquire_lock(lp)
        a.release_lock(lp)
    assert _wait_until(lambda: not (set(_lease_threads()) - before)), \
        "lease threads survived their holds"
    assert not a._thread_leases()


def test_only_the_thread_that_took_a_lock_can_stop_its_lease(cloud, fast_clock, capsys):
    """The holder id ends in the thread id, so another thread's release cannot delete the
    row; it must not be able to stop the holder's lease either."""
    fast_clock(FACTOR)
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    a.acquire_lock(lp)

    foreign = threading.Thread(target=lambda: a.release_lock(lp))
    foreign.start()
    foreign.join()

    assert _row(cloud, a, lp)["holder"]["S"].startswith("A:"), "a foreign release took the row"
    first = _ttl(cloud, a, lp)
    assert _wait_until(lambda: _ttl(cloud, a, lp) > first), \
        "a foreign release stopped the holder's lease"
    a.release_lock(lp)
    assert _row(cloud, a, lp) is None
    capsys.readouterr()


# --- failure modes -----------------------------------------------------------

def test_a_transient_renewal_failure_is_retried_and_the_lock_survives(cloud, fast_clock, capsys):
    fast_clock(FACTOR)
    a = _backend(cloud, "A", own_clients=True)
    lp = cloud["root"] / "world" / "r.lock"
    real_put, calls = a.ddb.put_item, []

    def flaky(**kw):
        if kw.get("ConditionExpression") == "holder = :me":      # a renewal, not the acquire
            calls.append(1)
            if len(calls) == 1:
                raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException",
                                             "Message": "throttled"}}, "PutItem")
        return real_put(**kw)

    a.ddb.put_item = flaky
    a.acquire_lock(lp)
    first = _ttl(cloud, a, lp)
    assert _wait_until(lambda: len(calls) >= 3), "the lease stopped after one failure"
    assert _wait_until(lambda: _ttl(cloud, a, lp) > first), "the retry never extended the ttl"

    a.release_lock(lp)
    err = capsys.readouterr().err
    assert err.count("renewal error") == 1 and "ProvisionedThroughputExceeded" in err
    assert "victim=self" not in err and "lost: a peer holds the lock now" not in err
    assert _wait_until(lambda: not _lease_threads())


def test_a_holder_stuck_past_the_cap_stops_being_renewed(cloud, monkeypatch, capsys):
    """A wedged holder must not own the lock for ever: past the cap the renewals stop and
    the row expires like any other. Real time: the cap is 2 s, the ttl 1 s."""
    monkeypatch.setenv(lock_lease.ENV_MAX_HOLD, "2")
    a, b = _backend(cloud, "A"), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "r.lock"

    a.acquire_lock(lp, stale_seconds=1)
    assert _poll_acquire(b, lp, timeout=10), "the lock was still held long after the cap"

    assert "held 2s: renewal stopped" in capsys.readouterr().err
    b.release_lock(lp)
    a.release_lock(lp)
    capsys.readouterr()


def test_a_lock_leaked_by_a_thread_that_ended_expires_instead_of_being_renewed(
        cloud, fast_clock, capsys):
    """The daemon's request threads end with their request. A lock one of them leaked must
    expire in its ttl, as it did before leases, not be held to the cap."""
    fast_clock(FACTOR)
    a, b = _backend(cloud, "A"), _backend(cloud, "B")
    lp = cloud["root"] / "world" / "r.lock"

    leaker = threading.Thread(target=lambda: a.acquire_lock(lp))
    leaker.start()
    leaker.join()

    assert _poll_acquire(b, lp, timeout=5), "a leaked lock was held after its thread ended"
    assert "owner thread ended" in capsys.readouterr().err
    b.release_lock(lp)
    assert _wait_until(lambda: not _lease_threads()), "the orphaned lease thread never ended"


def test_taking_a_lock_again_without_releasing_it_stops_the_old_lease(cloud):
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    key = a._lock_key(lp)

    a.acquire_lock(lp)
    first = a._thread_leases()[key]
    cloud["ddb"].delete_item(TableName=LOCKS, Key={"lock_key": {"S": key}})
    a.acquire_lock(lp)

    assert first.stopped, "the old lease kept running beside the new one"
    assert a._thread_leases()[key] is not first
    a.release_lock(lp)
    assert not a._thread_leases()


# --- what a waiter sees ------------------------------------------------------

@pytest.mark.parametrize("leased", [True, False], ids=["leased", "kill-switch-control"])
def test_a_waiter_behind_a_live_holder_waits_instead_of_taking_its_lock(
        cloud, monkeypatch, capsys, leased):
    """The waiter-visible change, pinned. Same-process callers stand in _write_queue and take
    the TURN once the holder has held past hold_stale (= the ttl). Without the lease the backend
    lock has lapsed by then as well, so the waiter takes it too and two writers are inside the
    critical section at once (the control). With it the row is kept fresh: the waiter has the
    turn but WAITS at the backend until the holder releases. Real time: ttl 2 s, holder in the
    section for 4 s."""
    import _fileops
    import _write_queue
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "1" if leased else "0")
    be = _backend(cloud, "A")
    monkeypatch.setattr(_fileops, "_lock_backend", lambda: be)
    # A stolen turn appends a line to the box's real, machine-local queue telemetry.
    monkeypatch.setattr(_write_queue, "_telemetry", lambda *args, **fields: None)
    lp = cloud["root"] / "world" / "q.lock"
    stolen_before = _write_queue.metrics_snapshot()["global"]["turns_stolen"]
    holder_in, seen = threading.Event(), {}

    def waiter():
        holder_in.wait(5)
        _fileops.acquire_lock(lp, timeout=8, stale_seconds=2)    # queues behind the holder
        seen["waiter_in"] = time.monotonic()
        _fileops.release_lock(lp)

    thread = threading.Thread(target=waiter)
    thread.start()
    _fileops.acquire_lock(lp, timeout=8, stale_seconds=2)
    holder_in.set()
    time.sleep(4.0)                      # twice the ttl and past the queue's hold_stale
    seen["holder_out"] = time.monotonic()
    _fileops.release_lock(lp)
    thread.join(15)

    err = capsys.readouterr().err
    assert not thread.is_alive(), "the waiter never got the lock after the holder released"
    assert _write_queue.metrics_snapshot()["global"]["turns_stolen"] > stolen_before, \
        "the queue turn was never stolen, so this test did not exercise the interplay"
    if leased:
        assert seen["waiter_in"] >= seen["holder_out"], \
            "the waiter was inside the critical section while the holder was still in it"
        assert "victim=self" not in err
    else:
        assert seen["waiter_in"] < seen["holder_out"], \
            "control: with no lease the waiter should already have been inside the section"
        assert "victim=self" in err
    assert _row(cloud, be, lp) is None
    assert _wait_until(lambda: not _lease_threads())


def test_a_waiter_that_stole_the_turn_and_timed_out_leaves_the_path_usable(
        cloud, monkeypatch, capsys):
    """The other end of the same interplay. The thief of the queue turn waits at the backend
    for a lock that is now kept alive and gives up at its own timeout. That path always
    existed; the lease makes it the common one, so the turn must come back with the error and
    the holder must be left alone. Waiter: stale 1 s (so it takes the turn after ~1 s) and a
    2 s timeout. Holder: ttl 2 s, in the section for 4.5 s."""
    import _fileops
    import _write_queue
    be = _backend(cloud, "A")
    monkeypatch.setattr(_fileops, "_lock_backend", lambda: be)
    monkeypatch.setattr(_write_queue, "_telemetry", lambda *args, **fields: None)
    lp = cloud["root"] / "world" / "q-timeout.lock"
    stolen_before = _write_queue.metrics_snapshot()["global"]["turns_stolen"]
    seen = {}

    def waiter():
        try:
            _fileops.acquire_lock(lp, timeout=2, stale_seconds=1)
            seen["got"] = True
            _fileops.release_lock(lp)
        except TimeoutError as e:
            seen["error"] = str(e)

    _fileops.acquire_lock(lp, timeout=8, stale_seconds=2)
    holder = be._holder()
    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(4.5)
    thread.join(10)

    assert not thread.is_alive()
    assert "got" not in seen, "the waiter took a lock a live holder was still working under"
    assert "Could not acquire lock" in seen.get("error", ""), seen
    assert _write_queue.metrics_snapshot()["global"]["turns_stolen"] > stolen_before
    assert _row(cloud, be, lp)["holder"]["S"] == holder, "the failed waiter disturbed the holder's row"

    _fileops.release_lock(lp)
    assert "victim=self" not in capsys.readouterr().err
    assert _row(cloud, be, lp) is None
    started = time.monotonic()
    _fileops.acquire_lock(lp, timeout=2, stale_seconds=2)        # the queue is not wedged
    _fileops.release_lock(lp)
    assert time.monotonic() - started < 1.0
    assert _wait_until(lambda: not _lease_threads())


# --- when there is no lease --------------------------------------------------

def test_a_ttl_that_reaches_the_cap_and_the_kill_switch_start_no_lease(cloud, monkeypatch):
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    before = set(_lease_threads())

    a.acquire_lock(lp, stale_seconds=3600)              # lease-style: already past the cap
    assert not (set(_lease_threads()) - before) and not a._thread_leases()
    a.release_lock(lp)

    monkeypatch.setenv(lock_lease.ENV_ENABLE, "0")
    a.acquire_lock(lp, stale_seconds=30)
    assert not (set(_lease_threads()) - before) and not a._thread_leases()
    a.release_lock(lp)

    monkeypatch.setenv(lock_lease.ENV_ENABLE, "1")      # the positive control
    a.acquire_lock(lp, stale_seconds=30)
    assert len(set(_lease_threads()) - before) == 1 and len(a._thread_leases()) == 1
    a.release_lock(lp)
    assert _wait_until(lambda: not (set(_lease_threads()) - before))


def test_a_lease_that_cannot_start_does_not_fail_the_acquire(cloud, monkeypatch, capsys):
    def no_thread(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(lock_lease.LockLease, "start", no_thread)
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "r.lock"
    failures_before = lock_lease.stats()["start_failures"]

    a.acquire_lock(lp)                                   # must not raise
    assert _row(cloud, a, lp)["holder"]["S"].startswith("A:")
    assert "[lock-lease] could not start" in capsys.readouterr().err
    assert lock_lease.stats()["start_failures"] == failures_before + 1   # counted, not only said
    assert not a._thread_leases()
    a.release_lock(lp)
    assert _row(cloud, a, lp) is None


# --- the victim line says what is known (outcome 2) --------------------------

def _the_victim_line(capsys):
    lines = [ln for ln in capsys.readouterr().err.splitlines()
             if "[lock-stale-break] victim=self" in ln]
    assert len(lines) == 1, f"expected exactly one victim line, got {lines!r}"
    return lines[0]


def _lose_the_row(cloud, backend, lp, how):
    """The row stops being the caller's: ``taken`` (a peer holds it now) or ``deleted``
    (absent, which the release's ``holder = :me`` condition cannot tell from taken)."""
    if how == "taken":
        _expire(cloud, backend, lp)
        _backend(cloud, "B").acquire_lock(lp, timeout=1, stale_seconds=3600)    # no lease
    else:
        cloud["ddb"].delete_item(
            TableName=LOCKS, Key={"lock_key": {"S": backend._lock_key(lp)}})


@pytest.mark.parametrize("how", ["taken", "deleted"])
def test_the_victim_line_keeps_its_fields_and_claims_only_what_is_known(
        cloud, monkeypatch, capsys, how):
    monkeypatch.setenv(lock_lease.ENV_ENABLE, "0")
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "v.lock"
    a.acquire_lock(lp)
    _lose_the_row(cloud, a, lp, how)
    capsys.readouterr()

    a.release_lock(lp)

    line = _the_victim_line(capsys)
    # the prefix a grep on the line keys on, unchanged but for the lease field
    assert f"victim=self lock_key={a._lock_key(lp)} holder={a._holder()} lease=none" in line
    assert "the lock row was no longer ours at release" in line
    assert "A fenced write (If-Match) re-ran or merged on its 412" in line
    assert ("an unfenced write (raw local, write-all on a cold fence) "
            "may have been a lost update") in line
    assert "g-115-8536" in line and "g-115-11695" in line
    assert "peer stole the lock" not in line, "the line asserts a steal it cannot know"
    assert "our RMW may be a lost update" not in line, "the line calls every write lost"


@pytest.mark.parametrize("flag", ["lost", "capped", "gave_up", "orphaned", None],
                         ids=["lost", "capped", "gave_up", "orphaned", "running"])
def test_the_victim_line_names_what_the_lease_did(cloud, capsys, flag):
    a = _backend(cloud, "A")
    lp = cloud["root"] / "world" / "v.lock"
    a.acquire_lock(lp)
    if flag is not None:
        setattr(a._thread_leases()[a._lock_key(lp)], flag, True)   # the lease's own record
    _lose_the_row(cloud, a, lp, "deleted")
    capsys.readouterr()

    a.release_lock(lp)

    assert f" lease={flag or 'running'} " in _the_victim_line(capsys)
    assert _wait_until(lambda: not _lease_threads())
