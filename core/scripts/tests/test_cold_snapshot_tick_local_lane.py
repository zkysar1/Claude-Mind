"""Pins for the per-box lane of cold-snapshot-tick.py ( F1).

The fleet tick fires ONE snapshot per interval for the whole fleet, because a single shared
marker makes every other box read `fresh` and stand down. The machine-local agent files the
local lane protects exist only on the box that writes them, so that rule is the wrong one
for them: the lane is claimed PER BOX, under a marker that names the box, and files its own
Investigate. What each test pins, so a green suite cannot hide the property:

  1. the marker key: unchanged for the fleet lane, per box for the local lane, so a fresh
     marker of one lane or one box never stands another down;
  2. the lane helpers: a caller that never set the flag is the fleet lane, and the fleet
     lane's claim, spawn argv, printed line and Investigate arguments are byte-identical to
     what they were before the lane existed (an empty extra);
  3. do_tick / do_run / do_check on the local lane: claim at the box's marker with the lane
     and box in it, spawn the run with `--lane local`, run the snapshot with `--local-only`,
     carry no transcripts leg, accept `nothing-to-archive` as ok on THIS lane only, and
     record the agents the box runs;
  4. the Investigate: one per lane and box (an open fleet goal never suppresses a box's and
     one box's never suppresses another's), under a sanctioned origin signal, naming the lane
     and the commands that differ;
  5. the wiring: iteration-close.sh calls the per-box tick after the fleet tick, fail-open,
     and argparse takes `--lane`.
"""
import argparse
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("cold_snapshot_tick_local_lane", "cold-snapshot-tick.py")
REAL_FILE = TICK._file_investigate   # the fixture replaces the attribute; this keeps the real filer

FLEET_KEY = "cust/test-env/cold-snapshots/_last-run.json"
LOCAL_KEY = "cust/test-env/cold-snapshots/local/box-a/_last-run.json"
LOCAL_SIGNAL = "drift_detected:cold-snapshot-tick:local:box-a"
HOUR = 3600.0


class _Backend:
    """What the tick's marker and claim calls reach: an env root, a bucket, and a raw client
    that records every object written to it."""

    env_id = "test-env"
    bucket = "test-bucket"

    def __init__(self):
        self.puts = []
        self.s3 = self

    def _customer_prefix(self):
        return "cust/"

    def put_object(self, Bucket, Key, Body):
        self.puts.append((Key, json.loads(Body.decode("utf-8"))))


def _args(lane=None, **extra):
    ns = argparse.Namespace(prefix="cold-snapshots", dry_run=False, run=False, file=False, **extra)
    if lane is not None:
        ns.lane = lane
    return ns


@pytest.fixture
def tick(tmp_path, monkeypatch):
    """A tick wired to a recording backend. `markers` maps a key to the (age, body) the marker
    read returns (absent by default), `spawned` records each detached run's argv and `filed`
    each Investigate the tick asked for."""
    monkeypatch.setenv("MACHINE_ID", "box-a")
    for var in ("COLD_SNAPSHOT_INTERVAL_HOURS", "COLD_SNAPSHOT_STUCK_HOURS", "COLD_SNAPSHOT_OVERDUE_HOURS"):
        monkeypatch.delenv(var, raising=False)
    env = types.SimpleNamespace(backend=_Backend(), markers={}, spawned=[], filed=[], ran=[], transcripts=[])
    monkeypatch.setattr(TICK, "_backend", lambda: env.backend)
    monkeypatch.setattr(TICK, "_backend_with_reason", lambda: (env.backend, None))
    monkeypatch.setattr(TICK, "_read_marker", lambda backend, key: env.markers.get(key, (None, None)))
    monkeypatch.setattr(TICK, "RUN_LOG", tmp_path / "logs" / "cold-snapshot.log")
    monkeypatch.setattr(TICK.subprocess, "Popen", lambda argv, **kw: env.spawned.append(argv))

    def _file(*a, **k):
        env.filed.append((a, k))
        return {"filed": True}
    monkeypatch.setattr(TICK, "_file_investigate", _file)

    def _transcripts():
        env.transcripts.append(True)
        return {"verdict": "ok", "ok": True, "detail": "", "copied": 7, "copied_gib": 1.5}
    monkeypatch.setattr(TICK, "_transcripts_leg", _transcripts)
    return env


