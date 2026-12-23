"""goal-retrieval-manifest: the manifest read behind aspirations-spark Phase 6.5's
Pattern-Outcome Recording and aspirations-learning-gate Phase 9.5. Every test writes
its own manifest under tmp_path."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core/scripts/goal-retrieval-manifest.py"
_SPEC = importlib.util.spec_from_file_location("goal_retrieval_manifest", SCRIPT)
rp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rp)


def _write(tmp_path, obj, name="retrieval-session.json"):
    p = tmp_path / name
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return p


def _sig(i):
    return {"type": "pattern_signature", "id": i}


def test_absent_and_unreadable(tmp_path):
    assert rp.read_manifest("g-1", tmp_path / "nope.json")["state"] == "absent"
    assert rp.read_manifest("g-1", _write(tmp_path, "{not json"))["state"] == "unreadable"
    assert rp.read_manifest("g-1", _write(tmp_path, "[1, 2]"))["state"] == "unreadable"


def test_other_goal_is_never_read_as_this_goal(tmp_path):
    p = _write(tmp_path, {"goal_id": "g-2", "supplementary_detail": [_sig("sig-4")]})
    r = rp.read_manifest("g-1", p)
    assert r["state"] == "other-goal" and r["sig_ids"] == [] and r["manifest_goal_id"] == "g-2"
    assert r["utilization_pending"] is None


def test_commons_only_file_without_goal_id_is_other_goal(tmp_path):
    p = _write(tmp_path, {"commons_patterns": [{"id": "sig-9"}]})
    assert rp.read_manifest("g-1", p)["state"] == "other-goal"


def test_stub_and_no_pattern_entries(tmp_path):
    stub = _write(tmp_path, {"goal_id": "g-1", "retrieval_performed": False,
                             "supplementary_detail": [], "tree_nodes_loaded": []})
    r = rp.read_manifest("g-1", stub)
    assert r["state"] == "ok" and r["sig_ids"] == [] and r["utilization_pending"] is False
    other = _write(tmp_path, {"goal_id": "g-1", "supplementary_detail": [
        {"type": "reasoning_bank", "id": "rb-1"}, {"type": "guardrail", "id": "guard-2"}]},
        name="b.json")
    r = rp.read_manifest("g-1", other)
    assert r["state"] == "ok" and r["sig_ids"] == []


def test_ok_lists_signatures_in_order_without_duplicates(tmp_path):
    p = _write(tmp_path, {"goal_id": "g-1", "supplementary_detail": [
        _sig("sig-7"), {"type": "guardrail", "id": "guard-2"}, _sig("sig-3"), _sig("sig-7"),
        {"type": "pattern_signature"}, "junk"]})
    r = rp.read_manifest("g-1", p)
    assert r["state"] == "ok" and r["sig_ids"] == ["sig-7", "sig-3"]


def test_utilization_pending_only_for_this_goal(tmp_path):
    p = _write(tmp_path, {"goal_id": "g-1", "utilization_pending": True})
    assert rp.read_manifest("g-1", p)["utilization_pending"] is True
    assert rp.read_manifest("g-9", p)["utilization_pending"] is None


def test_default_manifest_is_body_aware(tmp_path, monkeypatch):
    agent = tmp_path / "agent"
    sid = "sid-1"
    body = agent / "sessions" / sid
    body.mkdir(parents=True)
    (body / "working-memory.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MIND_SID", sid)
    sys.path.insert(0, str(ROOT / "core/scripts"))
    import _paths
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    assert rp.default_manifest() == body / "body-retrieval-session.json"
    monkeypatch.delenv("MIND_SID")
    assert rp.default_manifest().name == "retrieval-session.json"


def test_cli_prints_one_json_line(tmp_path):
    p = _write(tmp_path, {"goal_id": "g-1", "supplementary_detail": [_sig("sig-5")]})
    out = subprocess.run([sys.executable, str(SCRIPT), "--goal-id", "g-1", "--manifest", str(p)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    r = json.loads(out.stdout)
    assert r["state"] == "ok" and r["sig_ids"] == ["sig-5"] and r["goal_id"] == "g-1"


def test_both_skills_read_through_the_script():
    for rel in (".claude/skills/aspirations-spark/SKILL.md",
                ".claude/skills/aspirations-learning-gate/SKILL.md"):
        body = (ROOT / rel).read_text(encoding="utf-8")
        assert "goal-retrieval-manifest.sh --goal-id {goal.id}" in body, rel
        assert "agents/<agent>/session/retrieval-session.json" not in body, rel
