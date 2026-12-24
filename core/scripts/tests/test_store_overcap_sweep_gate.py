"""test_store_overcap_sweep_gate.py -- the cadence gate on StoreOvercapProbe
(g-115-15114).

THE GAP. The probe filed a HIGH Investigate goal on any shared store that crossed
1.25x cap, but the store-hygiene sweep (recurring g-115-1651) lands every
~16.5-17.3h and the shared board store grows ~1000-2575 rows/day against its
5000-line bound, so it crosses 1.25x mid-cycle. Measured consequence: HIGH
g-378-18231 and HIGH g-378-18505 filed in three days, each a Body pass to
investigate a store the next sweep was already about to cut back.

THE FIX. A store over cap BETWEEN healthy sweeps is the normal state of a
line-bounded store, so filing there is a cry-wolf. The gate keys on the sweep
goal's OWN record (freshness + its demonstrated p50 gap), not on this probe's
state, and FAILS OPEN: an unreadable / never-landed sweep goal, or an
unreadable cadence basis, files. A `refused-no-recovery-layer` store is exempt
too -- no sweep cadence can fix a store the sweep is structurally unable to act
on. The ratchet still marks a suppressed store, so when the sweep later falls
behind the store files on the first poll past the basis -- the alarm is delayed,
never lost.

The two verification outcomes this goal names:
  (a) a healthy sweep at the measured cadence no longer trips the alarm;
  (b) a store at ~1.46x one day after a healthy sweep does NOT file, and a
      store past the sweep goal's own p50 DOES file.

Every test here pins a boundary the gate owns. The gate's inputs (the sweep goal
record and the streak-break gaps) are stubbed at their sources, so no test reads
the live world queue or a live agent's streak-breaks -- the same isolation
posture test_store_overcap_delivery.py takes.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from collections import namedtuple
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import jsonl_hygiene as jh  # noqa: E402


def _load_watchdog():
    # agent-watchdog.py is hyphenated -- load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_store_overcap_sweep_gate", CORE_SCRIPTS / "agent-watchdog.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()
Probe = WD.StoreOvercapProbe
SWEEP_GOAL_ID = Probe.SWEEP_GOAL_ID

SHARED = "/fixture/world/shared-store.jsonl"
SHARED_2 = "/fixture/world/second-shared-store.jsonl"
LOCAL = "/fixture/meta/machine-local-debt.jsonl"

_Proc = namedtuple("_Proc", "returncode stdout stderr")


class _Ctx:
    """Minimal stand-in for WatchdogContext."""

    def __init__(self, root: Path) -> None:
        self.agent_name = "testagent"
        self.project_root_path = root
        self.agent_dir = root


class _World:
    """The goal queue behind the probe, with the two boundaries this test needs:
    `open_goal_exists` (dedup) and `subprocess.run` (the filing). No test here
    reaches the live world queue."""

    OPEN = {"pending", "in-progress", "blocked"}

    def __init__(self) -> None:
        self.goals: list[dict] = []
        self.calls: list[dict] = []
        self.add_rc = 0
        self._n = 0

    def open_goal_records(self, origin_signal, world_dir, agent_dir):
        return [dict(g) for g in self.goals
                if g["origin_signal"] == origin_signal and g["status"] in self.OPEN]

    def open_goal_exists(self, origin_signal, world_dir, agent_dir):
        return bool(self.open_goal_records(origin_signal, world_dir, agent_dir))

    def run(self, argv, **kw):
        names = [Path(str(a)).name for a in argv]
        if "aspirations-add-goal.sh" not in names:
            raise AssertionError("unexpected subprocess in a gate test: %r" % (argv,))
        self.calls.append({"script": "aspirations-add-goal.sh", "argv": list(argv),
                           "input": kw.get("input"), "cwd": kw.get("cwd")})
        if self.add_rc != 0:
            return _Proc(self.add_rc, "", "Could not acquire lock")
        body = json.loads(kw["input"])
        self._n += 1
        gid = "g-filed-%03d" % self._n
        self.goals.append({"id": gid, "status": "pending", "claimed_by": None,
                           "origin_signal": body["origin_signal"], "_source": "world"})
        return _Proc(0, json.dumps({"id": gid}), "")

    def adds(self):
        return [c for c in self.calls if c["script"] == "aspirations-add-goal.sh"]


class _Chain:
    """Real detect_overcap -> real probe, over a fake queue, with the gate's two
    inputs stubbed at their sources. The gate runs for real; only its reads of the
    sweep goal and the streak-break gaps are pinned."""

    def __init__(self, monkeypatch, tmp_path, machine_local=None,
                 sweep_goal=None, gaps=None):
        self.tmp = tmp_path
        self.log = tmp_path / "store-hygiene-overcap-log.jsonl"
        self.reports: list[dict] = []
        self.machine_local = dict(machine_local or {})   # path -> True/False/None; default shared
        self.world = _World()
        monkeypatch.setattr(jh, "_overcap_log_path", lambda: self.log)
        monkeypatch.setattr(jh, "sweep",
                            lambda apply=False: {"swept": len(self.reports),
                                                 "reports": list(self.reports)})
        monkeypatch.setattr(jh, "_machine_local",
                            lambda path: (self.machine_local.get(path, False), None))
        import pointer_freshness as pf
        monkeypatch.setattr(pf, "open_goal_records", self.world.open_goal_records)
        monkeypatch.setattr(pf, "open_goal_exists", self.world.open_goal_exists)
        monkeypatch.setattr(WD, "subprocess", types.SimpleNamespace(run=self.world.run))
        monkeypatch.setattr(Probe, "REFUSE_WRITES_UNDER_PYTEST", False)
        # THE GATE'S TWO INPUTS, STUBBED AT THEIR SOURCES. A sweep goal of None
        # means "unreadable / never-landed" -> the gate fails open. `gaps` is the
        # p50 the gate would read from the fleet's streak-breaks; None means
        # "no readable p50" -> the gate falls back to the declared interval.
        monkeypatch.setattr(Probe, "_read_sweep_goal", lambda self, world_dir: sweep_goal)
        # staticmethod: the real _sweep_goal_p50 is one, and the call site is
        # self._sweep_goal_p50(id) -- a bare lambda here would receive self too.
        monkeypatch.setattr(Probe, "_sweep_goal_p50", staticmethod(lambda goal_id: gaps))
        self.ctx = _Ctx(tmp_path)
        self.probe = Probe(self.ctx)

    def poll(self, ratios, probe=None, **row):
        """One hourly poll with the sweep pinned to `ratios` ({path: x-cap}).
        The 60-minute pacing is defeated, not under test here."""
        self.reports = [_report(p, r, **row) for p, r in ratios.items()]
        p = probe or self.probe
        p.last_polled = None
        return p.check()

    def surface(self, ratios, **row):
        """Two consecutive polls: the second is the one that can surface."""
        first = self.poll(ratios, **row)
        assert first == [], "a first recorded run must never fire"
        return self.poll(ratios, **row)


def _report(path, ratio, action="would-cap"):
    kept = 100
    return {"path": path, "by": "lines", "kept": kept,
            "total": int(round(kept * ratio)), "mode": "cap",
            "action": action, "owner_goal": "g-fixture"}


def _body(call):
    return json.loads(call["input"])


def _sweep_goal(ago_hours=6.0, interval=16.0, status="pending", last=True):
    """A sweep-goal record as the gate reads it. `ago_hours` is how old its
    lastAchievedAt is; None lastAchievedAt means never-landed."""
    from datetime import datetime, timedelta
    return {
        "id": SWEEP_GOAL_ID,
        "status": status,
        "interval_hours": interval,
        "lastAchievedAt": (datetime.now() - timedelta(hours=ago_hours)).isoformat()
                          if last and ago_hours is not None else None,
    }


# -- 1. the gate's own decision table ------------------------------------------

def test_suppressed_when_the_sweep_goal_is_inside_its_basis(monkeypatch, tmp_path):
    """A store over cap one day after a healthy sweep (outcome (b), first half):
    the sweep goal is 6h old, well inside its 16h declared interval -> NO filing,
    and the event is an `info` suppression, never a `critical` page."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=6.0), gaps=None)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap_suppressed"]
    assert events[0].severity == "info"
    assert events[0].payload["suppressed"] is True
    assert events[0].payload["goal"] is None
    assert events[0].payload["unfiled"] == []
    assert c.world.adds() == []
    # The gate keyed on the declared interval (no readable p50).
    assert events[0].payload["sweep_gate"]["basis"] == 16.0


