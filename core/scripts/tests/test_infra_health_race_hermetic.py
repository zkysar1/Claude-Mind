"""Regression tests for : test_infra_health_race.py must not touch a live store.

That file is main()-style, so pytest collects nothing from it and the conftest
pin never loads for it; it only runs as `python3 test_infra_health_race.py`
(run-invisible-suites.sh, the scoped suite's delegation, or by hand). It used to
back up the live world/infra-health.yaml, overwrite it with a seed, race eight
writers and restore it. These tests pin the properties that keep it off any
live store:

1. The environment its racers get cannot inherit the shared-store backend, nor
   the world or meta the run was launched with.
2. A run launched against a world leaves that world untouched.
3. A run launched against a meta leaves that meta untouched, and a racer's
   history telemetry lands in the meta it is given. The second half is the
   positive control for the first: a racer that wrote its telemetry nowhere
   would leave every meta untouched too.

Properties 2 and 3 must compare more than content. The old code restored the
original bytes in its `finally`, so a content-only comparison passes on it.
What it left behind was a changed mtime and new directory entries (.history,
changelog.jsonl) -- measured against the old code -- so the fingerprint below
holds all three.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

RACE_TEST = Path(__file__).resolve().parent / "test_infra_health_race.py"


def _load_race_module():
    spec = importlib.util.spec_from_file_location("infra_health_race_under_test", RACE_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fingerprint(directory: Path, name: str):
    target = directory / name
    return (
        sorted(p.name for p in directory.iterdir()),
        hashlib.sha256(target.read_bytes()).hexdigest(),
        target.stat().st_mtime_ns,
    )


def test_racer_env_cannot_inherit_the_shared_store_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path / "somewhere-else"))
    env = _load_race_module().racer_env(tmp_path / "world", tmp_path / "meta")
    assert env["STORAGE_BACKEND"] == "local"
    assert env["MIND_WORLD"] == str(tmp_path / "world")
    assert "MIND_ALLOW_TMP_OWNCLOUD_PUT" not in env


def test_racer_env_cannot_inherit_the_live_meta(monkeypatch, tmp_path):
    monkeypatch.setenv("MIND_META", str(tmp_path / "live-meta"))
    env = _load_race_module().racer_env(tmp_path / "world", tmp_path / "meta")
    assert env["MIND_META"] == str(tmp_path / "meta")


def _launch_race(tmp_path):
    """Run the race test as a user would, launched against a decoy world and a decoy meta.

    Returns the finished process, the two launch dirs, and their fingerprints from
    before the run.
    """
    launch_world = tmp_path / "launch-world"
    launch_world.mkdir()
    (launch_world / "infra-health.yaml").write_text(
        "components:\n  sentinel-component:\n    last_success: '2026-01-01T00:00:00'\n",
        encoding="utf-8",
    )
    launch_meta = tmp_path / "launch-meta"
    launch_meta.mkdir()
    (launch_meta / "history-save-telemetry.jsonl").write_text(
        '{"file": "sentinel", "ok": true}\n', encoding="utf-8"
    )
    before = (
        _fingerprint(launch_world, "infra-health.yaml"),
        _fingerprint(launch_meta, "history-save-telemetry.jsonl"),
    )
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
    assert _fingerprint(launch_world, "infra-health.yaml") == before[0]


def test_a_run_leaves_the_meta_it_was_launched_against_untouched(tmp_path):
    result, _, launch_meta, before = _launch_race(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _fingerprint(launch_meta, "history-save-telemetry.jsonl") == before[1]


def test_a_racer_writes_its_history_telemetry_to_the_meta_it_is_given(monkeypatch, tmp_path):
    # An ambient meta that is NOT the one handed to the racer: were the pin not to
    # take, the telemetry would land there and the assertions below would go red.
    ambient = tmp_path / "ambient-meta"
    ambient.mkdir()
    monkeypatch.setenv("MIND_META", str(ambient))
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    (world / "infra-health.yaml").write_text(
        "components:\n  test-race-0:\n    last_success: null\n    last_failure: null\n"
        "    last_failure_reason: null\n    consecutive_failures: 0\n"
        "    session_last_checked: null\n",
        encoding="utf-8",
    )
    racer = _load_race_module().run_record(world, meta, "test-race-0")
    assert racer.returncode == 0, racer.stdout + racer.stderr
    telemetry = meta / "history-save-telemetry.jsonl"
    assert telemetry.exists(), "the racer saved history but no telemetry reached the meta it was given"
    records = [json.loads(line) for line in telemetry.read_text(encoding="utf-8").splitlines()]
    assert records and all(Path(r["file"]).resolve().is_relative_to(world.resolve()) for r in records)
    assert not (ambient / "history-save-telemetry.jsonl").exists()
