""": a lock hold that runs long must leave the HOLDER's stack behind.

WHY THIS EXISTS. /v1/admin/health says how long the oldest hold has run and never
where the holder is. On a live daemon (2026-11-02) a world goal write took 52 s with
no other aspirations writer in flight, and the fleet's earlier 85-270 s holds were
explained only because someone ran `py-spy dump` by hand before a restart
(guard-7778). file_locks now samples the holder itself: a blocked writer already wakes
every poll to read the holder's age, and that wake-up records the holder thread's stack
once the age passes HOLD_SAMPLE_AFTER_S. A hold that ran long and had no waiter leaves
one `hold-end` row. This is DETECTION (guard-7135); what a sample names is fixed
elsewhere.

WHAT IS PINNED, each direction paired (guard-1660):
  * SENSITIVITY: an old hold with a waiter leaves a row naming the HOLDER thread and a
    frame only the holder is in (not the waiter's frames).
  * SPECIFICITY: a young hold leaves nothing; sampling is rate-limited per key; a short
    hold leaves no `hold-end` row; the registries are empty after release.
  * SAFETY: an unwritable runtime dir never reaches the caller; the wedge give-up
    still raises; /health's write_path keys are unchanged.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from mind_api.src import file_locks

REPO_ROOT = Path(__file__).resolve().parents[2]
_TS = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_FRAME = re.compile(r"[^@/\\]+@[^@/\\:]+:\d+")      # function@basename:line, never a full path


@pytest.fixture(autouse=True)
def _sampler_env(tmp_path, monkeypatch):
    """Isolate the sample file and shrink the clocks so no test needs a long sleep."""
    rt = tmp_path / "runtime"
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    monkeypatch.setattr(file_locks, "HOLD_SAMPLE_AFTER_S", 0.1)
    monkeypatch.setattr(file_locks, "HOLD_SAMPLE_PERIOD_S", 0.1)
    monkeypatch.setattr(file_locks, "HOLD_SAMPLE_MAX_BYTES", 4_000_000)
    return rt


@pytest.fixture
def victim(tmp_path):
    p = tmp_path / "victim.jsonl"
    p.write_text("{}\n", encoding="utf-8")
    return p


def _rows(rt, event=None):
    p = rt / file_locks.HOLD_SAMPLE_FILE
    if not p.exists():
        return []
    out = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in out if event is None or r["event"] == event]


def _wait_for_rows(rt, event, n=1, timeout=10.0):
    """Block until `n` rows of `event` exist, so no sensitivity test depends on a sleep length."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if len(_rows(rt, event)) >= n:
            return True
        time.sleep(0.02)
    return False


class _Holder:
    """Holds file_locks.locked(path), parked inside a frame only the holder is in."""

    def __init__(self, path, max_hold=30):
        self.path = path
        self.error = None          # what the holder thread saw leaving the lock
        self._release = threading.Event()
        self._held = threading.Event()
        self._max_hold = max_hold
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            with file_locks.locked(self.path):
                self._held.set()
                self._parked_in_the_holder_frame()
        except BaseException as e:  # noqa: BLE001 - the test inspects what the holder saw
            self.error = e

    def _parked_in_the_holder_frame(self):
        self._release.wait(self._max_hold)

    @property
    def ident(self):
        return self._t.ident

    @property
    def name(self):
        return self._t.name

    def __enter__(self):
        self._t.start()
        assert self._held.wait(10), "holder never acquired the lock"
        return self

    def __exit__(self, *exc):
        self._release.set()
        self._t.join(15)
        return False


def _start_waiter(path, poll, errors, done, giveup=None):
    def _waiter_body():
        try:
            with file_locks.thread_locked(path, poll_seconds=poll, giveup_seconds=giveup):
                pass
        except BaseException as e:  # noqa: BLE001 - the test inspects what the waiter saw
            errors.append(e)
        finally:
            done.set()

    t = threading.Thread(target=_waiter_body, daemon=True)
    t.start()
    return t


# ─── SENSITIVITY ─────────────────────────────────────────────────────────────

