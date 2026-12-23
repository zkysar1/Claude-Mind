"""loop-state-save read --with-age, and the skills that read the iteration checkpoint.

aspirations-graceful-stop read and removed agents/<agent>/session/iteration-checkpoint.json
by hand and judged its staleness from the clock; aspirations-state-update's ad-hoc path
rm'd the same agent-wide file. On a forked worker Body the single writer keeps the
checkpoint under sessions/<sid>/ (body_state_path), so those hand reads and removes hit
the agent-wide copy instead. Each test points the writer at its own temporary file with
MIND_CHECKPOINT_PATH, the module's documented test seam."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = CORE_SCRIPTS.parent.parent
SCRIPT = CORE_SCRIPTS / "loop-state-save.py"


def _mod():
    spec = importlib.util.spec_from_file_location("loop_state_save_age", str(SCRIPT))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _run(tmp_path, *args):
    env = {"MIND_CHECKPOINT_PATH": str(tmp_path / "ck.json"), "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, timeout=60, env=env)


def _stamp(hours_ago):
    return (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def test_age_prefers_last_updated_then_selected_then_started():
    m = _mod()
    now = datetime(2026, 12, 18, 12, 0, 0)
    assert m._age_hours({"last_updated": "2026-12-18T10:00:00",
                         "selected_at": "2026-12-18T01:00:00"}, now) == (2.0, "last_updated")
    assert m._age_hours({"last_updated": "junk", "selected_at": "2026-12-18T11:30:00"},
                        now) == (0.5, "selected_at")
    assert m._age_hours({"started_at": "2026-12-18T09:00:00Z"}, now) == (3.0, "started_at")
    assert m._age_hours({"goal_id": "g-1-1"}, now) == (None, None)


def test_aware_stamp_converts_to_utc():
    m = _mod()
    now = datetime(2026, 12, 18, 12, 0, 0)
    assert m._age_hours({"last_updated": "2026-12-18T13:00:00+02:00"}, now) == (1.0, "last_updated")


def test_read_with_age_wraps_the_checkpoint(tmp_path):
    ck = {"goal_id": "g-115-1", "last_updated": _stamp(2)}
    (tmp_path / "ck.json").write_text(json.dumps(ck), encoding="utf-8")
    out = _run(tmp_path, "read", "--with-age")
    assert out.returncode == 0
    r = json.loads(out.stdout)
    assert r["checkpoint"] == ck and r["age_from"] == "last_updated"
    assert 1.9 < r["age_hours"] < 2.1


def test_read_with_age_absent_and_unreadable(tmp_path):
    out = _run(tmp_path, "read", "--with-age")
    assert out.returncode == 1
    assert json.loads(out.stdout) == {"checkpoint": None, "age_hours": None, "age_from": None}
    (tmp_path / "ck.json").write_text("{nope", encoding="utf-8")
    out = _run(tmp_path, "read", "--with-age")
    assert out.returncode == 1 and json.loads(out.stdout)["unreadable"] is True


def test_plain_read_is_unchanged(tmp_path):
    text = '{"goal_id": "g-115-1"}\n'
    (tmp_path / "ck.json").write_text(text, encoding="utf-8")
    out = _run(tmp_path, "read")
    assert out.returncode == 0 and out.stdout == text
    (tmp_path / "ck.json").unlink()
    out = _run(tmp_path, "read")
    assert out.returncode == 1 and out.stdout.strip() == "null"


def test_skills_go_through_the_single_writer():
    gs = (ROOT / ".claude/skills/aspirations-graceful-stop/SKILL.md").read_text(encoding="utf-8")
    su = (ROOT / ".claude/skills/aspirations-state-update/SKILL.md").read_text(encoding="utf-8")
    assert "loop-state-save.sh read --with-age" in gs
    assert gs.count("loop-state-save.sh clear --if-goal {checkpoint.goal_id}") == 2
    assert "Read agents/<agent>/session/iteration-checkpoint.json" not in gs
    assert "loop-state-save.sh clear --if-goal <goal-id>" in su
    assert "rm -f agents/<agent>/session/iteration-checkpoint.json" not in su
