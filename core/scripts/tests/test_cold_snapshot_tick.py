"""Tests for cold-snapshot-tick.py () — the fleet-wide cadence tick
that replaced recurring goal g-115-4317.

Hermetic: no S3, no daemon, no real snapshot. `decide()` is a pure function of
(marker age, marker body, interval, stuck ceiling), so the cadence contract is
tested directly; the backend-touching paths are covered through a stub backend.

The property that matters is NOT "does it fire weekly" — it is "does exactly ONE
box fire per interval". That is carried entirely by the shared marker: a claim
write makes every other box read `fresh` and stand down. So the tests that earn
their keep are the ones pinning what happens when the marker says something
unexpected — absent, mid-run, stuck — because those are the states where a naive
implementation either fires 5x or silently stops firing at all.
"""
import datetime as dt
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("cold_snapshot_tick", "cold-snapshot-tick.py")

WEEK = 168 * 3600.0
STUCK = 2 * 3600.0


# ---- decide(): the cadence contract ----------------------------------------

def test_absent_marker_is_due():
    """First run ever, on any box: nothing has claimed the interval."""
    v = TICK.decide(None, None, WEEK, STUCK)
    assert v["due"] is True
    assert v["reason"] == "no-marker"
    assert v["stuck"] is False


def test_elapsed_interval_is_due():
    v = TICK.decide(WEEK + 60, {"status": "ok"}, WEEK, STUCK)
    assert v["due"] is True
    assert v["reason"].startswith("interval-elapsed")
    assert v["stuck"] is False


def test_fresh_marker_is_not_due():
    """The whole point: a partner box already claimed this interval."""
    v = TICK.decide(3600.0, {"status": "ok"}, WEEK, STUCK)
    assert v["due"] is False
    assert v["reason"].startswith("fresh")


def test_boundary_exactly_at_interval_is_due():
    """>= not >: at exactly one interval the next snapshot is owed."""
    assert TICK.decide(WEEK, {"status": "ok"}, WEEK, STUCK)["due"] is True


def test_in_progress_run_does_not_double_fire():
    """A claim younger than the stuck ceiling is a RUNNING peer, not a corpse.

    This is the case that makes claim-before-run safe: the marker is written
    seconds before a multi-minute snapshot, and every other box must read it as
    a live claim rather than as an interval that never completed.
    """
    v = TICK.decide(120.0, {"status": "running"}, WEEK, STUCK)
    assert v["due"] is False
    assert v["stuck"] is False


def test_stuck_claim_refires_and_reports_stuck():
    """A claim still `running` past the ceiling means that run died.

    Without this branch, claiming first would silently skip an entire interval
    whenever a run crashed after the claim — a backup that stops running without
    saying so, which is the exact failure the lane exists to prevent.
    """
    v = TICK.decide(STUCK + 1, {"status": "running"}, WEEK, STUCK)
    assert v["due"] is True
    assert v["stuck"] is True
    assert v["reason"].startswith("prior-run-stuck")


def test_stuck_only_applies_to_running_status():
    """A completed run is never `stuck`, however old it is (within interval)."""
    v = TICK.decide(STUCK + 1, {"status": "ok"}, WEEK, STUCK)
    assert v["due"] is False
    assert v["stuck"] is False


def test_unreadable_body_falls_back_to_time_only():
    """An empty/unparseable body must not resurrect a claimed interval.

    `_read_marker` maps a bad body to {}, so the decision degrades to pure
    age-vs-interval — the claim write still protects the fleet from double-firing.
    """
    assert TICK.decide(3600.0, {}, WEEK, STUCK)["due"] is False
    assert TICK.decide(WEEK + 1, {}, WEEK, STUCK)["due"] is True


# ---- marker key + backend gating -------------------------------------------

class _StubBackend:
    env_id = "test-env"
    bucket = "test-bucket"
    s3 = object()

    def _customer_prefix(self):
        return "cust/"


def test_marker_key_is_one_fixed_key_under_the_env_prefix():
    """One fixed key, beside the snapshots, inside the env root.

    Fixed because ListBucket is DENIED to this principal: the cadence cannot be
    derived by enumerating snapshot keys, so it must be readable at a key known
    without a listing.
    """
    key = TICK._marker_key(_StubBackend(), "cold-snapshots")
    assert key == "cust/test-env/cold-snapshots/_last-run.json"


def test_local_backend_is_a_silent_no_op(monkeypatch, capsys):
    """No object store means no remote retention clock to protect against.

    Same call cold_snapshot.py makes with its `skipped-local-backend` verdict —
    and load-bearing for every test box, which pins STORAGE_BACKEND=local.
    """
    monkeypatch.setattr(TICK, "_backend", lambda: None)
    args = TICK.argparse.Namespace(prefix="cold-snapshots", dry_run=False, run=False)
    assert TICK.do_tick(args) == 0
    assert capsys.readouterr().out == ""


def test_tick_never_raises_into_its_caller(monkeypatch):
    """Fail-open is the contract: this runs inside productivity-check.

    A cadence tick that aborts the close phase would cost far more than a missed
    snapshot, so every error path returns 0.
    """
    def _boom():
        raise RuntimeError("backend exploded")
    monkeypatch.setattr(TICK, "_backend", _boom)
    monkeypatch.setattr(TICK.sys, "argv", ["cold-snapshot-tick.py"])
    assert TICK.main() == 0


# ---- interval override ------------------------------------------------------

def test_interval_env_override(monkeypatch):
    monkeypatch.setenv("COLD_SNAPSHOT_INTERVAL_HOURS", "24")
    assert TICK._hours_env("COLD_SNAPSHOT_INTERVAL_HOURS", 168.0) == 24.0


