"""Tests for prime-categories.py (/prime Phase 1's category tiers)."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "prime-categories.py"
WRAPPER = ROOT / "core" / "scripts" / "prime-categories.sh"
SKILL = ROOT / ".claude" / "skills" / "prime" / "SKILL.md"

spec = importlib.util.spec_from_file_location("prime_categories", SCRIPT)
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def goal(cat, status="pending", priority=None):
    g = {"id": "g", "category": cat, "status": status}
    if priority:
        g["priority"] = priority
    return g


def asp(*goals, priority="MEDIUM"):
    return {"id": "asp-1", "priority": priority, "goals": list(goals)}


def names(result, key="categories"):
    return [(c["name"], c["depth"]) for c in result[key]]


def test_in_progress_is_tier1_and_high_pending_tier2():
    compact = [asp(goal("infra", "in-progress"), goal("code", "pending", "HIGH"),
                   goal("docs", "pending", "LOW"))]
    r = pc.build("RUNNING", compact, [])
    assert names(r) == [("infra", "medium"), ("code", "shallow")]
    assert r["skipped_tier3"] == ["docs"]


def test_aspiration_priority_applies_when_goal_has_none():
    r = pc.build("RUNNING", [asp(goal("code"), priority="HIGH")], [])
    assert names(r) == [("code", "shallow")]


def test_active_hypotheses_join_tier2():
    hyps = [{"category": "pipeline", "stage": "active"},
            {"category": "old", "stage": "resolved"}]
    r = pc.build("RUNNING", [], hyps)
    assert names(r) == [("pipeline", "shallow")]


def test_highest_tier_wins():
    compact = [asp(goal("infra", "in-progress"), goal("infra", "pending", "HIGH"))]
    r = pc.build("RUNNING", compact, [{"category": "infra"}])
    assert names(r) == [("infra", "medium")]
    assert r["skipped_tier3"] == []


def test_focus_leads_tier1_even_without_goals():
    compact = [asp(goal("infra", "in-progress"), goal("focusland", "pending", "HIGH"))]
    r = pc.build("RUNNING", compact, [], focus="focusland")
    assert names(r) == [("focusland", "medium"), ("infra", "medium")]
    assert r["categories"][0]["source"] == "focus"


def test_running_caps_three_medium_two_shallow_and_reports_dropped():
    gs = [goal(f"m{i}", "in-progress") for i in range(4)]
    gs += [goal(f"s{i}", "pending", "HIGH") for i in range(3)]
    r = pc.build("RUNNING", [asp(*gs)], [])
    assert [c["depth"] for c in r["categories"]] == ["medium"] * 3 + ["shallow"] * 2
    assert len(r["dropped"]) == 2


def test_idle_keeps_three_medium_and_no_shallow():
    gs = [goal(f"m{i}", "in-progress") for i in range(2)] + [goal("s", "pending", "HIGH")]
    r = pc.build("IDLE", [asp(*gs)], [])
    assert names(r) == [("m0", "medium"), ("m1", "medium")]
    assert names(r, "dropped") == [("s", "shallow")]


def test_rank_by_count_then_name():
    gs = [goal("b", "in-progress"), goal("a", "in-progress"),
          goal("c", "in-progress"), goal("c", "in-progress")]
    r = pc.build("RUNNING", [asp(*gs)], [])
    assert [c["name"] for c in r["categories"]] == ["c", "a", "b"]


def test_uncategorized_and_blank_are_ignored():
    gs = [goal("uncategorized", "in-progress"), goal("", "in-progress"),
          goal(None, "in-progress")]
    r = pc.build("RUNNING", [asp(*gs)], [])
    assert r["categories"] == [] and r["skipped_tier3"] == []


def test_missing_inputs_build_an_empty_list():
    r = pc.build("IDLE", None, None)
    assert r["categories"] == [] and r["dropped"] == []


def test_compact_as_dict_and_hypotheses_as_records():
    r = pc.build("RUNNING", {"aspirations": [asp(goal("x", "in-progress"))]},
                 {"records": [{"category": "y"}]})
    assert names(r) == [("x", "medium"), ("y", "shallow")]


def cli(tmp_path, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), *extra], capture_output=True,
                          text=True, timeout=60, cwd=str(tmp_path))


def test_cli_offline_json(tmp_path):
    c = tmp_path / "c.json"
    h = tmp_path / "h.json"
    c.write_text(json.dumps([asp(goal("infra", "in-progress"))]))
    h.write_text(json.dumps([{"category": "code", "stage": "active"}]))
    p = cli(tmp_path, "--state", "RUNNING", "--json", "--compact", str(c),
            "--hypotheses", str(h), "--focus", "")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert [x["name"] for x in out["categories"]] == ["infra", "code"]
    assert out["warnings"] == []


def test_cli_unreadable_compact_warns_and_still_exits_0(tmp_path):
    bad = tmp_path / "c.json"
    bad.write_text("{not json")
    h = tmp_path / "h.json"
    h.write_text("[]")
    p = cli(tmp_path, "--state", "IDLE", "--compact", str(bad), "--hypotheses", str(h),
            "--focus", "")
    assert p.returncode == 0
    assert "WARN: compact unreadable" in p.stdout
    assert "prime categories (IDLE): none" in p.stdout


def test_wrapper_executable_and_skill_calls_it():
    assert os.access(WRAPPER, os.X_OK)
    skill = SKILL.read_text(encoding="utf-8")
    assert "Bash: prime-categories.sh --state {state} --json" in skill
    assert "Deduplicate: if a category appears in multiple tiers" not in skill
