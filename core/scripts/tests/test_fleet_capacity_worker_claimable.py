"""Red-first tests for the worker_claimable count ().

What this count is FOR, from the owner ask and the 2026-12-12 supply research
(world/audit-reports/merge-supply-research-20261212/supply-worker-select.md):
the snapshot's `executable` column counts goals a worker Body's selector never
ranks (precondition-blocked, not-due recurring, reducer-only, routed away).
`worker_claimable` is the narrower per-agent count: what a worker on THIS box
could actually claim right now, from stored goal fields only.

The pins here are the FIELD LIST from the goal, one goal per exclusion, plus
the anti-inversion property (the count must be <= the broad executable count)
and the honesty rules (cadence_signal goals are NOT claimable-by-clock: the
SSOT says a signal, not the clock, decides them, so they read excluded).

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_fleet_capacity_snapshot.py -q
"""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "fleet_capacity_snapshot_under_test", SCRIPTS / "fleet-capacity-snapshot.py")
fcs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcs)


NOW = datetime(2026, 12, 12, 12, 0, 0)


def _goal(gid, **kw):
    g = {"id": gid, "status": "pending", "priority": "MEDIUM"}
    g.update(kw)
    return g


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Hermetic world + per-agent queues. Never touches the live stores.

    The roster is monkeypatched too: the predicate's off-roster routing rule
    (g-115-3482) reads the LIVE roster via get_active_agents, so without this
    a fixture goal routed to a name outside the real fleet would fall through
    as shared instead of routing away, and the hermetic corpus would not be
    hermetic at all.
    """
    monkeypatch.setattr(fcs, "WORLD_DIR", tmp_path / "world")
    monkeypatch.setattr(fcs, "agent_dir", lambda a: tmp_path / "agents" / a)
    monkeypatch.setattr(fcs, "get_active_agents", lambda: ("alpha", "bravo"))
    return tmp_path


def _world_queue(root):
    return root / "world" / "aspirations.jsonl"


def _agent_queue(root, agent):
    return root / "agents" / agent / "aspirations.jsonl"


def _write_queue(path, aspirations):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(a) + "\n" for a in aspirations),
                    encoding="utf-8")


def _wc(data, agent):
    return data["agents"][agent]["worker_claimable"]


# --------------------------------------------------------------------------
# The plain pass case.
# --------------------------------------------------------------------------

def test_plain_pending_goal_is_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-1", intended_agent="alpha")]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 1


# --------------------------------------------------------------------------
# One exclusion per goal's field list. Each goal alone must NOT be claimable;
# the control (g-0) IS, so a predicate that excluded everything cannot pass.
# --------------------------------------------------------------------------

def test_deferred_goal_is_not_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-1", defer_reason="human_blocked: waiting on operator")]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 1


def test_blocker_ref_goal_is_not_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"), _goal("g-1", blocker_ref="blk-1")]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 1


def test_unmet_blocked_by_is_not_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-1", blocked_by=["g-9"]),          # dep not in the store
                  _goal("g-2", blocked_by="g-9"),            # string shape, same read
                 ]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 1


def test_blocked_by_all_completed_is_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-9", status="completed"),
                  _goal("g-1", blocked_by=["g-9"])]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 2   # g-0 and g-1 (dep satisfied)


def test_reducer_only_goal_is_not_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"), _goal("g-1", executable_by_role="reducer")]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 1


def test_goal_routed_to_another_agent_is_not_worker_claimable(world):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"), _goal("g-1", intended_agent="bravo")]}])
    data = fcs.collect(["alpha", "bravo"])
    assert _wc(data, "alpha") == 1
    assert _wc(data, "bravo") == 2   # routed TO bravo counts for bravo


def test_not_due_recurring_goal_is_not_worker_claimable(world):
    closed = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-1", recurring=True, interval_hours=24,
                        lastAchievedAt=closed)]}])
    data = fcs.collect(["alpha"], now=NOW)
    assert _wc(data, "alpha") == 1


def test_due_recurring_goal_is_worker_claimable(world):
    closed = (NOW - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%S")
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-1", recurring=True, interval_hours=24,
                        lastAchievedAt=closed)]}])
    data = fcs.collect(["alpha"], now=NOW)
    assert _wc(data, "alpha") == 2


def test_cadence_signal_recurring_goal_reads_excluded(world):
    """not_due_yet's own contract: the SIGNAL decides a cadence goal, not the
    clock, and the snapshot measures stored fields only. Excluded, not guessed."""
    closed = (NOW - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%S")
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-0"),
                  _goal("g-1", recurring=True, interval_hours=24,
                        lastAchievedAt=closed,
                        cadence_signal={"type": "board_comment", "channel": "x"})]}])
    data = fcs.collect(["alpha"], now=NOW)
    assert _wc(data, "alpha") == 1


def test_agent_queue_goal_is_not_worker_claimable(world):
    """source='agent' rows sit behind the DDB runner claim every worker Body
    lacks (g-306-514); the snapshot counts the WORLD queue for this column."""
    _write_queue(_world_queue(world), [])
    _write_queue(_agent_queue(world, "alpha"), [{
        "id": "asp-p", "status": "active", "goals": [_goal("g-p1")]}])
    data = fcs.collect(["alpha"])
    assert _wc(data, "alpha") == 0


# --------------------------------------------------------------------------
# Anti-inversion: worker_claimable <= the broad executable count, always.
# --------------------------------------------------------------------------

def test_worker_claimable_never_exceeds_executable(world):
    goals = [_goal(f"g-ok{i}", intended_agent="alpha") for i in range(3)]
    goals += [_goal(f"g-dead{i}", defer_reason="x") for i in range(4)]
    goals += [_goal(f"g-red{i}", executable_by_role="reducer") for i in range(2)]
    goals += [_goal(f"g-route{i}", intended_agent="bravo") for i in range(5)]
    _write_queue(_world_queue(world), [{"id": "asp-1", "status": "active",
                                        "goals": goals}])
    data = fcs.collect(["alpha"])
    r = data["agents"]["alpha"]
    assert _wc(data, "alpha") == 3
    assert _wc(data, "alpha") <= r["routed_executable"] + r["private_executable"] \
        + data["shared_pool"]["executable"]


def test_shared_pool_worker_claimable_counts_each_goal_once(world):
    """A shared goal is offered to the whole roster, so every agent's own count
    includes it, but the shared pool's count is a count of GOALS: one goal any
    agent can claim counts once, never once per agent (2 goals x 3 agents read 6)."""
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-s1"), _goal("g-s2")]}])
    data = fcs.collect(["alpha", "bravo", "charlie"])
    for a in ("alpha", "bravo", "charlie"):
        assert _wc(data, a) == 2
    assert data["shared_pool"]["total"] == 2
    assert data["shared_pool"]["worker_claimable"] == 2
    assert data["shared_pool"]["worker_claimable"] <= data["shared_pool"]["executable"]


# --------------------------------------------------------------------------
# Release windows are RUN-TIME state, not stored fields (design constraint):
# the count must say so rather than silently pretend they do not exist.
# --------------------------------------------------------------------------

def test_release_windows_are_reported_not_measured(world, monkeypatch, capsys):
    _write_queue(_world_queue(world), [{
        "id": "asp-1", "status": "active",
        "goals": [_goal("g-1", intended_agent="alpha")]}])
    monkeypatch.setattr(fcs, "_discover_agents", lambda: ["alpha"])
    monkeypatch.setattr(fcs, "_read_team_state", lambda: {})
    assert fcs.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "release windows" in payload["worker_claimable_not_measured"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