def test_suppressed_at_24h_with_a_readable_p50_inside_the_basis(monkeypatch, tmp_path):
    """Outcome (b), first half, literally: a store at 1.46x ONE DAY (24h) after a
    healthy sweep. The sweep goal landed 24h ago; its demonstrated p50 gap is
    92h (the measured all-time median), so the basis is max(16, 92) = 92 and
    24 < 92 suppresses -- the store is between its own cycles, the normal state
    of a line-bounded store. NO filing; an `info` suppression event."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=24.0), gaps=92.0)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap_suppressed"]
    assert events[0].severity == "info"
    assert events[0].payload["suppressed"] is True
    assert events[0].payload["goal"] is None
    assert c.world.adds() == []
    # The gate keyed on the demonstrated p50 (92h), not the declared interval.
    assert events[0].payload["sweep_gate"]["basis"] == 92.0


def test_files_when_the_sweep_goal_is_past_the_demonstrated_p50(monkeypatch, tmp_path):
    """Outcome (b), second half: the sweep goal is 90h old and its demonstrated
    p50 gap is 100h, so it is NOT overdue -> the basis is max(16, 100) = 100 and
    90 < 100 suppresses. Push the goal to 105h and it files."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=105.0), gaps=100.0)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].severity == "critical"
    assert events[0].payload["goal"]["filed"] is True
    assert len(c.world.adds()) == 1


