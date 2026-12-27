#!/usr/bin/env python3
"""Tests for the daemon.log pointer-loss reader ().

Covers the pure scan() in pointer_loss.py and the episode semantics of
PointerLossProbe in agent-watchdog.py. The probe's filing path is stubbed so no
test touches a goal store (guard-3257 class: no wrapper writes from tests).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pointer_loss  # noqa: E402


@pytest.fixture(autouse=True)
def _own_log(monkeypatch):
    # The probe reads RUNTIME_DIR's daemon.log before its root's: a run that exports one for every
    # test would hand these tests another test's log ().
    monkeypatch.delenv("RUNTIME_DIR", raising=False)


def _ts(offset_s: int = 0) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - offset_s))


def _write_log(tmp_path: Path, lines: list[dict], name: str = "daemon.log") -> Path:
    log = tmp_path / name
    log.write_text("\n".join(json.dumps(ln) for ln in lines) + ("\n" if lines else ""))
    return log


# ── scan() ──────────────────────────────────────────────────────────────────


def test_one_pointer_event_reads_nonzero(tmp_path):
    """Verification outcome 1: a fixture daemon.log with one event reads nonzero."""
    log = _write_log(tmp_path, [
        {"ts": _ts(60), "event": "tick", "version": "2.12.141"},
        {"ts": _ts(30), "event": "pointers-republished", "version": "2.12.141",
         "damaged": ["daemon.pid"], "repairs": {"daemon.pid": {"old": None, "new": 123}}},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_POINTER_LOSS
    assert r["count"] == 1
    assert r["events"][0]["event"] == "pointers-republished"
    assert r["latest_version"] == "2.12.141"


def test_write_failed_event_also_counts(tmp_path):
    log = _write_log(tmp_path, [
        {"ts": _ts(10), "event": "pointers-write-failed", "version": "2.12.141",
         "error": "OSError: read-only file system"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_POINTER_LOSS
    assert r["count"] == 1


def test_event_outside_window_is_not_counted(tmp_path):
    """The trailing window bounds the reading: an event older than the window
    does not count (the window is what a 24 h report means)."""
    log = _write_log(tmp_path, [
        {"ts": _ts(2 * 24 * 3600), "event": "pointers-republished", "version": "2.12.141"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_CLEAN
    assert r["count"] == 0


def test_window_expiry_with_fresh_events_reads_clean(tmp_path):
    """PointerWatch-era daemon, events present but all older than the window:
    clean reading, not unable-to-write (the daemon CAN write; the window is just
    quiet)."""
    log = _write_log(tmp_path, [
        {"ts": _ts(48 * 3600), "event": "pointers-republished", "version": "2.12.141"},
        {"ts": _ts(30 * 3600), "event": "tick", "version": "2.12.141"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_CLEAN
    assert r["count"] == 0
    assert r["latest_version"] == "2.12.141"


def test_pre_floor_version_reports_unable_to_write(tmp_path):
    """Verification outcome 2: a daemon predating PointerWatch (version < floor)
    cannot write the events, so a quiet log is reported unable-to-write, never
    clean."""
    log = _write_log(tmp_path, [
        {"ts": _ts(60), "event": "tick", "version": "2.12.128"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_UNABLE_TO_WRITE
    assert r["count"] == 0
    assert r["latest_version"] == "2.12.128"


def test_no_versioned_event_at_all_is_unable_to_write(tmp_path):
    """A log with events but no version field carries no evidence the daemon can
    write pointer events: unable-to-write, not clean (guard-980 class)."""
    log = _write_log(tmp_path, [
        {"ts": _ts(60), "event": "tick"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_UNABLE_TO_WRITE
    assert r["latest_version"] is None


def test_missing_log_is_no_log_not_clean(tmp_path):
    r = pointer_loss.scan(tmp_path / "absent.log")
    assert r["verdict"] == pointer_loss.VERDICT_NO_LOG
    assert r["count"] == 0


def test_empty_log_is_no_log(tmp_path):
    log = _write_log(tmp_path, [])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_NO_LOG


def test_malformed_lines_are_skipped_not_fatal(tmp_path):
    """A corrupt line must never break the reader (a log reader must not be the
    thing that breaks the thing it watches)."""
    log = tmp_path / "daemon.log"
    log.write_text(
        '{"ts": "not-a-ts", "event": "pointers-republished", "version": "2.12.141"}\n'
        "this is not json\n"
        '{"ts": "%s", "event": "tick", "version": "2.12.141"}\n' % _ts(5)
    )
    r = pointer_loss.scan(log)
    # The unparseable-ts event still counts as positive evidence (a corrupt
    # clock must not hide a loss); the bad line is skipped.
    assert r["verdict"] == pointer_loss.VERDICT_POINTER_LOSS
    assert r["count"] == 1


def test_version_floor_boundary_is_inclusive(tmp_path):
    """2.12.129 is the first PointerWatch-carrying version: at the floor the
    reader CAN write, so a quiet log is clean, not unable-to-write."""
    log = _write_log(tmp_path, [
        {"ts": _ts(60), "event": "tick", "version": "2.12.129"},
    ])
    r = pointer_loss.scan(log)
    assert r["verdict"] == pointer_loss.VERDICT_CLEAN


# ── PointerLossProbe episode semantics ──────────────────────────────────────


def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "aw_pointer_loss_test", SCRIPTS / "agent-watchdog.py")
    aw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aw)
    return aw


@pytest.fixture
def aw_mod():
    os.environ.setdefault("STORAGE_BACKEND", "local")
    return _load_watchdog()


def _probe_with_log(aw_mod, tmp_path, lines):
    from datetime import datetime
    ctx = aw_mod.WatchdogContext(
        agent_name="alpha", agent_dir=tmp_path, project_root_path=tmp_path,
        body_role="worker")
    probe = aw_mod.PointerLossProbe(ctx)
    # _log_path honours RUNTIME_DIR else <root>/mind_api/state/daemon.log
    state_dir = tmp_path / "mind_api" / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "daemon.log").write_text(
        "\n".join(json.dumps(ln) for ln in lines) + "\n")
    return probe


def test_probe_fires_on_fixture_event(aw_mod, tmp_path, monkeypatch):
    """One fixture event → the probe emits a pointer_loss event and files a goal
    (filing stubbed; no store touched)."""
    probe = _probe_with_log(aw_mod, tmp_path, [
        {"ts": _ts(30), "event": "pointers-republished", "version": "2.12.141",
         "damaged": ["daemon.pid"]},
    ])
    filed = {}

    def fake_file(result):
        filed["result"] = result
        return {"filed": True, "goal_id": "g-test-1", "error": None}

    monkeypatch.setattr(probe, "_file_pointer_loss_goal", fake_file)
    events = probe.check()
    assert len(events) == 1
    assert events[0].event == "pointer_loss"
    assert events[0].payload["count"] == 1
    assert probe.fired is True
    assert filed["result"]["count"] == 1


def test_probe_filing_invocation_shown_without_store(aw_mod, tmp_path, monkeypatch):
    """OUTCOME 1's filing clause, SHOWN not asserted: run the real
    _file_pointer_loss_goal against a fixture log with the goal-store read and
    the filing subprocess stubbed, and capture the exact invocation — the dedup
    key, the box pin, intended_agent and the override reason must all be there.
    No goal store is touched (the fake pointer_freshness module intercepts the
    dedup read; the fake subprocess.run intercepts the filing)."""
    import types
    probe = _probe_with_log(aw_mod, tmp_path, [
        {"ts": _ts(30), "event": "pointers-republished", "version": "2.12.141",
         "damaged": ["daemon.pid"]},
    ])
    fake_pf = types.ModuleType("pointer_freshness")
    fake_pf.open_goal_exists = lambda *a, **k: False
    monkeypatch.setitem(sys.modules, "pointer_freshness", fake_pf)
    captured = {}

    class FakeProc:
        returncode = 0
        stdout = '{"id": "g-fake-1"}'
        stderr = ""

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["body"] = json.loads(kwargs.get("input", "{}"))
        return FakeProc()

    monkeypatch.setattr(aw_mod.subprocess, "run", fake_run)
    result = pointer_loss.scan(probe._log_path())
    goal = probe._file_pointer_loss_goal(result)
    assert goal["filed"] is True and goal["goal_id"] == "g-fake-1"
    argv = captured["argv"]
    assert "core/scripts/aspirations-add-goal.sh" in argv[1]
    assert "--override-duplication" in argv
    body = captured["body"]
    assert body["origin_signal"].startswith("investigate:pointer-loss-")
    assert body["intended_agent"] == "alpha"
    assert body["category"] == "framework-infrastructure"
    pins = body.get("verification", {}).get("preconditions", [])
    assert any(p.get("type") == "host_is" for p in pins)
    assert "pointers-republished" in body["description"]


def test_probe_cleared_retires_fired_goal(aw_mod, tmp_path, monkeypatch):
    """After a fired episode, a clean window emits pointer_loss_cleared and
    resets fired (the close path is stubbed)."""
    probe = _probe_with_log(aw_mod, tmp_path, [
        {"ts": _ts(60), "event": "tick", "version": "2.12.141"},
    ])
    probe.fired = True
    closed = {}
    monkeypatch.setattr(probe, "_close_pointer_loss_goal",
                        lambda: {"attempted": True, "closed": ["g-test-1"],
                                 "held": [], "detail": "closed g-test-1"})
    events = probe.check()
    assert len(events) == 1
    assert events[0].event == "pointer_loss_cleared"
    assert probe.fired is False


def test_probe_unable_to_write_announces_once(aw_mod, tmp_path):
    """A pre-PointerWatch daemon: unable-to-write announced once, no filing, no
    clean claim (verification outcome 2)."""
    probe = _probe_with_log(aw_mod, tmp_path, [
        {"ts": _ts(60), "event": "tick", "version": "2.12.128"},
    ])
    events = probe.check()
    assert len(events) == 1
    assert events[0].event == "pointer_loss_unable"
    # Second tick: still unable, already announced → no repeat event.
    assert probe.check() == []
    assert probe.unable_announced is True


def test_probe_no_log_is_quiet(aw_mod, tmp_path):
    """Absent/empty log: no event, no state change."""
    ctx = aw_mod.WatchdogContext(
        agent_name="alpha", agent_dir=tmp_path, project_root_path=tmp_path,
        body_role="worker")
    probe = aw_mod.PointerLossProbe(ctx)
    assert probe.check() == []
    assert probe.fired is False


def test_probe_state_roundtrips(aw_mod):
    probe = aw_mod.PointerLossProbe.__new__(aw_mod.PointerLossProbe)
    probe.ctx = None
    probe.fired = True
    probe.unable_announced = True
    d = probe.to_dict()
    probe2 = aw_mod.PointerLossProbe.__new__(aw_mod.PointerLossProbe)
    probe2.from_dict(d)
    assert probe2.fired is True and probe2.unable_announced is True


def test_pointer_loss_registered_in_worker_safe_set(aw_mod):
    assert "pointer-loss" in aw_mod.WORKER_SAFE_PROBES
    ctx = aw_mod.WatchdogContext(
        agent_name="alpha", agent_dir=Path("/nonexistent"),
        project_root_path=Path("/nonexistent"), body_role="worker")
    names = [p.name for p in aw_mod.build_probes(ctx)]
    assert "pointer-loss" in names