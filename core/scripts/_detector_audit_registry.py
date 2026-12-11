"""Detector-audit registry () — SSOT for the auto-close sweep.

WHY THIS FILE EXISTS
--------------------
unblock-parent-status-sweep.py and routing-audit-target-status-sweep.py each
close ONE producer's derived goals when the thing they were derived FROM goes
terminal — and each reports applied=0 on everything outside its own scope,
forever, invisibly from its own output. Two other detectors file goals with the
IDENTICAL lifecycle and nothing closes them: reason-less-blocked-check.py
(precheck 0.5b.11) and cadence-stale-canary.py (g-115-2986). That is finding
[2] of g-115-10258 (g-001-869), measured twice in one session on 2026-09-17:

  - g-001-832 filed naming exactly one target; the target completed 36 min
    later; the audit sat pending ~12h and had to be hand-executed.
  - g-001-810 filed naming a curriculum cadence stalled for 3 runs; its
    dispatch stamp advanced two days later, before anyone executed it.

SOUND SHAPE (the finding names it as option (a)): a REGISTRY with one row per
detector, keyed on that detector's EXACT producer signal, so adding a detector
means adding a row and NEVER widening a regex. This file is that registry.
The sweep (detector-audit-resolution-sweep.py) reads it; no sweep may match
title prose (a loose predicate that auto-CLOSES goals is far worse than a narrow
one that leaves some open — a wrongly-closed Investigate is SILENT).

RESOLUTION SIGNAL — per detector, what "the thing it was filed about has
resolved" means, and how the sweep measures it:

  reason-less-blocked-audit
    Producer:  reason-less-blocked-check.py (origin_signal
               AUDIT_ORIGIN_SIGNAL = investigate:reason-less-blocked-audit).
    Filed about: goals that are status=blocked with an EMPTY blocker reference
               schema (no blocker_ref, no blocked_by, no defer_reason).
    Resolution: the detector's OWN reason_less_count == 0 — every reason-less
               flagged goal has since gained a structured blocker field, been
               unblocked, or left the active queue. The detector publishes that
               count on every run; the sweep invokes it (read-only by default,
               no --apply) and reads the count. No target parsing needed — this
               is the finding's "cheap partial" in its general form.

  cadence-stale-canary:<cadence>
    Producer:  cadence-stale-canary.py (origin_signal
               investigate:cadence-stale-canary:<cadence>, one per cadence in
               _cadence_registry).
    Filed about: one cadence's dispatch staying stale (FIRE) across >= threshold
               consecutive canary runs.
    Resolution: the SAME cadence's check_cmd no longer FIREs (exit != 0 ==
               noop). The sweep runs the registry's check_cmd read-only, exactly
               as the canary does (_run_check semantics: exit 0 == FIRE, any
               non-zero == noop, spawn error == not firing + surfaced).
               The cadence list is IMPORTED from _cadence_registry (the same
               SSOT the canary reads), so a new cadence needs no new row here
               — its row's key is derived from the registry, never hand-typed.

FAIL-CLOSED BY CONSTRUCTION
---------------------------
A row whose resolution measurement cannot run (detector missing, check spawn
error, unparsable count) yields NO close for its detector class — the sweep
surfaces the measurement error instead. Leaving a stale audit open is the safe
direction; silently closing one is not.

Adding a detector = adding a row (or, for cadences, nothing at all: the row is
key-derived from _cadence_registry). Never widen a regex to cover a new
producer.
"""

from __future__ import annotations

import re
from pathlib import Path

# --- reason-less-blocked-audit ---------------------------------------------
# Exact producer constant. Mirrors reason-less-blocked-check.AUDIT_ORIGIN_SIGNAL
# (the producer's own value is the SSOT; this copy is pinned by a test in
# test_detector_audit_resolution_sweep.py so the two can never drift silently).
REASON_LESS_ORIGIN_SIGNAL = "investigate:reason-less-blocked-audit"
REASON_LESS_PRODUCER = "reason-less-blocked-check.py"

# --- cadence-stale-canary ---------------------------------------------------
# Exact producer prefix. Mirrors cadence-stale-canary's stamp
# (f"investigate:cadence-stale-canary:{cadence}"); the per-cadence rows are
# DERIVED from _cadence_registry.cadences() at sweep time, never hand-listed.
CADENCE_ORIGIN_PREFIX = "investigate:cadence-stale-canary:"
CADENCE_PRODUCER = "cadence-stale-canary.py"

# Resolution strategies the sweep dispatches on.
RESOLVE_BY_DETECTOR_COUNT = "detector_count"      # reason-less: detector's own count == 0
RESOLVE_BY_CADENCE_CHECK = "cadence_check"        # per-cadence: check_cmd no longer FIREs

REGISTRY_VERSION = "1"


def reason_less_match(origin_signal: str) -> bool:
    """Exact match on the reason-less audit producer signal. Not a prefix, not
    a regex on prose: the producer's whole origin_signal value."""
    return (origin_signal or "").strip() == REASON_LESS_ORIGIN_SIGNAL


def cadence_match(origin_signal: str) -> str | None:
    """Return the cadence name when origin_signal is exactly
    'investigate:cadence-stale-canary:<cadence>' for a cadence the SSOT
    registry names, else None. The name must be a real registry cadence —
    a signal carrying an unknown suffix is NOT this producer's (fail-closed:
    never close on a signal this registry cannot account for)."""
    os_ = (origin_signal or "").strip()
    if not os_.startswith(CADENCE_ORIGIN_PREFIX):
        return None
    name = os_[len(CADENCE_ORIGIN_PREFIX):]
    known = _registry_cadence_names()
    if known is not None and name not in known:
        return None
    return name or None


def _registry_cadence_names() -> set[str] | None:
    """Names of the cadences _cadence_registry declares, or None when the
    registry cannot be imported (the sweep then fail-closes per signal)."""
    try:
        from _cadence_registry import cadences
        return {c["name"] for c in cadences()}
    except Exception:
        return None


def rows() -> list[dict]:
    """The registry as data: one row per detector class.

    Each row: detector (producer script), origin key, resolution strategy,
    and — for the cadence rows — the check command the sweep runs read-only.
    Cadence rows are derived from _cadence_registry so adding a cadence adds
    a row with no edit here.
    """
    out: list[dict] = [
        {
            "detector": REASON_LESS_PRODUCER,
            "origin_signal": REASON_LESS_ORIGIN_SIGNAL,
            "resolution": RESOLVE_BY_DETECTOR_COUNT,
        },
    ]
    try:
        from _cadence_registry import cadences
        for c in cadences():
            out.append({
                "detector": CADENCE_PRODUCER,
                "origin_signal": CADENCE_ORIGIN_PREFIX + c["name"],
                "resolution": RESOLVE_BY_CADENCE_CHECK,
                "cadence": c["name"],
                "check_cmd": list(c["check_cmd"]),
            })
    except Exception:
        # Registry unreadable: cadence rows cannot be derived. The reason-less
        # row still stands; the sweep fail-closes cadence signals it cannot
        # account for (cadence_match returns None without the registry).
        pass
    return out
