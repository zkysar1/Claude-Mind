"""Daemon twin: POST /v1/team-state/update refuses a whole-row set that would delete
a stored field (the CLI twin and the predicate are pinned in
core/scripts/tests/test_team_state_whole_row_no_drop.py).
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


class _FakePaths:
    def __init__(self, world: Path):
        self.world = world
        self.agent_name = "alpha"


class _FakeCtx:
    def __init__(self, world: Path, query: dict):
        self.paths = _FakePaths(world)
        self.query = query
        self.body = b""
        self.headers = {"x-mind-agent": "alpha"}


def _seed(world: Path) -> Path:
    from _team_state import row_path
    p = row_path(world, "alpha")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump({
        "last_active": "2026-11-21T18:32:31",
        "beliefs": [{"id": "bel-1"}],
        "in_flight_bodies": {SID: {"goal_id": "g-1-01", "phase": "4"}},
    }, sort_keys=False), encoding="utf-8")
    return p


def test_daemon_refuses_an_empty_whole_row_with_409_and_writes_nothing(tmp_path):
    from mind_api.src.world import team_state_write
    world = tmp_path / "world"
    world.mkdir()
    shard = _seed(world)
    before = shard.read_bytes()
    resp = team_state_write.update(_FakeCtx(world, {
        "field": "agent_status.alpha", "value": "{}", "operation": "set"}))
    assert resp.status == 409
    body = json.loads(resp.body)
    assert body["error"] == "row_write_would_drop_fields"
    assert "in_flight_bodies" in body["detail"]
    assert shard.read_bytes() == before


def test_daemon_whole_row_superset_still_writes(tmp_path):
    from mind_api.src.world import team_state_write
    world = tmp_path / "world"
    world.mkdir()
    shard = _seed(world)
    row = yaml.safe_load(shard.read_text(encoding="utf-8"))
    row["current_focus"] = "asp-1: x"
    resp = team_state_write.update(_FakeCtx(world, {
        "field": "agent_status.alpha", "value": json.dumps(row), "operation": "set"}))
    assert resp.status == 200, resp.body
    after = yaml.safe_load(shard.read_text(encoding="utf-8"))
    assert after["current_focus"] == "asp-1: x"
    assert SID in after["in_flight_bodies"]
