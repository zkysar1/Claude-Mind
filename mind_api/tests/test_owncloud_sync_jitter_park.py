"""The own-cloud sweep thread jitters its cadence and parks on a box with no agent session ().

Two defects of the fixed cadence, both visible in the thread's own arithmetic:

  1. Daemons restarted together (a code roll restarts a fleet inside minutes) share one
     clock. Each ran its first sweep 30 s after start, then every 120 s, and its first
     pull on the 5th cycle, 30 s + 4 x 120 s after start, so the pulls of a whole roll
     scanned the store on the same cycle. The thread now waits interval x U(0.8, 1.2)
     every cycle, adds a random offset to the first wait (capped at 300 s), and starts
     the pull counter at a random phase.
  2. A box with no agent session has no reader of its mirror, yet its daemon swept and
     pulled it for as long as it ran. The thread now parks while every agent's
     agents/<name>/sessions/ dir is absent or empty, re-checks every 15 s, and pulls
     first on the cycle after a session dir appears. OWNCLOUD_PARK_WITHOUT_AGENT=off keeps
     the always-sweep behavior.

Harness: the thread runs for real; its shutdown event is a stand-in whose wait() never
blocks, records the timeout it was given, and reports the stop on the Nth call. The sync
modules the thread imports (owncloud_sync, _deletion_record, storage_backend) are stubs
that record each call in order, subprocess.run records the counter flush, and the rng is
seeded so a run repeats. Every assertion is a bound or an order, never a seeded value.
"""
from __future__ import annotations

import random
import subprocess
import sys
import types
from pathlib import Path

import pytest

import mind_api.src.__main__ as daemon

POLL = daemon._OWNCLOUD_PARK_POLL_S


class _Shutdown:
    """The daemon's shutdown Event, minus the blocking: wait() records its timeout and
    reports the stop on the stop_after-th call. on_wait(n) runs inside the n-th call."""

    def __init__(self, stop_after, on_wait=None):
        self.waits = []
        self._stop_after = stop_after
        self._on_wait = on_wait
        self._stopped = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self._on_wait is not None:
            self._on_wait(len(self.waits))
        if len(self.waits) >= self._stop_after:
            self._stopped = True
        return self._stopped

    def is_set(self):
        return self._stopped


def _bind(project: Path, agent="alpha", sid="sid-1") -> None:
    """What /start leaves behind: agents/<agent>/sessions/<SID>/."""
    (project / "agents" / agent / "sessions" / sid).mkdir(parents=True)


