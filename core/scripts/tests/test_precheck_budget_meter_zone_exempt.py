""" -- the deferrable battery is self-bounded, so the meter's tight-zone drop does not gate it.

`zone_drop_rules.tight = [deferrable]` made the battery drop almost every lane it asks about (45 a pass)
at zone tight. MEASURED on the five reducers' precheck-drops ledgers, the 14 days to 2026-11-15: 360 of
1,095 battery rows were tight; those rows executed 1.5 % of their lane-passes (non-tight rows 75.1 %);
15,807 of the fleet's 24,194 not-executed lane-passes (65.3 %) were meter drops; each tight row made
iteration-open print the same BLIND rows (4,178 B) that executing the lanes replaces with a finding row
per lane that has a finding (321-1,112 B on three normal-zone passes). On those passes dropping saved
no context, and it made the entry partial.

The fix is one optional argument. `meter check <sweep> --zone-exempt` skips the zone drop for that call and
nothing else: the lane is still ASKED (so the meter's lane accounting stays whole, guard-2832), still gets
its `executed` witness, and the tier table is untouched. The battery passes it on every metered lane. The
meter's own drop path stays live for every caller that does not pass it: the cadence rituals' dispatch-time
checks keep waiting for fresh budget (guard-7075).

THE TESTS RUN THE REAL SCRIPT, and each pins one half of a pair that must DISAGREE (guard-3292): the same
lane at the same zone drops without the flag and runs with it. The last test replays the argv the REAL
battery sends for a lane on the REAL meter (guard-3625: a mechanism whose enabling flag is absent at the one
call site is a mechanism that was never built).
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

_SCRIPTS = Path(__file__).resolve().parent.parent
_METER = _SCRIPTS / "aspirations-precheck-budget-meter.sh"
_BATTERY = _SCRIPTS / "precheck-deferrable-battery.py"

# Deferrable, and NOT retrospection-class: a retrospection sweep's tight drop can be overridden back to
# `run` by the reservation, which would make a `drop` assertion pass or fail for reasons that are not the zone.
DEFERRABLE = "locus-sweep"
ALWAYS_RUN = "tree-debt-gate"

import time

# Re-anchored from the fixed 2023 constant (): the meter's staleness
# bound (CB_STALE_AFTER_S=1800) measures sensor age against the REAL clock, so a
# 2-year-old start_ms made every fixture sensor look stale. `now - 10 min` keeps
# the sensor-vs-start relationship identical while putting the fixture inside the bound.
# "now" is read per TEST, never at import (guard-566, guard-4364): read at import, the sensor (start + 600 s)
# crossed the 1800 s bound once a test ran 1800 s after collection, and five tests here went red in long
# suite runs and green alone (measured 2026-12-16 with the import clock shifted back 3900 s).
_START_S = None
START_MS = None


@pytest.fixture(autouse=True)
def _anchor_at_execution(monkeypatch):
    start_s = time.time() - 600.0
    monkeypatch.setattr(sys.modules[__name__], "_START_S", start_s)
    monkeypatch.setattr(sys.modules[__name__], "START_MS", int(start_s * 1000))


def _meter(agent_dir, *args):
    env = dict(os.environ)
    env["MIND_AGENT_DIR"] = str(agent_dir)  # _paths.sh's test-only seam: keeps the fixture out of agents/
    env.pop("BODY_ROLE", None)
    r = subprocess.run(
        [BASH, _METER.as_posix(), *args],  # guard-581: .as_posix(), never str(Path)
        capture_output=True, text=True, timeout=120, env=env,
        cwd=str(_SCRIPTS.parent.parent),
    )
    return r.returncode, r.stdout.strip(), r.stderr


@pytest.fixture
def agent_dir(tmp_path):
    d = tmp_path / "agent"
    (d / "session").mkdir(parents=True)
    return d


def _seed_tight(agent_dir):
    """A meter window open at zone tight, with a live sensor that agrees (so the live-zone refresh,
    g-115-9091, does not flip the zone and make a `drop` here a statement about the sensor)."""
    state = {
        "start_ms": START_MS, "cap_ms": 9000, "budget_pct": 10, "iteration_budget_ms": 90000,
        "zone": "tight", "zone_drop_rules": {"tight": ["deferrable"]}, "sweeps": [],
    }
    sf = agent_dir / "session" / "precheck-budget-state.json"
    sf.write_text(json.dumps(state), encoding="utf-8")
    sensor = agent_dir / "session" / "context-budget.json"
    sensor.write_text(json.dumps({"zone": "tight", "used_pct": 90}), encoding="utf-8")
    os.utime(sensor, (_START_S + 600, _START_S + 600))
    return sf


def _state(agent_dir):
    return json.loads((agent_dir / "session" / "precheck-budget-state.json").read_text(encoding="utf-8"))


def _drop_log(agent_dir):
    p = agent_dir / "session" / "precheck-drops.jsonl"
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


# -- the pair that must disagree ---------------------------------------------------------

def test_without_the_flag_a_tight_zone_still_drops_a_deferrable_lane(agent_dir):
    """The anti-vacuity half: the drop path is live in this harness, so the `run` below is a decision."""
    _seed_tight(agent_dir)
    rc, out, _ = _meter(agent_dir, "check", DEFERRABLE)
    assert rc == 0 and out == "drop", f"the tight-zone drop must stay live for callers that do not pass the flag: {out!r}"
    assert [r["sweep"] for r in _drop_log(agent_dir)] == [DEFERRABLE]


def test_with_the_flag_the_same_lane_at_the_same_zone_runs(agent_dir):
    _seed_tight(agent_dir)
    rc, out, _ = _meter(agent_dir, "check", DEFERRABLE, "--zone-exempt")
    assert rc == 0 and out == "run", f"--zone-exempt did not lift the tight-zone drop: {out!r}"


def test_an_exempt_check_is_recorded_as_a_decision_and_leaves_no_drop_row(agent_dir):
    """The lane is still ASKED (it counts in tail_considered) and the reason names the lifted rule. A drop
    row for a lane that then ran would be the telemetry lie the `executed` witness was built to end."""
    _seed_tight(agent_dir)
    _meter(agent_dir, "check", DEFERRABLE, "--zone-exempt")
    rows = [s for s in _state(agent_dir)["sweeps"] if s["sweep"] == DEFERRABLE]
    assert rows == [{"sweep": DEFERRABLE, "tier": "deferrable", "decision": "run",
                     "reason": "zone-exempt:tight", "elapsed_ms": rows[0]["elapsed_ms"]}]
    assert _drop_log(agent_dir) == [], "an exempt check wrote a drop row"


def test_the_flag_may_come_before_the_sweep_name(agent_dir):
    """rb-873: a wrapper that reads a flag at one position rejects it at another."""
    _seed_tight(agent_dir)
    rc, out, _ = _meter(agent_dir, "check", "--zone-exempt", DEFERRABLE)
    assert rc == 0 and out == "run"
    assert [s["sweep"] for s in _state(agent_dir)["sweeps"]] == [DEFERRABLE]


def test_the_flag_changes_nothing_for_an_always_run_sweep_or_for_end(agent_dir):
    _seed_tight(agent_dir)
    assert _meter(agent_dir, "check", ALWAYS_RUN)[1] == "run"
    assert _meter(agent_dir, "check", ALWAYS_RUN, "--zone-exempt")[1] == "run"
    # `end --keep-state` reads its flag from the same position the new flag could be read from
    rc, _, _ = _meter(agent_dir, "end", "--keep-state")
    assert rc == 0
    assert (agent_dir / "session" / "precheck-budget-state.json").is_file(), "end --keep-state unlinked the state"
    end_rows = [r for r in _drop_log(agent_dir) if r.get("event") == "precheck-end"]
    assert len(end_rows) == 1 and end_rows[0]["zone"] == "tight"


# -- the caller: pin the REAL battery's argv against the REAL meter --------------------------

def _load_battery():
    spec = importlib.util.spec_from_file_location("precheck_deferrable_battery_zone_exempt", _BATTERY)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("apply", [False, True])
def test_every_check_the_battery_sends_carries_the_flag_and_the_real_meter_honors_it(agent_dir, tmp_path, capsys, apply):
    db = _load_battery()
    calls = []

    def runner(argv, timeout):
        calls.append(list(argv))
        return 0, "", None, ""

    battery_agent = tmp_path / "battery-agent"
    (battery_agent / "session").mkdir(parents=True)  # the end row lands here, never in a live agent
    db.run(as_json=True, apply=apply, runner=runner, env={"MIND_AGENT_DIR": str(battery_agent)})
    capsys.readouterr()
    checks = [c for c in calls if c[0] == db._METER and c[1] == "check"]
    # The lanes the meter is ASKED about: a standing hold is never asked, and an apply-only lane
    # is asked only under apply (a dry run holds it before it reaches the meter).
    asked = {l["meter_name"] for l in db.LANES
             if l["meter_name"] and not l["hold"] and (apply or not l["apply_only"])}
    assert {c[2] for c in checks} == asked and asked, "the battery stopped asking the meter about some lane"
    missing = [c[2] for c in checks if c[3:] != ["--zone-exempt"]]
    assert not missing, f"the battery asked without --zone-exempt for: {missing}"
    # replay the argv the battery really sent for DEFERRABLE on the real meter: run with it, drop without
    sent = next(c for c in checks if c[2] == DEFERRABLE)
    _seed_tight(agent_dir)
    assert _meter(agent_dir, *sent[1:])[1] == "run"
    assert _meter(agent_dir, *sent[1:-1])[1] == "drop", "the control (the same argv minus the flag) must drop"