def test_a_refused_store_is_exempt_and_files(monkeypatch, tmp_path):
    """A `refused-no-recovery-layer` store is exempt from the gate: no sweep
    cadence can fix a store the sweep is structurally unable to act on, so it
    files even with the sweep goal healthy inside its basis."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=6.0), gaps=None)
    events = c.surface({SHARED: 1.46}, action="refused-no-recovery-layer")

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"]["filed"] is True
    assert len(c.world.adds()) == 1


def test_a_blocked_sweep_goal_files(monkeypatch, tmp_path):
    """A `blocked` sweep goal is visibly stalled, not between cycles, so it files
    even while inside its basis."""
    c = _Chain(monkeypatch, tmp_path,
               sweep_goal=_sweep_goal(ago_hours=6.0, status="blocked"), gaps=None)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"]["filed"] is True


def test_an_unreadable_sweep_goal_fails_open(monkeypatch, tmp_path):
    """A never-landed / unreadable sweep goal (lastAchievedAt None) FAILS OPEN:
    the gate cannot confirm the sweep is healthy, so it files."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=None), gaps=None)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"]["filed"] is True


def test_an_unreadable_goal_record_fails_open(monkeypatch, tmp_path):
    """A sweep goal the gate cannot read at all (None) FAILS OPEN."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=None, gaps=None)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"]["filed"] is True


def test_a_missing_interval_and_p50_fails_open(monkeypatch, tmp_path):
    """No declared interval AND no readable p50 -> no basis at all -> FAILS OPEN."""
    c = _Chain(monkeypatch, tmp_path,
               sweep_goal=_sweep_goal(ago_hours=6.0, interval=None), gaps=None)
    events = c.surface({SHARED: 1.46})

    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"]["filed"] is True


def test_a_machine_local_store_stays_quiet(monkeypatch, tmp_path):
    """The gate only gates SHARED stores. A machine-local store is never filed and
    never suppressed -- it is quiet, as before the gate existed."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=6.0), gaps=None,
               machine_local={LOCAL: True})
    events = c.surface({LOCAL: 1.46})

    # The probe still emits its `store_overcap` event (the consumer owns that),
    # but it files nothing: machine-local stores were never gated on.
    assert [e.event for e in events] == ["store_overcap"]
    assert events[0].payload["goal"] is None
    assert c.world.adds() == []


def test_a_suppressed_store_is_not_carried_in_unfiled(monkeypatch, tmp_path):
    """A gate-suppressed store is NOT carried in `unfiled` (that is for FAILED
    filings only), so it cannot be double-counted as a retry."""
    c = _Chain(monkeypatch, tmp_path, sweep_goal=_sweep_goal(ago_hours=6.0), gaps=None)
    events = c.surface({SHARED: 1.46})

    assert events[0].payload["unfiled"] == []
    # The ratchet marked it, so a later poll past the basis re-surfaces it.
    c2 = _Chain(monkeypatch, tmp_path / "later", sweep_goal=_sweep_goal(ago_hours=105.0),
                gaps=100.0)
    later = c2.surface({SHARED: 1.46})
    assert [e.event for e in later] == ["store_overcap"]
    assert later[0].payload["goal"]["filed"] is True


def test_a_suppressed_store_files_once_the_sweep_falls_behind(monkeypatch, tmp_path):
    """The delay the gate promises, on ONE probe and ONE ratchet log: a store
    suppressed at 1.30x while the sweep goal was 6h old must file on the first
    poll after the sweep goal passes its basis, while the store is still over
    cap at about the same ratio. Before the fix the ratchet had already marked
    the store, the probe forgot it, and it filed only near 1.95x (the 1.5x
    regress factor), so the alarm was lost, not delayed (findings 2026-12-18)."""
    goal = {"rec": _sweep_goal(ago_hours=6.0)}
    c = _Chain(monkeypatch, tmp_path, sweep_goal=None, gaps=None)
    monkeypatch.setattr(Probe, "_read_sweep_goal", lambda self, world_dir: goal["rec"])
    events = c.surface({SHARED: 1.30})
    assert [e.event for e in events] == ["store_overcap_suppressed"]
    assert c.world.adds() == []

    # Still suppressed while the sweep goal stays inside its basis: no filing,
    # and no repeated info event every poll.
    assert c.poll({SHARED: 1.32}) == []
    assert c.world.adds() == []

    # The sweep goal is now 40h old, past its 16h basis; the store is at 1.40x.
    goal["rec"] = _sweep_goal(ago_hours=40.0)
    later = c.poll({SHARED: 1.40})
    assert [e.event for e in later] == ["store_overcap"]
    assert later[0].payload["goal"]["filed"] is True
    assert len(c.world.adds()) == 1


