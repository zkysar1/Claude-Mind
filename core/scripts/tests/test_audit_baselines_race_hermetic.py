"""Regression tests for : test_audit_baselines_race.py must not touch a live store.

That file is main()-style, so pytest collects nothing from it and the conftest
pin never loads for it; it only runs as `python3 test_audit_baselines_race.py`
(run-invisible-suites.sh, the scoped suite's delegation, or by hand). It used to
copy the live meta/audit-baselines.yaml to a backup beside it, overwrite the live
file with {}, race eight ratchets and restore the copy in a finally block. A run
killed in between stranded the backup and left the live file in the test's end
state. These tests pin the properties that keep it off any live store:

1. The environment its racers get cannot inherit the shared-store backend, nor
   the world or meta the run was launched with.
2. A run launched against a meta leaves that meta untouched.
3. A racer writes its baselines to the meta it is given. This is the positive
   control for 2: a racer that wrote its baselines nowhere would leave every
   meta untouched too.

Property 2 must compare more than content. The old code restored the original
bytes in its `finally`, so a content-only comparison passes on it. What it left
behind, measured against the old code, was a changed mtime and new directory
entries (.history, changelog.jsonl, history-save-telemetry.jsonl), so the
fingerprint below holds all three.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import yaml

RACE_TEST = Path(__file__).resolve().parent / "test_audit_baselines_race.py"

SENTINEL_BASELINES = (
    "sentinel_key:\n  baseline: 7\n  last_recorded: '2026-01-01T00:00:00'\n"
    "  last_verdict: stable\n  history: []\n"
)


def _load_race_module():
    spec = importlib.util.spec_from_file_location("audit_baselines_race_under_test", RACE_TEST)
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


def test_a_run_leaves_the_meta_it_was_launched_against_untouched(tmp_path):
    """Run the race test as a user would, launched against a decoy world and a decoy meta."""
    launch_world = tmp_path / "launch-world"
    launch_world.mkdir()
    launch_meta = tmp_path / "launch-meta"
    launch_meta.mkdir()
    (launch_meta / "audit-baselines.yaml").write_text(SENTINEL_BASELINES, encoding="utf-8")
    before = _fingerprint(launch_meta, "audit-baselines.yaml")
    env = os.environ.copy()
    env["MIND_WORLD"] = str(launch_world)
    env["MIND_META"] = str(launch_meta)
    env["STORAGE_BACKEND"] = "local"
    result = subprocess.run(
        [sys.executable, str(RACE_TEST)], capture_output=True, text=True, env=env, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TEST PASS" in result.stdout
    assert _fingerprint(launch_meta, "audit-baselines.yaml") == before


def test_a_racer_writes_its_baselines_to_the_meta_it_is_given(monkeypatch, tmp_path):
    # An ambient meta that is NOT the one handed to the racer: were the pin not to
    # take, the baselines would land there and the assertions below would go red.
    ambient = tmp_path / "ambient-meta"
    ambient.mkdir()
    monkeypatch.setenv("MIND_META", str(ambient))
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    (meta / "audit-baselines.yaml").write_text("{}\n", encoding="utf-8")
    racer = _load_race_module().run_ratchet(world, meta, ("routing", "routing-0"))
    assert racer.returncode == 0, racer.stdout + racer.stderr
    written = yaml.safe_load((meta / "audit-baselines.yaml").read_text(encoding="utf-8"))
    assert "learning_routing_drift" in written
    assert not (ambient / "audit-baselines.yaml").exists()
