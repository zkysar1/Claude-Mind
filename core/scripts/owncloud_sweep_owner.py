#!/usr/bin/env python3
"""One own-cloud sweeper per governed root per box ().

THE DEFECT THIS EXISTS FOR. Nothing stopped two own-cloud daemons on one box from
sweeping the same governed root. Measured on a pilot box (g-374-1385): a pilot
clone whose WORLD_PATH named the primary's world kept its OWN sync manifest and
its OWN periodic sweep thread, so each daemon read the other's PUT as a store move
against ITS baseline, union-merged, and re-PUT every locally appended hot file:
677 versions of one key in 12.3 h (346 + 332 events) where one sweeper makes half
that. Two daemons on one local disk share ONE mirror, so a second sweeper adds
store traffic and nothing else.

THE RULE. A periodic sweeper pushes a root only while it holds that root's sweep
owner lock. A daemon that finds a LIVE owner on a root it does not own skips that
root's push sweep (the mirror it would sweep is the owner's mirror); the periodic
pull half is unchanged. Ownership is per ROOT and per STORE: a pilot clone still
sweeps its own agents/ dir, and a daemon pointed at a different bucket or endpoint
does not contend with this one, because the lock name carries the store.

THE LOCK is `<root>/.sweep-owner-<store12>.lock`, a JSON record naming token, pid,
port, clone, machine, host, store, interval, claimed and heartbeat times. It lives
UNDER the root because the root is the one thing two clones agree on (their
RUNTIME_DIRs differ), and the `.lock` suffix is what keeps it out of both the sync
(`owncloud_sync._EXCLUDE_GLOBS` holds `*.lock`) and git (`.gitignore` holds `*.lock`).
Identity is a random per-gate token, never the pid: a restart, a second gate in one
process and a recycled pid are all different owners (g-374-1472).

LIVENESS. The owner renews the heartbeat on every sweep. A lock is dead when its
heartbeat is older than `ttl_for(interval)` (5 intervals, clamped to 600..1800 s,
read from the lock's own declared interval, so a parked daemon cannot pin a root
for a day), OR the owner is on THIS host and its pid is gone (a hard kill frees the
root on the next tick instead of after the TTL). The pid probe is injected
(`mind_api.src.lifecycle.is_pid_alive`, which knows Windows); without one the TTL
alone decides. A lock naming another host is judged by its heartbeat only.

THE FAIL-SAFE DIRECTION IS THE LOAD-BEARING PROPERTY. Wrongly skipping a root
silently stops a box's sync; wrongly sweeping only reproduces today's double
sweeper. So every ambiguous signal resolves to SWEEP: no lock, an unreadable lock,
an expired one, a dead owner, a read-only root, any exception. A daemon is told to
stand down on exactly one condition: a parseable lock, for this store, held by a
DIFFERENT token whose heartbeat is fresh and whose pid (same host) is not known
dead. (`tree_lock.py` is the same shape for the working tree.)

KNOWN LIMIT. Claiming is write-then-read-back, not an exclusive create, so two
daemons that claim an absent lock in the same instant can both believe they own it
for ONE tick; the next tick re-reads the lock and exactly one of them yields. That
is today's behavior for one tick, once, and it keeps the claim free of platform
locking primitives. The heartbeat is renewed when a sweep reaches the root, so a
sweep of one root that outlasts the TTL lets a peer take that root over mid-sweep:
the cost is an overlapping tick, never a root that nobody pushes (g-374-1472).

SCOPE. Only the daemon's periodic sweep thread passes a gate to `sweep()`. The
explicit flush endpoint, the CLI and tests pass none, so an operator's "push this
now" is never silently answered by a daemon that does not own the root. The kill
switch is `OWNCLOUD_SWEEP_OWNER=off` (read by the daemon, see `enabled`).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import sys
import time
import uuid
from pathlib import Path
from typing import Callable, NamedTuple, Optional

LOCK_PREFIX = ".sweep-owner-"
LOCK_SUFFIX = ".lock"  # must keep matching owncloud_sync._EXCLUDE_GLOBS and .gitignore ("*.lock")
SCHEMA = 1
TTL_INTERVALS = 5
TTL_FLOOR_S = 600.0
TTL_CEIL_S = 1800.0
_OFF_VALUES = frozenset({"0", "off", "false", "no", "disabled"})


class Verdict(NamedTuple):
    owned: bool                # True = this daemon may push the root
    reason: str                # claimed | held | took-over:<why> | owner-live | lost-race | disabled | no-root | error:<...>
    owner: Optional[dict]      # the OTHER owner's lock record when owned is False
    lock: Optional[str]        # the lock file path, when one was consulted


def enabled(value) -> bool:
    """The kill switch: off only for an explicit off value; unset or blank is ON."""
    return str("" if value is None else value).strip().lower() not in _OFF_VALUES


def store_id(be) -> str:
    """Which store a backend writes: endpoint, bucket and environment. Two daemons
    that write different stores cannot double-PUT each other's keys."""
    return "|".join(str(getattr(be, a, None) or "")
                    for a in ("s3_endpoint_url", "bucket", "env_id"))


