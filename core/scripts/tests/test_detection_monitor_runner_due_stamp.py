""": detection-monitor-runner.py stamps last_started with the tick's
OWN now, not each monitor's actual start.

The due rule (is_due) asks whether cadence minus DUE_SLACK_SECONDS (300 s) has
elapsed since a monitor's last_started. run_due takes `now` once per firing and
runs monitors serially in registry order, so a monitor that starts more than
300 s into its firing (behind slow monitors such as lock-hold-watch or
deploy-hold-audit) used to be stamped at its ACTUAL start. The next firing then
saw under 300 s elapsed and skipped it — a whole lost firing (measured on
zakpod1-thermal-poller: 914 s mean gap and 1247 s max against a 600 s cadence,
per the goal's progress note). Stamping with the tick's `now` makes the stamp
independent of the serial offset.

Pinned behaviours:
  1. a monitor starting 307 s into its firing is due at the NEXT firing (the
     verification outcome's required test), and its last_started carries the
     tick's now, not the late actual start;
  2. the due boundary itself: elapsed >= cadence*60 - DUE_SLACK_SECONDS is due,
     elapsed just under it is not (documents the slip the fix removes);
  3. the ledger row's `at` still records the ACTUAL start (the truthful run
     record), only the due-state stamp moved.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _runner_module():
    sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))
    try:
        from _paths import WORLD_DIR  # noqa: PLC0415
    finally:
        sys.path.pop(0)
    if not WORLD_DIR:
        pytest.skip("world/ is external; no world scripts on this box")
    path = Path(WORLD_DIR) / "scripts" / "detection-monitor-runner.py"
    if not path.is_file():
        pytest.skip("world/scripts/detection-monitor-runner.py absent")
    spec = importlib.util.spec_from_file_location("_dmr_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _spec(mid="slow-starter", cadence=10):
    return {
        "id": mid,
        "command": ["true"],
        "cadence_minutes": cadence,
        "timeout_seconds": 60,
        "host": None,  # set to the runner's HOST by the caller
        "board": {"channel": "test"},
        "disposing_goal": {"queue": "world", "goal_id": "g-test"},
    }


def _args(tmp_path):
    return SimpleNamespace(
        state=str(tmp_path / "dm-state.json"),
        ledger_dir=str(tmp_path / "ledger"),
        log_dir=str(tmp_path / "logs"),
        monitor=None,
        standby_for=None,
        force=False,
        dry_run=False,
        status=False,
        no_post=True,
    )


def test_a_monitor_starting_307s_into_its_firing_is_due_at_the_next_firing(tmp_path, monkeypatch):
    runner = _runner_module()
    T = dt.datetime(2026, 12, 19, 0, 0, 0)  # the first firing's tick clock
    # A clock stub: now_utc is called once per firing for the tick clock, and
    # once per monitor for its actual start. Sequence: tick1 now=T, actual=T+307,
    # tick2 now=T+600, actual=T+600.
    times = iter([T, T + dt.timedelta(seconds=307), T + dt.timedelta(seconds=600),
                  T + dt.timedelta(seconds=600)])
    monkeypatch.setattr(runner, "now_utc", lambda: next(times))

    spec = _spec()
    spec["host"] = runner.HOST
    args = _args(tmp_path)

    # Stub the side-effecting halves: no subprocess, no log writes, no board posts.
    runs = []
    monkeypatch.setattr(runner, "execute",
                        lambda s, w: (0, '{"v": "PASS"}', "", False, s["command"]))
    monkeypatch.setattr(runner, "write_log", lambda *a, **k: tmp_path / "x.log")

    def _flush(d, e):  # mirrors the real flush_tick's row stamping
        for row, _when, _mid in e:
            row["ledgered"] = True
        return {}

    monkeypatch.setattr(runner, "flush_tick", _flush)

    # Firing 1: the monitor is never-started, so it is due and runs — but 307 s
    # into the firing (the stub clock's second call). Pre-fix this stamped T+307.
    rc1 = runner.run_due([spec], args, "")
    assert rc1 == 0
    state = json.loads(Path(args.state).read_text())
    assert state[spec["id"]]["last_started"] == runner.fmt(T), (
        "last_started must carry the tick's own now (T), not the late actual start (T+307s)")

    # Firing 2, one cadence later: the monitor MUST be due again. Pre-fix the
    # T+307 stamp left 293 s < 300 s slack at T+600 and skipped it (a lost firing).
    rc2 = runner.run_due([spec], args, "")
    assert rc2 == 0
    state = json.loads(Path(args.state).read_text())
    assert state[spec["id"]]["last_started"] == runner.fmt(T + dt.timedelta(seconds=600))


def test_due_boundary_cadence_minus_slack(tmp_path):
    runner = _runner_module()
    spec = _spec(cadence=10)  # due threshold = 600 - 300 = 300 s
    T = dt.datetime(2026, 12, 19, 0, 0, 0)
    # A stamp at the tick clock (the fix's invariant): 600 s later, 600 >= 300 -> due.
    assert runner.is_due(spec, T, T + dt.timedelta(seconds=600)) is True
    # The slip the fix removes: a stamp 307 s late leaves 293 s at the next tick.
    assert runner.is_due(spec, T + dt.timedelta(seconds=307), T + dt.timedelta(seconds=600)) is False
    # The boundary itself is >=, not >: exactly 300 s elapsed is due.
    assert runner.is_due(spec, T + dt.timedelta(seconds=300), T + dt.timedelta(seconds=600)) is True
    # Never-started is always due.
    assert runner.is_due(spec, None, T) is True


def test_ledger_row_at_still_records_the_actual_start(tmp_path, monkeypatch):
    runner = _runner_module()
    T = dt.datetime(2026, 12, 19, 0, 0, 0)
    times = iter([T, T + dt.timedelta(seconds=307)])
    monkeypatch.setattr(runner, "now_utc", lambda: next(times))
    spec = _spec()
    spec["host"] = runner.HOST
    args = _args(tmp_path)
    monkeypatch.setattr(runner, "execute",
                        lambda s, w: (0, '{"v": "PASS"}', "", False, s["command"]))
    monkeypatch.setattr(runner, "write_log", lambda *a, **k: tmp_path / "x.log")
    captured = []

    def _flush(d, e):  # mirrors the real flush_tick's row stamping
        captured.extend(e)
        for row, _when, _mid in e:
            row["ledgered"] = True
        return {}

    monkeypatch.setattr(runner, "flush_tick", _flush)
    runner.run_due([spec], args, "")
    assert captured, "run_due must append a verdict row"
    row, when, mid = captured[0]
    assert row["at"] == runner.fmt(T + dt.timedelta(seconds=307)), (
        "the ledger row keeps the truthful ACTUAL start; only the due stamp moved")
    assert mid == spec["id"]