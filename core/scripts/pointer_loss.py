#!/usr/bin/env python3
"""pointer_loss.py — report-only reader of daemon.log pointer-loss events ().

lifecycle.PointerWatch (mind_api/src/lifecycle.py) republishes a daemon's pointer files
(daemon.pid, daemon.port, daemon.parent.pid, daemon.host) when they go missing or wrong, and
records each repair as one JSON line in mind_api/state/daemon.log:

    {"ts": "<local %Y-%m-%dT%H:%M:%S>", "event": "pointers-republished", "version": "2.12.129",
     "pid": ..., "port": ..., "damaged": [...], "damaged_passes": ..., "uptime_s": ...,
     "file_age_s": {...}, "launcher_alive": ..., "spawn_log_tail": ..., "repairs": ...}

or event "pointers-write-failed" with an "error" field. Once a daemon carries PointerWatch a
loss heals in about 20 s and nothing else records that it happened; before this reader the
four losses of 2026-11-29 to 12-02 were found only by sessions reading the log.

This module is the READ half: a pure scan() the watchdog probe calls. It never files goals and
never raises on a malformed line — a bad line is skipped, because a log reader must not be the
thing that breaks the thing it watches.

VERSION FLOOR. A daemon that predates PointerWatch (landed 2026-12-03, first carrying version
2.12.129) CANNOT write these events, so a log with zero pointer events is NOT evidence of
health: the scan reports verdict "unable-to-write" whenever the newest event it can see carries
a version below the floor, or when the log carries no versioned event at all. Absence of signal
is not health (guard-980 class).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

POINTER_EVENTS = frozenset({"pointers-republished", "pointers-write-failed"})

# PointerWatch landed 2026-12-03 (commit 569359f532); the first daemon version that carries it
# is 2.12.129. A daemon older than this cannot write the events, so its quiet log proves nothing.
POINTERWATCH_VERSION_FLOOR = (2, 12, 129)

# Trailing window for a "pointer loss happened" reading: 24 h. The events carry a naive LOCAL
# timestamp (lifecycle.log_event formats with time.localtime), so the window is computed in the
# same local clock.
WINDOW_SECONDS = 24 * 3600

# One scan reads at most this much of the log's tail. daemon.log measured 122 KB on one box;
# 2 MiB is generous and bounds the read on a pathological log.
MAX_SCAN_BYTES = 2 * 1024 * 1024

# Verdicts.
VERDICT_CLEAN = "clean"                    # events readable, none in window, daemon carries PointerWatch
VERDICT_POINTER_LOSS = "pointer-loss"     # >=1 pointer event inside the window
VERDICT_UNABLE_TO_WRITE = "unable-to-write"  # newest versioned event predates the floor (or none seen)
VERDICT_NO_LOG = "no-log"                 # log absent or empty: no reading at all


def _parse_version(version: str) -> Optional[tuple]:
    """('2.12.129') -> (2, 12, 129); None when it is not a dotted numeric version."""
    if not version:
        return None
    parts = []
    for chunk in str(version).split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            return None
        parts.append(int(digits))
    return tuple(parts) if parts else None


def _ts_epoch(ts: str) -> Optional[float]:
    """A lifecycle.log_event ts (naive local %Y-%m-%dT%H:%M:%S) -> epoch, or None."""
    if not ts:
        return None
    try:
        return time.mktime(time.strptime(str(ts), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def scan(log_path: Path, now_epoch: Optional[float] = None,
         version_floor: tuple = POINTERWATCH_VERSION_FLOOR,
         window_seconds: int = WINDOW_SECONDS) -> dict:
    """Read daemon.log and report pointer-loss activity in a trailing window.

    Returns {"verdict", "count", "events", "latest_version", "error"}.
      - events: the pointer-loss records inside the window, newest last (each with its ts).
      - latest_version: version string of the newest event of ANY kind the scan saw.
      - verdict per the constants above. A malformed line is skipped, never fatal.
    """
    result = {"verdict": VERDICT_NO_LOG, "count": 0, "events": [],
              "latest_version": None, "error": None}
    try:
        size = log_path.stat().st_size
    except OSError:
        return result
    if size == 0:
        return result
    try:
        with open(log_path, "rb") as f:
            if size > MAX_SCAN_BYTES:
                f.seek(size - MAX_SCAN_BYTES)
                f.readline()  # drop the partial first line
            data = f.read()
    except OSError as e:
        result["error"] = f"{type(e).__name__}: {e}"
        return result

    now = now_epoch if now_epoch is not None else time.time()
    cutoff = now - window_seconds
    pointer_events = []
    newest_version: Optional[str] = None
    newest_version_epoch: Optional[float] = None

    for raw in data.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue  # a malformed line is skipped, never fatal
        if not isinstance(rec, dict):
            continue
        ts_epoch = _ts_epoch(rec.get("ts", ""))
        version = rec.get("version")
        if isinstance(version, str) and version:
            if newest_version_epoch is None or (ts_epoch is not None and ts_epoch >= newest_version_epoch):
                newest_version = version
                newest_version_epoch = ts_epoch
        if rec.get("event") in POINTER_EVENTS:
            if ts_epoch is None or ts_epoch >= cutoff:
                # An event with no readable ts is counted: it is positive evidence, and
                # dropping it would let a corrupt clock hide a loss.
                pointer_events.append(rec)

    result["events"] = pointer_events
    result["count"] = len(pointer_events)
    result["latest_version"] = newest_version

    if pointer_events:
        result["verdict"] = VERDICT_POINTER_LOSS
        return result

    newest_parsed = _parse_version(newest_version) if newest_version else None
    if newest_parsed is None or newest_parsed < version_floor:
        # No versioned event at all, or the newest one predates PointerWatch: this daemon
        # cannot (or did not) write the events, so a zero count is NOT a clean reading.
        result["verdict"] = VERDICT_UNABLE_TO_WRITE
        return result

    result["verdict"] = VERDICT_CLEAN
    return result