def test_a_held_store_survives_a_restart_and_is_dropped_under_cap(monkeypatch, tmp_path):
    """The held list is saved with the probe's state, so a restart does not lose
    it, and a store that falls back under cap is dropped from it."""
    goal = {"rec": _sweep_goal(ago_hours=6.0)}
    c = _Chain(monkeypatch, tmp_path, sweep_goal=None, gaps=None)
    monkeypatch.setattr(Probe, "_read_sweep_goal", lambda self, world_dir: goal["rec"])
    c.surface({SHARED: 1.30})
    state = c.probe.to_dict()
    assert state.get("held") == [SHARED]

    fresh = Probe(c.ctx)
    fresh.from_dict(state)
    assert fresh.held == [SHARED]
    goal["rec"] = _sweep_goal(ago_hours=40.0)
    later = c.poll({SHARED: 1.35}, probe=fresh)
    assert [e.event for e in later] == ["store_overcap"]
    assert fresh.held == []

    # A store held and then back under cap is forgotten.
    goal["rec"] = _sweep_goal(ago_hours=6.0)
    c2 = _Chain(monkeypatch, tmp_path / "under", sweep_goal=None, gaps=None)
    monkeypatch.setattr(Probe, "_read_sweep_goal", lambda self, world_dir: goal["rec"])
    c2.surface({SHARED_2: 1.30})
    assert c2.probe.held == [SHARED_2]
    c2.poll({})
    assert c2.probe.held == []


# -- 2. the gate's real reads, pinned against the real source shapes ------------

def test_read_sweep_goal_finds_the_goal_in_a_real_queue_shape(tmp_path):
    """`_read_sweep_goal` reads the world queue directly. Pinned against the real
    record shape: an aspirations.jsonl line whose `goals` list holds the sweep
    goal, plus a decoy line, plus a malformed line (the daemon-free posture)."""
    world = tmp_path / "world"
    world.mkdir()
    decoy = {"goals": [{"id": "g-other-1", "status": "pending"}]}
    real = {"goals": [{"id": SWEEP_GOAL_ID, "status": "pending",
                       "interval_hours": 16.0, "lastAchievedAt": "2026-12-17T18:47:10"}]}
    (world / "aspirations.jsonl").write_text(
        "\n".join([json.dumps(decoy), "not json", json.dumps(real), ""]) + "\n",
        encoding="utf-8")
    goal = Probe(_Ctx(tmp_path))._read_sweep_goal(world)
    assert goal is not None
    assert goal["id"] == SWEEP_GOAL_ID
    assert goal["interval_hours"] == 16.0
    # A missing file is a fail-open None, not a crash.
    assert Probe(_Ctx(tmp_path))._read_sweep_goal(tmp_path / "nope") is None


def test_sweep_goal_p50_reads_fleet_streak_breaks(tmp_path, monkeypatch):
    """`_sweep_goal_p50` reads every agent's session/streak-breaks.jsonl. Pinned
    against the real record shape (goal_id + actual_elapsed_hours), fleet-wide:
    two agents contribute, a third contributes a row for a DIFFERENT goal, and a
    malformed line is skipped. Below 3 samples -> None (fail-open to interval)."""
    import _paths
    root = tmp_path / "agents"
    monkeypatch.setattr(_paths, "agents_root", lambda: root)
    for name, gaps in (("alpha", [10.0, 20.0, 30.0]), ("bravo", [40.0]),
                       ("charlie", [99.0])):
        d = root / name / "session"
        d.mkdir(parents=True)
        rows = [{"goal_id": SWEEP_GOAL_ID, "actual_elapsed_hours": g} for g in gaps]
        rows.append({"goal_id": "g-other-1", "actual_elapsed_hours": 500.0})
        (d / "streak-breaks.jsonl").write_text(
            "\n".join([json.dumps(r) for r in rows] + ["not json"]) + "\n",
            encoding="utf-8")
    # 5 valid samples for the sweep goal (alpha 3 + bravo 1 + charlie 1); the
    # last-5 window is all of them, sorted [10,20,30,40,99] -> median 30.
    assert Probe._sweep_goal_p50(SWEEP_GOAL_ID) == 30.0
    # A goal with too few samples is None (the caller fails open to the interval).
    assert Probe._sweep_goal_p50("g-too-few") is None
