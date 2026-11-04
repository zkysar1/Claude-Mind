"""Pin : the watchdog counts the gating hooks the dispatcher kills or cannot run, going forward.

A child hook that outlives its budget is killed and the call goes on without it, so a gate that expires fails
open; core/logs/hook-dispatcher.jsonl is the only record once a dispatcher pair is installed. The probe reads
only the bytes appended since its last tick. Layers: the probe against rows written by hand, the tick state
that carries the offset, the real writer (hook_dispatch._note) into the probe, and the tick entry point the
periodic caller actually runs (guard-4867).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import hook_dispatch as hd  # noqa: E402
import hook_dispatch_log as hdl  # noqa: E402


def _load_watchdog():
    spec = importlib.util.spec_from_file_location("agent_watchdog_hook_expiry", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()


def row(kind="timeout", command="bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", event="pre",
        ts="2026-11-03T10:00:00", sid="s-1", detail="5.0s"):
    return {"command": command, "kind": kind, "detail": detail, "ts": ts, "event": event, "sid": sid}


class Box:
    """A checkout root with core/logs, and a probe whose context points at it."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "checkout"
        (self.root / "core" / "logs").mkdir(parents=True)
        self.log = self.root / "core" / "logs" / "hook-dispatcher.jsonl"
        self.ctx = WD.WatchdogContext(agent_name="a", agent_dir=tmp_path / "agent", project_root_path=self.root,
                                      body_role="worker")

    def probe(self):
        return WD.HookExpiryProbe(self.ctx)

    def append(self, rows):
        with open(self.log, "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_the_first_tick_sets_a_baseline_and_history_is_not_replayed(box):
    box.append([row(), row(ts="2026-11-03T10:00:01"), row(ts="2026-11-03T10:00:02")])
    probe = box.probe()
    probe.initialize()
    assert probe.check() == []
    box.append([row(command="bash $D/core/scripts/gate-b.sh", ts="2026-11-03T11:00:00")])
    events = probe.check()
    assert len(events) == 1 and events[0].payload["gating_children_expired"] == {"gate-b.sh": 1}
    assert events[0].payload["rows"] == 1


def test_a_log_that_does_not_exist_yet_counts_its_first_row(box):
    probe = box.probe()
    probe.initialize()
    assert not box.log.exists() and probe.check() == []
    box.append([row()])
    assert len(probe.check()) == 1


def test_an_expired_gating_child_is_one_critical_event_naming_the_script(box):
    probe = box.probe()
    probe.initialize()
    box.append([row(ts="2026-11-03T10:00:00"), row(ts="2026-11-03T10:00:01"),
                row(command="bash $D/core/scripts/gate-b.sh", ts="2026-11-03T10:00:02")])
    events = probe.check()
    assert len(events) == 1
    event = events[0]
    assert (event.probe, event.event, event.severity) == ("hook-expiry", "hook_dispatch_failopen", "critical")
    assert event.payload == {"rows": 3, "first_ts": "2026-11-03T10:00:00", "last_ts": "2026-11-03T10:00:02",
                             "gating_children_expired": {"gate-b.sh": 1, "presence-tick.sh": 2},
                             "gating_children_not_started": {}, "whole_registry_skipped": 0,
                             "calls_that_lost_a_gating_hook": 3}
    assert "presence-tick.sh expired x2" in event.summary and "gate-b.sh expired x1" in event.summary
    assert "FAILS OPEN" in event.summary and "hook_dispatch_log.py" in event.summary


def test_a_gating_child_that_could_not_start_is_reported(box):
    probe = box.probe()
    probe.initialize()
    box.append([row("spawn", command="bash $D/core/scripts/gate-c.sh", detail="No such file")])
    events = probe.check()
    assert len(events) == 1 and events[0].payload["gating_children_not_started"] == {"gate-c.sh": 1}
    assert "gate-c.sh not started x1" in events[0].summary


@pytest.mark.parametrize("kind", ["registry-unreadable", "internal-error", "stdin-no-eof"])
@pytest.mark.parametrize("event", ["pre", "post"])
def test_a_call_that_ran_no_registry_hook_is_reported_on_either_event(box, kind, event):
    probe = box.probe()
    probe.initialize()
    box.append([row(kind, command="*", event=event)])
    events = probe.check()
    assert len(events) == 1 and events[0].severity == "critical"
    assert events[0].payload["whole_registry_skipped"] == 1
    assert "NO registry hook ran on 1 call(s)" in events[0].summary


@pytest.mark.parametrize("rows", [
    [row("timeout", event="post")],  # a post child is observability, not a gate
    [row("exit", detail="code 3")],
    [row("unmodelled-keys"), row("invalid-answer"), row("conflicting-updatedInput")],
    [row("payload-not-json", command="*"), row("payload-without-tool-name", command="*")],
])
def test_what_is_not_a_lost_gate_raises_nothing(box, rows):
    probe = box.probe()
    probe.initialize()
    box.append(rows)
    assert probe.check() == []


def test_rows_are_counted_once_and_the_next_event_covers_only_the_new_ones(box):
    probe = box.probe()
    probe.initialize()
    box.append([row(), row(ts="2026-11-03T10:00:01")])
    assert probe.check()[0].payload["rows"] == 2
    assert probe.check() == []
    box.append([row(ts="2026-11-03T10:05:00")])
    again = probe.check()
    assert len(again) == 1 and again[0].payload["rows"] == 1 and again[0].payload["first_ts"] == "2026-11-03T10:05:00"


def test_the_offset_survives_a_restart_through_tick_state(box):
    first = box.probe()
    first.initialize()
    box.append([row()])
    assert len(first.check()) == 1
    box.append([row(ts="2026-11-03T10:00:09")])
    second = box.probe()
    second.from_dict(json.loads(json.dumps(first.to_dict())))  # as run_tick saves and reloads it
    events = second.check()
    assert len(events) == 1 and events[0].payload["rows"] == 1


@pytest.mark.parametrize("state", [None, {}, [1], "x", {"offset": "7"}, {"offset": -1}, {"offset": True}, {"offset": 1.5}])
def test_a_torn_state_is_a_first_tick_not_a_replay_of_the_whole_log(box, state):
    box.append([row(), row(ts="2026-11-03T10:00:01")])
    probe = box.probe()
    probe.from_dict(state)
    assert probe.offset == box.log.stat().st_size and probe.check() == []


def test_a_rotated_log_is_read_from_its_start(box):
    probe = box.probe()
    box.append([row(), row(ts="2026-11-03T10:00:01"), row(ts="2026-11-03T10:00:02")])
    probe.initialize()
    box.log.write_text(json.dumps(row(command="bash $D/core/scripts/gate-b.sh", ts="2026-11-04T00:00:00")) + "\n",
                       encoding="utf-8")
    assert box.log.stat().st_size < probe.offset
    events = probe.check()
    assert len(events) == 1 and events[0].payload["gating_children_expired"] == {"gate-b.sh": 1}


def test_an_unreadable_log_is_one_info_event_per_episode_and_never_looks_like_a_clean_read(box, monkeypatch):
    probe = box.probe()
    probe.initialize()
    real = hdl.read_new
    monkeypatch.setattr(hdl, "read_new", lambda path, offset=0, **kw: ([], 0, offset, "unreadable"))
    first = probe.check()
    assert len(first) == 1 and (first[0].event, first[0].severity) == ("hook_expiry_log_unreadable", "info")
    assert "NOT being counted" in first[0].summary
    assert probe.check() == []
    monkeypatch.setattr(hdl, "read_new", real)
    box.append([row()])
    assert [e.event for e in probe.check()] == ["hook_dispatch_failopen"]
    monkeypatch.setattr(hdl, "read_new", lambda path, offset=0, **kw: ([], 0, offset, "unreadable"))
    assert len(probe.check()) == 1  # a new episode reports again


def test_the_state_carries_the_unreadable_flag_so_a_restart_does_not_repeat_the_report(box, monkeypatch):
    first = box.probe()
    first.initialize()
    monkeypatch.setattr(hdl, "read_new", lambda path, offset=0, **kw: ([], 0, offset, "unreadable"))
    assert len(first.check()) == 1
    second = box.probe()
    second.from_dict(first.to_dict())
    assert second.check() == []


# --------------------------------------------------------------------------- the real writer into the probe


def test_a_row_the_real_dispatcher_writer_wrote_raises_the_event(box):
    (box.root / "core" / "logs" / "hook-fires").mkdir()
    probe = box.probe()
    probe.initialize()
    hd._note({"CLAUDE_PROJECT_DIR": str(box.root), "MIND_SID": "sid-9"}, "pre", [
        {"command": "bash $CLAUDE_PROJECT_DIR/core/scripts/presence-tick.sh", "kind": "timeout", "detail": "5.0s"}])
    events = probe.check()
    assert len(events) == 1 and events[0].payload["gating_children_expired"] == {"presence-tick.sh": 1}


# --------------------------------------------------------------------------- registration and the tick entry point


def test_the_probe_is_box_level_so_a_worker_registers_it_too(tmp_path):
    assert "hook-expiry" in WD.WORKER_SAFE_PROBES
    for role in ("worker", "reducer"):
        ctx = WD.WatchdogContext(agent_name="a", agent_dir=tmp_path, project_root_path=tmp_path, body_role=role)
        assert "hook-expiry" in {p.name for p in WD.build_probes(ctx)}


def test_the_periodic_tick_reports_an_expiry_once_through_its_own_state_file(box, tmp_path, monkeypatch):
    """The entry point the cadence calls is run_tick, with probe state in a file between separate runs."""
    monkeypatch.setattr(WD, "build_probes", lambda ctx: [WD.HookExpiryProbe(ctx)])
    events_log, state = tmp_path / "events.jsonl", tmp_path / "state.json"
    assert WD.run_tick(box.ctx, events_log, state) == 0  # first tick: baseline
    assert not events_log.exists()
    box.append([row()])
    assert WD.run_tick(box.ctx, events_log, state) == 1
    logged = [json.loads(line) for line in events_log.read_text(encoding="utf-8").splitlines()]
    assert [(e["probe"], e["event"], e["severity"]) for e in logged] == [("hook-expiry", "hook_dispatch_failopen", "critical")]
    assert json.loads(state.read_text(encoding="utf-8"))["hook-expiry"]["offset"] == box.log.stat().st_size
    assert WD.run_tick(box.ctx, events_log, state) == 0  # counted once
