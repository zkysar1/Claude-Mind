"""Lane X - scratch-archive retirement of this machine's temp/scratch-archive-* folders
(g-378-18297).

The lane runs scratch-archive-retire.py --apply --format json --older-than-days <cfg age>, one
agent at a time, and reads the verdict from each agent's exit code + JSON. These tests pin what a
stub cannot reach on its own: the interval off-switch, the machine stamp gating re-runs, the
pytest chokepoint (a test that did not ASK for the lane must never move the real archives), the
verdict shapes (ok / not-applicable / partial / refused-only-with-progress-stamp), that the age
from cfg actually reaches the subprocess command, and that a refusal-only run still stamps (the
refusals are the script's own verdicts, not a lane failure).
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HK = _load("housekeeping_tick_lane_x", "housekeeping-tick.py")

RCFG = {"scratch_archive_retire_interval_hours": 24, "scratch_archive_retire_age_days": 30}
AGENTS = ["agent-a", "agent-b"]


@pytest.fixture(autouse=True)
def _stub_agents(monkeypatch):
    """The box always has exactly AGENTS; every test that needs the real enumeration path gets it."""
    monkeypatch.setattr(HK, "_lane_x_agents", lambda: list(AGENTS))


def _stub(body, rc=0) -> tuple:
    """One JSON document on stdout, whatever the exit code; records every cmd it was asked to run."""
    seen: list[list[str]] = []

    def fn(agent: str, age_days: float) -> list[str]:
        seen.append([agent, age_days])
        return [sys.executable, "-c",
                "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
                json.dumps(body), str(rc)]
    return fn, seen


def _stub_rc(rc: int, body: dict | None = None) -> tuple:
    """The real script's contract: ALWAYS prints the JSON doc (even on refusal), exit 4 when ANY
    folder was refused (cited or young stay). The lane reads retired/refused counts from the doc,
    so a rc=4 stub without a doc reads as retired=0 and classifies as not-applicable."""
    doc = body if body is not None else _doc(retired=0, refused=2)
    seen: list[list[str]] = []

    def fn(agent: str, age_days: float) -> list[str]:
        seen.append([agent, age_days])
        return [sys.executable, "-c",
                "import sys; sys.stdout.write(sys.argv[1]); sys.exit(int(sys.argv[2]))",
                json.dumps(doc), str(rc)]
    return fn, seen


def _stamp(sp):
    return HK.load_state(HK._machine_state_path(sp)).get("last_scratch_archive_retire")


def _doc(retired=0, refused=0):
    return {"retired": retired, "refused": refused,
            "results": [{"verdict": "retire"} if retired else {"verdict": "refuse-young"}]}


def test_the_lane_is_off_when_the_interval_is_zero_or_absent(tmp_path):
    sp = tmp_path / "s.json"
    assert HK.run_lane_x(dict(RCFG, scratch_archive_retire_interval_hours=0), state_path=sp,
                         retire_cmd_fn=_stub(_doc())[0]) == {"verdict": "disabled"}
    assert HK.run_lane_x({}, state_path=sp, retire_cmd_fn=_stub(_doc())[0]) == {"verdict": "disabled"}


def test_a_pytest_tick_without_an_explicit_cmd_never_moves_the_real_archives(tmp_path):
    """The  chokepoint: under PYTEST_CURRENT_TEST (which this run always sets), a call
    that did not pass retire_cmd_fn must refuse before enumerating agents."""
    sp = tmp_path / "s.json"
    out = HK.run_lane_x(RCFG, state_path=sp)
    assert out["verdict"] == "skipped-under-pytest"
    assert not _stamp(sp)


def test_a_run_that_retired_reads_ok_and_stamps_the_machine(tmp_path):
    sp = tmp_path / "s.json"
    fn, _ = _stub(_doc(retired=1, refused=1))
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=fn)
    # the stub answers the SAME document for every agent: 2 agents -> retired 2, refused 2
    assert out["verdict"] == "ok" and out["retired"] == 2 and out["refused"] == 2
    assert set(out["agents"]) == set(AGENTS) and out["age_days"] == 30.0
    assert _stamp(sp)


def test_a_stamped_machine_is_not_due_within_the_interval(tmp_path):
    sp = tmp_path / "s.json"
    fn, _ = _stub(_doc(retired=1))
    t0 = dt.datetime(2026, 12, 13, 12, 0, 0)
    assert HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=fn, now=t0)["verdict"] == "ok"
    again = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub(_doc())[0],
                          now=t0 + dt.timedelta(hours=23))
    assert again["verdict"] == "not-due"
    later = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=fn, now=t0 + dt.timedelta(hours=25))
    assert later["verdict"] == "ok"


def test_an_agentless_box_is_not_applicable(tmp_path, monkeypatch):
    sp = tmp_path / "s.json"
    monkeypatch.setattr(HK, "_lane_x_agents", lambda: [])
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub(_doc())[0])
    assert out["verdict"] == "not-applicable"


def test_a_box_with_nothing_past_the_age_is_not_applicable_and_stamps(tmp_path):
    sp = tmp_path / "s.json"
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub(_doc(retired=0))[0])
    assert out["verdict"] == "not-applicable"
    assert _stamp(sp)


def test_a_refusal_only_run_reads_not_applicable_and_stamps(tmp_path):
    """rc=4 is ACCEPTED: refusals (cited/young folders) are the script's own verdicts, not a lane
    failure, and a run that refused everything but retired nothing is not-applicable — it stamps."""
    sp = tmp_path / "a" / "s.json"
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub_rc(4)[0])
    assert out["verdict"] == "not-applicable" and out["refused"] == 4
    assert _stamp(sp)


def test_a_real_failure_makes_partial_no_progress_and_does_not_stamp(tmp_path):
    """rc outside (0, 4) — a spawn/parse/script failure — is a lane failure: partial, and with
    nothing retired it records the no-progress skip so the streak detector files (g-353-13724)."""
    sp = tmp_path / "c" / "s.json"
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub_rc(1)[0])
    assert out["verdict"] == "partial" and out["skipped"] == "no-progress"
    assert not _stamp(sp)


def test_a_partial_run_that_retired_something_is_not_a_skip(tmp_path):
    sp = tmp_path / "b" / "s.json"
    out = HK.run_lane_x(RCFG, state_path=sp,
                        retire_cmd_fn=_stub_rc(1, _doc(retired=1, refused=1))[0])
    assert out["verdict"] == "partial" and "skipped" not in out and not _stamp(sp)


def test_the_age_from_cfg_reaches_every_agents_command(tmp_path):
    sp = tmp_path / "s.json"
    fn, seen = _stub(_doc(retired=1))
    HK.run_lane_x(dict(RCFG, scratch_archive_retire_age_days=45), state_path=sp, retire_cmd_fn=fn)
    assert seen == [["agent-a", 45.0], ["agent-b", 45.0]]


def test_unparseable_json_is_a_partial_and_worst_rc(tmp_path):
    sp = tmp_path / "s.json"
    calls = []

    def fn(agent: str, age_days: float) -> list[str]:
        calls.append(agent)
        return [sys.executable, "-c", "import sys; sys.stdout.write('not json at all'); sys.exit(2)"]

    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=fn)
    assert out["verdict"] == "partial"
    assert all(a["verdict"] == "retire-error" for a in out["agents"].values())


def test_a_lock_held_by_another_run_reads_running(tmp_path):
    sp = tmp_path / "s.json"
    lock = HK._machine_state_path(sp).parent / HK.LANE_X_LOCK_NAME
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("999999 2026-12-13T12:00:00\n")
    # mtime is NOW: a held lock, not a killed run's stale one (utime 0,0 would make it stale
    # and _take_lane_s_lock would replace it instead of reading it as held)
    out = HK.run_lane_x(RCFG, state_path=sp, retire_cmd_fn=_stub_rc(0)[0])
    assert out["verdict"] == "running"
    assert not _stamp(sp)