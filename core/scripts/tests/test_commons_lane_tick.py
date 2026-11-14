"""Tests for commons-lane-tick.py - the trigger of the commons contribution lane (, U4a).

The owner's story: every Mind feeds the commons continuously, under its world's sharing tier. The
queue and send stages hold every gate on WHAT may leave. This file's job is WHEN, and the promises
that make a loop-driven trigger safe to ship:

  - it is INERT until a world arms it: no config, no `tick.agent`, another agent named as the
    sender, a worker Body, a private dial, an unreadable config - each ends the tick and each has a
    positive control beside it;
  - it reports before it sends: without `tick.send: true` the send stage runs `--dry-run` and
    NEVER anything else (the one line that keeps a freshly armed tick from leaving the machine);
  - it spawns once per interval by WALL CLOCK, stamps before it spawns, and does not overlap itself;
  - it is fail-open and its log holds counts, never a lesson's text;
  - its `tick:` config is validated like the rest of the lane's: a wrong type is an error, never a
    default, and it is not part of rules_hash (changing it must not re-screen every queued lesson).

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_commons_lane_tick.py -q
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import commons_lane as lane  # noqa: E402


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("commons_lane_tick", "commons-lane-tick.py")
NOW = dt.datetime(2026, 11, 13, 9, 0, 0)
R = TICK.Result


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    w.mkdir()
    monkeypatch.setattr(TICK, "WORLD_DIR", w)
    return w


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    monkeypatch.setattr(TICK, "AGENT_DIR", tmp_path / "agent")
    monkeypatch.setattr(TICK, "AGENT_NAME", "alpha")
    monkeypatch.setattr(TICK, "_now", lambda: NOW)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.setenv("CL_TICK_STATE_PATH", str(tmp_path / "state" / "tick-state.json"))
    monkeypatch.setenv("CL_TICK_LOG_PATH", str(tmp_path / "logs" / "tick.jsonl"))
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("allow", "selective"))


def write_config(world, text):
    (Path(world) / lane.CONFIG_NAME).write_text(text, encoding="utf-8")


def arm(world, **tick):
    write_config(world, yaml.safe_dump({"tick": {"agent": "alpha", **tick}}))


def decide(world, state=None, **over):
    kw = dict(world_dir=world, agent="alpha", role="", state=state or {}, now=NOW, force=False)
    kw.update(over)
    return TICK.decide(**kw)


def state_file():
    return Path(os.environ["CL_TICK_STATE_PATH"])


def log_records():
    path = Path(os.environ["CL_TICK_LOG_PATH"])
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def ago(minutes):
    return (NOW - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


# --------------------------------------------------------------------------- the config block --
def test_tick_defaults_arm_nothing(world):
    assert lane.load_config(world)["tick"] == {"agent": None, "every_minutes": 60, "send": False}      # no file
    write_config(world, "")                                                                              # an empty file
    assert lane.load_config(world)["tick"] == lane.TICK_DEFAULTS
    write_config(world, "private_terms: [zebra]\n")                                                      # no tick block
    assert lane.load_config(world)["tick"] == lane.TICK_DEFAULTS


def test_tick_block_is_read_and_the_agent_is_lowercased(world):
    write_config(world, "tick:\n  agent: Alpha\n  every_minutes: 0\n  send: true\n")
    assert lane.load_config(world)["tick"] == {"agent": "alpha", "every_minutes": 0, "send": True}
    write_config(world, "tick:\n  agent: bravo\n")
    assert lane.load_config(world)["tick"] == {"agent": "bravo", "every_minutes": 60, "send": False}
    write_config(world, "tick:\n")                              # a bare key is the defaults, not an error
    assert lane.load_config(world)["tick"] == lane.TICK_DEFAULTS


@pytest.mark.parametrize("text", [
    "tick: {agent: alpha, sned: true}\n",                       # a misspelt key must not become 'not armed'
    "tick: {agent: alpha, send: 'false'}\n",                    # the string 'false' is truthy: reject, never read as true
    "tick: {agent: alpha, send: 1}\n",
    "tick: {agent: alpha, send: null}\n",
    "tick: {agent: alpha, every_minutes: -1}\n",
    "tick: {agent: alpha, every_minutes: true}\n",
    "tick: {agent: alpha, every_minutes: 1.5}\n",
    "tick: {agent: alpha, every_minutes: '5'}\n",
    "tick: {agent: 5}\n",
    "tick: {agent: 'two words'}\n",
    "tick: {agent: ''}\n",
    "tick: [alpha]\n",
    "tick: alpha\n",
])
def test_a_bad_tick_block_is_an_error_never_a_silent_default(world, text):
    write_config(world, text)
    with pytest.raises(lane.ConfigError):
        lane.load_config(world)


def test_tick_settings_are_not_part_of_rules_hash(world):
    """Flipping send or the interval must not re-screen every queued lesson."""
    write_config(world, "")
    base = lane.rules_hash(lane.load_config(world))
    write_config(world, "tick: {agent: alpha, every_minutes: 5, send: true}\n")
    assert lane.rules_hash(lane.load_config(world)) == base
    write_config(world, "private_terms: [zebra]\n")             # control: a real rule change does move it
    assert lane.rules_hash(lane.load_config(world)) != base


# ------------------------------------------------------------------------------ the decision --
def test_a_fully_armed_world_is_due(world):
    arm(world)
    d = decide(world)
    assert d["due"] is True and d["reason"] == "due" and d["tick"]["send"] is False


@pytest.mark.parametrize("reason, setup", [
    ("no_world", lambda world, kw: kw.update(world_dir=None)),
    ("no_config", lambda world, kw: (world / lane.CONFIG_NAME).unlink()),
    ("unbound", lambda world, kw: kw.update(agent="")),
    ("config_error", lambda world, kw: write_config(world, "tick: {agent: alpha, send: 'no'}\n")),
    ("tick_not_armed", lambda world, kw: write_config(world, "")),
    ("tick_not_armed", lambda world, kw: write_config(world, "tick: {send: true}\n")),
    ("other_agent", lambda world, kw: arm(world, agent="bravo")),
    ("worker_body", lambda world, kw: kw.update(role="worker")),
    ("already_running", lambda world, kw: kw.update(state={"running_since": ago(5)})),
    ("not_due", lambda world, kw: kw.update(state={"last_run": ago(10)})),
])
def test_each_gate_ends_the_tick_and_names_itself(world, reason, setup):
    arm(world)
    assert decide(world)["due"] is True                          # the positive control: same world, armed
    kw = dict(world_dir=world, agent="alpha", role="", state={}, now=NOW, force=False)
    setup(world, kw)
    d = TICK.decide(**kw)
    assert d["due"] is False and d["reason"] == reason


@pytest.mark.parametrize("verdict, reason", [("deny", "dial_deny"), ("unavailable", "dial_unavailable")])
def test_a_dial_that_does_not_allow_ends_the_tick(world, monkeypatch, verdict, reason):
    arm(world)
    monkeypatch.setattr(lane, "egress_verdict", lambda: (verdict, "private"))
    d = decide(world)
    assert d["due"] is False and d["reason"] == reason


def test_the_interval_is_wall_clock_and_zero_means_every_iteration(world):
    arm(world, every_minutes=60)
    assert decide(world, {"last_run": ago(59)})["reason"] == "not_due"
    assert decide(world, {"last_run": ago(60)})["due"] is True
    assert decide(world, {"last_run": "not a time"})["due"] is True      # an unreadable stamp runs, not wedges
    arm(world, every_minutes=0)
    assert decide(world, {"last_run": ago(0)})["due"] is True


def test_a_stale_running_marker_does_not_block_forever(world):
    arm(world, every_minutes=0)
    stale = ago((TICK.RUN_STALE_SECONDS // 60) + 1)
    assert decide(world, {"running_since": stale})["due"] is True
    assert decide(world, {"running_since": ago(1)})["reason"] == "already_running"


def test_force_skips_the_interval_and_nothing_else(world, monkeypatch):
    arm(world)
    assert decide(world, {"last_run": ago(1)}, force=True)["due"] is True
    assert decide(world, {"last_run": ago(1)}, force=True, role="worker")["reason"] == "worker_body"
    assert decide(world, {"last_run": ago(1)}, force=True, agent="bravo")["reason"] == "other_agent"
    monkeypatch.setattr(lane, "egress_verdict", lambda: ("deny", "private"))
    assert decide(world, {"last_run": ago(1)}, force=True)["reason"] == "dial_deny"


def test_the_agent_name_is_compared_without_regard_to_case(world):
    arm(world, agent="Alpha")
    assert decide(world, agent="ALPHA")["due"] is True


# ------------------------------------------------------------------------------------ do_tick --
class Spawner:
    """Stands in for subprocess.Popen and records what the state file held at the moment of the spawn."""

    def __init__(self, fail=False):
        self.calls, self.state_at_spawn, self.fail = [], [], fail

    def __call__(self, argv, **kwargs):
        if self.fail:
            raise OSError("no fork")
        self.calls.append((argv, kwargs))
        self.state_at_spawn.append(json.loads(state_file().read_text(encoding="utf-8")) if state_file().is_file() else None)
        return object()


def args(**over):
    base = dict(tick=True, run=False, force=False, dry_run=False, source="test")
    base.update(over)
    return argparse.Namespace(**base)


def test_a_due_tick_stamps_before_it_spawns_and_spawns_the_run_detached(world, monkeypatch, capsys):
    arm(world)
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    assert TICK.do_tick(args()) == 0
    assert len(spawn.calls) == 1
    argv, kwargs = spawn.calls[0]
    assert argv[-3:] == ["--run", "--source", "test"] and Path(argv[1]).name == "commons-lane-tick.py"
    assert (kwargs.get("start_new_session") is True or "creationflags" in kwargs)       # detached, posix or nt
    assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stdin"] == subprocess.DEVNULL
    at_spawn = spawn.state_at_spawn[0]
    assert at_spawn["last_run"] == "2026-11-13T09:00:00" and at_spawn["running_since"] == "2026-11-13T09:00:00"
    assert json.loads(capsys.readouterr().out) == {"op": "commons-lane-tick", "spawned": True, "send": False}


def test_the_spawn_announces_whether_it_sends(world, monkeypatch, capsys):
    arm(world, send=True)
    monkeypatch.setattr(TICK.subprocess, "Popen", Spawner())
    TICK.do_tick(args())
    assert json.loads(capsys.readouterr().out)["send"] is True


def test_a_second_tick_while_the_run_is_going_does_not_overlap_it(world, monkeypatch):
    arm(world, every_minutes=0)
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    TICK.do_tick(args())
    TICK.do_tick(args())
    assert len(spawn.calls) == 1
    assert json.loads(state_file().read_text(encoding="utf-8"))["last_decision"] == "already_running"


@pytest.mark.parametrize("setup", [
    lambda world: None,                                            # no config at all
    lambda world: write_config(world, ""),                          # config, no sender named
    lambda world: arm(world, agent="bravo"),                        # another agent is the sender
])
def test_a_tick_that_is_not_due_spawns_nothing(world, monkeypatch, setup):
    setup(world)
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    assert TICK.do_tick(args()) == 0
    assert spawn.calls == []


def test_a_world_that_never_opted_in_leaves_no_file_behind(world, monkeypatch):
    monkeypatch.setattr(TICK.subprocess, "Popen", Spawner())
    TICK.do_tick(args())
    assert not state_file().exists() and not state_file().parent.exists()


def test_a_decision_is_written_when_it_changes_and_not_every_iteration(world, monkeypatch):
    arm(world, agent="bravo")
    saves = []
    real_save = TICK.save_state
    monkeypatch.setattr(TICK, "save_state", lambda p, s: (saves.append(dict(s)), real_save(p, s)))
    TICK.do_tick(args())
    TICK.do_tick(args())
    TICK.do_tick(args())
    assert len(saves) == 1 and saves[0]["last_decision"] == "other_agent"
    arm(world)                                                       # control: a different decision is written
    monkeypatch.setattr(TICK.subprocess, "Popen", Spawner())
    TICK.do_tick(args())
    assert json.loads(state_file().read_text(encoding="utf-8"))["last_decision"] == "due"


def test_a_config_error_warns_once_per_distinct_message_and_spawns_nothing(world, monkeypatch, capsys):
    write_config(world, "tick: {agent: alpha, send: 'no'}\n")
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    TICK.do_tick(args())
    TICK.do_tick(args())
    err = capsys.readouterr().err
    assert err.count("WARN") == 1 and "tick.send" in err and spawn.calls == []


def test_a_spawn_that_fails_clears_the_running_marker_and_does_not_raise(world, monkeypatch, capsys):
    arm(world)
    monkeypatch.setattr(TICK.subprocess, "Popen", Spawner(fail=True))
    assert TICK.do_tick(args()) == 0
    state = json.loads(state_file().read_text(encoding="utf-8"))
    assert "running_since" not in state and state["last_decision"] == "spawn_failed"
    assert "could not spawn" in capsys.readouterr().err


def test_a_claim_stamp_that_cannot_be_saved_starts_no_run(world, monkeypatch, capsys):
    """The stamp is what holds the NEXT ticks off. With nowhere to write it (here the state directory is a file),
    spawning anyway started a run on every tick: three ticks, three runs."""
    arm(world)
    blocker = state_file().parent
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("a file where the state directory should be", encoding="utf-8")
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    for _ in range(3):
        assert TICK.do_tick(args()) == 0
    assert spawn.calls == []
    assert "claim stamp could not be saved" in capsys.readouterr().err
    blocker.unlink()                                                                    # the positive control: same world, state savable
    assert TICK.do_tick(args()) == 0 and len(spawn.calls) == 1


def test_a_claim_stamp_that_cannot_be_saved_leaves_one_record_in_the_tick_log_per_stretch(world, monkeypatch):
    """The state file is the only memory a tick has, so with nowhere to write it the log is the only durable sign of a
    stuck lane: one record for a stretch of failed saves, not one per iteration."""
    arm(world)
    blocker = state_file().parent
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("a file where the state directory should be", encoding="utf-8")
    monkeypatch.setattr(TICK.subprocess, "Popen", Spawner())
    for _ in range(3):
        TICK.do_tick(args())
    assert [r["verdict"] for r in log_records()] == ["claim_unsaved"]
    first = log_records()[0]
    assert first["op"] == "commons-lane-tick" and first["agent"] == "alpha" and first["ts"] == NOW.strftime("%Y-%m-%dT%H:%M:%S")
    assert first["source"] == "test"                                                    # which caller found the claim unsaved
    TICK.append_record(TICK.log_path("alpha"), {"ts": "x", "op": "commons-lane-tick", "verdict": "ok"})     # a finished run ends the stretch
    TICK.do_tick(args())
    assert [r["verdict"] for r in log_records()] == ["claim_unsaved", "ok", "claim_unsaved"]


def test_the_last_log_record_is_the_newest_one_that_parses(tmp_path):
    path = tmp_path / "tick.jsonl"
    path.write_text('{"verdict":"a"}\n{"verdict":"b"}\n{"verdict":"c', encoding="utf-8")                  # a torn last line
    assert TICK._last_record(path) == {"verdict": "b"}
    path.write_text("x" * 20000 + '\n{"verdict":"z"}\n', encoding="utf-8")                                 # the tail of a long file
    assert TICK._last_record(path) == {"verdict": "z"}
    path.write_text("", encoding="utf-8")
    assert TICK._last_record(path) is None and TICK._last_record(tmp_path / "absent.jsonl") is None


def test_dry_run_prints_the_decision_and_touches_nothing(world, monkeypatch, capsys):
    arm(world)
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    TICK.do_tick(args(dry_run=True))
    assert json.loads(capsys.readouterr().out)["reason"] == "due"
    assert spawn.calls == [] and not state_file().exists()


def test_an_unbound_agent_directory_means_no_tick(world, monkeypatch):
    arm(world)
    monkeypatch.setattr(TICK, "AGENT_DIR", None)
    monkeypatch.delenv("CL_TICK_STATE_PATH")
    spawn = Spawner()
    monkeypatch.setattr(TICK.subprocess, "Popen", spawn)
    assert TICK.do_tick(args()) == 0 and spawn.calls == []


def test_main_is_fail_open(world, monkeypatch, capsys):
    def boom(_args):
        raise RuntimeError("the store is gone")
    monkeypatch.setattr(TICK, "do_tick", boom)
    monkeypatch.setattr(sys, "argv", ["commons-lane-tick.py", "--tick"])
    assert TICK.main() == 0
    assert "the store is gone" in capsys.readouterr().err


# -------------------------------------------------------------------------------------- do_run --
QUEUE_JSON = json.dumps({"ts": "2026-11-13T09:00:01", "op": "sweep", "rules_hash": "abc", "evaluated": 4, "unchanged": 1,
                         "inactive": 0, "screened": 2, "duplicate": 0, "refused": {"PERSON_NAME": 1, "HIGH_ENTROPY_TOKEN": 2},
                         "not_shared": {"unclassified_domain": 1}, "before_cutoff": 3, "cutoff": "2026-11-13T00:00:00",
                         "baseline_set": False, "contributed_now_unshareable": 0, "dry_run": False, "agent": "alpha",
                         "session_id": "SID-NOT-LOGGED"}, indent=1)
# The keys commons_send.py prints for `send --json` (its summary dict), plus one key the tick must not copy.
SEND_JSON = json.dumps({"ts": "2026-11-13T09:00:02", "op": "send", "mode": "dry-run", "tier": None, "cap": 20, "sent_before": 3,
                        "selected": 2, "previewed": 0, "accepted": 0, "contributed": 0, "rejected": 0, "conflicts": 0,
                        "unlisted": 0, "gateway_contributed": 0, "duplicate": 0, "skipped": {"stale_row": 1},
                        "unreadable_stores": [], "dry_run": True, "preview_only": False, "agent": "alpha",
                        "session_id": "SID-NOT-LOGGED", "lesson_text": "THIS MUST NEVER REACH THE LOG"}, indent=1)
OFF_TEXT = "[commons-lane] OFF: this world's dial is private; nothing was read, queued or written.\n"


def scripted(monkeypatch, queue, send=None):
    calls = []

    def fake(args, timeout, wrapper=None):
        calls.append(list(args))
        return {"queue": queue, "send": send}[args[0]]

    monkeypatch.setattr(TICK, "run_wrapper", fake)
    return calls


def test_report_mode_runs_the_send_stage_as_a_dry_run_and_never_otherwise(world, monkeypatch):
    """THE report-first promise (guard-314): without `send: true` the only send call is --dry-run."""
    arm(world)
    calls = scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))
    rec = TICK.do_run("test")
    assert calls == [["queue", "--json"], ["send", "--json", "--dry-run"]]
    assert rec["mode"] == "report" and rec["verdict"] == "ok"


def test_send_mode_runs_the_real_send_stage(world, monkeypatch):
    arm(world, send=True)
    calls = scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))
    rec = TICK.do_run("test")
    assert calls == [["queue", "--json"], ["send", "--json"]]
    assert rec["mode"] == "send" and rec["verdict"] == "ok"


def test_the_log_holds_counts_and_nothing_a_lesson_said(world, monkeypatch):
    arm(world)
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))
    TICK.do_run("iteration-close")
    (rec,) = log_records()
    assert rec["queue"]["screened"] == 2 and rec["queue"]["refused_total"] == 3 and rec["queue"]["baseline_set"] is False
    assert rec["queue"]["refused"] == {"PERSON_NAME": 1, "HIGH_ENTROPY_TOKEN": 2}
    assert rec["send"]["selected"] == 2 and rec["send"]["skipped"] == {"stale_row": 1} and rec["send"]["mode"] == "dry-run"
    assert rec["send"]["contributed"] == 0 and rec["send"]["gateway_contributed"] == 0       # stored rows, and the gateway's count
    raw = Path(os.environ["CL_TICK_LOG_PATH"]).read_text(encoding="utf-8")
    assert "THIS MUST NEVER" not in raw and "SID-NOT-LOGGED" not in raw
    assert rec["agent"] == "alpha" and rec["source"] == "iteration-close"


def test_a_run_clears_the_marker_and_records_its_result(world, monkeypatch):
    arm(world)
    TICK.save_state(state_file(), {"last_run": ago(1), "running_since": ago(1), "consecutive_failures": 2})
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))
    TICK.do_run("test")
    state = json.loads(state_file().read_text(encoding="utf-8"))
    assert "running_since" not in state and state["last_run"] == ago(1)
    assert state["last_result"]["verdict"] == "ok" and state["last_result"]["mode"] == "report"
    assert state["consecutive_failures"] == 0


def test_a_dial_that_turned_private_stops_after_the_queue_stage(world, monkeypatch):
    arm(world)
    calls = scripted(monkeypatch, R(0, OFF_TEXT, "", False), R(0, SEND_JSON, "", False))
    rec = TICK.do_run("test")
    assert calls == [["queue", "--json"]] and rec["verdict"] == "off" and rec["queue"]["off"] is True


@pytest.mark.parametrize("queue, verdict, said", [
    (R(2, "", "[commons-lane] REFUSED: this world has no commons-lane.yaml.\n", False), "queue_refused",
     "[commons-lane] REFUSED"),
    # One store unreadable: the lane still prints the sweep it could do AND exits 1 with the reason on stderr.
    (R(1, QUEUE_JSON, "[commons-lane] ERROR: could not read guardrail: rc=1\n", False), "queue_failed",
     "[commons-lane] ERROR: could not read guardrail"),
    (R(None, "", "", True), "queue_timeout", None),
    (R(None, "", "OSError", False), "unreadable", "OSError"),
])
def test_a_queue_stage_that_did_not_complete_skips_the_send_stage(world, monkeypatch, queue, verdict, said):
    arm(world, send=True)
    calls = scripted(monkeypatch, queue, R(0, SEND_JSON, "", False))
    rec = TICK.do_run("test")
    assert calls == [["queue", "--json"]] and rec["verdict"] == verdict and rec["queue"]["rc"] == queue.rc
    assert "send" not in rec
    if said is None:
        assert "said" not in rec["queue"]
    else:
        assert rec["queue"]["said"].startswith(said)
    if verdict == "queue_failed":                                  # the summary the failed stage did print is kept
        assert rec["queue"]["screened"] == 2


@pytest.mark.parametrize("send, verdict", [
    (R(1, "", "[commons-send] ERROR: preview_failed\n", False), "send_failed"),
    (R(2, "", "[commons-send] REFUSED: missing LODESTAR_API_URL\n", False), "send_refused"),
    (R(None, "", "", True), "send_timeout"),
])
def test_a_send_stage_that_failed_is_named_and_counted(world, monkeypatch, send, verdict):
    arm(world, send=True)
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), send)
    rec = TICK.do_run("test")
    assert rec["verdict"] == verdict
    assert json.loads(state_file().read_text(encoding="utf-8"))["consecutive_failures"] == 1
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), send)
    TICK.do_run("test")
    assert json.loads(state_file().read_text(encoding="utf-8"))["consecutive_failures"] == 2
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))      # control: success resets it
    TICK.do_run("test")
    assert json.loads(state_file().read_text(encoding="utf-8"))["consecutive_failures"] == 0


@pytest.mark.parametrize("payload", [
    {"outcome": "nothing_queued", "mode": "dry-run"},
    {"outcome": "cap_reached", "mode": "send", "cap": 20, "sent_today": 20},
    {"outcome": "tier_private", "mode": "send", "tier": "private"},
    {"outcome": "locked", "mode": "send"},
])
def test_an_early_send_outcome_is_recorded_by_name_and_is_not_a_failure(world, monkeypatch, payload):
    """The send stage ends cleanly (rc 0) with `outcome` for a queue it had nothing to do with: not an error."""
    arm(world, send=True)
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, json.dumps(payload, indent=1), "", False))
    rec = TICK.do_run("test")
    assert rec["verdict"] == "ok" and rec["send"]["outcome"] == payload["outcome"] and "said" not in rec["send"]
    assert json.loads(state_file().read_text(encoding="utf-8"))["consecutive_failures"] == 0
    if "sent_today" in payload:
        assert rec["send"]["sent_today"] == 20


def test_a_failure_says_why_in_one_short_line(world, monkeypatch):
    arm(world, send=True)
    long = "[commons-send] REFUSED: " + "x" * 500 + "\nsecond line is not recorded\n"
    scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(2, "", long, False))
    TICK.do_run("test")
    said = log_records()[0]["send"]["said"]
    assert said.startswith("[commons-send] REFUSED") and len(said) == 200 and "second line" not in said


def test_a_run_that_cannot_read_its_config_is_unreadable_not_a_crash(world, monkeypatch):
    write_config(world, "tick: [broken]\n")
    calls = scripted(monkeypatch, R(0, QUEUE_JSON, "", False), R(0, SEND_JSON, "", False))
    rec = TICK.do_run("test")
    assert calls == [] and rec["verdict"] == "unreadable" and rec["error"] == "ConfigError"
    assert log_records()[0]["verdict"] == "unreadable"


def _lesson(ident, extra=""):
    """An invented reasoning-bank lesson created after the baseline below (the shape the lane admits)."""
    return {"id": ident, "status": "active", "type": "failure", "applies_to": "framework",
            "title": "Verify a write by reading it back, not by trusting the exit code",
            "content": "After the writer returned success the file on disk was stale. Read it back and compare before "
                       "reporting that the write landed." + extra,
            "category": "verification", "tags": ["verification", "evidence"],
            "when_to_use": {"conditions": ["about to report a write as done"]}, "created": "2026-11-13T08:00:00"}


def test_the_queue_summary_reads_the_keys_the_real_sweep_prints(world):
    """The producer/consumer seam: parse summaries the lane itself produced. A hand-built fixture lets both halves
    agree forever, which is how a renamed key would turn every count in the tick log into a silent zero."""
    cfg = lane.load_config(world)
    first = lane.sweep(world, {}, cfg=cfg, env_id="w", now="2026-11-13T07:00:00.000001")              # sets the baseline
    base = TICK.summarize_queue(R(0, json.dumps(first["summary"], indent=1, sort_keys=True), "", False))
    assert base["baseline_set"] is True and base["evaluated"] == 0 and base["refused_total"] == 0
    key_shaped = " The notes held " + "AKIA" + "ABCDEFGHIJKLMNOP" + " beside it."                       # assembled: no literal
    entries = {"reasoning-bank": [_lesson("rb-1"), _lesson("rb-2", key_shaped)]}
    second = lane.sweep(world, entries, cfg=cfg, env_id="w", now="2026-11-13T09:00:00.000001")
    out = TICK.summarize_queue(R(0, json.dumps(second["summary"], indent=1, sort_keys=True), "", False))
    assert out["evaluated"] == 2 and out["screened"] == 1 and out["refused_total"] == 1 and out["baseline_set"] is False
    assert sum(out["refused"].values()) == 1 and out["unchanged"] == 0 and out["duplicate"] == 0
    assert set(out) >= {"evaluated", "unchanged", "inactive", "screened", "duplicate", "before_cutoff", "baseline_set",
                        "not_shared", "refused", "contributed_now_unshareable", "refused_total"}
    assert "AKIA" not in json.dumps(out)                                                                  # counts only


def test_the_real_wrapper_answers_status_through_run_wrapper(world, monkeypatch):
    """run_wrapper + bash_cmd + commons-lane.sh agree on one hermetic verb. The config written into the scratch world
    is the positive control: the wrapper read THIS world, not the checkout's own."""
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    before = TICK.run_wrapper(["status", "--json"], 120)
    assert before.rc == 0 and json.loads(before.out)["config_present"] is False, before.err
    arm(world)
    after = TICK.run_wrapper(["status", "--json"], 120)
    data = json.loads(after.out)
    assert after.rc == 0 and data["config_present"] is True and data["queued"] == 0, after.err


