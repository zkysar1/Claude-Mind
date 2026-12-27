"""`loop-state-save.sh init --phase-end <name>` writes the phase's end marker.

LLM-reduction item 519: aspirations-select Phase 2.95's anchor call passes
`--phase-end phase-2-select`, so the loop digest no longer types
`execution-diary.sh phase-end phase-2-select --goal {goal.id}` as a separate
call after every selection that returns a goal.

The flag is a second side effect in the checkpoint's single writer, so these
tests pin its limits: it is opt-in (no flag, no marker: the claim chokepoint's
own init never passes it), a refused anchor writes no marker, and a marker that
fails to land never changes the anchor or the exit code.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
ROOT = CORE_SCRIPTS.parent.parent
SAVE = CORE_SCRIPTS / "loop-state-save.py"
SELECT = ROOT / ".claude" / "skills" / "aspirations-select" / "SKILL.md"
DIGEST = ROOT / "core" / "config" / "aspirations-loop-digest.md"
CLAIM = CORE_SCRIPTS / "aspirations-claim.sh"


def _sandbox(tmp_path):
    agent_dir = tmp_path / "alpha-test"
    (agent_dir / "session").mkdir(parents=True)
    for d in ("world-test", "meta-test"):
        (tmp_path / d).mkdir()
    env = dict(os.environ, MIND_AGENT="alpha-test", MIND_AGENT_DIR=str(agent_dir),
               MIND_WORLD=str(tmp_path / "world-test"), MIND_META=str(tmp_path / "meta-test"),
               MIND_CHECKPOINT_PATH=str(tmp_path / "iteration-checkpoint.json"))
    env.pop("MIND_SID", None)
    return agent_dir, env


def _init(tmp_path, *flags, env_extra=None, stdin=None, agent_dir=None, env=None):
    if env is None:
        agent_dir, env = _sandbox(tmp_path)
    env.update(env_extra or {})
    res = subprocess.run([sys.executable, str(SAVE), "init", *flags], capture_output=True,
                         text=True, env=env, timeout=60, input=stdin)
    cp = tmp_path / "iteration-checkpoint.json"
    data = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else None
    diary = agent_dir / "session" / "execution-diary.jsonl"
    rows = ([json.loads(x) for x in diary.read_text(encoding="utf-8").splitlines() if x.strip()]
            if diary.exists() else [])
    return res, data, rows


def test_the_flag_writes_one_end_after_the_anchor(tmp_path):
    res, data, rows = _init(tmp_path, "--goal-id", "g-115-12", "--source", "world",
                            "--phase-end", "phase-2-select")
    assert res.returncode == 0, res.stderr
    assert data["goal_id"] == "g-115-12"
    assert [(r["entry_type"], r["phase"], r["goal_id"]) for r in rows] == [
        ("phase_end", "phase-2-select", "g-115-12")]
    lines = res.stdout.splitlines()
    assert lines[0].startswith("iteration-checkpoint anchored: g-115-12")
    assert lines[-1] == "phase-end phase-2-select: written"


def test_a_refused_anchor_writes_no_marker(tmp_path):
    res, data, rows = _init(tmp_path, "--goal-id", "g-115-12", "--source", "elsewhere",
                            "--phase-end", "phase-2-select")
    assert res.returncode == 1
    assert data is None and rows == []
    assert "phase-end phase-2-select: not written (anchor refused)" in res.stdout


def test_no_flag_writes_no_marker_and_prints_no_line(tmp_path):
    res, data, rows = _init(tmp_path, "--goal-id", "g-115-12")
    assert res.returncode == 0, res.stderr
    assert data["goal_id"] == "g-115-12" and rows == []
    assert "phase-end" not in res.stdout


def test_the_claims_stdin_form_writes_no_marker(tmp_path):
    payload = {"goal_id": "g-115-12", "aspiration_id": "asp-115", "source": "world",
               "phase": "selected", "selected_at": "2026-12-25T00:00:00"}
    res, data, rows = _init(tmp_path, stdin=json.dumps(payload))
    assert res.returncode == 0, res.stderr
    assert data["goal_id"] == "g-115-12" and rows == []
    assert "phase-end" not in res.stdout


def test_a_failed_marker_keeps_the_anchor_and_the_exit_code(tmp_path):
    agent_dir, env = _sandbox(tmp_path)
    (agent_dir / "session").rmdir()
    (agent_dir / "session").write_text("not a dir", encoding="utf-8")  # the diary cannot be written
    res, data, rows = _init(tmp_path, "--goal-id", "g-115-12", "--phase-end", "phase-2-select",
                            agent_dir=agent_dir, env=env)
    assert res.returncode == 0, res.stderr
    assert data["goal_id"] == "g-115-12"
    assert "phase-end phase-2-select: NOT WRITTEN (" in res.stdout


def test_an_observer_session_writes_no_marker(tmp_path):
    agent_dir, env = _sandbox(tmp_path)
    (agent_dir / "session" / "running-session-id").write_text("runner-sid", encoding="utf-8")
    res, data, rows = _init(tmp_path, "--goal-id", "g-115-12", "--phase-end", "phase-2-select",
                            env_extra={"MIND_SID": "observer-sid"}, agent_dir=agent_dir, env=env)
    assert res.returncode == 0, res.stderr
    assert rows == []
    assert "phase-end phase-2-select: observer" in res.stdout


def test_the_flag_without_a_goal_id_writes_the_anchor_only(tmp_path):
    payload = {"goal_id": "g-115-12", "aspiration_id": "asp-115", "source": "world",
               "phase": "selected", "selected_at": "2026-12-25T00:00:00"}
    res, data, rows = _init(tmp_path, "--json", json.dumps(payload), "--phase-end", "phase-2-select")
    assert res.returncode == 0, res.stderr
    assert data["goal_id"] == "g-115-12" and rows == []
    assert "phase-end phase-2-select: not written (needs --goal-id)" in res.stdout


def _module():
    spec = importlib.util.spec_from_file_location("loop_state_save_mod", SAVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_diary_that_exits_at_import_is_reported_not_raised():
    class Exits:
        def write_phase_marker(self, *a, **kw):
            raise SystemExit(2)
    line = _module()._write_phase_end("phase-2-select", "g-115-12", 0, diary=Exits())
    assert line == "phase-end phase-2-select: NOT WRITTEN (SystemExit: 2)"


def test_a_spaced_name_is_not_written():
    class Never:
        def write_phase_marker(self, *a, **kw):
            raise AssertionError("must not be called")
    line = _module()._write_phase_end("phase-2-select g-115-12", "g-115-12", 0, diary=Never())
    assert line.endswith(": not written (the name must be one token)")


def test_select_passes_the_flag_and_the_digest_types_no_end():
    text = SELECT.read_text(encoding="utf-8")
    body = text[text.index("## Phase 2.95"):text.index("## Chaining")]
    assert "--phase-end phase-2-select" in body
    assert "Bash: execution-diary.sh phase-end phase-2-select --goal" not in DIGEST.read_text(
        encoding="utf-8")


def test_the_claims_own_init_never_passes_the_flag():
    assert "--phase-end" not in CLAIM.read_text(encoding="utf-8")
