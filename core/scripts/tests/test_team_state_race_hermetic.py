"""Regression tests for : test_team_state_race.py must not touch a live store.

That file is main()-style, so pytest collects nothing from it and the conftest
pin never loads for it; it only runs as `python3 test_team_state_race.py`
(run-invisible-suites.sh, the scoped suite's delegation, or by hand). It used to
back up the live world/team-state.yaml, overwrite it with an empty seed, race
eight writers whose row files landed in the live world's team-state/agents/, and
delete those rows in a finally block. These tests pin the properties that keep it
off any live store:

1. The environment its racers get cannot inherit the shared-store backend, nor
   the world or meta the run was launched with.
2. A run launched against a world leaves that world untouched, and a run
   launched against a meta leaves that meta untouched.
3. A racer writes its row to the world it is given and its history telemetry to
   the meta it is given. This is the positive control for 2: a racer that wrote
   its row and telemetry nowhere would leave every world and meta untouched too.

Property 2 must compare more than content. The old code restored the original
bytes of the core file in its `finally` and unlinked the row files, so a
content-only comparison passes on it. What it left behind was changed mtimes, so
the fingerprint below holds every path, every file's sha256 and mtime, and every
directory's mtime.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

RACE_TEST = Path(__file__).resolve().parent / "test_team_state_race.py"

SENTINEL_CORE = "last_updated: '2026-01-01T00:00:00'\nagent_status: {}\n"
SENTINEL_ROW = "last_active: '2026-01-01T00:00:00'\n"


def _load_race_module():
    spec = importlib.util.spec_from_file_location("team_state_race_under_test", RACE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fingerprint(root: Path):
    """Every path under root, each file's sha256 and mtime, each directory's mtime."""
    files, dirs = {}, {".": root.stat().st_mtime_ns}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_dir():
            dirs[rel] = p.stat().st_mtime_ns
        else:
            files[rel] = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
    return files, dirs


def test_racer_env_cannot_inherit_the_shared_store_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path / "somewhere-else"))
    env = _load_race_module().racer_env(tmp_path / "world", tmp_path / "meta", "test-race-3")
    assert env["STORAGE_BACKEND"] == "local"
    assert env["MIND_WORLD"] == str(tmp_path / "world")
    assert env["MIND_AGENT"] == "test-race-3"
    assert "MIND_ALLOW_TMP_OWNCLOUD_PUT" not in env


def test_racer_env_cannot_inherit_the_live_meta(monkeypatch, tmp_path):
    monkeypatch.setenv("MIND_META", str(tmp_path / "live-meta"))
    env = _load_race_module().racer_env(tmp_path / "world", tmp_path / "meta", "test-race-3")
    assert env["MIND_META"] == str(tmp_path / "meta")


def _launch_race(tmp_path):
    """Run the race test as a user would, launched against a decoy world and a decoy meta.

    Returns the finished process, the two launch dirs, and their fingerprints from
    before the run.
    """
    launch_world = tmp_path / "launch-world"
    (launch_world / "team-state" / "agents").mkdir(parents=True)
    (launch_world / "team-state.yaml").write_text(SENTINEL_CORE, encoding="utf-8")
    # A row a racer would write, already there: the leftover an earlier run strands.
    # The old code snapshotted it before overwriting it, which is what put telemetry
    # in the meta, and then deleted it in its finally block.
    (launch_world / "team-state" / "agents" / "test-race-0.yaml").write_text(
        SENTINEL_ROW, encoding="utf-8"
    )
    launch_meta = tmp_path / "launch-meta"
    launch_meta.mkdir()
    (launch_meta / "history-save-telemetry.jsonl").write_text(
        '{"file": "sentinel", "ok": true}\n', encoding="utf-8"
    )
    before = (_fingerprint(launch_world), _fingerprint(launch_meta))
    env = os.environ.copy()
    env["MIND_WORLD"] = str(launch_world)
    env["MIND_META"] = str(launch_meta)
    env["STORAGE_BACKEND"] = "local"
    result = subprocess.run(
        [sys.executable, str(RACE_TEST)], capture_output=True, text=True, env=env, timeout=120
    )
    return result, launch_world, launch_meta, before


def test_a_run_leaves_the_world_it_was_launched_against_untouched(tmp_path):
    result, launch_world, _, before = _launch_race(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TEST PASS" in result.stdout
    assert _fingerprint(launch_world) == before[0]


def test_a_run_leaves_the_meta_it_was_launched_against_untouched(tmp_path):
    result, _, launch_meta, before = _launch_race(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _fingerprint(launch_meta) == before[1]


def test_a_racer_writes_its_row_and_telemetry_to_the_world_and_meta_it_is_given(
    monkeypatch, tmp_path
):
    # An ambient world and meta that are NOT the ones handed to the racer: were the
    # pin not to take, the row and telemetry would land there and the assertions
    # below would go red.
    ambient_world, ambient_meta = tmp_path / "ambient-world", tmp_path / "ambient-meta"
    ambient_world.mkdir()
    ambient_meta.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(ambient_world))
    monkeypatch.setenv("MIND_META", str(ambient_meta))
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    (world / "team-state.yaml").write_text(SENTINEL_CORE, encoding="utf-8")
    # The row must already exist: locked_modify_yaml snapshots the file as it stood
    # BEFORE the write, so a first write of a row saves no history and no telemetry.
    row = world / "team-state" / "agents" / "test-race-0.yaml"
    row.parent.mkdir(parents=True)
    row.write_text(SENTINEL_ROW, encoding="utf-8")
    racer = _load_race_module().run_in_flight(world, meta, "test-race-0")
    assert racer.returncode == 0, racer.stdout + racer.stderr
    assert yaml.safe_load(row.read_text(encoding="utf-8"))["in_flight"]["goal_id"] == "g-race-test-race-0"
    telemetry = meta / "history-save-telemetry.jsonl"
    assert telemetry.exists(), "the racer saved its row but no telemetry reached the meta it was given"
    records = [json.loads(line) for line in telemetry.read_text(encoding="utf-8").splitlines()]
    assert records and all(Path(r["file"]).resolve().is_relative_to(world.resolve()) for r in records)
    assert not any(ambient_world.iterdir())
    assert not any(ambient_meta.iterdir())
