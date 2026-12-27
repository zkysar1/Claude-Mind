#!/usr/bin/env python3
"""The loop digest's Phase 4 and Phase 6 checkpoint stamps go through
loop-state-save.sh update, the checkpoint's single writer, instead of asking the
model to hand-write iteration-checkpoint.json. Since item 398 the digest reaches it
through phase-close.sh --checkpoint, which also writes the phase-end diary marker.

A hand Write replaces the whole file (losing goal_id, started_at and
phase_progress unless the model re-types them), skips typed-key validation and
the atomic write, and ignores the --if-goal guard that stops a refresh landing on
another goal's checkpoint (g-357-84). The graceful-stop handler resumes from
phase_completed, so these two stamps decide what it re-runs after a stop.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
DIGEST = REPO / "core" / "config" / "aspirations-loop-digest.md"
WRAPPER = REPO / "core" / "scripts" / "phase-close.sh"


def _calls():
    text = DIGEST.read_text(encoding="utf-8")
    calls = re.findall(
        r"Bash: (phase-close\.sh --phase (phase-[\w-]+) --goal \{goal\.id\} --checkpoint (\w+))", text)
    return {stamp: (cmd, phase) for cmd, phase, stamp in calls}


def test_execute_and_spark_stamps_use_the_writer():
    calls = _calls()
    assert {k: v[1] for k, v in calls.items()} == {
        "execute": "phase-4-execute", "spark": "phase-6-spark"}, calls
    text = DIGEST.read_text(encoding="utf-8")
    assert "Write iteration-checkpoint.json" not in text
    # The infrastructure-failure path still ends Phase 4, without a stamp.
    assert "Bash: phase-close.sh --phase phase-4-execute --goal {goal.id}; LOOP_CONTINUE." in text


@pytest.mark.parametrize("stamp", ["execute", "spark"])
def test_stamp_merges_into_the_checkpoint_and_respects_if_goal(tmp_path, stamp):
    ckpt = tmp_path / "iteration-checkpoint.json"
    agent = tmp_path / "agent-t"
    (agent / "session").mkdir(parents=True)
    for d in ("world", "meta"):
        (tmp_path / d).mkdir()
    (agent / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (tmp_path / "world", tmp_path / "meta"), encoding="utf-8")
    diary = agent / "session" / "execution-diary.jsonl"
    base = {"goal_id": "g-001-01", "started_at": "2026-12-19T00:00:00",
            "phase_completed": "selected", "phase_progress": {"q1_passed": True}}
    ckpt.write_text(json.dumps(base), encoding="utf-8")
    env = {"MIND_CHECKPOINT_PATH": str(ckpt), "PATH": "/usr/bin:/bin",
           "MIND_AGENT": "t", "MIND_AGENT": "t", "STORAGE_BACKEND": "local",
           "MIND_AGENT_DIR": str(agent), "MIND_WORLD": str(tmp_path / "world"),
           "MIND_META": str(tmp_path / "meta"), "HOME": str(tmp_path),
           # The diary writer reaches the daemon launcher, which refuses a test
           # child it can tell is one (and logs the refusal into the repo if not).
           "PYTEST_CURRENT_TEST": os.environ.get("PYTEST_CURRENT_TEST", "x")}
    cmd_text, phase = _calls()[stamp]

    def run(goal):
        cmd = cmd_text.replace("phase-close.sh", "bash %s" % WRAPPER.as_posix())
        cmd = cmd.replace("{goal.id}", goal)
        return subprocess.run([BASH, "-c", cmd], cwd=REPO, env=env,
                              capture_output=True, text=True, timeout=60)

    r = run("g-001-01")
    assert r.returncode == 0, r.stdout + r.stderr
    got = json.loads(ckpt.read_text(encoding="utf-8"))
    assert got["phase_completed"] == stamp
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", got["last_updated"])
    assert {k: got[k] for k in ("goal_id", "started_at", "phase_progress")} == {
        k: base[k] for k in ("goal_id", "started_at", "phase_progress")}
    rows = [json.loads(l) for l in diary.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert [(x["entry_type"], x["phase"], x.get("goal_id")) for x in rows] == [
        ("phase_end", phase, "g-001-01")]
    assert json.loads(r.stdout)["checkpoint"] == "ok" and json.loads(r.stdout)["marker"] == "ok"

    ckpt.write_text(json.dumps(base), encoding="utf-8")
    r = run("g-999-99")
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads(ckpt.read_text(encoding="utf-8"))["phase_completed"] == "selected"
    # The writer exits 0 on a write it refused: the report must not call that "ok".
    res = json.loads(r.stdout)
    assert res["checkpoint"] == "not-written", res
    assert "update REFUSED" in str(res["notes"]) and "init --goal-id" in str(res["notes"]), res

    ckpt.unlink()
    r = run("g-001-01")
    res = json.loads(r.stdout)
    assert r.returncode == 0 and not ckpt.exists()
    assert res["checkpoint"] == "not-written" and "MISSING iteration-checkpoint" in str(res["notes"]), res


def test_phase4_line_runs_whole_and_carries_the_close_digest(tmp_path):
    """The Phase 4 line as written (item 492's --close-digest included) runs end to
    end: Phase 4.7 reads the iteration-close digest path from its output."""
    line = next(l for l in DIGEST.read_text(encoding="utf-8").splitlines()
                if "--checkpoint execute" in l)
    cmd = line.split("Bash: ", 1)[1].strip()
    assert cmd.endswith(" --close-digest"), cmd
    ckpt = tmp_path / "iteration-checkpoint.json"
    agent = tmp_path / "agent-t"
    (agent / "session").mkdir(parents=True)
    for d in ("world", "meta"):
        (tmp_path / d).mkdir()
    (agent / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (tmp_path / "world", tmp_path / "meta"), encoding="utf-8")
    ckpt.write_text(json.dumps({"goal_id": "g-001-01", "phase_completed": "selected"}), encoding="utf-8")
    env = {"MIND_CHECKPOINT_PATH": str(ckpt), "PATH": "/usr/bin:/bin",
           "MIND_AGENT": "t", "MIND_AGENT": "t", "STORAGE_BACKEND": "local",
           "MIND_AGENT_DIR": str(agent), "MIND_WORLD": str(tmp_path / "world"),
           "MIND_META": str(tmp_path / "meta"), "HOME": str(tmp_path),
           "PYTEST_CURRENT_TEST": os.environ.get("PYTEST_CURRENT_TEST", "x")}
    cmd = cmd.replace("phase-close.sh", "bash %s" % WRAPPER.as_posix()).replace("{goal.id}", "g-001-01")
    r = subprocess.run([BASH, "-c", cmd], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    res = json.loads(r.stdout)
    assert res["checkpoint"] == "ok" and res["marker"] == "ok", res
    # A fresh tracker holds no Read of the digest, so the loader prints its path.
    assert res["close_digest"].endswith("iteration-close-digest.md"), res