# ---------------------------------------------------------------------------------- the wiring --
def test_iteration_close_calls_the_tick_fail_open_inside_the_productivity_check_phase():
    raw = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    text = re.sub(r"\\\n\s*", " ", raw)                     # a logical line: a continued command joins into one
    calls = list(re.finditer(r'^[ \t]*python3 "\$\(_winpath "\$SCRIPT_DIR/commons-lane-tick\.py"\)"[^\n]*$', text, re.M))
    assert len(calls) == 1, "exactly one live call (comment lines do not count)"
    call = calls[0].group(0)
    assert "--tick" in call and "--source iteration-close" in call
    assert '2>>"$CORE_ROOT/logs/iteration-close-stderr.log"' in call and call.rstrip().endswith("|| true")
    start = text.index("do_productivity_check() {")
    assert start < calls[0].start()
    nxt = re.search(r"^(?:do_[a-z_]+\(\) \{|main\b)", text[start + 10:], re.M)
    assert nxt is not None and calls[0].start() < start + 10 + nxt.start(), "inside the productivity-check phase"


def test_the_tick_module_never_sends_and_never_calls_a_bare_bash():
    src = (SCRIPTS / "commons-lane-tick.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(import|from)\s+(urllib|http|requests|socket|ssl)\b", src, re.M)
    assert "bash_cmd(" in src and not re.search(r'["\']bash["\']\s*,', src)


