"""Tests for routine-question-pick.py (aspirations-state-update Step 5r)."""

import hashlib
import importlib.util
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("routine_question_pick", SCRIPTS / "routine-question-pick.py")
rqp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rqp)


def _run(*args):
    proc = subprocess.run([sys.executable, str(SCRIPTS / "routine-question-pick.py"), *args],
                          capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, json.loads(proc.stdout)


def test_picks_from_the_real_templates_file():
    qs = rqp.load_questions()
    rc, out = _run("--goal-id", "g-115-12", "--achieved-count", "7")
    assert rc == 0
    assert out["count"] == len(qs) == 8
    assert out["question"] == qs[out["index"]]
    seed = "g-115-127".encode("utf-8")
    assert out["index"] == int(hashlib.sha256(seed).hexdigest(), 16) % 8


def test_same_goal_and_count_always_gives_the_same_question():
    qs = ["a", "b", "c", "d"]
    assert rqp.pick("g-1-01", 3, qs) == rqp.pick("g-1-01", 3, qs)


def test_successive_runs_of_one_goal_rotate_through_the_list():
    qs = ["q%d" % i for i in range(8)]
    seen = Counter(rqp.pick("g-200-04", n, qs)[0] for n in range(1, 201))
    assert len(seen) == 8                 # every question comes up
    assert max(seen.values()) < 50        # and none dominates (expected 25 each)


def test_missing_list_fails_open(tmp_path):
    bad = tmp_path / "t.yaml"
    bad.write_text("routine_lens:\n  focus: x\n", encoding="utf-8")
    rc, out = _run("--goal-id", "g-1", "--achieved-count", "1", "--templates", str(bad))
    assert rc == 0
    assert out["index"] is None and out["count"] == 0 and out["question"] == ""
    assert "routine_lens.questions" in out["error"]


def test_missing_file_fails_open(tmp_path):
    rc, out = _run("--goal-id", "g-1", "--achieved-count", "1", "--templates", str(tmp_path / "none.yaml"))
    assert rc == 0 and out["question"] == "" and "error" in out


def test_skill_step_5r_runs_the_script():
    skill = (REPO / ".claude" / "skills" / "aspirations-state-update" / "SKILL.md").read_text(encoding="utf-8")
    step = skill[skill.index("# Step 5r"):skill.index("# 7r.")]
    assert "bash core/scripts/routine-question-pick.sh --goal-id {goal.id} --achieved-count {goal.achievedCount}" in step
    assert "Read core/config/reflection-templates.yaml" not in step
    assert "hash(goal.id" not in step


def test_wrapper_is_executable_and_runs_the_script():
    sh = SCRIPTS / "routine-question-pick.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/routine-question-pick.py" "$@"' in sh.read_text(encoding="utf-8")
