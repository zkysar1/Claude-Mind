"""Tests for completion-candidates.py (precheck Phase 0 detective).

Every test reads goals from a temporary --goals-json file, so no daemon and no
real goal queue is touched; file checks point at files under tmp_path.
"""

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "completion-candidates.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("completion_candidates", SCRIPT)
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)

from predicate import evaluate, normalize_check  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)


def _goal(**kw):
    g = {"id": "g-1-01", "title": "t", "status": "pending"}
    g.update(kw)
    return g


def _scan(goals):
    return cc.scan([("world", "asp-1", g) for g in goals], NOW, evaluate, normalize_check)


def test_file_present_is_candidate(tmp_path):
    f = tmp_path / "out.md"
    f.write_text("x")
    out = _scan([_goal(verification={"checks": [{"type": "file_check", "path": str(f)}]})])
    assert [e["goal_id"] for e in out["file_candidates"]] == ["g-1-01"]
    e = out["file_candidates"][0]
    assert e["file_only"] is True and e["other_check_types"] == []
    assert e["file_checks"][0]["matches"] == 1


def test_file_missing_is_not_candidate(tmp_path):
    out = _scan([_goal(verification={"checks": [{"type": "file_check",
                                                 "path": str(tmp_path / "no.md")}]})])
    assert out["file_candidates"] == [] and out["file_unevaluable"] == []


def test_recurring_and_closed_goals_skipped(tmp_path):
    f = tmp_path / "out.md"
    f.write_text("x")
    checks = {"checks": [{"type": "file_check", "path": str(f)}]}
    out = _scan([_goal(id="a", recurring=True, verification=checks),
                 _goal(id="b", status="completed", verification=checks),
                 _goal(id="c", status="blocked", verification=checks)])
    assert out["file_candidates"] == []


def test_every_file_check_must_pass(tmp_path):
    f = tmp_path / "out.md"
    f.write_text("x")
    out = _scan([_goal(verification={"checks": [
        {"type": "file_check", "path": str(f)},
        {"type": "file_check", "path": str(tmp_path / "missing.md")}]})])
    assert out["file_candidates"] == []


def test_mixed_checks_flagged_not_file_only(tmp_path):
    f = tmp_path / "out.md"
    f.write_text("x")
    out = _scan([_goal(verification={"checks": [
        {"type": "file_check", "path": str(f)},
        {"type": "command_check", "command": "true"}]})])
    e = out["file_candidates"][0]
    assert e["file_only"] is False
    assert e["other_check_types"] == ["command_succeeds"]


def test_alias_type_and_field_are_read(tmp_path):
    f = tmp_path / "out.md"
    f.write_text("x")
    out = _scan([_goal(verification={"checks": [{"type": "artifact_check", "target": str(f)}]})])
    assert len(out["file_candidates"]) == 1


def test_not_exists_and_min_count(tmp_path):
    (tmp_path / "a.log").write_text("x")
    out = _scan([
        _goal(id="ne", verification={"checks": [{"type": "file_check", "condition": "not_exists",
                                                 "path": str(tmp_path / "gone.lock")}]}),
        _goal(id="mc", verification={"checks": [{"type": "file_check", "min_count": 2,
                                                 "path": str(tmp_path / "*.log")}]})])
    assert [e["goal_id"] for e in out["file_candidates"]] == ["ne"]


def test_unevaluable_check_reported_not_closed():
    out = _scan([_goal(verification={"checks": [{"type": "file_check"}]})])
    assert out["file_candidates"] == []
    assert out["file_unevaluable"][0]["goal_id"] == "g-1-01"


def test_goal_without_checks_ignored():
    out = _scan([_goal(), _goal(id="x", verification="free text")])
    assert out["file_candidates"] == [] and out["expiry_candidates"] == []


def test_hypothesis_past_deadline_is_expiry_candidate():
    out = _scan([_goal(hypothesis_id="2026-11-01_x", resolves_by="2026-12-15")])
    e = out["expiry_candidates"][0]
    assert e["hypothesis_id"] == "2026-11-01_x"
    assert e["days_past"] == 3.5


def test_hypothesis_not_yet_due_or_closed_skipped():
    out = _scan([_goal(id="a", hypothesis_id="h", resolves_by="2026-12-20"),
                 _goal(id="b", hypothesis_id="h", resolves_by="2026-12-01", status="completed"),
                 _goal(id="c", hypothesis_id="h"),
                 _goal(id="d", resolves_by="2026-12-01")])
    assert out["expiry_candidates"] == [] and out["expiry_unparseable"] == []


def test_unparseable_deadline_reported():
    out = _scan([_goal(hypothesis_id="h", resolves_by="next week")])
    assert out["expiry_candidates"] == []
    assert out["expiry_unparseable"][0]["resolves_by"] == "next week"


def test_expiry_sorted_most_overdue_first():
    out = _scan([_goal(id="a", hypothesis_id="h", resolves_by="2026-12-10"),
                 _goal(id="b", hypothesis_id="h", resolves_by="2026-11-01")])
    assert [e["goal_id"] for e in out["expiry_candidates"]] == ["b", "a"]


def test_cli_goals_json_both_sources(tmp_path):
    f = tmp_path / "done.md"
    f.write_text("x")
    data = {"world": [{"id": "asp-1", "goals": [
                _goal(id="w", verification={"checks": [{"type": "file_check", "path": str(f)}]})]}],
            "agent": [{"id": "asp-2", "goals": [
                _goal(id="a", hypothesis_id="h", resolves_by="2026-12-01T00:00:00")]}]}
    gj = tmp_path / "goals.json"
    gj.write_text(json.dumps(data))
    p = subprocess.run([sys.executable, str(SCRIPT), "--goals-json", str(gj),
                        "--now", "2026-12-18T12:00:00"],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["scanned"] == 2 and out["degraded"] is False
    assert [(e["goal_id"], e["source"]) for e in out["file_candidates"]] == [("w", "world")]
    assert [(e["goal_id"], e["source"]) for e in out["expiry_candidates"]] == [("a", "agent")]


def test_cli_bad_now_exits_2(tmp_path):
    gj = tmp_path / "goals.json"
    gj.write_text("[]")
    p = subprocess.run([sys.executable, str(SCRIPT), "--goals-json", str(gj), "--now", "soon"],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 2