# ------------------------------------------------------------------------------- the status view --
STATUS_KEYS = {"state", "queued", "screened", "contributed", "duplicate", "refused", "refused_by_reason", "stale_rules",
               "last_sweep", "dial", "dial_verdict", "tick"}


@pytest.fixture
def status_mod(world, tmp_path, monkeypatch):
    mod = _load("status_for_tick_test", "status.py")
    monkeypatch.setattr(mod, "WORLD_DIR", world)
    monkeypatch.setattr(mod, "AGENT_DIR", tmp_path / "agent")
    return mod


def _status_blob(commons):
    """The composite `render_pretty` takes, with every other section empty."""
    return {"agent": "alpha", "session": {"state": "IDLE", "mode": "assistant", "persona": "true"},
            "team": {"last_updated": None, "last_updated_by": None, "agent_status": {}, "strategic_focus": None,
                     "active_blockers_count": 0, "critical_blockers_count": 0},
            "handoffs_inbound": {"count": 0, "oldest_age_hours": None, "ids": [], "top": []},
            "pipeline": {"active": 0, "discovered": 0}, "context": {"zone": None, "used_pct": None, "pct_to_autocompact": None},
            "commons_lane": commons}


def test_status_says_nothing_about_a_world_that_never_opted_in(status_mod, monkeypatch):
    assert status_mod.collect_commons_lane() == {"state": "not-configured"}
    monkeypatch.setattr(status_mod, "WORLD_DIR", None)
    assert status_mod.collect_commons_lane() == {"state": "not-configured"}
    assert "Commons lane" not in status_mod.render_pretty(_status_blob({"state": "not-configured"}))


