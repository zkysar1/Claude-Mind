"""Trailing-window cap for evolution-cadence-check.py ().

WHY: the per-session cap (loop_state.evolutions >= max_evolutions_per_session)
is tested BEFORE the cadence in decide(), so a perpetual-loop session gets two
evolution passes and then none, however stale last_evolution_at_time is — the
2026-12-09 starvation: 15 days stale, stamp 2026-11-24T10:17:17, cadence 12h,
cap 2/2 reached, and the log's last evolution_pass row dated 2026-11-24.

THE FIX (zeta's filed decision, g-378-17919): count the cap over a TRAILING 24h
window of evolution PASSES instead of the loop session. log_pass_ages is the
list of ages (hours ago) of evolution_pass rows read from the evolution log
(meta/evolution-log.jsonl, the fleet-wide pass history); a pass counts toward
the cap only when its age is < window_hours. The cap is therefore "max_evo
passes in the last 24h" — a stale stamp always re-arms, because the passes that
held the cap age out. log_pass_ages None means the log is UNAVAILABLE (missing
or unreadable): fall CLOSED to the old per-session counter, with a loud warn.
The session counter stays as the fallback so a fresh deployment or a broken log
never spuriously fires.

These tests pin the pure decision: a capped-but-STALE session fires; passes
inside the trailing window still noop; the session cap re-arms once passes age
out of the window; the fallback fires when the log is unavailable.

Pattern: same importlib + sys.path shape as test_evolution_cadence_check.py
(the script name has hyphens, so it cannot be a plain `import`).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "evolution-cadence-check.py"

NOW = dt.datetime(2026, 12, 9, 17, 0, 0)
NOW_EPOCH = NOW.timestamp()
CADENCE = 12.0      # maintenance_cadence.evolution.hours_cadence
MAX_EVO = 2         # global.max_evolutions_per_session
WINDOW_H = 24.0     # trailing-window hours for the cap


def _import():
    spec = importlib.util.spec_from_file_location(
        "evolution_cadence_window_check", SCRIPT
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["evolution_cadence_window_check"] = mod
    spec.loader.exec_module(mod)
    return mod


def _epoch(iso: str) -> float:
    return dt.datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S").timestamp()


def test_capped_but_stale_fires():
    """RED under the current decide(): cap reached + stamp 15 days stale must
    FIRE (the starvation g-378-17919 names), with zero window passes."""
    m = _import()
    last = "2026-11-24T10:17:17"  # ~15 days before NOW
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [], WINDOW_H
    )
    assert code == 0
    assert warn is None
    assert "fire:" in msg


def test_two_passes_inside_window_still_noop():
    """Cap is NOT a hard stop: 2 passes inside the trailing 24h window noop,
    even when the stamp is stale (a fresh pass resets the staleness clock)."""
    m = _import()
    last = "2026-12-09T10:00:00"  # 7h stale, still >= no — fresh is 12h; 7h < 12h
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [0.5, 6.0], WINDOW_H
    )
    assert code == 1
    assert warn is None


def test_passes_aging_out_of_window_rearm():
    """Session counter says capped, but both window passes are older than the
    trailing window -> cap has zero recent passes -> stale stamp FIRES."""
    m = _import()
    last = "2026-12-07T10:00:00"  # 55h stale
    code, msg, warn = m.decide(
        last,
        _epoch(last),
        CADENCE,
        MAX_EVO,
        MAX_EVO,
        NOW_EPOCH,
        [30.0, 30.0],  # two passes 30h ago: outside the 24h window
        WINDOW_H,
    )
    assert code == 0
    assert "fire:" in msg
    assert warn is None


def test_window_unavailable_falls_back_to_session_cap():
    """No window rows readable at all (None): fail CLOSED to the old session
    cap — a capped session noops, loud, never spuriously fires."""
    m = _import()
    last = "2026-11-24T10:17:17"  # stale
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, None, WINDOW_H
    )
    assert code == 1
    assert "evolution cap reached" in msg
    # the fallback is loud (capped-and-stale) so the shape stays visible
    assert warn is not None and "capped-and-stale" in warn and "fallback" in warn


def test_window_unavailable_fresh_stamp_still_noops():
    """Fallback path: stamp fresh, session cap not reached -> noop (unchanged)."""
    m = _import()
    last = "2026-12-09T12:30:00"  # 0.5h old
    code, msg, warn = m.decide(
        last, _epoch(last), CADENCE, 1, MAX_EVO, NOW_EPOCH, None, WINDOW_H
    )
    assert code == 1
    assert warn is None


def test_window_unavailable_unset_stamp_fires():
    """Fallback path: stamp unset fires regardless of window (unchanged)."""
    m = _import()
    code, msg, warn = m.decide(None, None, CADENCE, 0, MAX_EVO, NOW_EPOCH, None, WINDOW_H)
    assert code == 0
    assert "unset" in msg


def test_window_unparseable_stamp_still_fails_open_noop():
    """An unparseable stamp is staleness-indeterminate: NOOP + loud warn, even
    when the window would otherwise fire (guard-424)."""
    m = _import()
    code, msg, warn = m.decide(
        "garbage-not-a-date", None, CADENCE, MAX_EVO, MAX_EVO, NOW_EPOCH, [], WINDOW_H
    )
    assert code == 1
    assert msg == ""
    assert warn is not None and "unparseable" in warn