"""Tests for blocker-share.py (aspirations-evolve Step 2.5's blocker shares)."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "blocker-share.py"
WRAPPER = ROOT / "core" / "scripts" / "blocker-share.sh"
SKILL = ROOT / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"

spec = importlib.util.spec_from_file_location("blocker_share", SCRIPT)
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)


def infra(gid, bid, priority="MEDIUM", skill="deploy"):
    return {"goal_id": gid, "block_reason": "infrastructure", "blocker_id": bid,
            "priority": priority, "skill": skill}


def view(*rows):
    return {"blocked_goals": list(rows), "summary": {"total_blocked": len(rows)}}


def test_share_counts_per_blocker_and_flags_over_threshold():
    v = view(infra("g1", "b-ssh"), infra("g2", "b-ssh", "HIGH"),
             infra("g3", "b-ssh", skill="replay"), infra("g4", "b-db"))
    r = bs.build_report(v, pending=10, threshold=0.30)
    assert [b["blocker_id"] for b in r["blockers"]] == ["b-ssh", "b-db"]
    ssh = r["blockers"][0]
    assert ssh["goals"] == 3 and ssh["share"] == 0.3
    # Exactly 30% is not over: the rule is "more than 30%".
    assert ssh["over_threshold"] is False
    assert ssh["high_goal_ids"] == ["g2"]
    assert ssh["skills"] == ["deploy", "replay"]
    assert r["infrastructure_rows"] == 4 and r["over_threshold"] == []


def test_over_threshold_is_strictly_greater():
    v = view(infra("g1", "b"), infra("g2", "b"), infra("g3", "b"), infra("g4", "b"))
    r = bs.build_report(v, pending=10, threshold=0.30)
    assert r["blockers"][0]["over_threshold"] is True
    assert r["over_threshold"] == ["b"]


def test_other_block_reasons_are_ignored():
    v = view(infra("g1", "b"),
             {"goal_id": "g2", "block_reason": "dependency", "priority": "HIGH"},
             {"goal_id": "g3", "block_reason": "explicit_status"})
    r = bs.build_report(v, pending=4, threshold=0.30)
    assert r["infrastructure_rows"] == 1
    assert [b["blocker_id"] for b in r["blockers"]] == ["b"]


def test_missing_blocker_id_is_grouped_as_unnamed():
    r = bs.build_report(view(infra("g1", ""), infra("g2", None)), 5, 0.30)
    assert r["blockers"][0]["blocker_id"] == bs.UNNAMED
    assert r["blockers"][0]["goals"] == 2


def test_zero_pending_flags_nothing_and_does_not_divide():
    r = bs.build_report(view(infra("g1", "b")), pending=0, threshold=0.30)
    assert r["blockers"][0]["share"] == 0.0
    assert r["over_threshold"] == []


def test_ties_sort_by_blocker_id():
    r = bs.build_report(view(infra("g1", "zz"), infra("g2", "aa")), 10, 0.30)
    assert [b["blocker_id"] for b in r["blockers"]] == ["aa", "zz"]


def test_priority_match_is_case_insensitive():
    r = bs.build_report(view(infra("g1", "b", priority="high")), 10, 0.30)
    assert r["blockers"][0]["high_goal_ids"] == ["g1"]


def test_count_pending_counts_only_pending_goals_in_active_aspirations():
    asps = [
        {"status": "active", "goals": [{"status": "pending"}, {"status": "pending"},
                                       {"status": "in-progress"}, {"status": "completed"}]},
        {"status": "paused", "goals": [{"status": "pending"}]},
        {"status": "active", "goals": None},
        "not-a-dict",
    ]
    assert bs.count_pending(asps) == 2


def test_parse_view_refuses_non_json_and_wrong_shape():
    for text in ("not json", "[]", json.dumps({"blocked_goals": "x"})):
        try:
            bs.parse_view(text)
        except bs.ReadError:
            continue
        raise AssertionError("parse_view accepted %r" % text)


def test_text_render_marks_over_lines():
    v = view(*[infra("g%d" % i, "b-ssh", "HIGH") for i in range(4)])
    text = bs.render_text(bs.build_report(v, 10, 0.30))
    assert "OVER b-ssh: 4 goals (40.0%), 4 HIGH, skills deploy" in text


def run_cli(tmp_path, data, *extra):
    f = tmp_path / "view.json"
    f.write_text(data if isinstance(data, str) else json.dumps(data))
    return subprocess.run([sys.executable, str(SCRIPT), "--blocked-json", str(f), *extra],
                          capture_output=True, text=True, timeout=60)


def test_cli_offline_json(tmp_path):
    p = run_cli(tmp_path, view(infra("g1", "b"), infra("g2", "b")),
                "--pending", "5", "--json")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["pending_goals"] == 5 and out["over_threshold"] == ["b"]


def test_cli_bad_view_exits_2(tmp_path):
    p = run_cli(tmp_path, "garbage", "--pending", "5")
    assert p.returncode == 2
    assert "UNMEASURED" in p.stderr


def test_cli_requires_pending_with_blocked_json(tmp_path):
    p = run_cli(tmp_path, view())
    assert p.returncode != 0
    assert "go together" in p.stderr


def test_wrapper_executable_and_skill_calls_it():
    assert os.access(WRAPPER, os.X_OK)
    skill = SKILL.read_text(encoding="utf-8")
    assert "Bash: blocker-share.sh --json" in skill
    assert "Count pending goals blocked by each known_blocker" not in skill