def test_status_reports_the_ledger_counts_and_the_ticks_last_word_and_nothing_a_lesson_said(status_mod, world, tmp_path):
    arm(world, every_minutes=30)
    cfg = lane.load_config(world)
    lane.sweep(world, {}, cfg=cfg, env_id="w", now="2026-11-13T07:00:00.000001")                  # the baseline
    key_shaped = " The notes held " + "AKIA" + "ABCDEFGHIJKLMNOP" + " beside it."
    lane.sweep(world, {"reasoning-bank": [_lesson("rb-1"), _lesson("rb-2", key_shaped)]}, cfg=cfg, env_id="w",
               now="2026-11-13T09:00:00.000001")
    TICK.save_state(tmp_path / "agent" / "session" / TICK.STATE_NAME,
                    {"last_run": ago(12), "last_decision": "due", "consecutive_failures": 0,
                     "last_result": {"at": ago(11), "verdict": "ok", "mode": "report", "duration_s": 4.2}})
    out = status_mod.collect_commons_lane()
    assert out["state"] == "configured" and set(out) <= STATUS_KEYS
    assert out["queued"] == 2 and out["screened"] == 1 and out["refused"] == 1 and out["contributed"] == 0
    assert sum(out["refused_by_reason"].values()) == 1
    assert out["tick"]["agent"] == "alpha" and out["tick"]["every_minutes"] == 30 and out["tick"]["send"] is False
    assert out["tick"]["last_decision"] == "due" and out["tick"]["last_result"]["verdict"] == "ok"
    blob = json.dumps(out)
    assert "AKIA" not in blob and "Verify a write" not in blob                                  # counts, not lessons
    line = [ln for ln in status_mod.render_pretty(_status_blob(out)).splitlines() if ln.startswith("Commons lane")]
    assert len(line) == 1 and "2 queued (1 screened, 0 contributed, 1 refused)" in line[0]
    assert "tick alpha every 30m, report-only" in line[0] and "last ok" in line[0]