class TestAnOldHoldLeavesTheHoldersStack:
    def test_a_waiter_records_the_holders_stack_once_the_hold_is_old_enough(self, victim, _sampler_env):
        errors, done = [], threading.Event()
        with _Holder(victim):
            _start_waiter(victim, 0.05, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample"), "an old hold with a blocked writer left no sample"
        assert done.wait(10) and not errors
        r = _rows(_sampler_env, "hold-sample")[0]
        assert r["key"] == str(victim.resolve())
        assert r["age_s"] >= 0.1
        assert r["pid"] == os.getpid()
        assert r["blocked_writers"] >= 1
        assert _TS.fullmatch(r["ts"]), r["ts"]
        assert isinstance(r["stack"], list) and r["stack"]
        assert all(_FRAME.fullmatch(f) for f in r["stack"]), r["stack"]
        # the holder's own exit left the hold-end row, and the waiter was still queued behind it
        end = _rows(_sampler_env, "hold-end")[0]
        assert end["key"] == r["key"] and end["pid"] == os.getpid()
        assert end["held_s"] >= 0.1
        assert end["blocked_writers"] >= 1
        assert _TS.fullmatch(end["ts"]), end["ts"]

    def test_the_sample_names_the_holder_thread_and_not_the_waiter(self, victim, _sampler_env):
        errors, done = [], threading.Event()
        with _Holder(victim) as h:
            _start_waiter(victim, 0.05, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample")
        assert done.wait(10) and not errors
        r = _rows(_sampler_env, "hold-sample")[0]
        assert r["holder_tid"] == h.ident
        assert r["holder_name"] == h.name
        # a frame only the holder is inside, and none of the waiter's
        assert any("_parked_in_the_holder_frame" in f for f in r["stack"]), r["stack"]
        assert not any("_waiter_body" in f for f in r["stack"]), r["stack"]
        assert r["stack"][-1].startswith("wait@"), "innermost frame is the holder's park"

    def test_a_long_hold_with_no_waiter_leaves_a_hold_end_row(self, victim, _sampler_env):
        with _Holder(victim):
            time.sleep(0.3)
        ends = _rows(_sampler_env, "hold-end")
        assert len(ends) == 1
        assert ends[0]["key"] == str(victim.resolve())
        assert ends[0]["held_s"] >= 0.1
        assert _rows(_sampler_env, "hold-sample") == [], "nobody waited, so there is no stack to sample"

    def test_the_wedge_give_up_still_raises_and_is_sampled_first(self, victim, _sampler_env):
        # ONE poll (0.3 s) finds the hold past BOTH the sample threshold (0.1 s) and the
        # give-up (0.2 s), so a row can exist only if the sample is taken before the raise.
        errors, done = [], threading.Event()
        with _Holder(victim):
            _start_waiter(victim, 0.3, errors, done, giveup=0.2)
            assert done.wait(10)
        assert len(errors) == 1 and isinstance(errors[0], file_locks.WritePathWedged)
        assert len(_rows(_sampler_env, "hold-sample")) == 1, "the refused waiter must have sampled the holder first"

    def test_the_stack_keeps_only_the_innermost_frames(self, victim, _sampler_env, monkeypatch):
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_FRAMES", 3)
        errors, done = [], threading.Event()
        with _Holder(victim):
            _start_waiter(victim, 0.05, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample")
        assert done.wait(10) and not errors
        r = _rows(_sampler_env, "hold-sample")[0]
        assert len(r["stack"]) == 3, r["stack"]
        assert r["stack"][-1].startswith("wait@"), "the cap keeps the END of the stack, where the holder is"
        assert any("_parked_in_the_holder_frame" in f for f in r["stack"]), r["stack"]


# ─── SPECIFICITY ─────────────────────────────────────────────────────────────

class TestAYoungOrQuietHoldLeavesNothing:
    def test_a_hold_younger_than_the_threshold_leaves_no_row(self, victim, _sampler_env, monkeypatch):
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_AFTER_S", 30.0)
        errors, done = [], threading.Event()
        with _Holder(victim):
            _start_waiter(victim, 0.05, errors, done)
            time.sleep(0.4)
        assert done.wait(10) and not errors
        assert _rows(_sampler_env) == []
        assert not (_sampler_env / file_locks.HOLD_SAMPLE_FILE).exists()

    def test_a_short_hold_leaves_no_hold_end_row(self, victim, _sampler_env, monkeypatch):
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_AFTER_S", 30.0)
        with _Holder(victim):
            time.sleep(0.2)
        assert _rows(_sampler_env, "hold-end") == []

    def test_sampling_is_rate_limited_per_key(self, victim, _sampler_env, monkeypatch):
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_PERIOD_S", 0.3)
        errors, done = [], threading.Event()
        t0 = time.monotonic()
        with _Holder(victim):
            _start_waiter(victim, 0.02, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample", n=3), "a hold sampled every 0.3 s must leave three rows"
        elapsed = time.monotonic() - t0
        assert done.wait(10) and not errors
        n = len(_rows(_sampler_env, "hold-sample"))
        # polling every 0.02 s would give ~elapsed/0.02 rows; the period caps it at one per 0.3 s
        assert n <= int(elapsed / 0.3) + 2, (n, elapsed)

    def test_the_registries_are_empty_after_release(self, victim, _sampler_env):
        errors, done = [], threading.Event()
        key = str(victim.resolve())
        with _Holder(victim) as h:
            _start_waiter(victim, 0.05, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample")
            # all three registries were populated during the hold, so the checks below are not vacuous
            assert key in file_locks._HOLDS
            assert file_locks._HOLD_THREADS[key] == h.ident
            assert key in file_locks._LAST_SAMPLE
        assert done.wait(10) and not errors
        assert key not in file_locks._HOLDS
        assert key not in file_locks._HOLD_THREADS
        assert key not in file_locks._LAST_SAMPLE

    def test_sampling_an_unheld_key_writes_nothing(self, _sampler_env):
        file_locks._sample_holder("/no/such/key.jsonl", 99.0)
        assert _rows(_sampler_env) == []
        assert "/no/such/key.jsonl" not in file_locks._LAST_SAMPLE, "an unheld key must not be rate-limit stamped"

    def test_a_holder_thread_that_vanished_leaves_no_row(self, _sampler_env):
        key = "/no/such/holder.jsonl"
        with file_locks._TELEMETRY_LOCK:
            file_locks._HOLDS[key] = time.monotonic()
            file_locks._HOLD_THREADS[key] = -1          # no live thread has this ident
        try:
            file_locks._sample_holder(key, 99.0)
        finally:
            with file_locks._TELEMETRY_LOCK:
                file_locks._HOLDS.pop(key, None)
                file_locks._HOLD_THREADS.pop(key, None)
                file_locks._LAST_SAMPLE.pop(key, None)
        assert _rows(_sampler_env) == [], "a holder with no live frame has no stack to record"

    def test_an_unregistered_holder_is_neither_sampled_nor_fatal(self, victim, _sampler_env):
        # a bare manager().get(path) holder writes no _HOLDS entry, so its age is None
        raw = file_locks.manager().get(victim)
        assert raw.acquire(timeout=5)
        errors, done = [], threading.Event()
        try:
            _start_waiter(victim, 0.05, errors, done)
            time.sleep(0.4)
        finally:
            raw.release()
        assert done.wait(10)
        assert errors == [], errors
        assert _rows(_sampler_env) == []

    def test_the_hold_end_row_is_written_after_the_path_lock_is_released(self, victim, _sampler_env, monkeypatch):
        seen = []
        real = file_locks._append_hold_row

        def _spy(row):
            seen.append((row["event"], file_locks.manager().get(victim).locked()))
            real(row)

        monkeypatch.setattr(file_locks, "_append_hold_row", _spy)
        with _Holder(victim):
            time.sleep(0.3)
        assert seen == [("hold-end", False)], seen

    def test_the_stack_of_a_thread_that_is_gone_is_none(self):
        assert file_locks._holder_stack(-1) is None


# ─── SAFETY ──────────────────────────────────────────────────────────────────

class TestTelemetryNeverBreaksTheWritePath:
    def test_an_unwritable_runtime_dir_never_reaches_the_caller(self, victim, tmp_path, monkeypatch):
        blocker = tmp_path / "a-regular-file"
        blocker.write_text("x", encoding="utf-8")
        monkeypatch.setenv("RUNTIME_DIR", str(blocker / "sub"))   # mkdir under a file fails
        errors, done = [], threading.Event()
        with _Holder(victim) as h:
            _start_waiter(victim, 0.05, errors, done)
            time.sleep(0.4)
        assert done.wait(10)
        assert errors == [], "a failing sample write must never fail the lock"
        # the holder's own exit writes the hold-end row; failing to write it must not raise there either
        assert h.error is None, h.error

    def test_write_path_status_keys_are_unchanged(self):
        assert set(file_locks.write_path_status()) == {
            "wedged", "longest_hold_s", "longest_hold_path", "holds_in_flight",
            "blocked_writers", "wedge_threshold_s"}

    def test_the_sample_file_rotates_to_one_generation(self, _sampler_env, monkeypatch):
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_MAX_BYTES", 300)
        for i in range(1, 6):
            file_locks._append_hold_row({"event": "x", "i": i, "pad": "y" * 200})
        live = _rows(_sampler_env)
        old_path = _sampler_env / (file_locks.HOLD_SAMPLE_FILE + ".1")
        old = [json.loads(line) for line in old_path.read_text(encoding="utf-8").splitlines()]
        assert [r["i"] for r in live] == [5]
        assert [r["i"] for r in old] == [3, 4]

    def test_a_file_exactly_at_the_cap_does_not_rotate(self, _sampler_env, monkeypatch):
        file_locks._append_hold_row({"event": "x", "i": 1})
        live = _sampler_env / file_locks.HOLD_SAMPLE_FILE
        monkeypatch.setattr(file_locks, "HOLD_SAMPLE_MAX_BYTES", live.stat().st_size)   # exactly at the cap
        file_locks._append_hold_row({"event": "x", "i": 2})
        assert [r["i"] for r in _rows(_sampler_env)] == [1, 2]
        assert not (_sampler_env / (file_locks.HOLD_SAMPLE_FILE + ".1")).exists()

    def test_a_missing_runtime_dir_is_created_with_its_parents(self, tmp_path, monkeypatch):
        deep = tmp_path / "a" / "b" / "c"
        monkeypatch.setenv("RUNTIME_DIR", str(deep))
        file_locks._append_hold_row({"event": "x"})
        assert (deep / file_locks.HOLD_SAMPLE_FILE).is_file()

    def test_every_descriptor_the_row_write_opens_is_closed(self, _sampler_env, monkeypatch):
        target = str(_sampler_env / file_locks.HOLD_SAMPLE_FILE)
        real_open, real_close = os.open, os.close
        opened, closed = [], []

        def _open(path, *a, **k):
            fd = real_open(path, *a, **k)
            if str(path) == target:
                opened.append(fd)
            return fd

        def _close(fd):
            if fd in opened:
                closed.append(fd)
            return real_close(fd)

        with monkeypatch.context() as m:
            m.setattr(os, "open", _open)
            m.setattr(os, "close", _close)
            file_locks._append_hold_row({"event": "x"})
        assert opened and opened == closed, (opened, closed)

    def test_a_failing_stack_read_never_reaches_the_caller(self, victim, _sampler_env, monkeypatch):
        def _boom(tid):
            raise RuntimeError("stack read failed")

        monkeypatch.setattr(file_locks, "_holder_stack", _boom)
        errors, done = [], threading.Event()
        with _Holder(victim) as h:
            _start_waiter(victim, 0.05, errors, done)
            time.sleep(0.5)
        assert done.wait(10)
        assert errors == [], errors
        assert h.error is None
        assert _rows(_sampler_env, "hold-sample") == []

    def test_no_lock_is_held_while_a_row_is_written(self, victim, _sampler_env, monkeypatch):
        got = []
        real = file_locks._append_hold_row

        def _spy(row):
            # any other thread holds _TELEMETRY_LOCK for a few dict ops only, so a timed acquire
            # succeeds unless THIS thread holds it across the write (a plain Lock is not reentrant)
            ok = file_locks._TELEMETRY_LOCK.acquire(timeout=1.0)
            if ok:
                file_locks._TELEMETRY_LOCK.release()
            got.append((row["event"], ok))
            real(row)

        monkeypatch.setattr(file_locks, "_append_hold_row", _spy)
        errors, done = [], threading.Event()
        with _Holder(victim):
            _start_waiter(victim, 0.05, errors, done)
            assert _wait_for_rows(_sampler_env, "hold-sample")
        assert done.wait(10) and not errors
        assert {e for e, _ in got} == {"hold-sample", "hold-end"}, got
        assert all(ok for _, ok in got), got

    def test_a_hold_whose_registration_vanished_exits_cleanly(self, victim, _sampler_env):
        with file_locks.thread_locked(victim) as key:
            file_locks._HOLDS.pop(key, None)         # nothing but a bug elsewhere does this
        assert _rows(_sampler_env) == []
        assert file_locks.manager().get(victim).acquire(timeout=1), "the path lock must have been released"
        file_locks.manager().get(victim).release()

    def test_the_default_location_is_the_daemon_state_dir(self, monkeypatch):
        monkeypatch.delenv("RUNTIME_DIR", raising=False)
        assert file_locks._hold_sample_path() == (
            Path(file_locks.__file__).resolve().parent.parent / "state" / "write-hold-samples.jsonl")

    def test_the_clocks_default_and_take_an_env_override(self):
        def clocks(extra):
            env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_HOLD_SAMPLE_")}
            env.update(extra)
            env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            env["STORAGE_BACKEND"] = "local"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            out = subprocess.run(
                [sys.executable, "-c",
                 "from mind_api.src import file_locks as f; print(f.HOLD_SAMPLE_AFTER_S, f.HOLD_SAMPLE_PERIOD_S)"],
                env=env, capture_output=True, text=True, timeout=120, cwd=str(REPO_ROOT))
            assert out.returncode == 0, out.stderr
            return out.stdout.strip()

        assert clocks({}) == "15.0 5.0"
        assert clocks({"MIND_HOLD_SAMPLE_AFTER_S": "7", "MIND_HOLD_SAMPLE_PERIOD_S": "2"}) == "7.0 2.0"
        assert clocks({"MIND_HOLD_SAMPLE_AFTER_S": "", "MIND_HOLD_SAMPLE_PERIOD_S": ""}) == "15.0 5.0"