def _snapshot_says(monkeypatch, env, result, returncode=0):
    """Stand in for `cold-snapshot.sh`: record the argv and answer with `result` as its JSON."""
    def _run(argv, **kw):
        env.ran.append(list(argv))
        return types.SimpleNamespace(stdout=json.dumps(result), stderr="phase lines", returncode=returncode)
    monkeypatch.setattr(TICK.subprocess, "run", _run)


def _printed(capsys):
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else None


# --- 1. the marker key ---------------------------------------------------------

def test_the_fleet_marker_key_is_unchanged(tick):
    assert TICK._marker_key(tick.backend, "cold-snapshots") == FLEET_KEY
    assert TICK._marker_key(tick.backend, "cold-snapshots", "fleet") == FLEET_KEY


def test_the_local_marker_key_names_the_box_and_sits_beside_that_boxs_archives(tick, monkeypatch):
    assert TICK._marker_key(tick.backend, "cold-snapshots", "local") == LOCAL_KEY
    monkeypatch.setenv("MACHINE_ID", "box-b")
    assert TICK._marker_key(tick.backend, "cold-snapshots", "local") == (
        "cust/test-env/cold-snapshots/local/box-b/_last-run.json")


# --- 2. the lane helpers ---------------------------------------------------------

@pytest.mark.parametrize("ns,lane", [
    (argparse.Namespace(), "fleet"),               # a caller that never set the flag
    (argparse.Namespace(lane="fleet"), "fleet"),
    (argparse.Namespace(lane="local"), "local"),
    (argparse.Namespace(lane="anything-else"), "fleet"),
])
def test_lane_defaults_to_fleet(ns, lane):
    assert TICK._lane(ns) == lane


def test_the_fleet_lane_adds_nothing_and_the_local_lane_names_itself_and_its_box(tick):
    assert TICK._lane_fields("fleet") == {}
    assert TICK._lane_fields("local") == {"lane": "local", "box": "box-a"}
    assert TICK._investigate_kwargs("fleet") == {}
    assert TICK._investigate_kwargs("local") == {"signal": LOCAL_SIGNAL, "lane": "local"}


def test_the_local_origin_signal_is_sanctioned_so_it_is_not_rewritten(tick):
    """A signal with an unsanctioned prefix is silently replaced by the filer's auto-derive,
    which would put this lane back under the fleet lane's dedup."""
    from gates import origin_signal
    assert origin_signal.is_valid(LOCAL_SIGNAL)
    assert LOCAL_SIGNAL.startswith(TICK.ORIGIN_SIGNAL + ":")


# --- 3. do_tick -------------------------------------------------------------------

def test_a_local_tick_claims_its_own_box_marker_and_spawns_the_local_run(tick, capsys):
    assert TICK.do_tick(_args("local")) == 0
    ((key, body),) = tick.backend.puts
    assert key == LOCAL_KEY
    assert body["status"] == "running" and body["lane"] == "local" and body["box"] == "box-a"
    (argv,) = tick.spawned
    assert argv[2:] == ["--run", "--prefix", "cold-snapshots", "--lane", "local"]
    printed = _printed(capsys)
    assert printed["spawned"] is True and printed["marker_key"] == LOCAL_KEY
    assert printed["lane"] == "local" and printed["box"] == "box-a"


@pytest.mark.parametrize("lane", [None, "fleet"])
def test_a_fleet_tick_is_what_it_was_before_the_lane_existed(tick, capsys, lane):
    assert TICK.do_tick(_args(lane)) == 0
    ((key, body),) = tick.backend.puts
    assert key == FLEET_KEY
    assert "lane" not in body and "box" not in body
    (argv,) = tick.spawned
    assert argv[2:] == ["--run", "--prefix", "cold-snapshots"]
    printed = _printed(capsys)
    assert printed["marker_key"] == FLEET_KEY and "lane" not in printed and "box" not in printed


def test_a_fresh_fleet_marker_does_not_stand_the_local_lane_down_and_the_converse(tick):
    tick.markers[FLEET_KEY] = (60.0, {"status": "ok"})
    TICK.do_tick(_args("local"))
    assert [k for k, _ in tick.backend.puts] == [LOCAL_KEY]
    tick.backend.puts.clear()
    tick.spawned.clear()
    tick.markers.clear()
    tick.markers[LOCAL_KEY] = (60.0, {"status": "ok"})
    TICK.do_tick(_args("fleet"))
    assert [k for k, _ in tick.backend.puts] == [FLEET_KEY]


