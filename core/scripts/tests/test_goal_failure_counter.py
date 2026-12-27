"""Tests for goal-failure-counter.py (circuit-breaker counter pair, loop Phase 5.3/5.5).

Every test writes a temporary working-memory file and passes it with --wm-path,
so no live working memory is read or written.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "goal-failure-counter.py"

_spec = importlib.util.spec_from_file_location("goal_failure_counter", SCRIPT)
gfc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gfc)


def _wm(tmp_path, signals=None):
    p = tmp_path / "working-memory.yaml"
    wm = {"slots": {"loop_state": {"goals_completed": 4,
                                   "signals": dict(signals or {"productive_streak": 2})}},
          "slot_meta": {"loop_state": {"update_count": 7}}}
    p.write_text(yaml.safe_dump(wm, sort_keys=False), encoding="utf-8")
    return p


def _signals(p):
    return yaml.safe_load(p.read_text(encoding="utf-8"))["slots"]["loop_state"]["signals"]


def _cli(p, *args):
    env = {**os.environ, "MIND_AGENT_DIR": str(p.parent)}  # the shared writer asks for an agent's folder
    out = subprocess.run([sys.executable, str(SCRIPT), *args, "--wm-path", str(p)],
                         capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_three_failures_of_one_goal_trip(tmp_path):
    p = _wm(tmp_path)
    r1 = _cli(p, "record", "--goal-id", "g-1-01", "--verify-outcome", "blocked")
    r2 = _cli(p, "record", "--goal-id", "g-1-01", "--verify-outcome", "skipped")
    r3 = _cli(p, "record", "--goal-id", "g-1-01", "--verify-outcome", "blocked")
    assert [r1["action"], r2["action"], r3["action"]] == ["started", "incremented", "incremented"]
    assert [r1["trip"], r2["trip"], r3["trip"]] == [False, False, True]
    s = _signals(p)
    assert s["consecutive_goal_failures"] == 3 and s["last_failed_goal_id"] == "g-1-01"
    assert s["productive_streak"] == 2  # other signals untouched


def test_a_different_failing_goal_starts_over_at_one(tmp_path):
    p = _wm(tmp_path, {"consecutive_goal_failures": 2, "last_failed_goal_id": "g-1-01"})
    r = _cli(p, "record", "--goal-id", "g-2-01", "--verify-outcome", "blocked")
    assert r["action"] == "started" and r["consecutive_goal_failures"] == 1
    assert r["last_failed_goal_id"] == "g-2-01" and r["trip"] is False


def test_deep_completion_of_another_goal_resets(tmp_path):
    p = _wm(tmp_path, {"consecutive_goal_failures": 2, "last_failed_goal_id": "g-1-01"})
    r = _cli(p, "record", "--goal-id", "g-2-01", "--verify-outcome", "completed",
             "--outcome", "deep")
    assert r["action"] == "reset" and _signals(p)["consecutive_goal_failures"] == 0


def test_routine_or_same_goal_completion_leaves_the_count(tmp_path):
    p = _wm(tmp_path, {"consecutive_goal_failures": 2, "last_failed_goal_id": "g-1-01"})
    before = p.read_text(encoding="utf-8")
    assert _cli(p, "record", "--goal-id", "g-2-01", "--verify-outcome", "completed",
                "--outcome", "routine")["action"] == "unchanged"
    assert _cli(p, "record", "--goal-id", "g-1-01", "--verify-outcome", "completed",
                "--outcome", "deep")["action"] == "unchanged"
    assert p.read_text(encoding="utf-8") == before  # no write at all


def test_reset_after_escalation_and_read(tmp_path):
    p = _wm(tmp_path, {"consecutive_goal_failures": 3, "last_failed_goal_id": "g-1-01"})
    assert _cli(p, "read")["trip"] is True
    r = _cli(p, "reset")
    assert r["action"] == "reset" and r["trip"] is False
    assert _cli(p, "read")["consecutive_goal_failures"] == 0


def test_a_write_advances_the_cas_token(tmp_path):
    p = _wm(tmp_path)
    _cli(p, "record", "--goal-id", "g-1-01", "--verify-outcome", "blocked")
    meta = yaml.safe_load(p.read_text(encoding="utf-8"))["slot_meta"]["loop_state"]
    assert meta["update_count"] == 8 and meta["updated_at"]


def test_missing_working_memory_fails_open(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "reset", "--wm-path",
                          str(tmp_path / "absent.yaml")],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    r = json.loads(out.stdout)
    assert r["trip"] is False and "error" in r


def test_apply_matches_the_digest_branches():
    s = {}
    assert gfc.apply(s, "record", "g-1", "released") == (True, "started")
    assert gfc.apply(s, "record", "g-1", "blocked") == (True, "incremented")
    assert s == {"last_failed_goal_id": "g-1", "consecutive_goal_failures": 2}
    assert gfc.apply(s, "reset") == (True, "reset")
    assert gfc.apply(s, "reset") == (False, "unchanged")
