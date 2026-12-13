""" — the precheck budget meter must not read a stale sensor as a live zone.

Two defects, both pinned here:

A) `start` snapshots the zone from context-budget.json via read_zone() with no
   age check. If the status line stopped writing (a harness that never renders
   the status line never refreshes it), the snapshot holds a stale 'tight' and
   `check` lets it govern: measured 2026-12-11/12 on zeta, a 3h+ old zone=tight
   reading produced zone-drop:tight on every deferrable cadence sweep, starving
   fresh-eyes-review / felt-sense / strategic-scan. The banner already fixed the
   identical problem for the DISPLAY path (context-budget-banner.sh,
   STALE_AFTER_S=1800); the meter that CONSUMES the same file had no bound.

B) _precheck_budget_reserve.reserve_decision advances last_retro_iter on ANY
   'run' for a retrospection sweep, including --zone-exempt battery runs
   (reason 'zone-exempt:tight'). parent-supersession-sweep runs EVERY iteration
   under the battery, so the counter never goes stale and the g-303-06
   reservation can never fire. Only a DISPATCH-TIME decision may advance it.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_precheck_budget_meter_stale_zone.py -q
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

_SCRIPTS = Path(__file__).resolve().parent.parent
_METER = _SCRIPTS / "aspirations-precheck-budget-meter.sh"

# A deferrable sweep that is NOT retrospection-class, so a drop assertion here
# cannot be flipped back to run by the  reservation.
DEFERRABLE = "locus-sweep"
# A retrospection-class deferrable: the one the reservation exists for.
RETRO_SWEEP = "parent-supersession-sweep"
STALE_AFTER_S = 1800  # the banner's bound — the meter must match it


def _meter(agent_dir, *args):
    env = dict(os.environ)
    env["MIND_AGENT_DIR"] = str(agent_dir)
    env.pop("BODY_ROLE", None)
    r = subprocess.run(
        [BASH, _METER.as_posix(), *args],
        capture_output=True, text=True, timeout=120, env=env,
        cwd=str(_SCRIPTS.parent.parent),
    )
    return r.returncode, r.stdout.strip(), r.stderr


@pytest.fixture
def agent_dir(tmp_path):
    d = tmp_path / "agent"
    (d / "session").mkdir(parents=True)
    return d


def _seed_state(agent_dir, snapshot_zone="tight", start_ms=None):
    # start 10 min in the past: a sensor aged < 600 s is then strictly newer
    # than start_ms (the  live-refresh gate) AND inside the
    # STALE_AFTER_S bound, so the two gates can be discriminated independently.
    start_ms = start_ms if start_ms is not None else int(time.time() * 1000) - 600_000
    state = {
        "start_ms": start_ms,
        "cap_ms": 9000,
        "budget_pct": 10,
        "iteration_budget_ms": 90000,
        "zone": snapshot_zone,
        "zone_drop_rules": {"tight": ["deferrable"]},
        "sweeps": [],
    }
    p = agent_dir / "session" / "precheck-budget-state.json"
    p.write_text(json.dumps(state), encoding="utf-8")
    return start_ms


def _seed_sensor(agent_dir, zone, *, age_s):
    """Write context-budget.json with an mtime `age_s` seconds in the past."""
    p = agent_dir / "session" / "context-budget.json"
    p.write_text(json.dumps({"zone": zone, "used_pct": 71}), encoding="utf-8")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def _read_state(agent_dir):
    return json.loads(
        (agent_dir / "session" / "precheck-budget-state.json").read_text(encoding="utf-8")
    )


# ── defect A: a stale sensor must not govern ─────────────────────────────────

def test_a_stale_tight_sensor_fails_open_to_run(agent_dir):
    """The measured defect: 3h+ old zone=tight must NOT drop a deferrable."""
    _seed_state(agent_dir, "tight")
    _seed_sensor(agent_dir, "tight", age_s=3 * 3600)
    rc, out, _ = _meter(agent_dir, "check", DEFERRABLE)
    assert rc == 0
    assert out == "run", f"a stale tight sensor manufactured a drop: {out!r}"


def test_stale_fail_open_records_source_and_age(agent_dir):
    """The state must say WHY the zone was not trusted (guard-772: silence is not a record)."""
    _seed_state(agent_dir, "tight")
    _seed_sensor(agent_dir, "tight", age_s=2 * 3600)
    _meter(agent_dir, "check", DEFERRABLE)
    st = _read_state(agent_dir)
    assert st.get("zone_source") == "sensor-stale-fail-open", st.get("zone_source")
    assert st.get("zone_age_s", 0) >= STALE_AFTER_S, st.get("zone_age_s")


def test_a_fresh_tight_sensor_still_drops(agent_dir):
    """The anti-over-correction control: a CURRENT tight reading still governs."""
    _seed_state(agent_dir, "fresh")
    _seed_sensor(agent_dir, "tight", age_s=60)
    rc, out, _ = _meter(agent_dir, "check", DEFERRABLE)
    assert rc == 0
    assert out == "drop", f"a genuinely tight window no longer drops: {out!r}"


def test_a_fresh_sensor_inside_the_bound_still_refreshes(agent_dir):
    """Boundary control: inside the bound and newer than start_ms -> live path."""
    _seed_state(agent_dir, "tight")
    _seed_sensor(agent_dir, "fresh", age_s=300)  # newer than start (-600s), < 1800
    rc, out, _ = _meter(agent_dir, "check", DEFERRABLE)
    assert rc == 0
    assert out == "run"
    st = _read_state(agent_dir)
    assert st.get("zone_source") == "live-sensor", st.get("zone_source")


# ── defect B: zone-exempt runs must not advance the reservation counter ──────

def test_zone_exempt_run_does_not_advance_the_reservation(agent_dir):
    """A battery run (zone-exempt) must leave last_retrospection_run_iter alone."""
    start_ms = _seed_state(agent_dir, "tight")
    _seed_sensor(agent_dir, "tight", age_s=60)
    tracker = agent_dir / "session" / "precheck-retrospection-tracker.json"
    tracker.write_text(json.dumps({"iter": 5453, "last_retrospection_run_iter": 5400}),
                       encoding="utf-8")
    _meter(agent_dir, "check", RETRO_SWEEP, "--zone-exempt")
    tr = json.loads(tracker.read_text(encoding="utf-8"))
    assert tr["last_retrospection_run_iter"] == 5400, (
        f"zone-exempt battery run advanced the reservation counter: {tr}")


def test_dispatch_time_run_still_advances_the_reservation(agent_dir):
    """A dispatch-time retrospection run (not zone-exempt) DOES advance it."""
    _seed_state(agent_dir, "fresh")
    _seed_sensor(agent_dir, "fresh", age_s=60)
    tracker = agent_dir / "session" / "precheck-retrospection-tracker.json"
    tracker.write_text(json.dumps({"iter": 5453, "last_retrospection_run_iter": 5400}),
                       encoding="utf-8")
    _meter(agent_dir, "check", RETRO_SWEEP)
    tr = json.loads(tracker.read_text(encoding="utf-8"))
    assert tr["last_retrospection_run_iter"] == 5453, (
        f"dispatch-time run did not advance the reservation counter: {tr}")


def test_stale_retrospection_still_reserved_under_tight(agent_dir):
    """The reservation itself still works once the counter is genuinely stale."""
    _seed_state(agent_dir, "tight")
    _seed_sensor(agent_dir, "tight", age_s=60)
    tracker = agent_dir / "session" / "precheck-retrospection-tracker.json"
    tracker.write_text(json.dumps({"iter": 5453, "last_retrospection_run_iter": 5400}),
                       encoding="utf-8")
    rc, out, _ = _meter(agent_dir, "check", RETRO_SWEEP)
    assert rc == 0
    assert out == "run", f"stale retrospection not reserved: {out!r}"
    tr = json.loads(tracker.read_text(encoding="utf-8"))
    assert tr["last_retrospection_run_iter"] == 5453