def test_interval_override_rejects_garbage_and_zero(monkeypatch):
    """A malformed override must not disable the cadence or fire it every tick."""
    monkeypatch.setenv("COLD_SNAPSHOT_INTERVAL_HOURS", "not-a-number")
    assert TICK._hours_env("COLD_SNAPSHOT_INTERVAL_HOURS", 168.0) == 168.0
    monkeypatch.setenv("COLD_SNAPSHOT_INTERVAL_HOURS", "0")
    assert TICK._hours_env("COLD_SNAPSHOT_INTERVAL_HOURS", 168.0) == 168.0


# ---- dedup gate: fail direction ---------------------------------------------

def test_dedup_gate_fails_closed_when_no_queue_is_readable(monkeypatch):
    """An ABSENT queue file must suppress, not permit.

    A missing path raises nothing, so an exception-only net leaves this case
    failing OPEN while the docstring promises CLOSED. Under own-cloud the local
    tree is a read-through cache (guard-980), so "not on this box" is an
    ordinary state, not a fault — the miss is reachable. Found by the g-115-5279
    fresh-eyes pass, which pointed both queues at nonexistent paths and got
    False back.
    """
    monkeypatch.setattr(TICK, "WORLD_DIR", "/nonexistent-world-xyz")
    monkeypatch.setattr(TICK, "AGENT_DIR", "/nonexistent-agent-xyz")
    assert TICK._recent_investigate_exists() is True


def test_dedup_gate_fails_closed_when_paths_unresolvable(monkeypatch):
    monkeypatch.setattr(TICK, "WORLD_DIR", None)
    monkeypatch.setattr(TICK, "AGENT_DIR", None)
    assert TICK._recent_investigate_exists() is True


