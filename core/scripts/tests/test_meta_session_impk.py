"""meta-session-impk.sh: the session's imp@k and the meta.yaml values Step 8.65 writes.

aspirations-consolidate Step 8.65 used to read the whole velocity store, pick the
session's entries by hand and write an unnamed "rolling average". These tests pin
the selection (date window, optional goal filter), the cumulative-mean formula the
agents' journals show, the no-entries case that must write nothing, and the skill's
call.
"""
import json
import subprocess
from pathlib import Path

import yaml

from _bash_helpers import BASH

ROOT = Path(__file__).resolve().parents[3]
SH = ROOT / "core" / "scripts" / "meta-session-impk.sh"


def _meta(tmp_path, entries, overall=0.4556, sessions=37, write_meta=True):
    d = tmp_path / "meta"
    d.mkdir(exist_ok=True)
    if write_meta:
        (d / "meta.yaml").write_text(yaml.safe_dump(
            {"overall_imp_k": overall, "sessions_evaluated": sessions}), encoding="utf-8")
    if entries is not None:
        (d / "improvement-velocity.yaml").write_text(
            yaml.safe_dump({"entries": entries, "rolling_averages": {}}), encoding="utf-8")
    return d


def _run(d, *args):
    r = subprocess.run([BASH, SH.as_posix(), "--meta-dir", str(d), "--json", *args],
                       capture_output=True, text=True, cwd=ROOT, timeout=60,
                       env={"PATH": "/usr/bin:/bin", "MIND_AGENT": "t", "MIND_AGENT": "t",
                            "STORAGE_BACKEND": "local", "HOME": str(d)})
    return r


E = [
    {"goal_id": "g-1-01", "learning_value": 0.2, "date": "2026-12-01T09:00:00"},   # before session
    {"goal_id": "g-1-01", "learning_value": 0.9, "date": "2026-12-03T10:00:00"},
    {"goal_id": "g-1-02", "learning_value": 1.0, "date": "2026-12-03T11:00:00"},
    {"goal_id": "g-9-99", "learning_value": 0.0, "date": "2026-12-03T12:00:00"},   # another Body
    {"goal_id": "g-1-03", "learning_value": "n/a", "date": "2026-12-03T12:30:00"},
]


def test_window_and_goal_filter_and_cumulative_mean(tmp_path):
    d = _meta(tmp_path, E)
    r = _run(d, "--since", "2026-12-03T00:00:00", "--goal-ids", "g-1-01,g-1-02,g-1-03")
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert o["status"] == "ok"
    assert o["entries_in_window"] == 4
    assert o["dropped_by_goal_filter"] == 1
    assert o["non_numeric"] == 1
    assert o["session_entries"] == 2
    assert o["session_imp_k"] == 0.95
    assert o["direction"] == "UP"
    # alpha's journal, 2026-11-23: 0.4556 over 37 sessions plus 0.94 gave 0.4683.
    assert o["write"] == {"overall_imp_k": round((0.4556 * 37 + 0.95) / 38, 4),
                          "last_session_imp_k": 0.95, "sessions_evaluated": 38}


def test_journal_figures_reproduce(tmp_path):
    d = _meta(tmp_path, [{"goal_id": "g", "learning_value": 0.94, "date": "2026-11-23T01:00:00"}])
    o = json.loads(_run(d, "--since", "2026-11-23T00:00:00").stdout)
    assert o["write"]["overall_imp_k"] == 0.4683


def test_without_goal_filter_counts_the_whole_window(tmp_path):
    o = json.loads(_run(_meta(tmp_path, E), "--since", "2026-12-03T00:00:00").stdout)
    assert o["goal_filter"] is False
    assert o["session_entries"] == 3
    assert o["session_imp_k"] == round(1.9 / 3, 4)


def test_no_entries_writes_nothing(tmp_path):
    o = json.loads(_run(_meta(tmp_path, E), "--since", "2026-12-04T00:00:00").stdout)
    assert o["status"] == "no-entries"
    assert "write" not in o


def test_absent_files(tmp_path):
    o = json.loads(_run(_meta(tmp_path, None), "--since", "2026-12-01").stdout)
    assert o["status"] == "absent"
    assert o["missing"] == ["improvement-velocity.yaml"]


def test_unquoted_yaml_dates_and_flat_direction(tmp_path):
    d = tmp_path / "meta"
    d.mkdir()
    (d / "meta.yaml").write_text("overall_imp_k: 0.5\nsessions_evaluated: 0\n", encoding="utf-8")
    (d / "improvement-velocity.yaml").write_text(
        "entries:\n- goal_id: g\n  learning_value: 0.55\n  date: 2026-12-03T10:00:00\n",
        encoding="utf-8")
    o = json.loads(_run(d, "--since", "2026-12-03T09:00:00").stdout)
    assert o["session_entries"] == 1
    assert o["direction"] == "flat"
    assert o["write"] == {"overall_imp_k": 0.55, "last_session_imp_k": 0.55,
                          "sessions_evaluated": 1}


def test_line_output_and_bad_since(tmp_path):
    d = _meta(tmp_path, E)
    r = subprocess.run([BASH, SH.as_posix(), "--meta-dir", str(d), "--since", "2026-12-03T00:00:00"],
                       capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("META SESSION: session imp@k")
    assert "sessions_evaluated 38" in r.stdout
    assert _run(d, "--since", "  ").returncode == 2


def test_corrupt_store_exits_2(tmp_path):
    d = _meta(tmp_path, [])
    (d / "improvement-velocity.yaml").write_text("entries: [\n", encoding="utf-8")
    r = _run(d, "--since", "2026-12-01")
    assert r.returncode == 2
    assert "cannot parse" in r.stderr


def test_skill_calls_the_script():
    s = (ROOT / ".claude/skills/aspirations-consolidate/SKILL.md").read_text(encoding="utf-8")
    step = s[s.index("8.65. **Meta-Strategy Session Review**"):s.index("8.7. User Goal Recap")]
    assert "meta-session-impk.sh --since" in step
    assert "meta-read.sh improvement-velocity.yaml" not in step
    assert "recomputed rolling average" not in step
    assert "Write ONLY on status ok" in step
