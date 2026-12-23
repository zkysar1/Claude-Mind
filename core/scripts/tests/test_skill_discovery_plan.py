"""skill-discovery-plan.py: aspirations-evolve's Skill Discovery Audit in one call.

Pins the title, priority and goal JSON per status, the dedup on title OR
description against active goals only, the utility-type downgrade, that --file
sends stdin JSON with no --title flag and logs one event per goal, and that an
unreadable input exits 2 with nothing on stdout.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location("skill_discovery_plan", CORE_SCRIPTS / "skill-discovery-plan.py")
sdp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sdp)

STRATEGY = {"goals": {"target_aspiration": "asp-115",
                      "priority": {"silently_undertriggering": "HIGH", "cold_after_use": "MEDIUM",
                                   "declining": "MEDIUM"}},
            "type_triage": {"utility": {"downgrade_action_required": True}}}


def rec(name, status, **kw):
    base = {"skill": name, "status": status, "type": "workflow", "forged_date": "2026-10-01",
            "days_since_forge": 78.5, "total_invocations": 0, "invocation_sources": {"ledger": 0},
            "confidence": "high", "last_invocation_date": None, "invocations_per_week": 0.0,
            "days_since_last_invocation": 40.25, "decline_signal": {"ratio": 0.234},
            "triage_hints": "1. rule out under-logging"}
    base.update(kw)
    return base


def flagged(*recs):
    return {"generated_at": "2026-12-18T10:00:00", "count": len(recs), "skills": list(recs)}


def test_titles_and_priorities_per_status():
    plan = sdp.build_plan(flagged(rec("a", "silently_undertriggering"), rec("b", "cold_after_use"),
                                  rec("c", "declining")), STRATEGY, goals_rows=[])
    got = {e["skill"]: e["goal"] for e in plan}
    assert got["a"]["title"] == "Investigate: forged skill a silent for 78.5d (0 invocations logged)"
    assert got["a"]["priority"] == "HIGH"
    assert got["b"]["title"] == "Idea: review forged skill b — last invoked 40.25d ago"
    assert got["c"]["title"] == "Idea: investigate declining usage of c (rate 23% of prior window)"
    assert {e["target_aspiration"] for e in plan} == {"asp-115"}


def test_goal_json_shape():
    (e,) = sdp.build_plan(flagged(rec("a", "silently_undertriggering")), STRATEGY, goals_rows=[])
    g = e["goal"]
    assert g["category"] == "framework-meta" and g["participants"] == ["agent"]
    assert g["origin_signal"] == "skill-discovery-audit:a:silently_undertriggering"
    assert g["description"].startswith("Forged skill: a\nForged: 2026-10-01 (78.5 days ago)\n")
    assert "Last invocation: never\n" in g["description"]
    assert "Triage:\n1. rule out under-logging\n" in g["description"]
    assert g["description"].endswith("Strategy: meta/skill-discovery-strategy.yaml\n")


def test_dedup_title_or_description_active_only():
    rows = [{"goal_id": "g-1-1", "title": "Investigate: forged skill a silent", "status": "pending"},
            {"goal_id": "g-1-2", "title": "other", "description": "mentions b here", "status": "blocked"},
            {"goal_id": "g-1-3", "title": "about c", "status": "completed"}]
    plan = sdp.build_plan(flagged(rec("a", "declining"), rec("b", "declining"), rec("c", "declining")),
                          STRATEGY, goals_rows=rows)
    acts = {e["skill"]: e for e in plan}
    assert acts["a"]["action"] == "skip" and acts["a"]["existing_goals"] == ["g-1-1"]
    assert acts["b"]["action"] == "skip" and acts["b"]["existing_goals"] == ["g-1-2"]
    assert acts["c"]["action"] == "file"


def test_live_dedup_probes_title_and_description(monkeypatch):
    calls = []

    def fake(name, *argv, stdin=None):
        calls.append((name, argv))
        if argv[0] == "--description-contains":
            return json.dumps([{"goal_id": "g-2-1", "status": "in-progress"}])
        return "[]"

    monkeypatch.setattr(sdp, "_run_wrapper", fake)
    assert sdp.active_followups("a") == ["g-2-1"]
    assert calls == [("aspirations-query.sh", ("--title-contains", "a")),
                     ("aspirations-query.sh", ("--description-contains", "a"))]


def test_utility_downgrade_and_switch_off():
    plan = sdp.build_plan(flagged(rec("u", "silently_undertriggering", type="utility")), STRATEGY, goals_rows=[])
    assert plan[0]["action"] == "advisory"
    off = dict(STRATEGY, type_triage={"utility": {"downgrade_action_required": False}})
    assert sdp.build_plan(flagged(rec("u", "silently_undertriggering", type="utility")), off,
                          goals_rows=[])[0]["action"] == "file"


def test_unknown_status_ignored():
    plan = sdp.build_plan(flagged(rec("x", "healthy")), STRATEGY, goals_rows=[])
    assert plan[0]["action"] == "ignore"


def test_file_sends_stdin_json_and_logs(monkeypatch):
    calls = []

    def fake(name, *argv, stdin=None):
        calls.append((name, argv, json.loads(stdin)))
        return "{}"

    monkeypatch.setattr(sdp, "_run_wrapper", fake)
    monkeypatch.setattr(sdp, "_source_for", lambda asp: "agent" if asp == "asp-115" else "world")
    plan = sdp.build_plan(flagged(rec("a", "declining"), rec("b", "healthy")), STRATEGY, goals_rows=[])
    assert sdp.file_plan(plan, "2026-12-18") == ["a"]
    assert [c[0] for c in calls] == ["aspirations-add-goal.sh", "evolution-log-append.sh"]
    assert calls[0][1] == ("--source", "agent", "asp-115")
    assert "--title" not in calls[0][1]
    assert calls[1][2]["event"] == "discovery-audit-fire" and calls[1][2]["date"] == "2026-12-18"


def test_filing_failure_exits_2(monkeypatch, tmp_path, capsys):
    f = tmp_path / "flagged.json"
    f.write_text(json.dumps(flagged(rec("a", "declining"))))
    s = tmp_path / "strategy.yaml"
    s.write_text(json.dumps(STRATEGY))
    g = tmp_path / "goals.json"
    g.write_text("[]")

    def boom(name, *argv, stdin=None):
        raise sdp.ReadError(f"{name} rc=1: refused")

    monkeypatch.setattr(sdp, "_run_wrapper", boom)
    monkeypatch.setattr(sdp, "_source_for", lambda asp: "world")
    assert sdp.main(["--flagged-json", str(f), "--strategy", str(s), "--goals-json", str(g), "--file"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "filing a failed after 0 filed" in out.err


def test_missing_strategy_goals_exits_2(tmp_path, capsys):
    f = tmp_path / "flagged.json"
    f.write_text(json.dumps(flagged(rec("a", "declining"))))
    s = tmp_path / "strategy.yaml"
    s.write_text("windows: {}\n")
    assert sdp.main(["--flagged-json", str(f), "--strategy", str(s), "--goals-json", str(f)]) == 2
    assert capsys.readouterr().out == ""


def test_unreadable_flagged_exits_2(tmp_path, capsys):
    assert sdp.main(["--flagged-json", str(tmp_path / "missing.json")]) == 2
    assert capsys.readouterr().out == ""


def test_render_lines(capsys, tmp_path):
    f = tmp_path / "flagged.json"
    f.write_text(json.dumps(flagged(rec("a", "declining"), rec("u", "declining", type="utility"))))
    s = tmp_path / "strategy.yaml"
    s.write_text(json.dumps(STRATEGY))
    g = tmp_path / "goals.json"
    g.write_text("[]")
    assert sdp.main(["--flagged-json", str(f), "--strategy", str(s), "--goals-json", str(g)]) == 0
    out = capsys.readouterr().out
    assert "FILE a (declining): MEDIUM into asp-115" in out
    assert "ADVISORY u (declining)" in out
    assert "filed:" not in out