def test_the_composite_status_carries_the_commons_section_and_the_field_reader_finds_it(status_mod, world, monkeypatch):
    """build_status() is what `status.sh` prints; the collector alone proves nothing about the wiring."""
    arm(world)
    stubs = {"collect_session": {"state": "IDLE", "mode": "assistant", "persona": "true"}, "collect_team_state": {},
             "collect_handoffs_inbound": {"count": 0, "oldest_age_hours": None, "ids": [], "top": []},
             "collect_pipeline_counts": {}, "collect_context_zone": {}}
    for name, value in stubs.items():
        monkeypatch.setattr(status_mod, name, lambda v=value: v)
    s = status_mod.build_status()
    assert s["commons_lane"]["state"] == "configured" and s["commons_lane"]["tick"]["agent"] == "alpha"
    assert status_mod.render_field(s, "commons_lane.state") == "configured"
    assert status_mod.render_field(s, "commons_lane.tick.every_minutes") == "60"
    assert "Commons lane:" in status_mod.render_pretty(s)
    (world / lane.CONFIG_NAME).unlink()                                    # control: the same composite, no opt-in
    assert status_mod.build_status()["commons_lane"] == {"state": "not-configured"}


def test_status_names_a_tick_nobody_armed_and_a_sender_that_sends(status_mod, world):
    write_config(world, "")
    out = status_mod.collect_commons_lane()
    assert out["state"] == "configured" and out["tick"]["agent"] is None
    assert "tick not armed" in status_mod.render_pretty(_status_blob(out))
    arm(world, send=True)
    assert "sending" in status_mod.render_pretty(_status_blob(status_mod.collect_commons_lane()))


def test_status_with_an_unreadable_config_says_so_and_does_not_raise(status_mod, world):
    write_config(world, "tick: [broken]\n")
    out = status_mod.collect_commons_lane()
    assert out == {"state": "unreadable", "error": "ConfigError"}
    assert "unreadable (ConfigError)" in status_mod.render_pretty(_status_blob(out))


def test_status_survives_a_torn_tick_state_file(status_mod, world, tmp_path):
    arm(world)
    path = tmp_path / "agent" / "session" / TICK.STATE_NAME
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    out = status_mod.collect_commons_lane()
    assert out["state"] == "configured" and "last_run" not in out["tick"]
