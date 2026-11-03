"""Keep ONE held lock alive while its holder is still inside the critical section.

WHY (g-115-11695). A lock whose liveness is a time-to-live (the own-cloud lock row:
``ttl = acquired + stale_seconds``, taken by any caller once ``ttl < now``) is only as
long as the holder's critical section is SHORT. The holder's slowest step is a store call
that its own transport timeouts bound at 3 x (10 + 30) = 120 s, while the default
``stale_seconds`` is 30 and the working-memory one is 10. So a holder that is slow but
still inside its own timeouts loses the lock, a peer takes it, and the holder's release
finds the lock gone (``[lock-stale-break] victim=self``). Measured 2026-09-30 on three
boxes: 82 such lines (47, 16 and 19; per-box counts are on the goal), none with a dead holder.

THE FIX IS A LEASE, NOT A LONGER TTL. A TTL long enough for the worst call (>= 120 s)
makes a crashed holder block every peer for two minutes; the short TTL exists so a
dead holder is replaced quickly. A lease keeps both: the holder extends the TTL every
``stale_seconds / 3`` for as long as it is alive and inside the section, so a live
holder keeps the lock however slow its call, and a dead one (process gone, thread gone,
renewals stopped) expires after at most ``stale_seconds``, exactly as before.

WHAT THIS MODULE IS: the renewal loop only. It owns no lock, no client and no table: the
caller hands it ``renew_fn`` (one conditional extension, True = extended, False = the
lock is no longer ours, raises = could not tell). That keeps it testable without any
store and lets the backend wiring stay a few lines (rb-9837: build unwired, wire last).

THE FOUR WAYS A LEASE MUST NOT FAIL (guard-2753, rb-6857):

  * It must not fail silently. A refusal (``False``: a peer holds the lock now) never
    heals, so it is surfaced once and the loop ends. An error that a retry can fix is
    retried at half the interval; the first one is surfaced, and after
    ``max_consecutive_errors`` the lease gives up out loud. A renewal that fails in
    silence reports a protection it is not providing.
  * It must not outlive its usefulness. ``max_hold_seconds`` (default 240, the daemon's
    own give-up bound for a wedged holder) stops the renewals of a holder that is stuck
    rather than slow, so a wedge expires the lock instead of owning it forever.
  * It must not outlive its holder. A lease handed ``owner`` (the thread that took the
    lock) stops renewing, and says so, once that thread has ended without releasing: a
    leaked lock then expires within ``stale_seconds`` as it did before the lease existed,
    instead of being held until the cap. It matters in the daemon, whose request threads
    end when their request does.
  * It must not act after release. ``stop()`` sets a flag the loop checks again AFTER an
    in-flight renewal returns, so a renewal that was racing the release is dropped
    unreported instead of being read as a lost lock.

``stop()`` never blocks and never joins: a renewal stuck in a slow call must not hold up
the release that follows it. The thread is a daemon and ends at the next wake.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Optional

ENV_ENABLE = "MIND_LOCK_LEASE_RENEW"
ENV_MAX_HOLD = "MIND_LOCK_LEASE_MAX_S"

#: A holder older than this is wedged, not slow. Equal to the daemon's own bound for
#: giving up on a wedged holder (mind_api/src/file_locks.py ACQUIRE_GIVEUP_SECONDS).
DEFAULT_MAX_HOLD_SECONDS = 240.0
DEFAULT_MAX_CONSECUTIVE_ERRORS = 5
#: Renewals land at 1/3 and 2/3 of the TTL, so one late or failed renewal still has a
#: second chance before the lock can be taken.
INTERVAL_DIVISOR = 3.0
MIN_INTERVAL_SECONDS = 0.25

_OFF_VALUES = ("0", "off", "false", "no")


def enabled(env=None) -> bool:
    """Renewal is on unless the kill switch says otherwise. Read per call, so a test can
    flip it with ``monkeypatch.setenv`` and an operator can flip it with the next
    process start (no daemon-wide state)."""
    raw = (os.environ if env is None else env).get(ENV_ENABLE, "1")
    return str(raw).strip().lower() not in _OFF_VALUES


def max_hold_seconds(env=None) -> float:
    """The renewal cap. A malformed or non-positive override falls back to the default
    rather than disabling the cap: an unbounded lease is the failure the cap exists for."""
    raw = (os.environ if env is None else env).get(ENV_MAX_HOLD, "")
    try:
        value = float(str(raw).strip())
    except ValueError:
        return DEFAULT_MAX_HOLD_SECONDS
    return value if value > 0 else DEFAULT_MAX_HOLD_SECONDS


def renew_interval(stale_seconds: float) -> float:
    """Seconds between renewals for a lock whose TTL is ``stale_seconds``."""
    return max(MIN_INTERVAL_SECONDS, float(stale_seconds) / INTERVAL_DIVISOR)


def worth_leasing(stale_seconds: float, env=None) -> bool:
    """Whether a lock with this TTL should get a lease at all.

    The lease exists to stretch a TTL that is SHORTER than the hold the system tolerates
    (the cap). A TTL that already reaches the cap needs none: it survives to the cap
    unrenewed, and renewing it would only carry it past the bound the cap sets. That
    leaves the long lease-style locks (a store pass holding 30 minutes) exactly as they
    were, with no thread and no cap message. A non-positive TTL has nothing to extend."""
    return enabled(env) and 0 < float(stale_seconds) < max_hold_seconds(env)


def _stderr_log(message: str) -> None:
    try:
        sys.stderr.write(f"[lock-lease] {message}\n")
    except Exception:
        pass


# --- what this process can see of its own leases () -----------------------
# A healthy lease is SILENT: it speaks only when it fails, so a log with no lease lines reads
# the same whether leases are working, switched off, or never reached. These counters are the
# positive signal. They live in process memory (no store round trip), so the daemon's health
# endpoint can publish them, and they count THIS process only: a script keeps its own and
# nothing aggregates them. Read ``stats()`` as the difference between two readings.
_STATS_LOCK = threading.Lock()
_COUNTS = {"started": 0, "renewals": 0, "errors": 0, "lost": 0, "capped": 0,
           "orphaned": 0, "gave_up": 0, "start_failures": 0}
#: Leases whose thread is still running. ``active`` is derived from it rather than kept as
#: its own counter, so a lease that ends by any path cannot leave the figure high (rb-7433).
_LIVE: set = set()


def _count(name: str) -> None:
    with _STATS_LOCK:
        _COUNTS[name] += 1


def note_start_failure() -> None:
    """The caller could not start a lease for a lock it holds, so that lock keeps its plain
    ttl. The caller says so on stderr; this makes the same fact countable."""
    _count("start_failures")


def stats() -> dict:
    """This process's lease activity: ``started``, ``renewals``, ``errors`` (renewals that
    raised), the four ways a lease ends early (``lost``, ``capped``, ``orphaned``,
    ``gave_up``), ``start_failures``, ``active`` (lease threads still running) and
    ``enabled`` (the kill switch as this process reads it now, so all-zero counters can be
    told apart from a lease that is switched off). Memory only."""
    with _STATS_LOCK:
        snapshot = dict(_COUNTS)
        snapshot["active"] = len(_LIVE)
    snapshot["enabled"] = enabled()
    return snapshot


class LockLease:
    """The renewal loop for one held lock. ``start()`` once after the lock is taken,
    ``stop()`` before it is released.

    State a caller or test may read (single writer, the lease thread): ``renewals``,
    ``errors``, ``lost``, ``capped``, ``orphaned``, ``gave_up``, ``last_error``.
    """

    def __init__(self, *, label: str, stale_seconds: float,
                 renew_fn: Callable[[], bool],
                 owner: Optional[threading.Thread] = None,
                 interval: Optional[float] = None,
                 max_hold: Optional[float] = None,
                 max_consecutive_errors: int = DEFAULT_MAX_CONSECUTIVE_ERRORS,
                 log: Optional[Callable[[str], None]] = None):
        self.label = label
        self.stale_seconds = float(stale_seconds)
        self.owner = owner
        self.interval = float(interval) if interval is not None else renew_interval(stale_seconds)
        self.max_hold = float(max_hold) if max_hold is not None else max_hold_seconds()
        self.max_consecutive_errors = max(1, int(max_consecutive_errors))
        self._renew_fn = renew_fn
        self._log = log if log is not None else _stderr_log
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.renewals = 0
        self.errors = 0
        self.lost = False
        self.capped = False
        self.orphaned = False
        self.gave_up = False
        self.last_error: Optional[str] = None

    def start(self) -> "LockLease":
        thread = threading.Thread(target=self._run, name=f"lock-lease:{self.label}",
                                  daemon=True)
        self._thread = thread
        with _STATS_LOCK:           # counted BEFORE the thread can end, so it cannot be missed
            _LIVE.add(self)
            _COUNTS["started"] += 1
        try:
            thread.start()
        except BaseException:
            with _STATS_LOCK:       # it never ran: not live, not started
                _LIVE.discard(self)
                _COUNTS["started"] -= 1
            raise
        return self

    def stop(self) -> None:
        """Idempotent and non-blocking."""
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def join(self, timeout: Optional[float] = None) -> bool:
        """True once the lease thread has ended. For tests and shutdown paths only; the
        release path must never call this (a stuck renewal would hold up the release)."""
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _say(self, message: str) -> None:
        try:
            self._log(f"{message} lock={self.label}")
        except Exception:
            pass

    def _run(self) -> None:
        try:
            self._loop()
        finally:
            self._finish()

    def _finish(self) -> None:
        """Runs once when the lease thread ends, however it ended: fold how it ended into
        the process counters and drop it from the live set."""
        with _STATS_LOCK:
            _LIVE.discard(self)
            for name in ("lost", "capped", "orphaned", "gave_up"):
                if getattr(self, name):
                    _COUNTS[name] += 1

    def _loop(self) -> None:
        started = time.monotonic()
        delay = self.interval
        consecutive = 0
        while not self._stop.wait(delay):
            if time.monotonic() - started >= self.max_hold:
                self.capped = True
                self._say(f"held {self.max_hold:g}s: renewal stopped, so the lock can now be "
                          f"taken from a holder that is stuck rather than slow "
                          f"(renewals={self.renewals})")
                return
            if self.owner is not None and not self.owner.is_alive():
                self.orphaned = True
                self._say(f"owner thread ended without releasing: renewal stopped, so the "
                          f"lock expires within {self.stale_seconds:g}s "
                          f"(renewals={self.renewals})")
                return
            try:
                extended = self._renew_fn()
            except Exception as exc:  # noqa: BLE001 — a renewer must never die unreported
                if self._stop.is_set():
                    return
                self.errors += 1
                _count("errors")
                consecutive += 1
                self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
                if consecutive == 1:
                    self._say(f"renewal error ({self.last_error}); retrying "
                              f"(renewals={self.renewals})")
                if consecutive >= self.max_consecutive_errors:
                    self.gave_up = True
                    self._say(f"giving up after {consecutive} consecutive renewal errors "
                              f"(last: {self.last_error}); the lock will expire unless "
                              f"released first")
                    return
                delay = max(MIN_INTERVAL_SECONDS, self.interval / 2.0)
                continue
            if self._stop.is_set():
                return
            consecutive = 0
            delay = self.interval
            if not extended:
                self.lost = True
                self._say(f"lost: a peer holds the lock now (renewals={self.renewals}); "
                          f"writes under it are no longer exclusive")
                return
            self.renewals += 1
            _count("renewals")