@pytest.fixture
def box(monkeypatch, tmp_path):
    """An own-cloud sweep thread with stubbed sync modules; returns (project, events)."""
    events = []
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("OWNCLOUD_SYNC_INTERVAL", "120")
    monkeypatch.setenv("OWNCLOUD_PULL_EVERY_N", "5")
    monkeypatch.delenv("OWNCLOUD_PARK_WITHOUT_AGENT", raising=False)
    monkeypatch.delenv("OWNCLOUD_SWEEP_OWNER", raising=False)
    monkeypatch.delenv("OWNCLOUD_EXACT_EVERY_N", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))  # the thread prepends core/scripts

    sync = types.ModuleType("owncloud_sync")
    sync.materialize_firmware = lambda be, root: {}
    sync.sweep = lambda be, **kw: events.append("sweep") or {}
    sync.pull_sweep = lambda be, **kw: events.append("pull") or {}
    deletion = types.ModuleType("_deletion_record")
    deletion.summary = lambda stats: ""
    backend = types.ModuleType("storage_backend")
    backend.get_backend = lambda: object()
    monkeypatch.setitem(sys.modules, "owncloud_sync", sync)
    monkeypatch.setitem(sys.modules, "_deletion_record", deletion)
    monkeypatch.setitem(sys.modules, "storage_backend", backend)
    monkeypatch.setitem(sys.modules, "owncloud_sweep_owner", None)  # import fails: gate off, as the thread allows

    def fake_run(cmd, **kw):
        events.append("flush")
        return types.SimpleNamespace(stdout="", stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(daemon, "random", types.SimpleNamespace(Random=lambda: random.Random(7)))

    project = tmp_path / "project"
    (project / "agents" / "alpha").mkdir(parents=True)
    return project, events


def _run(project, shutdown):
    thread = daemon._start_owncloud_sync_thread(project, shutdown)
    assert thread is not None, "the own-cloud sweep thread did not start"
    thread.join(timeout=20)
    assert not thread.is_alive(), "the sweep thread did not stop on the stand-in shutdown"


def _cycles(events):
    """[(cycle number, True when that cycle pulled)] from the recorded calls."""
    out = []
    for e in events:
        if e == "sweep":
            out.append([len(out) + 1, False])
        elif e == "pull":
            out[-1][1] = True
    return [(n, pulled) for n, pulled in out]


# --- the wait arithmetic ---------------------------------------------------------------------------

class _Edge:
    """An rng whose uniform() returns one end of the range it is asked for."""

    def __init__(self, end):
        self.end = end

    def uniform(self, lo, hi):
        return lo if self.end == "lo" else hi


def test_the_wait_is_the_interval_scaled_into_the_jitter_band():
    assert daemon._jittered_wait(120, 0, _Edge("lo")) == pytest.approx(96.0)
    assert daemon._jittered_wait(120, 0, _Edge("hi")) == pytest.approx(144.0)


def test_the_wait_gives_back_the_time_the_cycle_took_and_never_drops_under_a_second():
    assert daemon._jittered_wait(120, 100, _Edge("hi")) == pytest.approx(44.0)
    assert daemon._jittered_wait(120, 500, _Edge("lo")) == 1.0


def test_a_thousand_waits_stay_in_the_band_and_actually_vary():
    rng = random.Random(0)
    waits = [daemon._jittered_wait(120, 0, rng) for _ in range(1000)]
    assert min(waits) >= 96.0 and max(waits) <= 144.0
    assert max(waits) - min(waits) > 40.0, "the draws did not spread over the band"
    assert sum(waits) / len(waits) == pytest.approx(120.0, abs=3.0)


# --- what counts as a bound agent --------------------------------------------------------------------

def test_a_session_dir_under_any_agent_is_a_bound_agent(tmp_path):
    (tmp_path / "agents" / "alpha").mkdir(parents=True)
    _bind(tmp_path, agent="zeta")
    assert daemon._agent_session_bound(tmp_path) is True


def test_no_sessions_dir_or_an_empty_one_is_not_a_bound_agent(tmp_path):
    (tmp_path / "agents" / "alpha").mkdir(parents=True)
    (tmp_path / "agents" / "bravo" / "sessions").mkdir(parents=True)
    (tmp_path / "agents" / ".sweep-owner.lock").write_text("x", encoding="utf-8")  # a file beside the agent dirs
    assert daemon._agent_session_bound(tmp_path) is False


def test_an_unreadable_box_keeps_sweeping(tmp_path, monkeypatch):
    assert daemon._agent_session_bound(tmp_path) is True  # no agents dir at all: cannot tell

    def refuse(path):
        raise PermissionError(13, "denied")

    (tmp_path / "agents").mkdir()
    monkeypatch.setattr(daemon.os, "scandir", refuse)
    assert daemon._agent_session_bound(tmp_path) is True


# --- the thread --------------------------------------------------------------------------------------

def test_a_bound_box_sweeps_every_cycle_on_jittered_waits(box):
    project, events = box
    _bind(project)
    shutdown = _Shutdown(stop_after=14)
    _run(project, shutdown)

    settle, *waits = shutdown.waits
    assert 30.0 < settle <= 30.0 + 120.0, "the first wait is the settle delay plus an offset of at most one interval"
    assert len(waits) == 13
    assert all(95.0 <= w <= 144.0 for w in waits), waits
    assert max(waits) - min(waits) > 10.0, "the waits barely vary: the cycle is not jittered"
    assert events.count("sweep") == 13 and events.count("flush") == 13


def test_the_pull_counter_starts_at_a_random_phase_and_then_pulls_every_fifth_cycle(box):
    project, events = box
    _bind(project)
    _run(project, _Shutdown(stop_after=24))

    pulls = [n for n, pulled in _cycles(events) if pulled]
    assert 1 <= pulls[0] <= 5, "the first pull falls on one of the first five cycles"
    assert [b - a for a, b in zip(pulls, pulls[1:])] == [5] * (len(pulls) - 1)
    assert len(pulls) >= 4


def test_a_pull_that_ran_out_of_time_goes_on_after_the_next_sweep(box):
    """A new box's first pull runs for hours. It gives the thread back at its time limit, the
    push sweep gets its turn, and the pull goes on in the next cycle, not five cycles later."""
    project, events = box
    _bind(project)
    limits = []

    def pull(be, **kw):
        events.append("pull")
        limits.append(kw["budget_s"])
        return {"stopped_early": len(limits) <= 2}

    sys.modules["owncloud_sync"].pull_sweep = pull
    _run(project, _Shutdown(stop_after=24))

    pulls = [n for n, pulled in _cycles(events) if pulled]
    assert [b - a for a, b in zip(pulls, pulls[1:])][:3] == [1, 1, 5]
    assert set(limits) == {daemon._OWNCLOUD_PULL_BUDGET_S}


def test_daemons_do_not_share_the_phase_of_their_first_pull(box, monkeypatch):
    project, events = box
    _bind(project)
    first_pull_cycles = set()
    for seed in range(12):
        events.clear()
        monkeypatch.setattr(daemon, "random", types.SimpleNamespace(Random=lambda s=seed: random.Random(s)))
        _run(project, _Shutdown(stop_after=8))
        first_pull_cycles.add(next(n for n, pulled in _cycles(events) if pulled))
    assert len(first_pull_cycles) >= 3, f"twelve daemons pulled first on cycles {sorted(first_pull_cycles)}"


@pytest.mark.parametrize("interval, ceiling", [(30, 60.0), (120, 150.0), (86400, 330.0)])
def test_the_start_offset_is_capped_by_the_interval_and_by_300_seconds(box, monkeypatch, interval, ceiling):
    project, _ = box
    _bind(project)
    monkeypatch.setenv("OWNCLOUD_SYNC_INTERVAL", str(interval))
    shutdown = _Shutdown(stop_after=2)
    _run(project, shutdown)
    assert 30.0 < shutdown.waits[0] <= ceiling


def test_no_pull_runs_when_the_pull_half_is_off(box, monkeypatch):
    project, events = box
    _bind(project)
    monkeypatch.setenv("OWNCLOUD_PULL_EVERY_N", "0")
    _run(project, _Shutdown(stop_after=8))
    assert events.count("sweep") == 7 and events.count("pull") == 0


def test_a_box_with_no_agent_session_parks_and_runs_nothing(box, capsys):
    project, events = box
    shutdown = _Shutdown(stop_after=7)
    _run(project, shutdown)

    assert events == [], "a parked box ran a sweep, a pull or a counter flush"
    assert shutdown.waits[1:] == [POLL] * 6
    assert capsys.readouterr().err.count("[owncloud-sync] parked") == 1


def _listing_passes(project, shutdown):
    """Whether each sweep was told to take "unchanged" from the folder listing."""
    told = []
    sys.modules["owncloud_sync"].sweep = lambda be, **kw: told.append(kw["listing"]) or {}
    _run(project, shutdown)
    return told


def test_the_first_sweep_and_every_fifth_after_it_ask_every_file(box):
    project, _ = box
    _bind(project)
    told = _listing_passes(project, _Shutdown(stop_after=13))
    assert told == [n % daemon._OWNCLOUD_EXACT_EVERY_N != 0 for n in range(12)]
    assert [n for n, listing in enumerate(told) if not listing] == [0, 5, 10]


@pytest.mark.parametrize("value, asked", [("1", [0, 1, 2, 3, 4, 5]), ("0", [0, 1, 2, 3, 4, 5]), ("-3", [0, 1, 2, 3, 4, 5]),
                                          ("3", [0, 3]), ("many", [0, 5])])
def test_the_setting_says_how_often_a_sweep_asks_every_file(box, monkeypatch, value, asked):
    project, _ = box
    _bind(project)
    monkeypatch.setenv("OWNCLOUD_EXACT_EVERY_N", value)
    told = _listing_passes(project, _Shutdown(stop_after=7))
    assert [n for n, listing in enumerate(told) if not listing] == asked and len(told) == 6


def test_a_sweep_that_failed_is_not_counted_as_one_that_asked_every_file(box):
    project, _ = box
    _bind(project)
    told = []

    def sweep(be, **kw):
        told.append(kw["listing"])
        if len(told) < 3:
            raise OSError("no store")
        return {}

    sys.modules["owncloud_sync"].sweep = sweep
    _run(project, _Shutdown(stop_after=7))
    assert told == [False, False, False, True, True, True]


def test_the_first_sweep_after_a_park_asks_every_file(box):
    project, _ = box
    _bind(project)
    session = project / "agents" / "alpha" / "sessions" / "sid-1"
    moves = {4: session.rmdir, 6: session.mkdir}  # the box loses its session after three sweeps and has one again two polls later
    told = _listing_passes(project, _Shutdown(stop_after=9, on_wait=lambda n: moves.get(n, lambda: None)()))
    assert told == [False, True, True, False, True, True], told


def test_a_session_appearing_resumes_the_sweep_and_pulls_first(box, capsys):
    project, events = box
    shutdown = _Shutdown(stop_after=8, on_wait=lambda n: _bind(project) if n == 4 else None)
    _run(project, shutdown)

    assert shutdown.waits[1:4] == [POLL] * 3
    assert all(w >= 95.0 for w in shutdown.waits[4:]), "after the resume the waits are the jittered interval"
    assert events[:5] == ["sweep", "flush", "pull", "sweep", "flush"], events
    err = capsys.readouterr().err
    assert err.count("[owncloud-sync] parked") == 1 and err.count("[owncloud-sync] resumed") == 1


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no"])
def test_the_kill_switch_keeps_an_agentless_box_sweeping(box, monkeypatch, value):
    project, events = box
    monkeypatch.setenv("OWNCLOUD_PARK_WITHOUT_AGENT", value)
    _run(project, _Shutdown(stop_after=5))
    assert events.count("sweep") == 4


@pytest.mark.parametrize("value", ["", "on", "1", "yes"])
def test_any_other_value_leaves_the_park_on(box, monkeypatch, value):
    project, events = box
    monkeypatch.setenv("OWNCLOUD_PARK_WITHOUT_AGENT", value)
    _run(project, _Shutdown(stop_after=5))
    assert events == []
