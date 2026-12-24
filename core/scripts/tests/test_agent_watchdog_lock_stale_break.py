#!/usr/bin/env python3
"""test_agent_watchdog_lock_stale_break.py —  outcome 3 probe pins.

LockStaleBreakProbe counts the `[lock-stale-break] victim=self` lines the lock
backends write to mind_api/state/spawn.log. Before it existed nothing read them
(47, 16 and 19 lines on three boxes, no reader).

What is pinned here, and why each is a pin and not a nicety:
  - the matcher against the verbatim shape of BOTH writers, with the sibling
    breaker line as the negative control, and against the writers' source so a
    reworded line fails here and not silently in production;
  - the incremental read: baseline at the end, each complete line once, a
    half-written line later, replayed bytes not recounted;
  - the rotation handling for cap_log_file's in-place rewrite, which keeps the
    old file's last 2000 lines (a naive restart at byte 0 resurrects a storm
    that ended days ago);
  - the control token: blind stops CLEARING and never FILING;
  - the episode state machine: file every storm tick (no latch), close on every
    quiet tick (no dependence on the probe's own state), hysteresis between;
  - the filer and the closer against the shared goal-lease helpers;
  - the real run_tick state round trip.
The store is never touched: filing and closing are stubbed or driven through a
faked subprocess.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))


def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_lock_stale_break", SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wd():
    return _load_watchdog()


# ── fixture lines: the shapes the writers emit, host/pid/path made up ──────

def victim_oc(n: int = 0, key: str = "acme/world/aspirations.lock") -> bytes:
    """owncloud_backend.py, release_lock victim branch."""
    return (f"[lock-stale-break] victim=self lock_key={key} holder=host-a:4242:{n} "
            "— peer stole the lock mid-work; our RMW may be a lost update "
            "(g-115-8536)\n").encode("utf-8")


def victim_local(path: str = "/run/acme/aspirations.lock") -> bytes:
    """storage_backend.py, LocalBackend.release_lock victim branch."""
    return (f"[lock-stale-break] victim=self path={path} held_by=other-id "
            "our_id=my-id — peer stole the lock mid-work; skipping release, our "
            "RMW may be a lost update (g-115-8536)\n").encode("utf-8")


# The SAME family of line from the acquire side: a breaker, not a victim.
BREAKER = (b"[lock-stale-break] path=/run/acme/aspirations.lock age=61.0s "
           b"stale_seconds=60 holder_pid=123 breaker_pid=456\n")
# What mind-api-start.sh's _log puts on every line it writes.
CONTROL_LINE = (b"[2026-10-31T16:07:30] daemon-start: daemon healthy (PID=1 parent=1) "
                b"but --restart requested; recycling for fresh code\n")
NOISE = b"[_paths] WARN: something unrelated\n"
# What cap_log_file appends after an in-place rewrite.
CAP_LINE = (b"[2026-11-01T00:00:00] log-cap: truncated /run/acme/spawn.log "
            b"(was 10485900 bytes; kept last 2000 lines)\n")


def append(log: Path, *chunks: bytes) -> None:
    with open(log, "ab") as f:
        for c in chunks:
            f.write(c)


def age(probe, n: int, hours: float) -> None:
    """Push the n oldest counted lines back in time (state, not the clock)."""
    for e in probe.seen[:n]:
        e[2] -= hours * 3600


@pytest.fixture
def env(wd, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(state))
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path / "agent",
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    filed, closed = [], []
    probe._file_storm_goal = lambda payload: (
        filed.append(payload) or {"filed": True, "goal_id": "g-test-1", "error": None})
    probe._close_storm_goal = lambda n24: (
        closed.append(n24) or {"attempted": False, "detail": None})
    return types.SimpleNamespace(probe=probe, log=state / "spawn.log",
                                 filed=filed, closed=closed, ctx=ctx)


def events_of(evs):
    return [e.event for e in evs]


# ── the matcher ───────────────────────────────────────────────────────────

def test_counts_both_writer_shapes_and_not_the_breaker_line(wd, env):
    # negative control is a real member of the family, not a strawman
    assert b"[lock-stale-break]" in BREAKER and wd.LockStaleBreakProbe.MARKER not in BREAKER
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1), BREAKER, NOISE, victim_local(), CONTROL_LINE)
    assert env.probe.check() == []              # 2 lines: counted, below the storm level
    assert [e[3] for e in env.probe.seen] == [
        "acme/world/aspirations.lock", "/run/acme/aspirations.lock"]


def test_matcher_and_control_are_pinned_to_the_writers_source(wd):
    marker = wd.LockStaleBreakProbe.MARKER.decode()
    assert marker in (SCRIPTS / "owncloud_backend.py").read_text(encoding="utf-8")
    assert marker in (SCRIPTS / "storage_backend.py").read_text(encoding="utf-8")
    control = wd.LockStaleBreakProbe.CONTROL.decode()
    assert f"] {control} $*" in (SCRIPTS / "mind-api-start.sh").read_text(encoding="utf-8")
    cap = wd.LockStaleBreakProbe.LOG_CAP_MARKER.decode()
    assert cap in (SCRIPTS / "_paths.sh").read_text(encoding="utf-8")


def test_a_healthy_log_is_silent_tick_after_tick(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    for _ in range(20):
        append(env.log, NOISE, CONTROL_LINE)
        assert env.probe.check() == []
    assert env.filed == [] and env.probe.seen == []


# ── the incremental read ──────────────────────────────────────────────────

def test_first_tick_baselines_at_the_end_so_history_is_not_a_storm(env):
    env.log.write_bytes(CONTROL_LINE + b"".join(victim_oc(n=i) for i in range(10)))
    env.probe.initialize()
    assert env.probe.check() == [] and env.probe.seen == [] and env.filed == []
    # positive control: those history lines were countable, so the zero above was
    # the baseline's decision and not a matcher that cannot see
    append(env.log, *[victim_oc(n=100 + i) for i in range(5)])
    assert events_of(env.probe.check()) == ["lock_break_storm"]


def test_each_line_is_counted_once_across_ticks(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1), victim_oc(n=2), victim_oc(n=3))
    env.probe.check()
    env.probe.check()                           # no new bytes
    assert len(env.probe.seen) == 3
    append(env.log, victim_oc(n=4), victim_oc(n=5))
    assert events_of(env.probe.check()) == ["lock_break_storm"]
    assert len(env.probe.seen) == 5


def test_a_line_still_being_written_waits_until_it_is_complete(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    line = victim_oc(n=1)
    append(env.log, line[:10])                  # cut inside the marker
    env.probe.check()
    assert env.probe.seen == []
    append(env.log, line[10:])
    env.probe.check()
    assert len(env.probe.seen) == 1


def test_replaying_bytes_already_counted_does_not_double_count(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1), victim_oc(n=2), victim_oc(n=3))
    env.probe.check()
    env.probe.offset = len(CONTROL_LINE)        # what an older saved state looks like
    env.probe.check()
    assert len(env.probe.seen) == 3


def test_a_backlog_beyond_the_scan_cap_is_skipped_and_reported(env):
    env.probe.MAX_SCAN_BYTES = 4096             # instance attribute shadows the class one
    env.probe.STORM_THRESHOLD = 1
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, NOISE * 300, victim_oc(n=1))        # ~10 KB, well past the cap
    storm = [e for e in env.probe.check() if e.event == "lock_break_storm"][0]
    assert storm.payload["skipped_bytes"] > 0
    assert len(env.probe.seen) == 1             # the line inside the kept tail counts


def test_missing_log_holds_state_and_baselines_when_it_appears(env):
    env.probe.initialize()
    assert env.probe.check() == [] and not env.probe.baselined
    env.log.write_bytes(CONTROL_LINE + victim_oc(n=1))
    assert env.probe.check() == []              # baselines at the end now
    assert env.probe.baselined and env.probe.seen == []


def test_an_unreadable_log_never_raises(env):
    env.log.mkdir()                             # a directory where the log should be
    env.probe.initialize()
    assert env.probe.check() == [] and not env.probe.baselined


@pytest.mark.parametrize("unset", [None, ""])
def test_log_path_falls_back_to_the_project_state_dir_without_runtime_dir(
        wd, tmp_path, monkeypatch, unset):
    """The input the probe reads is ABSENT in production on most boxes; every other
    test here sets it. Same resolution as mind-api-start.sh: ${RUNTIME_DIR:-...}
    treats an empty value as unset (guard-1515)."""
    if unset is None:
        monkeypatch.delenv("RUNTIME_DIR", raising=False)
    else:
        monkeypatch.setenv("RUNTIME_DIR", unset)
    ctx = wd.WatchdogContext(agent_name="t", agent_dir=tmp_path, project_root_path=tmp_path)
    assert wd.LockStaleBreakProbe(ctx)._log_path() == tmp_path / "mind_api" / "state" / "spawn.log"


# ── rotation: cap_log_file rewrites the file IN PLACE and keeps its tail ───

def _counted_three_then(env, tail_extra: bytes):
    """A probe that has counted three victim lines, then the log is rewritten in
    place to a small file holding those same three lines plus `tail_extra`."""
    env.log.write_bytes(CONTROL_LINE + NOISE * 400)
    env.probe.initialize()
    olds = [victim_oc(n=i) for i in range(3)]
    append(env.log, *olds)
    env.probe.check()
    assert len(env.probe.seen) == 3
    inode = env.log.stat().st_ino
    env.log.write_bytes(CONTROL_LINE + NOISE * 5 + b"".join(olds) + tail_extra)
    assert env.log.stat().st_ino == inode                # same inode, like `cat tmp > path`
    assert env.log.stat().st_size < env.probe.offset     # and it shrank under us


def test_an_in_place_cap_resumes_after_the_marker_and_does_not_recount_the_kept_tail(env):
    _counted_three_then(env, CAP_LINE)
    append(env.log, victim_oc(n=10), victim_oc(n=11))    # written after the rewrite
    env.probe.check()
    # the file holds 5 victim lines; each is counted exactly once. Restarting at
    # byte 0 would have counted the 3 kept ones a second time (8)
    assert env.log.read_bytes().count(env.probe.MARKER) == 5
    assert [e[0] for e in env.probe.seen] == [0, 0, 0, 1, 1]


def test_an_in_place_truncation_without_a_marker_resumes_at_the_end(env):
    _counted_three_then(env, b"")
    env.probe.check()                           # notices the shrink, resumes at the end
    assert len(env.probe.seen) == 3             # the kept tail is not recounted
    append(env.log, victim_oc(n=10))            # written after that tick: counted
    env.probe.check()
    assert env.log.read_bytes().count(env.probe.MARKER) == 4
    assert [e[0] for e in env.probe.seen] == [0, 0, 0, 1]


def test_the_real_cap_log_file_rewrite_is_not_recounted(env):
    """The rotation design rests on what cap_log_file REALLY does, so this runs the
    real shell function instead of simulating it: same inode, shrunk, the kept tail
    still holding the lines already counted, the cap marker as the last line."""
    from _runtime_bash import BASH
    env.log.write_bytes(CONTROL_LINE * 300)
    env.probe.initialize()
    append(env.log, victim_oc(1), CONTROL_LINE, victim_oc(2), CONTROL_LINE,
           victim_oc(3), CONTROL_LINE)
    env.probe.check()
    assert len(env.probe.seen) == 3
    inode = env.log.stat().st_ino
    r = subprocess.run(
        [BASH, "-c", 'source core/scripts/_paths.sh >/dev/null 2>&1; cap_log_file "$1" 5000 12',
         "x", str(env.log)], cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert env.log.stat().st_ino == inode and env.log.stat().st_size < env.probe.offset
    assert env.probe.LOG_CAP_MARKER in env.log.read_bytes().splitlines()[-1]
    # the kept tail DOES hold the three counted lines: a restart at byte 0 would
    # have counted them again, and this is the number that proves it
    assert env.log.read_bytes().count(env.probe.MARKER) == 3
    append(env.log, victim_oc(10), CONTROL_LINE)
    env.probe.check()
    assert [e[0] for e in env.probe.seen] == [0, 0, 0, 1]


def test_a_new_file_is_read_from_its_start_and_generations_do_not_collide(env, tmp_path):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1))
    env.probe.check()
    x = len(CONTROL_LINE)
    assert [(e[0], e[1]) for e in env.probe.seen] == [(0, x)]
    new = tmp_path / "state" / "spawn.log.new"
    new.write_bytes(CONTROL_LINE + victim_oc(n=2) + victim_oc(n=3))
    os.replace(new, env.log)                             # a different inode
    env.probe.check()
    # same byte offset X in two generations is two lines, not one
    assert [(e[0], e[1]) for e in env.probe.seen] == [
        (0, x), (1, x), (1, x + len(victim_oc(n=2)))]
    assert env.probe.control_total == 1                  # accounting restarted with the file


# ── the control token ─────────────────────────────────────────────────────

def test_blind_log_stops_clearing_but_never_filing(env):
    env.log.write_bytes(NOISE * 40000)                   # ~1.4 MB, no control token
    env.probe.initialize()
    assert events_of(env.probe.check()) == ["lock_break_probe_blind"]
    assert env.probe.blind and env.closed == []          # a zero taken blind is not a reading
    append(env.log, *[victim_oc(n=i) for i in range(5)])
    # the lines matched, so they are evidence whatever the control says
    assert events_of(env.probe.check()) == ["lock_break_storm"]
    assert len(env.filed) == 1
    append(env.log, CONTROL_LINE)
    assert events_of(env.probe.check()) == ["lock_break_probe_sighted"]
    assert not env.probe.blind


def test_a_small_log_without_the_control_is_not_declared_blind(env):
    env.log.write_bytes(NOISE * 100)
    env.probe.initialize()
    assert env.probe.check() == [] and not env.probe.blind


# ── the episode state machine ─────────────────────────────────────────────

def _storm(env, n=5):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, *[victim_oc(n=i) for i in range(n)])
    return env.probe.check()


def test_storm_fires_once_and_the_filer_reruns_only_on_new_evidence(env):
    t1 = _storm(env)
    assert events_of(t1) == ["lock_break_storm"] and t1[0].severity == "critical"
    assert t1[0].payload["goal"]["goal_id"] == "g-test-1" and len(env.filed) == 1
    # a quiet tick of a holding storm: its 5 lines linger in the window, nothing is
    # new. A goal an investigator closed now must not come back one tick later.
    assert env.probe.check() == [] and len(env.filed) == 1
    append(env.log, victim_oc(n=99))
    assert env.probe.check() == []              # the event is episode-deduped ...
    assert len(env.filed) == 2                  # ... fresh lines re-ask the filer


def test_a_failed_filing_is_retried_on_the_next_tick_then_settles(env):
    outcomes = iter([{"filed": False, "goal_id": None, "error": "boom"},
                     {"filed": True, "goal_id": "g-test-2", "error": None}])
    calls = []
    env.probe._file_storm_goal = lambda payload: (calls.append(1) or next(outcomes))
    t1 = _storm(env)
    assert events_of(t1) == ["lock_break_storm"] and t1[0].payload["goal"]["error"] == "boom"
    assert env.probe.file_pending
    env.probe.check()                           # no new lines, but the attempt failed
    assert len(calls) == 2 and not env.probe.file_pending
    env.probe.check()                           # settled: quiet again
    assert len(calls) == 2


def test_a_dedup_answer_settles_the_filing(env):
    calls = []
    env.probe._file_storm_goal = lambda payload: (calls.append(1) or {
        "filed": False, "dedup": True, "goal_id": None, "error": "open goal exists (dedup)"})
    _storm(env)
    env.probe.check()
    env.probe.check()
    assert len(calls) == 1 and not env.probe.file_pending


def test_clearing_resets_a_pending_filing(env):
    env.probe._file_storm_goal = lambda payload: {"filed": False, "goal_id": None, "error": "boom"}
    _storm(env)
    assert env.probe.file_pending
    age(env.probe, 5, 25)                       # the whole storm ages out
    assert events_of(env.probe.check()) == ["lock_break_storm_cleared"]   # the flag was set
    assert not env.probe.storm and not env.probe.file_pending


def test_between_the_levels_nothing_files_and_nothing_closes(env):
    _storm(env)
    age(env.probe, 2, 25)                       # 5 -> 3: inside [CLEAR_BELOW, STORM_THRESHOLD)
    filed, closed = len(env.filed), len(env.closed)
    assert env.probe.check() == [] and len(env.probe.seen) == 3
    assert (len(env.filed), len(env.closed)) == (filed, closed) and env.probe.storm


def test_falling_below_the_clear_level_closes_and_reports(env):
    _storm(env)
    age(env.probe, 4, 25)                       # 5 -> 1
    env.probe._close_storm_goal = lambda n24: {
        "attempted": True, "closed": ["g-test-1"], "held": [], "detail": "closed g-test-1"}
    ev = env.probe.check()
    assert events_of(ev) == ["lock_break_storm_cleared"] and not env.probe.storm
    assert ev[0].payload["closed"]["closed"] == ["g-test-1"]


def test_the_close_runs_without_the_probes_own_state(env):
    # a reset state file (storm False) must not orphan a goal this probe filed
    env.probe._close_storm_goal = lambda n24: {
        "attempted": True, "closed": ["g-old"], "held": [], "detail": "closed g-old"}
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    assert events_of(env.probe.check()) == ["lock_break_storm_cleared"]


def test_lines_older_than_the_window_stop_counting(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1), victim_oc(n=2), victim_oc(n=3))
    env.probe.check()
    age(env.probe, 2, 25)
    env.probe.check()
    assert len(env.probe.seen) == 1


def test_storm_payload_names_the_locks(env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, *[victim_oc(n=i, key="acme/a.lock") for i in range(3)],
           *[victim_oc(n=9 + i, key="acme/b.lock") for i in range(2)])
    storm = env.probe.check()[0]
    assert storm.payload["by_lock_key"] == {"acme/a.lock": 3, "acme/b.lock": 2}
    assert "5 lost-lock" in storm.summary and "acme/a.lock" in storm.summary


# ── persistence ───────────────────────────────────────────────────────────

def test_state_survives_the_json_round_trip_tick_mode_uses(wd, env):
    env.log.write_bytes(CONTROL_LINE)
    env.probe.initialize()
    append(env.log, victim_oc(n=1), victim_oc(n=2), victim_oc(n=3))
    env.probe.check()
    saved = json.loads(json.dumps(env.probe.to_dict()))
    probe2 = wd.LockStaleBreakProbe(env.ctx)
    probe2._file_storm_goal = lambda payload: {"filed": True, "goal_id": "g-test-1", "error": None}
    probe2._close_storm_goal = lambda n24: {"attempted": False, "detail": None}
    probe2.from_dict(saved)
    assert probe2.check() == [] and len(probe2.seen) == 3     # nothing recounted
    append(env.log, victim_oc(n=4), victim_oc(n=5))
    assert events_of(probe2.check()) == ["lock_break_storm"]


def test_a_failed_filing_survives_the_state_round_trip(wd, env):
    env.probe._file_storm_goal = lambda payload: {"filed": False, "goal_id": None, "error": "boom"}
    _storm(env)
    assert env.probe.file_pending
    saved = json.loads(json.dumps(env.probe.to_dict()))
    probe2 = wd.LockStaleBreakProbe(env.ctx)
    calls = []
    probe2._file_storm_goal = lambda payload: (
        calls.append(1) or {"filed": True, "goal_id": "g-test-2", "error": None})
    probe2._close_storm_goal = lambda n24: {"attempted": False, "detail": None}
    probe2.from_dict(saved)
    assert probe2.check() == []                 # the storm event already fired ...
    assert len(calls) == 1 and not probe2.file_pending    # ... but the retry is still owed


@pytest.mark.parametrize("junk", [None, {}, {"seen": 7}, {"seen": [[1, 2]]}])
def test_from_dict_tolerates_junk(wd, env, junk):
    probe = wd.LockStaleBreakProbe(env.ctx)
    probe.from_dict(junk)
    assert probe.seen == []


def test_run_tick_baselines_then_resumes_from_the_saved_state(wd, tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(state_dir))
    log = state_dir / "spawn.log"
    log.write_bytes(CONTROL_LINE + victim_oc(n=0))               # history

    class Stubbed(wd.LockStaleBreakProbe):
        def _file_storm_goal(self, payload):
            return {"filed": True, "goal_id": "g-test-1", "error": None}

        def _close_storm_goal(self, n24):
            return {"attempted": False, "detail": None}

    monkeypatch.setattr(wd, "build_probes", lambda ctx: [Stubbed(ctx)])
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path / "agent",
                             project_root_path=tmp_path)
    log_path = tmp_path / "wd.jsonl"
    state_path = tmp_path / "agent" / "session" / "watchdog-prev-state.json"
    assert wd.run_tick(ctx, log_path, state_path) == 0           # initialize(): history is not a storm
    append(log, *[victim_oc(n=i) for i in range(1, 6)])
    assert wd.run_tick(ctx, log_path, state_path) == 1           # from_dict(): the 5 new lines
    rows = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert [(r["probe"], r["event"], r["severity"]) for r in rows] == [
        ("lock-stale-break", "lock_break_storm", "critical")]
    saved = json.loads(state_path.read_text())["lock-stale-break"]
    assert saved["offset"] == log.stat().st_size and len(saved["seen"]) == 5
    assert wd.run_tick(ctx, log_path, state_path) == 0           # the event does not repeat


# ── registration ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("role", ["reducer", "worker"])
def test_registered_for_both_roles(wd, tmp_path, role):
    ctx = wd.WatchdogContext(agent_name="t", agent_dir=tmp_path, project_root_path=tmp_path,
                             body_role=role)
    assert "lock-stale-break" in {p.name for p in wd.build_probes(ctx)}
    assert "lock-stale-break" in wd.WORKER_SAFE_PROBES


# ── the goal lease: filer and closer ──────────────────────────────────────

def test_origin_signal_is_box_scoped_and_one_builder_serves_filer_and_closer(
        wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    monkeypatch.setattr(wd, "_box_id", lambda: "box-a")
    sig_a = probe._origin_signal()
    assert sig_a == "investigate:lock-stale-break-storm-testagent-on-box-a"
    monkeypatch.setattr(wd, "_box_id", lambda: "box-b")
    assert probe._origin_signal() != sig_a
    # the take and the release of one lease read the SAME key (guard-3419)
    pf = importlib.import_module("pointer_freshness")
    keys = []
    monkeypatch.setattr(pf, "open_goal_exists", lambda sig, *a, **k: keys.append(sig) or True)
    monkeypatch.setattr(pf, "open_goal_records", lambda sig, *a, **k: keys.append(sig) or [])
    probe._file_storm_goal({})
    probe._close_storm_goal(0)
    assert keys == [probe._origin_signal()] * 2


def _fake_run(calls, rc=0, stdout=""):
    class _P:
        returncode = rc
        stderr = ""

    _P.stdout = stdout

    def run(argv, **kw):
        calls.append((argv, kw.get("input")))
        return _P()
    return run


def test_file_storm_goal_files_one_box_scoped_goal_past_the_fuzzy_gate(wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    monkeypatch.setattr(wd, "_box_id", lambda: "box-a")
    monkeypatch.setattr(wd, "_lane_pin_box_local_surface", lambda *a, **k: None)
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: False)
    calls = []
    monkeypatch.setattr(wd.subprocess, "run", _fake_run(calls, stdout='{"id": "g-test-99"}'))
    payload = {"victim_self_24h": 7, "threshold": 5, "clear_below": 2, "window_hours": 24,
               "by_lock_key": {"acme/a.lock": 7}, "log": "/x/spawn.log",
               "control_token": "daemon-start:", "control_total": 913, "scanned_total": 3662565}
    assert probe._file_storm_goal(payload) == {"filed": True, "goal_id": "g-test-99", "error": None}
    argv, body_json = calls[0]
    assert wd.ESCALATION_ASP in argv and "--override-duplication" in argv
    assert argv[argv.index("--override-duplication") + 1].strip()
    body = json.loads(body_json)
    assert body["origin_signal"] == probe._origin_signal()
    assert body["intended_agent"] == "testagent" and body["participants"] == ["agent"]
    assert body["priority"] == "MEDIUM" and body["title"].startswith("Investigate:")
    assert "box-a" in body["title"] and "7 '[lock-stale-break] victim=self'" in body["description"]


def test_file_storm_goal_dedups_when_an_open_goal_covers_the_box(wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_exists", lambda *a, **k: True)
    calls = []
    monkeypatch.setattr(wd.subprocess, "run", _fake_run(calls))
    r = probe._file_storm_goal({})
    assert r["filed"] is False and r["dedup"] is True and calls == []


def test_close_storm_goal_closes_only_what_is_retirable(wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    pf = importlib.import_module("pointer_freshness")
    records = [
        {"id": "g-1", "status": "pending", "_source": "world"},
        {"id": "g-2", "status": "candidate", "_source": "world"},          # still closable
        {"id": "g-3", "status": "in-progress", "claimed_by": "x", "_source": "world"},
    ]
    monkeypatch.setattr(pf, "open_goal_records", lambda *a, **k: records)
    calls = []
    monkeypatch.setattr(wd.subprocess, "run", _fake_run(calls))
    r = probe._close_storm_goal(1)
    assert r["closed"] == ["g-1", "g-2"] and r["held"] == ["g-3:in-progress/claimed"]
    # per goal: the observation FIRST, then the kind, then the status; nothing to g-3
    assert [(c[0][2], c[0][3]) for c in calls] == [
        ("g-1", "outcome_note"), ("g-1", "skip_kind"), ("g-1", "status"),
        ("g-2", "outcome_note"), ("g-2", "skip_kind"), ("g-2", "status")]
    assert [c[0][4] for c in calls[1:3]] == ["cleared", "skipped"]
    assert "No investigation was performed" in calls[0][0][4]


def test_a_failed_note_write_leaves_the_goal_open_and_skips_the_status(wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    pf = importlib.import_module("pointer_freshness")
    monkeypatch.setattr(pf, "open_goal_records",
                        lambda *a, **k: [{"id": "g-1", "status": "pending", "_source": "world"}])
    calls = []
    monkeypatch.setattr(wd.subprocess, "run", _fake_run(calls, rc=1))
    r = probe._close_storm_goal(0)
    assert len(calls) == 1 and r["closed"] == [] and r["held"] == ["g-1:close-failed"]


def test_a_store_error_in_the_closer_never_kills_the_tick(wd, tmp_path, monkeypatch):
    ctx = wd.WatchdogContext(agent_name="testagent", agent_dir=tmp_path,
                             project_root_path=tmp_path)
    probe = wd.LockStaleBreakProbe(ctx)
    pf = importlib.import_module("pointer_freshness")

    def boom(*a, **k):
        raise RuntimeError("store unreadable")
    monkeypatch.setattr(pf, "open_goal_records", boom)
    r = probe._close_storm_goal(0)
    assert r["closed"] == [] and r["detail"].startswith("error: RuntimeError")