def test_another_boxs_claim_does_not_stand_this_box_down(tick):
    tick.markers["cust/test-env/cold-snapshots/local/box-b/_last-run.json"] = (60.0, {"status": "ok"})
    TICK.do_tick(_args("local"))
    assert [k for k, _ in tick.backend.puts] == [LOCAL_KEY]


def test_a_fresh_local_marker_stands_the_local_lane_down(tick, capsys):
    tick.markers[LOCAL_KEY] = (3 * HOUR, {"status": "ok"})
    assert TICK.do_tick(_args("local")) == 0
    assert tick.backend.puts == [] and tick.spawned == [] and capsys.readouterr().out == ""


def test_a_local_dry_run_reports_its_marker_and_claims_nothing(tick, capsys):
    args = _args("local")
    args.dry_run = True
    assert TICK.do_tick(args) == 0
    printed = _printed(capsys)
    assert printed["dry_run"] is True and printed["marker_key"] == LOCAL_KEY
    assert printed["lane"] == "local" and printed["box"] == "box-a" and printed["due"] is True
    assert tick.backend.puts == [] and tick.spawned == []


@pytest.mark.parametrize("lane,kwargs", [
    ("local", {"signal": LOCAL_SIGNAL, "lane": "local"}),
    ("fleet", {}),
])
def test_a_stuck_claim_files_under_its_own_lanes_signal(tick, lane, kwargs):
    key = LOCAL_KEY if lane == "local" else FLEET_KEY
    tick.markers[key] = (3 * HOUR, {"status": "running"})
    TICK.do_tick(_args(lane))
    ((args, kw),) = tick.filed
    assert args[0] == "a stuck claim" and kw == kwargs


# --- 3. do_run --------------------------------------------------------------------

_OK = {"verdict": "ok", "archive_key": "k/archive", "receipt_key": "k/receipt", "files": 3,
       "archive_bytes": 10, "agents_run_here": ["alpha"]}


def test_a_local_run_snapshots_with_local_only_and_records_the_box_without_a_transcripts_leg(tick, monkeypatch, capsys):
    _snapshot_says(monkeypatch, tick, _OK)
    assert TICK.do_run(_args("local")) == 0
    (argv,) = tick.ran
    assert "--local-only" in argv and argv[-2:] == ["--output", "json"]
    assert tick.transcripts == [], "the per-box lane carries no transcripts leg"
    ((key, marker),) = tick.backend.puts
    assert key == LOCAL_KEY
    assert marker["status"] == "ok" and marker["verdict"] == "ok"
    assert marker["lane"] == "local" and marker["box"] == "box-a"
    assert marker["agents_run_here"] == ["alpha"] and marker["file_count"] == 3
    assert marker["archive_key"] == "k/archive" and marker["receipt_key"] == "k/receipt"
    assert not [k for k in marker if k.startswith("transcripts_")]
    assert tick.filed == []
    printed = _printed(capsys)
    assert printed["op"] == "cold-snapshot-run" and printed["lane"] == "local" and printed["box"] == "box-a"
    assert printed["transcripts_verdict"] == "not-run"


def test_a_fleet_run_is_what_it_was_before_the_lane_existed(tick, monkeypatch, capsys):
    _snapshot_says(monkeypatch, tick, _OK)
    assert TICK.do_run(_args(None)) == 0
    (argv,) = tick.ran
    assert "--local-only" not in argv and argv[-2:] == ["--output", "json"]
    assert tick.transcripts == [True]
    ((key, marker),) = tick.backend.puts
    assert key == FLEET_KEY and marker["status"] == "ok"
    assert marker["transcripts_verdict"] == "ok" and marker["transcripts_copied"] == 7
    assert "lane" not in marker and "box" not in marker and "agents_run_here" not in marker
    printed = _printed(capsys)
    assert "lane" not in printed and "box" not in printed and printed["transcripts_verdict"] == "ok"


