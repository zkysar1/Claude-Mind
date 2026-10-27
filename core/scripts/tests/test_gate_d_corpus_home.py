"""test_gate_d_corpus_home.py -- the Gate D corpus is deployment data and lives in the world dir ().

Background (2026-10-21, g-115-13016):
  The frozen Gate D corpus is 338 original records of the deployment that froze it. It sat in
  core/config/, so every release shipped it to every downstream repo (and its object-store
  mirror). Fix: the corpus lives at <world>/config/ and gate-d-inject.sh derives its default
  from WORLD_PATH; a deployment without the file stays dormant (arm B -> no_patterns), which
  is the designed default. These tests use SYNTHETIC corpora only: nothing here reads the real file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
WRAPPER = SCRIPTS / "gate-d-inject.sh"
CORPUS_NAME = "gate-d-corpus-zds-2026-06-10.jsonl"

sys.path.insert(0, str(SCRIPTS))
import _gate_d  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _arm_b_goal_id() -> str:
    for i in range(2000):
        gid = f"g-home-{i}"
        if _gate_d.assign_arm(gid)[0] == "B":
            return gid
    raise RuntimeError("no arm-B goal id in 2000 candidates")


def _write_corpus(path: Path, n: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [json.dumps({
        "world": "test", "kind": "rb", "id": f"rb-{i:03d}",
        "generalized": {
            "context": "database migration schema change rollout",
            "approach": ["backfill then atomic swap"],
            "lesson": "verify symmetry before applying a clamp",
        },
    }) for i in range(n)]
    path.write_text("\n".join(rows), encoding="utf-8")


def _run_wrapper(world: Path, *, corpus_override: Path | None = None) -> dict:
    env = dict(os.environ)
    env.pop("GATE_D_CORPUS_PATH", None)          # the default path is what is under test
    env["MIND_WORLD"] = str(world)              # _paths.sh derives WORLD_PATH from this
    if corpus_override is not None:
        env["GATE_D_CORPUS_PATH"] = str(corpus_override)
    out = subprocess.run(
        [BASH, WRAPPER.as_posix(), "--goal-id", _arm_b_goal_id(),
         "--goal-text", "database migration schema rollout", "--category", "framework"],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(REPO),
    )
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_corpus_is_not_shipped_in_the_framework_tier():
    shipped = sorted(p.name for p in (REPO / "core" / "config").glob("gate-d-corpus*"))
    assert shipped == [], f"deployment data is back in the shipped tier: {shipped}"


def test_default_corpus_resolves_from_the_world_dir(tmp_path):
    world = tmp_path / "world"
    _write_corpus(world / "config" / CORPUS_NAME, n=3)
    rec = _run_wrapper(world)
    assert rec["corpus_size"] == 3, rec
    assert rec["corpus_source"] == CORPUS_NAME, rec
    assert rec["status"] == "injected", rec


def test_deployment_without_the_file_stays_dormant(tmp_path):
    world = tmp_path / "world"
    (world / "config").mkdir(parents=True)
    rec = _run_wrapper(world)
    assert rec["status"] == "no_patterns", rec
    assert rec["corpus_size"] == 0, rec


def test_explicit_override_still_wins_over_the_world_default(tmp_path):
    world = tmp_path / "world"
    _write_corpus(world / "config" / CORPUS_NAME, n=3)
    other = tmp_path / "elsewhere" / "other.jsonl"
    _write_corpus(other, n=5)
    rec = _run_wrapper(world, corpus_override=other)
    assert rec["corpus_size"] == 5, rec
    assert rec["corpus_source"] == "other.jsonl", rec
