"""Daemon: POST /v1/team-state/update refuses a Body-row write for an agent with no live row,
and POST /v1/team-state/clear-body-row never brings a retired agent back (g-115-15506).

THE DEFECT. A write under agent_status.<name>.in_flight_bodies CREATES the agent's row when it
has none (locked_modify_yaml materializes a missing file), so a Body bound to a name that is not
on the roster minted a roster member: a routable intended_agent, and a body row that
reducer_selection_policy.live_worker_count counts. Measured 2026-11-24 on a tmp world: the
composed roster went from ['alpha'] to ['alpha', 'ghost-agent'] and the stored row held exactly
in_flight_bodies, row_updated and row_updated_by. The script gate (the agent dir exists on the
Body's box) does not say whether the agent is on the roster, and a retired agent's dir stays.
The dedicated clear had the mirror hole: it stamps last_active, and on a tombstoned row that
stamp is a heartbeat newer than retired_at, so clearing one stale body row revived the agent.

THE RULE UNDER TEST (g-115-15506). A body-row write needs a stored row that is not a retirement tombstone,
read inside the write lock; the clear removes the entry but leaves a tombstoned row's
last_active alone. Registration (any other field, e.g. last_active) still creates a row.

The predicate, the exception and the CLI twin are pinned in
core/scripts/tests/test_team_state_body_row_write_refusal.py.

Run: STORAGE_BACKEND=local python -m pytest mind_api/tests/test_team_state_write_body_row_refusal.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))

SID = "a1b2c3d4" + "e" * 24
BODY = json.dumps({"goal_id": "g-1-01", "title": "a goal", "claimed_at": "2026-11-24T13:00:00",
                   "phase": None})
RETIRED_AT = "2026-10-02T15:30:08"


class _FakePaths:
    def __init__(self, world: Path):
        self.world = world
        self.agent_name = "alpha"


class _FakeCtx:
    def __init__(self, world: Path, query: dict, agent: str = "alpha"):
        self.paths = _FakePaths(world)
        self.query = query
        self.body = b""
        self.headers = {"x-mind-agent": agent}


def _world(tmp_path: Path, core_agents=("alpha",)) -> Path:
    world = tmp_path / "world"
    world.mkdir()
    status = {a: {"last_active": "2026-11-24T12:00:00"} for a in core_agents}
    (world / "team-state.yaml").write_text(
        yaml.safe_dump({"agent_status": status}), encoding="utf-8")
    return world


def _write_row(world: Path, agent: str, row: dict) -> Path:
    from _team_state import row_path
    p = row_path(world, agent)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(row, sort_keys=False), encoding="utf-8")
    return p


def _roster(world: Path) -> list:
    from _team_state import compose_agent_status, load_rows
    core = yaml.safe_load((world / "team-state.yaml").read_text(encoding="utf-8")) or {}
    return sorted(compose_agent_status(core.get("agent_status") or {}, load_rows(world)))


def _update(world: Path, field: str, value: str, operation: str = "set"):
    from mind_api.src.world import team_state_write
    resp = team_state_write.update(_FakeCtx(world, {
        "field": field, "value": value, "operation": operation}))
    body = resp.body.decode() if isinstance(resp.body, bytes) else str(resp.body)
    return resp.status, json.loads(body)


def _tombstone(last_active="2026-10-01T05:55:08") -> dict:
    return {"last_active": last_active, "retired": True, "retired_at": RETIRED_AT,
            "retired_by": "alpha"}


# --- the refusal ------------------------------------------------------------

def test_unknown_name_is_refused_and_no_row_is_created(tmp_path):
    from _team_state import row_path
    world = _world(tmp_path)
    before = _roster(world)
    status, body = _update(world, f"agent_status.ghost-agent.in_flight_bodies.{SID}", BODY)
    assert status == 409
    assert body["error"] == "body_row_write_refused"
    assert "agent_status.ghost-agent has no row" in body["detail"]
    assert not row_path(world, "ghost-agent").exists()
    assert _roster(world) == before == ["alpha"]


def test_the_null_write_shape_is_refused_too(tmp_path):
    """A set of ...in_flight_bodies.<sid>.goal_id to null was the pre- clear: setting
    null is not a no-op on an absent row (guard-2611)."""
    from _team_state import row_path
    world = _world(tmp_path)
    status, body = _update(world, f"agent_status.ghost-agent.in_flight_bodies.{SID}.goal_id", "null")
    assert (status, body["error"]) == (409, "body_row_write_refused")
    assert not row_path(world, "ghost-agent").exists()


def test_append_and_remove_are_refused_for_an_unknown_name(tmp_path):
    """Every operation under the body-row map is gated: before this change a remove of an
    absent key still materialized an empty shard ('{}') for the name."""
    from _team_state import row_path
    world = _world(tmp_path)
    for op in ("append", "remove"):
        status, body = _update(world, f"agent_status.ghost-agent.in_flight_bodies.{SID}", "x", op)
        assert (status, body["error"]) == (409, "body_row_write_refused"), op
    assert not row_path(world, "ghost-agent").exists()


def test_tombstoned_row_is_refused_and_left_byte_identical(tmp_path):
    world = _world(tmp_path)
    shard = _write_row(world, "retired-agent", _tombstone())
    before = shard.read_bytes()
    status, body = _update(world, f"agent_status.retired-agent.in_flight_bodies.{SID}", BODY)
    assert status == 409
    assert body["error"] == "body_row_write_refused"
    assert "retirement tombstone" in body["detail"]
    assert shard.read_bytes() == before


def test_whole_body_map_set_is_refused_for_an_unknown_name(tmp_path):
    from _team_state import row_path
    world = _world(tmp_path)
    status, body = _update(world, "agent_status.ghost-agent.in_flight_bodies",
                           json.dumps({SID: json.loads(BODY)}))
    assert (status, body["error"]) == (409, "body_row_write_refused")
    assert not row_path(world, "ghost-agent").exists()


# --- what must keep working (the controls) ----------------------------------

def test_live_shard_accepts_a_body_row(tmp_path):
    from _team_state import row_path
    world = _world(tmp_path)
    shard = _write_row(world, "live-agent", {"last_active": "2026-11-24T12:00:00"})
    status, _ = _update(world, f"agent_status.live-agent.in_flight_bodies.{SID}", BODY)
    assert status == 200
    stored = yaml.safe_load(row_path(world, "live-agent").read_text(encoding="utf-8"))
    assert stored["in_flight_bodies"][SID]["goal_id"] == "g-1-01"
    assert stored["last_active"] == "2026-11-24T12:00:00"  # the write never moves a heartbeat
    assert shard.exists()


def test_core_residual_only_agent_is_on_the_roster_and_accepts_a_body_row(tmp_path):
    """The composed roster is shard UNION core residual, so an agent whose only row is still in
    the core file is on it. The write seeds its shard from that residual (lazy migration)."""
    from _team_state import row_path
    world = _world(tmp_path, core_agents=("alpha", "core-only-agent"))
    assert not row_path(world, "core-only-agent").exists()
    status, _ = _update(world, f"agent_status.core-only-agent.in_flight_bodies.{SID}", BODY)
    assert status == 200
    stored = yaml.safe_load(row_path(world, "core-only-agent").read_text(encoding="utf-8"))
    assert SID in stored["in_flight_bodies"]
    assert stored["last_active"] == "2026-11-24T12:00:00"  # seeded from the residual


def test_revived_agent_accepts_a_body_row(tmp_path):
    """A heartbeat newer than retired_at lifts the tombstone (_is_retired), so the agent is
    back on the roster and its Bodies may be recorded."""
    world = _world(tmp_path)
    _write_row(world, "back-agent", _tombstone(last_active="2026-11-01T00:00:00"))
    status, _ = _update(world, f"agent_status.back-agent.in_flight_bodies.{SID}", BODY)
    assert status == 200


def test_registration_by_heartbeat_still_creates_a_row(tmp_path):
    """The gate is scoped to the body-row map. A new agent's first stamp is how it joins the
    roster, so a refusal there would break agent creation."""
    from _team_state import row_path
    world = _world(tmp_path)
    status, _ = _update(world, "agent_status.new-agent.last_active",
                        json.dumps("2026-11-24T13:00:00"))
    assert status == 200
    assert row_path(world, "new-agent").exists()
    assert "new-agent" in _roster(world)


def test_a_sibling_key_that_merely_starts_with_the_map_name_is_not_gated(tmp_path):
    """in_flight_bodies_archive is not the body-row map: the prefix match ends at the dot."""
    from _team_state import row_path
    world = _world(tmp_path)
    status, _ = _update(world, "agent_status.new-agent.in_flight_bodies_archive", json.dumps({"n": 1}))
    assert status == 200
    assert row_path(world, "new-agent").exists()


# --- the clear must not revive ----------------------------------------------

def _clear(world: Path, agent: str, sid: str):
    from mind_api.src.world import team_state_write
    resp = team_state_write.clear_body_row(_FakeCtx(world, {"agent": agent, "sid": sid}))
    body = resp.body.decode() if isinstance(resp.body, bytes) else str(resp.body)
    return resp.status, json.loads(body)


def test_clearing_a_body_row_of_a_tombstoned_agent_keeps_it_retired(tmp_path):
    """Measured before the fix: the stale-row clear returned removed:true, last_active moved to
    now, and the retired agent re-entered the composed roster."""
    from _team_state import _is_retired
    world = _world(tmp_path)
    row = _tombstone()
    row["in_flight_bodies"] = {SID: {"claimed_at": "2026-10-15T08:58:42", "goal_id": None,
                                     "phase": None, "title": ""}}
    shard = _write_row(world, "retired-agent", row)
    assert "retired-agent" not in _roster(world)
    status, body = _clear(world, "retired-agent", SID)
    assert status == 200 and body["removed"] is True
    stored = yaml.safe_load(shard.read_text(encoding="utf-8"))
    assert "in_flight_bodies" not in stored          # the entry is still removed
    assert stored["last_active"] == "2026-10-01T05:55:08"   # and the heartbeat is untouched
    assert _is_retired(stored) is True
    assert "retired-agent" not in _roster(world)


def test_clearing_a_body_row_of_a_live_agent_still_stamps_last_active(tmp_path):
    """The durability stamp stays for a live row (merge_team_state_shard is LWW on it)."""
    world = _world(tmp_path)
    shard = _write_row(world, "live-agent", {
        "last_active": "2026-01-01T00:00:00",
        "in_flight_bodies": {SID: {"goal_id": "g-1-01"}}})
    status, body = _clear(world, "live-agent", SID)
    assert status == 200 and body["removed"] is True
    stored = yaml.safe_load(shard.read_text(encoding="utf-8"))
    assert stored["last_active"] != "2026-01-01T00:00:00"
