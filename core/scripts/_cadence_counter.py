#!/usr/bin/env python3
"""Shared completed-goal counter for the cadence rituals ().

THE DEFECT THIS FIXES. The cadence rituals (l1-skew-check, scar-tissue-check,
completed-not-closed-triage, guardrail-protocol-conflict-check,
felt-sense-cadence-check) each carried a local `_count_completed_goals` that
shelled out to fresh-eyes-cadence-check.py --print-current and returned 0 on
EVERY failure path: subprocess rc != 0, TimeoutExpired, OSError, and
unparseable stdout. A failed read was therefore indistinguishable from a real
zero count.

That 0 was load-bearing in two ways, both bad:
  1. The zero-guard (guard-1091) in each gate caught `current == 0` inside
     `diff < 0` and noop'd WITHOUT re-stamping — correct, but only because the
     guard could not tell a failure from a genuine empty store. The guard was
     the ONLY defense against the fake zero.
  2. When the box is loaded the 10s timeout straddles the producer's real
     runtime (measured 1.224s idle, 5.79-12.05s at load 33 — the goal title),
     so a loaded box made every cadence lane report a FAILED MEASUREMENT and
     starve.

THE FIX SHAPE (three parts):
  A. This module is the ONE counter. `count_current()` shells out to the same
     producer and RAISES CadenceCountError on every failure path. It never
     returns 0 as a sentinel: a real zero is returned as 0, a failed read is an
     exception.
  B. TIMEOUT is 30s, above the measured worst-case runtime under load (the
     10s value sat inside the observed 12.05s tail). felt-sense already ran 30s.
  C. Each gate keeps its own zero-guard but the counter now also signals failure
     explicitly, so a failed read is a FAILED MEASUREMENT by construction, not
     by inference from a zero.

The producers' own definition of "completed" (world+agent aspirations + archive,
census-folded, dedup per queue) is untouched — this module only changes how a
FAILURE is reported, not what a SUCCESS counts.
"""

import subprocess
import sys
from pathlib import Path

# Timeout sized above the measured worst-case producer runtime. The prior 10s
# value straddled the observed tail (5.79-12.05s at load 33); felt-sense already
# used 30s. 30s keeps a loaded box out of the failure path without letting a
# truly hung producer block the ritual forever.
TIMEOUT_SECONDS = 30


class CadenceCountError(Exception):
    """Raised when the completed-goal count could not be READ.

    Deliberately distinct from a real zero: a caller that catches this knows
    the count FAILED and must not treat the result as a basis. A real zero is
    a valid count (returned as 0); this exception is not.
    """


def _producer_path() -> Path:
    """Resolve fresh-eyes-cadence-check.py next to this module.

    Both files live in core/scripts/, so the sibling path is stable regardless
    of how the consumer was invoked (direct, via -m, or from a test harness).
    """
    return Path(__file__).resolve().parent / "fresh-eyes-cadence-check.py"


def count_current() -> int:
    """Return the current completed-goal count, or raise CadenceCountError.

    Shells out to fresh-eyes-cadence-check.py --print-current (the single
    producer every cadence ritual shares) and parses its stdout. Every failure
    mode raises; a genuine zero returns 0.
    """
    script = str(_producer_path())
    try:
        result = subprocess.run(
            [sys.executable, script, "--print-current"],
            cwd=str(Path(__file__).resolve().parent.parent.parent),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as e:
        raise CadenceCountError(
            f"completed-goal count timed out after {TIMEOUT_SECONDS}s: {e}"
        ) from e
    except OSError as e:
        raise CadenceCountError(
            f"completed-goal count could not spawn producer: {e}"
        ) from e

    if result.returncode != 0:
        raise CadenceCountError(
            f"completed-goal producer exited rc={result.returncode}: "
            f"{(result.stderr or '').strip()[:300]}"
        )

    out = (result.stdout or "").strip()
    if not out:
        raise CadenceCountError("completed-goal producer printed no count")
    try:
        return int(out)
    except ValueError as e:
        raise CadenceCountError(
            f"completed-goal producer stdout not an int: {out!r}"
        ) from e