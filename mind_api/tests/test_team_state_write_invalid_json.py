""": POST /v1/team-state/update refuses an object/array-shaped value that
fails to parse (invalid_json, nothing stored); plain strings and JSON-quoted strings
still store as strings."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts"))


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


def _update(world, value):
    from mind_api.src.world import team_state_write
    return team_state_write.update(_FakeCtx(world, {
        "field": "strategic_focus.rationale", "value": value, "operation": "set"}))


def _world(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    return world


def _files(world):
    return sorted(str(p.relative_to(world)) for p in world.rglob("*") if p.is_file())


@pytest.mark.parametrize("bad", ['{"a": 1, "b": "x\ty"', '[1, 2', '{not json}'])
def test_object_shaped_invalid_json_is_refused_and_stores_nothing(tmp_path, bad):
    world = _world(tmp_path)
    resp = _update(world, bad)
    assert resp.status == 400
    assert json.loads(resp.body)["error"] == "invalid_json"
    assert _files(world) == []


def test_plain_string_still_stores_as_string(tmp_path):
    world = _world(tmp_path)
    resp = _update(world, "plain words")
    assert resp.status == 200, resp.body
    assert any(p.endswith(".yaml") for p in _files(world))


def test_json_quoted_brace_string_still_stores_as_string(tmp_path):
    world = _world(tmp_path)
    resp = _update(world, json.dumps("{x"))
    assert resp.status == 200, resp.body
