"""Consolidation triage: one copy of the gate (LLM-reduction item 145).

aspirations-consolidate Step 0.1 used to re-derive the lean/full tier by hand
from a full working-memory read and the whole unreflected-hypothesis array,
while consolidation-precheck.py carried a second copy of the same gate. Step
0.1 now runs the script and takes its `tier`.

The script's lean ceiling also used to read handoff.yaml
consolidation_meta.consecutive_lean_sessions — an informational copy in a
file boot consumes — instead of the consolidation-lean-streak file that the
convention names as the source of truth. These tests pin the streak file as
the one input, and the tier the SKILL reads.

Every run is hermetic: a tmp world and agent dir, STORAGE_BACKEND=local.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS = _TESTS_DIR.parent
PROJECT_ROOT = SCRIPTS.parent.parent
PRECHECK = SCRIPTS / "consolidation-precheck.py"
SKILL = PROJECT_ROOT / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md"


def _dirs(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    return world, agent


def _run(world, agent):
    env = os.environ.copy()
    env.update({
        "MIND_WORLD": str(world),
        "MIND_AGENT_DIR": str(agent),
        "MIND_AGENT": "testagent",
        "STORAGE_BACKEND": "local",
    })
    for key in ("BODY_WM_PATH", "MIND_SID", "BODY_ROLE"):
        env.pop(key, None)
    r = subprocess.run(
        [sys.executable, str(PRECHECK)],
        capture_output=True, text=True, env=env,
        cwd=str(PROJECT_ROOT), timeout=30,
    )
    assert r.returncode == 0, (r.returncode, r.stderr[-500:])
    out = json.loads(r.stdout)
    assert "error" not in out, out
    return out


def _streak(agent, text):
    (agent / "session" / "consolidation-lean-streak").write_text(text, encoding="utf-8")


def test_empty_stores_are_lean(tmp_path):
    world, agent = _dirs(tmp_path)
    out = _run(world, agent)
    assert out["verdict"] == "FAST" and out["tier"] == "lean", out
    assert out["prior_lean"] == 0 and out["lean_ceiling_hit"] is False, out


def test_streak_below_ceiling_stays_lean(tmp_path):
    world, agent = _dirs(tmp_path)
    _streak(agent, "2\n")
    out = _run(world, agent)
    assert out["prior_lean"] == 2, out
    assert out["lean_ceiling_hit"] is False and out["tier"] == "lean", out


def test_streak_at_ceiling_forces_full(tmp_path):
    world, agent = _dirs(tmp_path)
    _streak(agent, "3")
    out = _run(world, agent)
    assert out["prior_lean"] == 3 and out["lean_ceiling_hit"] is True, out
    assert out["verdict"] == "FULL" and out["tier"] == "full", out
    assert out["total"] == 0, out  # the ceiling alone, no queued work


def test_handoff_copy_is_not_the_ceiling_source(tmp_path):
    """The old read: handoff.yaml's informational copy. It must no longer
    decide the tier either way."""
    world, agent = _dirs(tmp_path)
    (agent / "session" / "handoff.yaml").write_text(
        "consolidation_meta:\n  triage_tier: lean\n  consecutive_lean_sessions: 5\n",
        encoding="utf-8")
    out = _run(world, agent)
    assert out["lean_ceiling_hit"] is False and out["tier"] == "lean", out


def test_unreadable_streak_reads_as_zero(tmp_path):
    world, agent = _dirs(tmp_path)
    _streak(agent, "three")
    out = _run(world, agent)
    assert out["prior_lean"] == 0 and out["tier"] == "lean", out


def test_queued_work_is_full(tmp_path):
    world, agent = _dirs(tmp_path)
    (agent / "session" / "working-memory.yaml").write_text(
        "slots:\n  recent_violations:\n    - {id: v1}\n  micro_hypotheses: []\n"
        "encoding_queue:\n  - {id: e1}\n  - {id: e2}\n",
        encoding="utf-8")
    out = _run(world, agent)
    assert out["violations"] == 1 and out["encoding_queue"] == 2, out
    assert out["total"] == 3 and out["tier"] == "full", out


def _step01():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("0.1. CONSOLIDATION TRIAGE GATE:")
    end = text.index("# ── LEAN FAST PATH", start)
    return text[start:end]


def test_skill_step01_runs_the_precheck():
    block = _step01()
    assert "bash core/scripts/consolidation-precheck.sh" in block
    assert "triage.tier" in block
    assert 'consolidation_tier = "lean"' in block
    assert 'consolidation_tier = "full"' in block
    assert "consolidation-lean-streak" in block


def test_skill_step01_has_no_hand_count():
    block = _step01()
    assert "Bash: wm-read.sh --json" not in block
    assert "Bash: pipeline-read.sh" not in block
    assert "data_total" not in block
