"""handoff-resume: boot Step 0.5's resume rules (sub-steps 3, 4b, 4c), by script.

Pins decision expiry (age > 3 sessions; a world_claim at 1 when weak and 2 when
moderate; strong world_claims and strategies only by age), current_session =
session_number + 1, the missing-kind count, debt promotion at sessions_deferred
>= 2, the critical-path lines, the no-handoff and bad-handoff exits, that the
seed is only attempted with --seed-debts, and that boot calls the script.
No daemon: the seed is replaced in-process.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("hr", SCRIPTS / "handoff-resume.py")
hr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hr)


def d(decision, made, kind="strategy", strength=None):
    row = {"decision": decision, "made_session": made, "reason": "r", "kind": kind}
    if strength:
        row["evidence_strength"] = strength
    return row


def test_decision_expiry_rules():
    h = {"session_number": 10, "decisions_locked": [
        d("old strategy", 6), d("recent strategy", 8),
        d("weak claim", 10, "world_claim", "weak"),
        d("moderate young", 10, "world_claim", "moderate"),
        d("moderate old", 9, "world_claim", "moderate"),
        d("strong claim", 8, "world_claim", "strong"),
    ]}
    out = hr.resume(h)
    assert out["current_session"] == 11
    assert [x["decision"] for x in out["decisions_locked"]] == ["recent strategy", "moderate young", "strong claim"]
    exp = {x["decision"]: x["expired_because"] for x in out["decisions_expired"]}
    assert set(exp) == {"old strategy", "weak claim", "moderate old"}
    assert exp["old strategy"].startswith("age 5")
    assert exp["weak claim"].startswith("weak evidence, age 1")


def test_current_session_override_and_missing_kind():
    h = {"session_number": 3, "decisions_locked": [{"decision": "no kind", "made_session": 3}]}
    out = hr.resume(h, current=9)
    assert out["current_session"] == 9
    assert out["decisions_missing_kind"] == 1
    assert out["decisions_expired"][0]["decision"] == "no kind"


def test_debt_promotion():
    h = {"session_number": 1, "knowledge_debts_pending": [
        {"node_key": "a", "priority": "medium", "sessions_deferred": 2},
        {"node_key": "b", "priority": "medium", "sessions_deferred": 1},
        {"node_key": "c", "priority": "HIGH", "sessions_deferred": 0},
    ]}
    out = hr.resume(h)
    assert [e["priority"] for e in out["knowledge_debts"]] == ["HIGH", "medium", "HIGH"]
    assert out["debts_promoted"] == 1 and out["debts_high"] == 2 and out["debts_carried"] == 3


def test_critical_path_lines():
    cp = {"primary_blocker": {"goal_id": "g-1-01", "title": "Fix it", "cause": "blocked by g-2-01",
                              "downstream_count": 4},
          "blocked_fraction": 0.25,
          "top_bottlenecks": [{"title": "Fix it", "downstream_count": 4}, {"title": "Other", "downstream_count": 2}]}
    lines = hr.critical_path_lines(cp)
    assert lines[0] == "CRITICAL PATH: Fix it [g-1-01] — blocks 4 goals (0.25 of active work)"
    assert lines[1] == "  Cause: blocked by g-2-01"
    assert lines[2] == "  Also blocking: Other (2 downstream)"
    assert hr.critical_path_lines({}) == [] and hr.critical_path_lines({"primary_blocker": None}) == []


def _cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "handoff-resume.py"), *args],
                          capture_output=True, text=True, timeout=30)


def test_cli_absent_bad_and_read_only(tmp_path):
    r = _cli("--handoff", str(tmp_path / "none.yaml"))
    assert r.returncode == 0 and json.loads(r.stdout)["present"] is False
    bad = tmp_path / "bad.yaml"
    bad.write_text("- just\n- a list\n", encoding="utf-8")
    r = _cli("--handoff", str(bad))
    assert r.returncode == 2 and "error" in json.loads(r.stdout)
    good = tmp_path / "handoff.yaml"
    good.write_text(yaml.safe_dump({"session_number": 2, "knowledge_debts_pending": [
        {"node_key": "a", "priority": "medium", "sessions_deferred": 3}]}), encoding="utf-8")
    r = _cli("--handoff", str(good))   # no --seed-debts: nothing written
    out = json.loads(r.stdout)
    assert r.returncode == 0 and out["debts_seeded"] is False and out["debts_promoted"] == 1


def test_seed_is_called_with_the_promoted_list(monkeypatch, tmp_path, capsys):
    good = tmp_path / "handoff.yaml"
    good.write_text(yaml.safe_dump({"session_number": 2, "knowledge_debts_pending": [
        {"node_key": "a", "priority": "medium", "sessions_deferred": 3}]}), encoding="utf-8")
    seen = []
    monkeypatch.setattr(hr, "seed_debts", lambda debts: (seen.append(debts), (0, ""))[1])
    monkeypatch.setattr(sys, "argv", ["handoff-resume.py", "--handoff", str(good), "--seed-debts"])
    assert hr.main() == 0
    assert seen == [[{"node_key": "a", "priority": "HIGH", "sessions_deferred": 3}]]
    assert json.loads(capsys.readouterr().out)["debts_seeded"] is True
    monkeypatch.setattr(hr, "seed_debts", lambda debts: (9, "stale token"))
    assert hr.main() == 2


def test_boot_calls_the_script():
    boot = (REPO / ".claude" / "skills" / "boot" / "SKILL.md").read_text(encoding="utf-8")
    step = boot.split("## Step 0.5: Continuation Detection", 1)[1].split("    5. Delete handoff.yaml", 1)[0]
    assert "handoff-resume.sh --seed-debts" in step
    assert "critical_path_lines" in step
    assert "Challenge world_claims" not in step