def test_nothing_to_archive_is_ok_on_the_local_lane_and_a_failure_on_the_fleet_lane(tick, monkeypatch):
    _snapshot_says(monkeypatch, tick, {"verdict": "nothing-to-archive", "files": 0, "agents_run_here": []})
    TICK.do_run(_args("local"))
    ((key, marker),) = tick.backend.puts
    assert key == LOCAL_KEY and marker["status"] == "ok" and marker["verdict"] == "nothing-to-archive"
    assert tick.filed == []
    tick.backend.puts.clear()
    TICK.do_run(_args("fleet"))
    ((key, marker),) = tick.backend.puts
    assert key == FLEET_KEY and marker["status"] == "failed"
    ((args, kw),) = tick.filed
    assert "snapshot verdict=nothing-to-archive" in args[0] and kw == {}


def test_a_failed_local_run_files_under_the_box_signal_and_marks_the_marker_failed(tick, monkeypatch):
    _snapshot_says(monkeypatch, tick, {"verdict": "size-mismatch", "files": 3})
    TICK.do_run(_args("local"))
    ((key, marker),) = tick.backend.puts
    assert key == LOCAL_KEY and marker["status"] == "failed" and marker["verdict"] == "size-mismatch"
    ((args, kw),) = tick.filed
    assert args[0] == "snapshot verdict=size-mismatch"
    assert kw == {"signal": LOCAL_SIGNAL, "lane": "local"}


def test_a_local_backend_is_a_correct_no_op_on_the_local_lane(tick, monkeypatch):
    _snapshot_says(monkeypatch, tick, {"verdict": "skipped-local-backend", "files": 4})
    TICK.do_run(_args("local"))
    assert tick.backend.puts[0][1]["status"] == "ok" and tick.filed == []


# --- 3. do_check ------------------------------------------------------------------

def test_a_local_check_reads_the_box_marker_and_names_the_lane(tick, capsys):
    tick.markers[LOCAL_KEY] = (7 * HOUR, {"status": "ok", "verdict": "ok"})
    tick.markers[FLEET_KEY] = (400 * HOUR, {"status": "ok", "verdict": "ok"})
    assert TICK.do_check(_args("local")) == 0
    out = _printed(capsys)
    assert out["state"] == "on-cadence" and out["healthy"] is True
    assert out["lane"] == "local" and out["box"] == "box-a" and out["age_hours"] == 7.0
    assert TICK.do_check(_args("fleet")) == 1, "control: the fleet marker is the stale one"
    out = _printed(capsys)
    assert out["state"] == "overdue" and "lane" not in out and "box" not in out


@pytest.mark.parametrize("lane,key,word,kwargs", [
    ("local", LOCAL_KEY, "per-box", {"signal": LOCAL_SIGNAL, "lane": "local"}),
    ("fleet", FLEET_KEY, "shared", {}),
])
def test_an_unhealthy_check_with_file_files_under_its_own_lane(tick, capsys, lane, key, word, kwargs):
    tick.markers[key] = (40 * HOUR, {"status": "ok"})
    args = _args(lane)
    args.file = True
    assert TICK.do_check(args) == 1
    ((a, kw),) = tick.filed
    assert word in kw["headline"]
    assert {k: v for k, v in kw.items() if k != "headline"} == kwargs
    assert _printed(capsys)["filed"] == {"filed": True}


# --- 4. the Investigate -------------------------------------------------------------

def _capture_filing(monkeypatch, recent=False):
    """Run the real _file_investigate against a recording subprocess; returns (payloads, dedup calls)."""
    payloads, dedup = [], []

    def _run(argv, **kw):
        payloads.append(json.loads(kw["input"]))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def _recent(*a, **k):
        dedup.append((a, k))
        return recent
    monkeypatch.setattr(TICK.subprocess, "run", _run)
    monkeypatch.setattr(TICK, "_recent_investigate_exists", _recent)
    return payloads, dedup


def test_the_local_investigate_names_its_lane_box_and_commands(tick, monkeypatch):
    payloads, dedup = _capture_filing(monkeypatch)
    result = REAL_FILE("a reason", "a detail", signal=LOCAL_SIGNAL, lane="local")
    assert result == {"filed": True}
    (payload,) = payloads
    assert payload["origin_signal"] == LOCAL_SIGNAL
    assert "(machine-local lane, box box-a)" in payload["title"] and "a reason" in payload["title"]
    desc = payload["description"]
    assert "LANE:" in desc and "cold-snapshot.sh --local-only" in desc
    assert "--check --lane local" in desc and "cold-snapshots/local/box-a/_last-run.json" in desc
    assert dedup == [((LOCAL_SIGNAL,), {})], "one open goal per box"