def lock_path(root, store: str) -> Path:
    fp = hashlib.sha1(store.encode("utf-8")).hexdigest()[:12]
    return Path(root) / f"{LOCK_PREFIX}{fp}{LOCK_SUFFIX}"


def ttl_for(interval_s) -> float:
    try:
        iv = float(interval_s)
    except (TypeError, ValueError):
        iv = 0.0
    if not iv > 0:  # also NaN
        iv = 0.0
    return min(TTL_CEIL_S, max(TTL_FLOOR_S, TTL_INTERVALS * iv))


def read_lock(path) -> Optional[dict]:
    """The lock record, or None when absent, unreadable or not a JSON object. All
    three mean "no evidence that anyone owns this root" and are treated alike."""
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8"))
    except Exception:  # noqa: BLE001 — unreadable is indistinguishable from absent, by design
        return None
    return data if isinstance(data, dict) else None


def _say(msg: str) -> None:
    print(msg, file=sys.stderr)


class SweepOwnerGate:
    """The per-daemon claim on a set of roots. `allows(root, prefix)` is the callable
    `owncloud_sync.sweep(root_gate=...)` takes: True = push this root, False = skip it."""

    def __init__(self, *, store: str, interval_s: float, clone: str = "", machine: str = "",
                 host: Optional[str] = None, pid: Optional[int] = None,
                 pid_alive: Optional[Callable[[int], Optional[bool]]] = None,
                 port: Optional[Callable[[], Optional[int]]] = None,
                 clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = _say, on: bool = True):
        self.store = store
        self.interval_s = float(interval_s)
        self.clone = clone
        self.machine = machine
        self.host = host if host is not None else socket.gethostname()
        self.pid = pid if pid is not None else os.getpid()
        self.pid_alive = pid_alive
        self.port = port
        self.clock = clock
        self.log = log
        self.on = on
        self.token = uuid.uuid4().hex
        self._held: dict = {}   # lock path -> Path, for release()
        self._seen: dict = {}   # root -> last logged state, so only a CHANGE is printed

    # --- the decision --------------------------------------------------------
    def check(self, root) -> Verdict:
        if not self.on:
            return Verdict(True, "disabled", None, None)
        root = Path(root)
        if not root.is_dir():
            return Verdict(True, "no-root", None, None)
        path = lock_path(root, self.store)
        now = self.clock()
        rec = read_lock(path)
        if rec is not None and rec.get("token") == self.token:
            self._write(path, now, rec.get("claimed_at"))
            return self._won(path, "held")
        if rec is None:
            reason = "claimed"
        else:
            live, why = self._owner_live(rec, now)
            if live:
                return Verdict(False, "owner-live", rec, str(path))
            reason = "took-over:" + why
        self._write(path, now)
        back = read_lock(path)  # whoever's token is on disk after the write owns the root
        if back is not None and back.get("token") == self.token:
            return self._won(path, reason)
        return Verdict(False, "lost-race", back, str(path))

    def allows(self, root, prefix) -> bool:
        try:
            v = self.check(root)
        except Exception as e:  # noqa: BLE001 — fail OPEN: today's behavior is to sweep
            v = Verdict(True, f"error:{type(e).__name__}: {e}", None, None)
        self._note(prefix, root, v)
        return v.owned

    def release(self) -> None:
        """Remove the locks this gate still owns (thread exit). A lock another daemon
        has since taken over is left alone; a hard kill skips this and is covered by
        the pid probe and the TTL."""
        for path in list(self._held.values()):
            rec = read_lock(path)
            if rec is not None and rec.get("token") == self.token:
                with contextlib.suppress(OSError):
                    path.unlink()
        self._held.clear()

    # --- internals -----------------------------------------------------------
    def _won(self, path: Path, reason: str) -> Verdict:
        self._held[str(path)] = path
        return Verdict(True, reason, None, str(path))

    def _owner_live(self, rec: dict, now: float):
        """(live, why). Live = fresh heartbeat AND, on this host, a pid not known dead."""
        beat = rec.get("beat")
        if isinstance(beat, bool) or not isinstance(beat, (int, float)):
            return False, "no-heartbeat"
        age = now - beat
        ttl = ttl_for(rec.get("interval_s"))
        if age > ttl:
            return False, f"expired({int(age)}s>{int(ttl)}s)"
        if age < -TTL_CEIL_S:
            return False, "future-dated"
        pid = rec.get("pid")
        if (self.pid_alive is not None and rec.get("host") == self.host
                and isinstance(pid, int) and not isinstance(pid, bool)):
            try:
                alive = self.pid_alive(pid)
            except Exception:  # noqa: BLE001 — cannot tell is not the same as dead
                alive = None
            if alive is False:
                return False, "owner-pid-dead"
        return True, "fresh"

    def _record(self, now: float, claimed_at) -> dict:
        port = None
        if self.port is not None:
            with contextlib.suppress(Exception):
                port = self.port()
        return {"v": SCHEMA, "token": self.token, "pid": self.pid, "port": port,
                "clone": self.clone, "machine": self.machine, "host": self.host,
                "store": hashlib.sha1(self.store.encode("utf-8")).hexdigest()[:12],
                "interval_s": self.interval_s,
                "claimed_at": claimed_at if isinstance(claimed_at, (int, float)) else now,
                "beat": now}

    def _write(self, path: Path, now: float, claimed_at=None) -> None:
        tmp = path.with_name(f"{path.name}.{self.pid}.{self.token[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(self._record(now, claimed_at), sort_keys=True),
                           encoding="utf-8")
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()  # gone already when the replace succeeded

    def _note(self, prefix, root, v: Verdict) -> None:
        """Print a root's ownership state when it CHANGES, never once per tick."""
        state = (v.owned, (v.owner or {}).get("token"),
                 v.reason if v.reason.startswith("error") else "")
        if self._seen.get(str(root)) == state:
            return
        self._seen[str(root)] = state
        if v.owned:
            self.log(f"[owncloud-sweep-owner] {prefix} root: this daemon sweeps it ({v.reason})")
            return
        o = v.owner or {}
        age = self.clock() - o["beat"] if isinstance(o.get("beat"), (int, float)) else "?"
        self.log(f"[owncloud-sweep-owner] {prefix} root: swept by another live daemon "
                 f"(pid {o.get('pid')}, port {o.get('port')}, clone {o.get('clone')}, "
                 f"machine {o.get('machine')}, heartbeat {int(age) if age != '?' else age}s ago); "
                 f"this daemon does not push it ({v.reason})")