def test_dedup_gate_permits_when_a_queue_was_actually_read(tmp_path, monkeypatch):
    """The positive control: a readable queue with no match must return False.

    Without this, the fix above could be satisfied by returning True always —
    which would silence the Investigate the lane exists to raise.
    """
    (tmp_path / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-999", "goals": [
            {"id": "g-999-01", "origin_signal": "idea:unrelated", "status": "pending"}]}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(TICK, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(TICK, "AGENT_DIR", None)
    assert TICK._recent_investigate_exists() is False


def test_dedup_gate_suppresses_on_open_duplicate(tmp_path, monkeypatch):
    (tmp_path / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-999", "goals": [
            {"id": "g-999-02", "origin_signal": TICK.ORIGIN_SIGNAL,
             "status": "pending"}]}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(TICK, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(TICK, "AGENT_DIR", None)
    assert TICK._recent_investigate_exists() is True


# ---- wall-clock bound on --tick () -------------------------------
#
# iteration-close.sh WAITS for this process. The object-store client's connect,
# read and retry limits bound each socket operation, not the call: at the
# backend's own Config one stalled marker read measured 44 s against an address
# that never completes the connect and 126 s against an endpoint that accepts
# and never answers, and an endpoint that trickles bytes inside the read timeout
# is bounded by neither. So the tick carries its own ceiling, TICK_DEADLINE_S.

class _SilentServer:
    """Accepts connections and never answers, so a read against it ends only on a timeout."""

    def __init__(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(16)
        self.port = self._srv.getsockname()[1]
        self._held = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self._srv.accept()
            except OSError:
                return
            self._held.append(conn)

    def close(self):
        # Lets a call abandoned mid-read fail fast instead of lingering to its own timeout.
        self._srv.close()
        for conn in self._held:
            try:
                conn.close()
            except OSError:
                pass


# Child process: a real botocore client built with the backend's own Config
# (owncloud_backend.py: 10 s connect, 30 s read, 3 retries) aimed at the silent
# socket, standing in for the marker backend. Nothing in the call that hangs is mocked.
_STALLED_TICK = '''
import importlib.util, sys
import boto3
from botocore.config import Config
spec = importlib.util.spec_from_file_location("cold_snapshot_tick", sys.argv[1])
tick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tick)
class _Backend:
    env_id = "test-env"
    bucket = "test-bucket"
    def _customer_prefix(self):
        return "cust/"
backend = _Backend()
backend.s3 = boto3.client(
    "s3", endpoint_url="http://127.0.0.1:" + sys.argv[2], region_name="us-east-1",
    aws_access_key_id="x", aws_secret_access_key="x",
    config=Config(retries={"max_attempts": 3, "mode": "standard"},
                  connect_timeout=10.0, read_timeout=30.0))
tick._backend = lambda: backend
tick.TICK_DEADLINE_S = float(sys.argv[3])
sys.argv = ["cold-snapshot-tick.py", "--tick"]
sys.exit(tick.main())
'''


def test_tick_returns_inside_its_ceiling_when_the_marker_read_never_answers():
    """The literal condition: the marker read hangs, the tick still exits 0 in bounded time.

    Red on a tick with no ceiling: the child is still blocked in the read when the
    20 s guard fires (the backend's own limits would let it run ~126 s).
    """
    pytest.importorskip("boto3")
    ceiling = 1.5
    server = _SilentServer()
    try:
        try:
            proc = subprocess.run(
                [sys.executable, "-c", _STALLED_TICK, str(SCRIPTS / "cold-snapshot-tick.py"),
                 str(server.port), str(ceiling)],
                capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail(f"the tick was still blocked 20 s after its {ceiling}s ceiling")
    finally:
        server.close()
    assert proc.returncode == 0, proc.stderr
    bound_lines = [ln for ln in proc.stderr.splitlines() if "wall-clock bound" in ln]
    assert len(bound_lines) == 1, proc.stderr
    assert bound_lines[0].startswith("[cold-snapshot-tick]") and "1.5s" in bound_lines[0]


def test_a_blocked_tick_is_cut_at_the_ceiling_with_one_stderr_line(monkeypatch, capsys):
    release = threading.Event()

    def blocked(args):
        release.wait(5)
        return 0

    monkeypatch.setattr(TICK, "do_tick", blocked)
    monkeypatch.setattr(TICK, "TICK_DEADLINE_S", 0.3, raising=False)
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", "--tick"])
    try:
        t0 = time.monotonic()
        rc = TICK.main()
        elapsed = time.monotonic() - t0
    finally:
        release.set()
    assert rc == 0
    assert 0.25 <= elapsed < 3, elapsed
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("[cold-snapshot-tick]") and "0.3s wall-clock bound" in lines[0]


def test_a_tick_that_raises_inside_the_ceiling_still_fails_open_with_its_own_line(monkeypatch, capsys):
    """do_tick runs on a worker thread; its exception must still reach main()'s handler.

    A wrapper that absorbs the callee's exception shrinks the caller's try/except
    extent: the original line would vanish, or the failure would escape main().
    """
    def boom(args):
        raise RuntimeError("boom")

    monkeypatch.setattr(TICK, "do_tick", boom)
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", "--tick"])
    assert TICK.main() == 0
    assert capsys.readouterr().err == "[cold-snapshot-tick] boom\n"


def test_a_tick_that_finishes_inside_the_ceiling_passes_its_result_through(monkeypatch, capsys):
    monkeypatch.setattr(TICK, "do_tick", lambda args: 7)
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", "--tick"])
    assert TICK.main() == 7
    assert capsys.readouterr().err == ""


def test_the_detached_run_leg_is_not_under_the_tick_ceiling(monkeypatch, capsys):
    """--run IS the multi-minute snapshot; cutting it at the tick's ceiling would abandon an upload."""
    def slow_run(args):
        time.sleep(0.6)
        return 5

    monkeypatch.setattr(TICK, "do_run", slow_run)
    monkeypatch.setattr(TICK, "TICK_DEADLINE_S", 0.2, raising=False)
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", "--run"])
    assert TICK.main() == 5
    assert capsys.readouterr().err == ""


def test_close_comment_names_the_ceiling_that_makes_returns_immediately_true():
    """'Returns immediately' holds only up to the ceiling; a comment that drops it invites the next unbounded edit."""
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    idx = src.index("Returns immediately")
    assert "TICK_DEADLINE_S" in src[idx:idx + 600], (
        "the iteration-close.sh comment claims the tick 'Returns immediately' without "
        "naming the TICK_DEADLINE_S ceiling that makes it true (g-115-12917)")


# ---- wiring: the trigger half of the integration path -----------------------

def test_tick_is_wired_into_iteration_close():
    """The tick must actually be invoked from the close phase.

    Every test above proves the handler behaves; none proves it ever RUNS. That
    gap is this framework's most expensive recurring defect — pre-edit-context-gate.sh
    was 100% inert for 59 days while hand-testing green, and was declared fixed
    twice while still inert. A unit-tested script nobody calls is indistinguishable
    from no script at all, and it fails silently and upward.

    Asserted here rather than as a /verify-learning grep because a suite-collected
    test has strictly more power and runs on every full-suite invocation.
    """
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    assert "cold-snapshot-tick.py" in src, (
        "cold-snapshot-tick.py is no longer invoked from iteration-close.sh — "
        "the weekly retention-immune backup has no trigger (g-115-5279)")
    line = next(ln for ln in src.splitlines() if "cold-snapshot-tick.py" in ln
                and not ln.lstrip().startswith("#"))
    assert "--tick" in line or "--tick" in src, "invoked without --tick"


def test_tick_invocation_is_fail_open():
    """The tick must never abort the close phase it runs inside.

    Its neighbours all end in `|| true` for the same reason: a telemetry or
    backup miss is cheap, and a close phase that aborts is not.
    """
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    idx = src.index("cold-snapshot-tick.py")
    window = src[idx:idx + 300]
    assert "|| true" in window, (
        "the cold-snapshot tick invocation lost its `|| true` — a failing tick "
        "would now abort productivity-check")
    assert "iteration-close-stderr.log" in window, (
        "tick stderr is no longer routed to the diagnostic log")


# ---- read path --------------------------------------------------------------

def test_read_marker_absent_returns_none(monkeypatch):
    """A 404 is 'never claimed', not an error — it must not abort the tick."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from botocore.exceptions import ClientError

    class _S3:
        def get_object(self, **kw):
            raise ClientError({"Error": {"Code": "404"}}, "GetObject")

    class _B(_StubBackend):
        s3 = _S3()

    age, body = TICK._read_marker(_B(), "k")
    assert age is None and body is None


def test_read_marker_returns_age_and_body():
    pytest.importorskip("botocore")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    class _Body:
        @staticmethod
        def read():
            return json.dumps({"status": "ok", "verdict": "ok"}).encode()

    class _S3:
        def get_object(self, **kw):
            return {"LastModified": dt.datetime.now(dt.timezone.utc)
                    - dt.timedelta(hours=3), "Body": _Body()}

    class _B(_StubBackend):
        s3 = _S3()

    age, body = TICK._read_marker(_B(), "k")
    assert 3 * 3600 - 60 < age < 3 * 3600 + 60
    assert body["status"] == "ok"


# ---- the marker follows the archive () ------------------------------

def _live_backend():
    class _B:
        s3 = object()
    return _B()


def _wire(monkeypatch, target_mode, pinned=None):
    import types
    live = _live_backend()
    fake_cs = types.SimpleNamespace(
        resolve_cold_target=lambda env: {"mode": target_mode},
        build_cold_backend=lambda target: pinned)
    fake_sb = types.SimpleNamespace(get_backend=lambda: live)
    monkeypatch.setitem(__import__("sys").modules, "cold_snapshot", fake_cs)
    monkeypatch.setitem(__import__("sys").modules, "storage_backend", fake_sb)
    return live


def test_backend_uses_the_pinned_target_so_the_marker_lives_with_the_archive(monkeypatch):
    pinned = object()
    _wire(monkeypatch, "pinned", pinned)
    assert TICK._backend() is pinned


def test_backend_keeps_the_live_store_for_the_marker_when_the_target_is_refused(monkeypatch):
    """A refused target must NOT read as 'no object store': the cadence has to
    keep firing so the run itself refuses loudly and files the Investigate."""
    live = _wire(monkeypatch, "refused")
    assert TICK._backend() is live


def test_backend_shares_the_live_store_pre_cutover(monkeypatch):
    live = _wire(monkeypatch, "live")
    assert TICK._backend() is live


# ---- the detector: assess() and --check () ------------------------
#
# decide() answers "should the tick fire now". These pin the other question, "is the
# snapshot being taken", for the three modes the tick cannot report on itself:
# (b) a stuck running claim, (c) no run for far too long, (d) an unreadable marker.

DAY = 24 * 3600.0
OVERDUE = 36 * 3600.0


def _assess(age, body, read_error=None, overdue=OVERDUE):
    return TICK.assess(age, body, DAY, STUCK, overdue, read_error)


def test_assess_on_cadence_is_healthy():
    v = _assess(7.3 * 3600, {"status": "ok", "verdict": "ok"})
    assert (v["state"], v["healthy"]) == ("on-cadence", True)


def test_assess_a_healthy_fleet_never_reads_overdue():
    """The headroom the default threshold claims, pinned at the measured maximum.

    Measured 2026-10-29 from the marker's own version list: 15 consecutive daily
    claims, each landing 24.0 to 24.64 h after the previous run finished. A marker
    that old is the NORMAL moment before the next claim, so it must read healthy
    (guard-5202: an overdue-detector denominated by a number the fleet never meets
    is a standing false alarm).
    """
    assert _assess(24.64 * 3600, {"status": "ok"})["healthy"] is True


def test_assess_overdue_boundary_is_inclusive():
    assert _assess(OVERDUE - 1, {"status": "ok"})["state"] == "on-cadence"
    v = _assess(OVERDUE, {"status": "ok"})
    assert (v["state"], v["healthy"]) == ("overdue", False)


def test_assess_default_overdue_is_one_and_a_half_intervals():
    assert TICK.assess(DAY * 1.5 - 1, {"status": "ok"}, DAY, STUCK)["healthy"] is True
    assert TICK.assess(DAY * 1.5, {"status": "ok"}, DAY, STUCK)["state"] == "overdue"


def test_assess_running_inside_the_ceiling_is_a_live_peer_not_a_finding():
    v = _assess(120.0, {"status": "running"})
    assert (v["state"], v["healthy"]) == ("running", True)


def test_assess_running_past_the_ceiling_is_stuck():
    v = _assess(STUCK + 1, {"status": "running"})
    assert (v["state"], v["healthy"]) == ("stuck-running", False)


def test_assess_reports_stuck_at_any_age_where_decide_stops_looking():
    """The mode-(b) hole, both halves pinned.

    decide() tests the interval BEFORE the stuck branch, so a claim older than one
    interval re-fires with `stuck: False` and the tick files nothing. The detector
    must still call it stuck, or a run that died and was never noticed for a day
    would be reported by nobody.
    """
    age = DAY + 3600
    assert TICK.decide(age, {"status": "running"}, DAY, STUCK)["stuck"] is False
    assert _assess(age, {"status": "running"})["state"] == "stuck-running"


def test_assess_failed_marker_is_a_finding():
    v = _assess(3600.0, {"status": "failed", "verdict": "error"})
    assert (v["state"], v["healthy"]) == ("last-run-failed", False)
    assert "error" in v["detail"]


def test_assess_no_marker_is_a_finding():
    v = _assess(None, None)
    assert (v["state"], v["healthy"]) == ("no-marker", False)


def test_assess_read_error_is_unreadable_and_wins_over_any_age():
    v = _assess(None, None, read_error="ClientError:AccessDenied")
    assert (v["state"], v["healthy"]) == ("unreadable", False)
    assert "ClientError:AccessDenied" in v["detail"]
    # The error outranks a (stale-cache) reading that would otherwise look fine.
    assert _assess(100.0, {"status": "ok"}, read_error="boom")["state"] == "unreadable"


def test_every_unhealthy_state_has_an_investigate_title_phrase():
    """do_check files with _STATE_PHRASE[state]. A state missing from it would raise
    inside the fail-open net, exit 3, and reach the probe as 'unrunnable' instead of as
    the finding it is."""
    cases = [
        _assess(None, None),                                          # no-marker
        _assess(100.0, {"status": "ok"}, read_error="e"),             # unreadable
        _assess(100.0, {}),                                           # unreadable
        _assess(STUCK + 1, {"status": "running"}),                    # stuck-running
        _assess(100.0, {"status": "failed"}),                         # last-run-failed
        _assess(OVERDUE, {"status": "ok"}),                           # overdue
    ]
    unhealthy = [v for v in cases if not v["healthy"]]
    assert {v["state"] for v in unhealthy} == {
        "no-marker", "unreadable", "stuck-running", "last-run-failed", "overdue"}
    for v in unhealthy:
        assert v["state"] in TICK._STATE_PHRASE, v["state"]
    # And the table carries nothing the verdict cannot emit.
    assert set(TICK._STATE_PHRASE) == {v["state"] for v in unhealthy}


def test_assess_body_without_a_status_is_unreadable_where_decide_passes_it():
    """A corrupt marker with a fresh LastModified.

    _read_marker maps an undecodable body to {}; decide() then reads a plain age and
    calls it fresh. assess() must not: the status is what every other check reads.
    """
    assert TICK.decide(3600.0, {}, DAY, STUCK)["due"] is False
    for body in ({}, None, {"status": "weird"}, {"verdict": "ok"}):
        v = _assess(3600.0, body)
        assert (v["state"], v["healthy"]) == ("unreadable", False), body


# ---- _backend_with_reason: a store that cannot be resolved is not "no store" --

def test_backend_with_reason_names_a_local_backend_as_no_store_with_no_reason(monkeypatch):
    import types
    monkeypatch.setitem(__import__("sys").modules, "storage_backend",
                        types.SimpleNamespace(get_backend=lambda: object()))
    assert TICK._backend_with_reason() == (None, None)


def test_backend_with_reason_names_a_resolution_failure(monkeypatch):
    import types

    def _boom():
        raise RuntimeError("no credentials")
    monkeypatch.setitem(__import__("sys").modules, "storage_backend",
                        types.SimpleNamespace(get_backend=_boom))
    backend, why = TICK._backend_with_reason()
    assert backend is None
    assert "RuntimeError" in why and "no credentials" not in why


def test_backend_with_reason_names_a_pinned_target_that_cannot_be_built(monkeypatch):
    """The tick maps this to a silent skip; --check must say so."""
    import types

    def _boom(target):
        raise KeyError("missing key")
    live = _live_backend()
    monkeypatch.setitem(__import__("sys").modules, "cold_snapshot", types.SimpleNamespace(
        resolve_cold_target=lambda env: {"mode": "pinned"}, build_cold_backend=_boom))
    monkeypatch.setitem(__import__("sys").modules, "storage_backend",
                        types.SimpleNamespace(get_backend=lambda: live))
    backend, why = TICK._backend_with_reason()
    assert backend is None and "KeyError" in why
    assert TICK._backend() is None      # the tick's behaviour is unchanged


# ---- do_check: the CLI contract ----------------------------------------------

def _args(**kw):
    return TICK.argparse.Namespace(prefix="cold-snapshots", file=kw.get("file", False))


def _marker(monkeypatch, age, body):
    monkeypatch.setattr(TICK, "_backend_with_reason", lambda: (_StubBackend(), None))
    monkeypatch.setattr(TICK, "_read_marker", lambda b, k: (age, body))


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def test_check_on_cadence_exits_0_and_does_not_print_the_key(monkeypatch, capsys):
    _marker(monkeypatch, 7 * 3600.0, {"status": "ok", "verdict": "ok",
                                       "claimed_by_agent": "a", "finished_at": "t"})
    assert TICK.do_check(_args()) == 0
    raw_out = capsys.readouterr().out
    out = json.loads(raw_out)
    assert out["state"] == "on-cadence" and out["healthy"] is True
    assert out["age_hours"] == 7.0 and out["overdue_hours"] == 36.0
    assert "cust/" not in raw_out and "_last-run" not in raw_out


def test_check_overdue_exits_1(monkeypatch, capsys):
    _marker(monkeypatch, 40 * 3600.0, {"status": "ok"})
    assert TICK.do_check(_args()) == 1
    assert _out(capsys)["state"] == "overdue"


def test_check_overdue_threshold_is_overridable(monkeypatch, capsys):
    monkeypatch.setenv("COLD_SNAPSHOT_OVERDUE_HOURS", "30")
    _marker(monkeypatch, 31 * 3600.0, {"status": "ok"})
    assert TICK.do_check(_args()) == 1
    out = _out(capsys)
    assert out["state"] == "overdue" and out["overdue_hours"] == 30.0


def test_check_with_no_object_store_is_not_applicable(monkeypatch, capsys):
    monkeypatch.setattr(TICK, "_backend_with_reason", lambda: (None, None))
    assert TICK.do_check(_args()) == 0
    out = _out(capsys)
    assert (out["state"], out["healthy"]) == ("not-applicable", True)


def test_check_with_an_unresolvable_store_is_unreadable_not_applicable(monkeypatch, capsys):
    """Mode (d), variant 1: the tick would skip this in silence."""
    monkeypatch.setattr(TICK, "_backend_with_reason",
                        lambda: (None, "cold-snapshot target unresolvable (KeyError)"))
    assert TICK.do_check(_args()) == 1
    out = _out(capsys)
    assert out["state"] == "unreadable" and "KeyError" in out["detail"]


def test_check_read_error_is_unreadable_and_prints_class_and_code_only(monkeypatch, capsys):
    """Mode (d), variant 2: _read_marker re-raises every non-404 error."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from botocore.exceptions import ClientError
    monkeypatch.setattr(TICK, "_backend_with_reason", lambda: (_StubBackend(), None))

    def _denied(b, k):
        raise ClientError({"Error": {"Code": "AccessDenied",
                                     "Message": "request-id-9f3 account 000111222333"}},
                          "GetObject")
    monkeypatch.setattr(TICK, "_read_marker", _denied)
    assert TICK.do_check(_args()) == 1
    raw_out = capsys.readouterr().out
    out = json.loads(raw_out)
    assert out["state"] == "unreadable"
    assert "ClientError:AccessDenied" in out["detail"]
    assert "request-id-9f3" not in raw_out and "000111222333" not in raw_out


def test_check_never_claims_or_spawns(monkeypatch, capsys):
    def _forbidden(*a, **k):
        raise AssertionError("--check must not write or spawn")
    _marker(monkeypatch, 40 * 3600.0, {"status": "running"})
    monkeypatch.setattr(TICK, "_write_marker", _forbidden)
    monkeypatch.setattr(TICK.subprocess, "Popen", _forbidden)
    monkeypatch.setattr(TICK.subprocess, "run", _forbidden)
    assert TICK.do_check(_args()) == 1       # stuck-running, and nothing was touched
    assert _out(capsys)["state"] == "stuck-running"


def test_check_files_only_on_request_and_only_when_unhealthy(monkeypatch, capsys):
    calls = []

    def _fake_file(reason, detail, headline=""):
        calls.append((reason, detail, headline))
        return {"filed": True}
    monkeypatch.setattr(TICK, "_file_investigate", _fake_file)

    _marker(monkeypatch, 40 * 3600.0, {"status": "ok"})
    TICK.do_check(_args(file=False))
    assert calls == []                       # a by-hand run never files
    capsys.readouterr()

    _marker(monkeypatch, 7 * 3600.0, {"status": "ok"})
    TICK.do_check(_args(file=True))
    assert calls == []                       # healthy: nothing to file
    capsys.readouterr()

    _marker(monkeypatch, 40 * 3600.0, {"status": "ok"})
    assert TICK.do_check(_args(file=True)) == 1
    out = _out(capsys)
    assert out["filed"] == {"filed": True}
    assert len(calls) == 1
    reason, detail, headline = calls[0]
    assert reason == "an overdue snapshot"
    assert "--check" in headline and "overdue" in headline


def test_check_that_breaks_exits_3_instead_of_reading_as_healthy(monkeypatch, capsys):
    def _boom():
        raise RuntimeError("resolver exploded")
    monkeypatch.setattr(TICK, "_backend_with_reason", _boom)
    assert TICK.do_check(_args()) == 3
    assert "resolver exploded" in capsys.readouterr().err


def test_main_runs_check_outside_the_fail_open_net(monkeypatch, capsys):
    """The tick returns 0 on every error because it runs inside the close; --check's
    exit code IS its answer, so main() must pass it through."""
    _marker(monkeypatch, 40 * 3600.0, {"status": "ok"})
    monkeypatch.setattr(TICK.sys, "argv", ["cold-snapshot-tick.py", "--check"])
    assert TICK.main() == 1
    assert _out(capsys)["state"] == "overdue"


# ---- the finding must reach a selector ---------------------------------------

def test_a_backup_that_did_not_land_is_queued_and_not_parked(monkeypatch):
    """The selector never offers a parked goal, and a stuck claim or a failed verdict is the one
    signal this lane exists to raise. Judged by the real door and the live config: the goal goes
    in because it says data is at risk (HIGH), and the same goal below HIGH parks."""
    from gates import intake_route, origin_signal
    seen = {}
    monkeypatch.setattr(TICK, "_recent_investigate_exists", lambda: False)
    monkeypatch.setattr(TICK.subprocess, "run", lambda cmd, input=None, **kw: seen.update(
        json.loads(input)) or subprocess.CompletedProcess(cmd, 0, "", ""))
    TICK._file_investigate("a stuck claim", "dead after 3h")
    config = intake_route.load_config(SCRIPTS.parent.parent)
    assert config["enabled"]
    route = lambda goal: intake_route.route_intake(  # noqa: E731
        goal, config=config, user_context=False)
    assert route(seen) == "pending"
    assert route(dict(seen, priority="MEDIUM")) == "candidate"
    assert origin_signal.is_valid(TICK.ORIGIN_SIGNAL)


def test_investigate_payload_uses_the_detector_headline_and_not_a_stale_word(monkeypatch):
    """--check's goal must not claim the tick fired a run, and the cadence is daily."""
    seen = {}

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def _run(cmd, input=None, **kw):
        seen["payload"] = json.loads(input)
        return _Proc()
    monkeypatch.setattr(TICK, "_recent_investigate_exists", lambda: False)
    monkeypatch.setattr(TICK.subprocess, "run", _run)
    res = TICK._file_investigate("an overdue snapshot", "marker 40h old",
                                 headline="the --check detector read the marker.")
    assert res == {"filed": True}
    p = seen["payload"]
    assert p["origin_signal"] == TICK.ORIGIN_SIGNAL
    assert p["description"].startswith("the --check detector read the marker. Detail:")
    assert "fired the cold snapshot" not in p["description"]
    assert "weekly" not in p["title"] and "scheduled" in p["title"]
    assert "cold-snapshot-tick.py --check" in p["description"]      # the re-measure command


def test_investigate_payload_default_opening_is_unchanged_for_a_run_failure(monkeypatch):
    seen = {}

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def _run(cmd, input=None, **kw):
        seen["payload"] = json.loads(input)
        return _Proc()
    monkeypatch.setattr(TICK, "_recent_investigate_exists", lambda: False)
    monkeypatch.setattr(TICK.subprocess, "run", _run)
    TICK._file_investigate("a stuck claim", "dead after 3h")
    assert "fired the cold snapshot and the run did not report verdict=ok" in \
        seen["payload"]["description"]


def test_the_filed_goal_clears_the_gates_that_can_be_evaluated_offline(monkeypatch):
    """The tick's filing path had never run in production (no goal has ever carried
    its origin), so no gate in the add-goal battery had met its body. Pin the ones
    that can be evaluated offline: a field the allowlist does not know is refused, a
    prose 'Verification outcomes:' marker with an empty structured field is blocked,
    a goal with no structured outcomes can only be asserted done, and the duplication
    gate scores a file path in an outcome against every open goal that touches it."""
    import _goal_fields
    from gates import goal_duplication, prose_verification, verification_outcomes
    seen = {}

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def _run(cmd, input=None, **kw):
        seen["payload"] = json.loads(input)
        return _Proc()
    monkeypatch.setattr(TICK, "_recent_investigate_exists", lambda: False)
    monkeypatch.setattr(TICK.subprocess, "run", _run)
    TICK._file_investigate("an overdue snapshot", "marker 40h old")
    p = seen["payload"]
    assert set(p) <= set(_goal_fields.GOAL_KNOWN_FIELDS), sorted(set(p) - set(_goal_fields.GOAL_KNOWN_FIELDS))
    assert prose_verification.evaluate(dict(p))["would_block"] is False
    assert verification_outcomes.evaluate(dict(p))["warned"] is False
    outcomes = p["verification"]["outcomes"]
    assert len(outcomes) == 2 and all(isinstance(o, str) and o for o in outcomes)
    assert "`--check`" in outcomes[1]
    # The gate's own extractor, not a regex of mine: an empty set here is what let the
    # dry run pass without an override (the first body blocked on pending_queue).
    paths, _keywords, source = goal_duplication._extract_signals(dict(p))
    assert source == "verification" and paths == set(), paths


def test_the_duplication_gate_extractor_would_see_a_path_in_an_outcome():
    """Control for the pin above: an empty path set is only a measurement if the same
    extractor returns the path when an outcome carries it.

    This is the wording of outcome 2 in the body that was blocked on 2026-10-29: the
    gate scored the script's path as a target file against an open goal about another
    defect. The gate's remedy for a path that enters through a 'run X to check' clause
    is to reword it, not to override, and an override by habit erodes the audit value of
    every override in the ledger (gates/goal_duplication.py, g-115-3408).
    """
    from gates import goal_duplication
    body = {"title": "t", "description": "d", "verification": {"outcomes": [
        "`py -3 core/scripts/cold-snapshot-tick.py --check` exits 0 after a "
        "scheduled run has landed since the fix"]}}
    paths, _keywords, source = goal_duplication._extract_signals(body)
    assert source == "verification"
    assert paths == {"core/scripts/cold-snapshot-tick.py"}


def test_transcripts_leg_keeps_the_copiers_own_detail_when_the_wrapper_stderr_is_only_target_lines(monkeypatch):
    """: a verdict=error leg read as an empty cause because only the
    wrapper's stderr ([target] lines) was kept; the copier's own detail and
    errors ride in the JSON on stdout."""
    out = json.dumps({"verdict": "error", "detail": "copier exited 137 with no report",
                      "errors": ["boom: key x"]})
    fake = subprocess.CompletedProcess(args=[], returncode=1, stdout=out,
                                       stderr="[target] mode=pinned cold_bucket=b\n")
    monkeypatch.setattr(TICK.subprocess, "run", lambda *a, **k: fake)
    leg = TICK._transcripts_leg()
    assert leg["verdict"] == "error" and leg["ok"] is False
    assert "[target]" in leg["detail"]
    assert "copier exited 137 with no report" in leg["detail"]
    assert "boom: key x" in leg["detail"]


def test_a_timed_out_snapshot_keeps_the_childs_partial_stderr(monkeypatch):
    """: the tick's detail read only 'timed out after 3600 seconds', so
    nothing said which phase the run died in."""
    seen = {}

    def _run(cmd, **kw):
        raise subprocess.TimeoutExpired(
            cmd, 3600, stderr=b"[target] mode=pinned\n[cold-snapshot] built 7 entries\n")

    monkeypatch.setattr(TICK.subprocess, "run", _run)
    monkeypatch.setattr(TICK, "_transcripts_leg",
                        lambda: {"verdict": "ok", "ok": True, "detail": ""})
    monkeypatch.setattr(TICK, "_backend", lambda: None)
    monkeypatch.setattr(TICK, "_file_investigate",
                        lambda reason, detail, **kw: seen.update(detail=detail))
    TICK.do_run(type("A", (), {"prefix": "cold-snapshots"})())
    assert "timed out after 3600s" in seen["detail"]
    assert "[cold-snapshot] built 7 entries" in seen["detail"]


# ---- : the transcripts leg's failure cause reaches marker + Investigate ----

def _copier_report(failed, errors, verdict="failed"):
    """A transcripts-dr-copy.sh --output json stdout payload: the copier's own
    failed count and its first per-object error rows, as transcripts_dr_copy.run()
    puts them on the wire."""
    return json.dumps({"op": "transcripts-dr-copy", "verdict": verdict,
                       "copied": 210, "copied_gib": 4.2, "failed": failed,
                       "scanned": 516, "detail": "[target] mode=pinned",
                       "errors": errors})


def test_a_partial_transcripts_failure_carries_the_failed_count_and_error_classes(monkeypatch):
    """Outcome 1, failed>0 branch: the leg returns the copier's failed count, the
    do_run marker carries it as transcripts_failed, and the filed Investigate
    Detail names the failed count and the first error CLASSES. The marker and
    the goal are readable fleet-wide, so no object key and no error message may
    ride in either (the g-115-14819 lesson: the cause of the failure, not just
    that one happened)."""
    errors = [{"key": "transcripts/2026/09/secret-object.bin", "phase": "transfer",
               "error": "ClientError: 503 Service Unavailable"},
              {"key": "transcripts/2026/09/other.bin", "phase": "transfer",
               "error": "NoSuchKey: gone"}]
    fake = subprocess.CompletedProcess(
        args=[], returncode=1, stdout=_copier_report(2, errors),
        stderr="[target] mode=pinned cold_bucket=b\n")
    monkeypatch.setattr(TICK.subprocess, "run", lambda *a, **k: fake)
    leg = TICK._transcripts_leg()
    assert leg["failed"] == 2
    assert "failed=2" in leg["detail"]
    assert "transfer:ClientError" in leg["detail"]
    assert "transfer:NoSuchKey" in leg["detail"]
    assert "secret-object" not in leg["detail"]
    assert "Service Unavailable" not in leg["detail"]
    assert "NoSuchKey: gone" not in leg["detail"]

    # do_run half: a leg dict that reports the failure, a stub backend so the
    # marker write runs, and a snapshot child that succeeds.
    marker_seen, filed_seen = {}, {}
    stub = type("B", (), {"_customer_prefix": lambda s: "cust/", "env_id": "e"})()
    monkeypatch.setattr(TICK, "_write_marker",
                        lambda backend, key, payload: marker_seen.update(payload))
    monkeypatch.setattr(TICK, "_file_investigate",
                        lambda reason, detail, **kw: filed_seen.update(detail=detail))
    monkeypatch.setattr(TICK, "_backend", lambda: stub)
    monkeypatch.setattr(TICK, "_transcripts_leg",
                        lambda: {"verdict": "failed", "ok": False,
                                 "detail": "[target] mode=pinned | copier: failed=2 "
                                           "transfer:ClientError transfer:NoSuchKey",
                                 "copied": 210, "copied_gib": 4.2, "failed": 2})
    monkeypatch.setattr(TICK.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(
                            args=[], returncode=0,
                            stdout=json.dumps({"verdict": "ok", "files": 3,
                                               "archive_key": "k/a"}), stderr=""))
    TICK.do_run(type("A", (), {"prefix": "cold-snapshots"})())
    assert marker_seen.get("transcripts_failed") == 2
    assert "failed=2" in filed_seen["detail"]
    assert "transfer:ClientError" in filed_seen["detail"]
    assert "secret-object" not in filed_seen["detail"]


def test_a_clean_transcripts_run_writes_no_failed_key_and_no_copier_tail(monkeypatch):
    """Outcome 1, failed=0 branch: the marker stays key-for-key as it was before
    the fix — no transcripts_failed — and the copier contributes NO failure
    cause to the detail (no failed count, no error classes). The copier's own
    stderr tail still rides the detail, as it has since g-115-15602: that is a
    pass-through, not a failure cause, and a healthy run's detail stays exactly
    as it was before this fix."""
    fake = subprocess.CompletedProcess(
        args=[], returncode=0,
        stdout=_copier_report(0, [], verdict="ok"),
        stderr="[target] mode=pinned cold_bucket=b\n")
    monkeypatch.setattr(TICK.subprocess, "run", lambda *a, **k: fake)
    leg = TICK._transcripts_leg()
    assert leg["failed"] == 0 and leg["ok"] is True
    assert "failed=" not in leg["detail"]
    assert leg["detail"].endswith("[target] mode=pinned cold_bucket=b | copier: [target] mode=pinned")

    marker_seen = {}
    stub = type("B", (), {"_customer_prefix": lambda s: "cust/", "env_id": "e"})()
    monkeypatch.setattr(TICK, "_write_marker",
                        lambda backend, key, payload: marker_seen.update(payload))
    monkeypatch.setattr(TICK, "_backend", lambda: stub)
    monkeypatch.setattr(TICK.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(
                            args=[], returncode=0,
                            stdout=json.dumps({"verdict": "ok", "files": 3,
                                               "archive_key": "k/a"}), stderr=""))
    TICK.do_run(type("A", (), {"prefix": "cold-snapshots"})())
    assert "transcripts_failed" not in marker_seen
    assert marker_seen["transcripts_verdict"] == "ok"


def test_error_classes_survive_an_unexpected_row_shape():
    """The collapse never drops a row silently: a non-dict row keeps its
    truncated repr, a dict without a class keeps `unknown:Unknown`."""
    assert TICK._error_classes(None) == []
    assert TICK._error_classes([{"phase": "list", "error": "ClientError: x"}]) == ["list:ClientError"]
    assert TICK._error_classes([{"phase": "list"}]) == ["list:Unknown"]
    assert TICK._error_classes(["bare string"]) == ["bare string"]
    assert TICK._error_classes([{"phase": "transfer", "error": "E"}] * 5) == \
        ["transfer:E", "transfer:E", "transfer:E"]


def test_check_reads_an_old_marker_exactly_as_before_the_fix(monkeypatch, capsys):
    """Outcome 2: a marker written before transcripts_failed existed (no new
    keys at all) returns the SAME state and verdict as before the change —
    --check never reads the transcripts keys, so adding them cannot flip a
    verdict either way. The same old marker is read both against a healthy age
    (on-cadence) and a failed-status body (last-run-failed), and neither reads
    the transcripts keys at all."""
    old_marker = {"status": "ok", "verdict": "ok", "archive_key": "k/a",
                  "transcripts_verdict": "ok", "transcripts_copied": 516,
                  "transcripts_gib": 4.2, "finished_at": "2026-11-10T01:00:00",
                  "claimed_by_agent": "alpha"}
    failed_marker = dict(old_marker, status="failed", verdict="error")

    def _check(body, age):
        monkeypatch.setattr(TICK, "_backend_with_reason",
                            lambda: (type("B", (), {"_customer_prefix": lambda s: "cust/",
                                                    "env_id": "e"})(), None))
        monkeypatch.setattr(TICK, "_read_marker", lambda backend, key: (age, body))
        args = type("A", (), {"prefix": "cold-snapshots", "file": False,
                              "lane": "fleet"})()
        capsys.readouterr()
        rc = TICK.do_check(args)
        return rc, json.loads(capsys.readouterr().out)

    rc, payload = _check(old_marker, 2 * 3600.0)      # fresh: on-cadence
    assert rc == 0
    assert payload["state"] == "on-cadence" and payload["healthy"] is True
    assert payload["marker_status"] == "ok" and payload["marker_verdict"] == "ok"
    assert "transcripts_failed" not in payload          # --check never surfaces it

    rc, payload = _check(failed_marker, 2 * 3600.0)    # old failed marker still reads failed
    assert rc == 1
    assert payload["state"] == "last-run-failed" and payload["healthy"] is False