def test_the_fleet_investigate_is_what_it_was_before_the_lane_existed(tick, monkeypatch):
    payloads, dedup = _capture_filing(monkeypatch)
    assert REAL_FILE("a reason", "a detail") == {"filed": True}
    (payload,) = payloads
    assert payload["origin_signal"] == TICK.ORIGIN_SIGNAL
    assert "machine-local lane" not in payload["title"] and "LANE:" not in payload["description"]
    assert dedup == [((), {})], "the dedup call keeps its zero-argument shape for the fleet signal"


def test_an_open_duplicate_suppresses_the_filing(tick, monkeypatch):
    payloads, _ = _capture_filing(monkeypatch, recent=True)
    assert REAL_FILE("r", "d", signal=LOCAL_SIGNAL, lane="local") == {
        "filed": False, "suppressed": "recent-duplicate"}
    assert payloads == []


def _queue(tmp_path, monkeypatch, signal):
    """A readable queue holding ONE open goal under `signal`."""
    (tmp_path / "aspirations.jsonl").write_text(json.dumps({"id": "asp-999", "goals": [
        {"id": "g-999-01", "origin_signal": signal, "status": "pending"}]}) + "\n", encoding="utf-8")
    monkeypatch.setattr(TICK, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(TICK, "AGENT_DIR", None)


def test_an_open_fleet_goal_does_not_suppress_a_box_goal(tmp_path, monkeypatch):
    _queue(tmp_path, monkeypatch, TICK.ORIGIN_SIGNAL)
    assert TICK._recent_investigate_exists() is True
    assert TICK._recent_investigate_exists(LOCAL_SIGNAL) is False


def test_an_open_box_goal_suppresses_only_that_box_and_not_the_fleet_lane(tmp_path, monkeypatch):
    _queue(tmp_path, monkeypatch, LOCAL_SIGNAL)
    assert TICK._recent_investigate_exists(LOCAL_SIGNAL) is True
    assert TICK._recent_investigate_exists(LOCAL_SIGNAL.replace("box-a", "box-b")) is False
    assert TICK._recent_investigate_exists() is False


# --- 5. wiring ---------------------------------------------------------------------

@pytest.mark.parametrize("argv,expected", [
    (["--tick"], "fleet"), (["--tick", "--lane", "local"], "local"), (["--tick", "--lane", "fleet"], "fleet"),
])
def test_main_passes_the_lane_to_the_tick(monkeypatch, argv, expected):
    seen = []
    monkeypatch.setattr(TICK, "_tick_with_deadline", lambda args, deadline: seen.append(args.lane) or 0)
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", *argv])
    assert TICK.main() == 0 and seen == [expected]


def test_main_passes_the_lane_to_the_run_and_the_check(monkeypatch):
    seen = []
    monkeypatch.setattr(TICK, "do_run", lambda args: seen.append(("run", args.lane)) or 0)
    monkeypatch.setattr(TICK, "do_check", lambda args: seen.append(("check", args.lane)) or 0)
    for flag in ("--run", "--check"):
        monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", flag, "--lane", "local"])
        TICK.main()
    assert seen == [("run", "local"), ("check", "local")]


def test_an_unknown_lane_is_refused_not_run_as_the_fleet_lane(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["cold-snapshot-tick.py", "--tick", "--lane", "everything"])
    with pytest.raises(SystemExit) as exc:
        TICK.main()
    assert exc.value.code == 2


def test_the_per_box_tick_follows_the_fleet_tick_in_iteration_close_and_is_fail_open():
    lines = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8").splitlines()
    calls = [i for i, ln in enumerate(lines)
             if "cold-snapshot-tick.py" in ln and not ln.lstrip().startswith("#")]
    assert len(calls) == 2, "one fleet call and one per-box call"
    fleet_i, local_i = calls
    assert "--tick" in lines[fleet_i] and "--lane" not in lines[fleet_i], (
        "the fleet call stays first and unchanged: the watchdog's ordering test reads the first line")
    assert "--tick --lane local" in lines[local_i]
    window = "\n".join(lines[local_i:local_i + 3])
    assert "|| true" in window and "iteration-close-stderr.log" in window, (
        "a failing per-box tick must not abort productivity-check")
