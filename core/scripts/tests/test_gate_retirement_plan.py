"""gate-retirement-plan.py: aspirations-evolve's gate-retirement bookkeeping in one call.

Pins the goal type, priority and title per recommendation, the investigate split
on the evaluator's own cause evidence (never HIGH on the fail_open counter
alone), whole-token dedup against non-terminal goals, the evolution-log journal, and
that an unreadable evaluation or world store exits 2 with nothing on stdout.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location("gate_retirement_plan", CORE_SCRIPTS / "gate-retirement-plan.py")
grp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(grp)


def rec(gid, kind, **ev):
    base = {"total_firings": 40, "pass": 1, "block": 2, "override": 3, "noop": 30, "fail_open": 0,
            "meaningful_firings": 10}
    base.update(ev)
    return {"gate_id": gid, "recommendation": kind, "reason": f"why {gid}", "evidence": base}


def evaluation(*recs):
    return {"evaluated_at": "2026-12-18T10:00:00", "gates_evaluated": len(recs) + 1,
            "recommendations": list(recs) + [rec("quiet-gate", "keep")]}


def plan_of(*recs, goals=(), fn=None):
    return {e["gate_id"]: e for e in grp.build_plan(evaluation(*recs), list(goals), fn or {})}


def test_each_recommendation_gets_its_goal():
    p = plan_of(rec("a-gate", "retire"), rec("b-gate", "tighten"), rec("c-gate", "widen"),
                rec("d-gate", "inert_candidate", inert_prior_recommendation="tighten",
                    last_firing_ts="2026-09-01T00:00:00", gate_impl_modified_ts="2026-10-01T00:00:00"),
                fn={"c-gate": "a bad edit slips through"})
    assert p["a-gate"]["title"] == "Investigate: gate-retirement-eval recommends retiring a-gate"
    assert p["b-gate"]["type"] == "Idea" and "tighten" in p["b-gate"]["title"]
    assert "a bad edit slips through" in p["c-gate"]["description"]
    assert p["d-gate"]["title"] == "Investigate: gate d-gate appears inert — stale tighten recommendation"
    assert "2026-10-01" in p["d-gate"]["description"]
    assert "quiet-gate" not in p
    assert all(e["action"] == "file" and e["priority"] == "MEDIUM" for e in p.values())


def test_investigate_split_follows_the_cause_evidence():
    p = plan_of(
        rec("fault-gate", "investigate", fail_open=5,
            fail_open_recent_causes={"fault": 2, "named": 1, "unattributed": 0}),
        rec("dark-gate", "investigate", fail_open=3,
            fail_open_recent_causes={"fault": 0, "named": 0, "unattributed": 3}),
        rec("fn-gate", "investigate", meaningful_firings=0, fp_cost="low", fn_cost="high"),
        rec("legacy-gate", "investigate", fail_open=4),
    )
    assert (p["fault-gate"]["type"], p["fault-gate"]["priority"]) == ("Investigate", "HIGH")
    assert (p["dark-gate"]["type"], p["dark-gate"]["priority"]) == ("Investigate", "MEDIUM")
    assert "record no cause" in p["dark-gate"]["title"]
    assert (p["fn-gate"]["type"], p["fn-gate"]["priority"]) == ("Idea", "MEDIUM")
    assert p["legacy-gate"]["priority"] == "MEDIUM"


def test_dedup_matches_whole_gate_ids_in_open_goals_only():
    goals = [{"id": "g-1-1", "title": "Idea: tighten gate b-gate-extra trigger patterns", "status": "pending"},
             {"id": "g-1-2", "title": "Investigate: gate-retirement-eval recommends retiring a-gate",
              "status": "in-progress"}]
    p = plan_of(rec("a-gate", "retire"), rec("b-gate", "tighten"), goals=goals)
    assert p["a-gate"] == {"gate_id": "a-gate", "recommendation": "retire", "action": "skip",
                           "existing_goal": "g-1-2"}
    assert p["b-gate"]["action"] == "file"


def test_terminal_goals_do_not_block_refiling(tmp_path):
    f = tmp_path / "asps.json"
    f.write_text(json.dumps([{"id": "asp-1", "goals": [
        {"id": "g-1-1", "title": "Idea: tighten gate b-gate trigger patterns", "status": "completed"},
        {"id": "g-1-2", "title": "Idea: widen gate c-gate trigger patterns", "status": "blocked"}]}]))
    goals, note = grp.load_open_goals(str(f))
    assert [g["id"] for g in goals] == ["g-1-2"] and note is None


def test_journal_logs_evolution_events(monkeypatch, tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps(evaluation(rec("a-gate", "retire"), rec("b-gate", "tighten"),
                                        rec("k-gate", "keep"))))
    asps = tmp_path / "asps.json"
    asps.write_text("[]")
    calls = []

    def fake(name, *argv, stdin=None):
        calls.append((name, argv, json.loads(stdin)))
        return ""

    monkeypatch.setattr(grp, "_run_wrapper", fake)
    assert grp.main(["--eval-json", str(ev), "--aspirations-json", str(asps), "--journal", "--json"]) == 0
    assert [c[0] for c in calls] == ["evolution-log-append.sh"] * 2
    evts = [c[2] for c in calls]
    assert [e["event"] for e in evts] == ["gate-eval-recommendation"] * 2
    assert evts[0]["details"] == "a-gate: retire (why a-gate)"
    assert evts[1]["evaluated_at"] == "2026-12-18T10:00:00"
    assert all(len(e["date"]) == 10 for e in evts)


def test_journal_failure_exits_2(monkeypatch, tmp_path, capsys):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps(evaluation(rec("a-gate", "retire"))))
    asps = tmp_path / "asps.json"
    asps.write_text("[]")

    def boom(name, *argv, stdin=None):
        raise grp.ReadError("evolution-log-append.sh rc=1: daemon down")

    monkeypatch.setattr(grp, "_run_wrapper", boom)
    assert grp.main(["--eval-json", str(ev), "--aspirations-json", str(asps), "--journal"]) == 2
    assert capsys.readouterr().out == ""


def test_render_names_skip_and_file(capsys, tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps(evaluation(rec("a-gate", "retire"), rec("b-gate", "tighten"))))
    asps = tmp_path / "asps.json"
    asps.write_text(json.dumps([{"goals": [{"id": "g-9-9", "title": "about a-gate", "status": "pending"}]}]))
    assert grp.main(["--eval-json", str(ev), "--aspirations-json", str(asps)]) == 0
    out = capsys.readouterr().out
    assert "SKIP a-gate (retire): open goal g-9-9" in out
    assert "FILE b-gate (tighten): Idea MEDIUM" in out
    assert "journal:" not in out


def test_nothing_actionable(capsys, tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps(evaluation()))
    asps = tmp_path / "asps.json"
    asps.write_text("[]")
    assert grp.main(["--eval-json", str(ev), "--aspirations-json", str(asps)]) == 0
    assert "Nothing to file." in capsys.readouterr().out


def test_unreadable_evaluation_exits_2(capsys, tmp_path):
    assert grp.main(["--eval-json", str(tmp_path / "missing.json"), "--aspirations-json", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "cannot read" in captured.err


def test_evaluation_without_recommendations_exits_2(capsys, tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text("{}")
    assert grp.main(["--eval-json", str(ev), "--aspirations-json", str(ev)]) == 2


def test_live_world_failure_is_fatal_agent_failure_is_a_note(monkeypatch):
    def world_down(name, *argv):
        raise grp.ReadError("daemon down")
    monkeypatch.setattr(grp, "_run_wrapper", world_down)
    try:
        grp.load_open_goals(None)
    except grp.ReadError:
        pass
    else:
        raise AssertionError("world read failure must raise")

    def agent_down(name, *argv):
        if "agent" in argv:
            raise grp.ReadError("no agent")
        return json.dumps([{"goals": [{"id": "g-1-1", "title": "t", "status": "pending"}]}])
    monkeypatch.setattr(grp, "_run_wrapper", agent_down)
    goals, note = grp.load_open_goals(None)
    assert [g["id"] for g in goals] == ["g-1-1"] and "agent aspirations not checked" in note


def test_live_path_runs_the_evaluator(monkeypatch, capsys):
    calls = []

    def fake(name, *argv):
        calls.append((name, argv))
        if name == "gate-retirement-eval.sh":
            return json.dumps(evaluation(rec("a-gate", "widen")))
        return "[]"
    monkeypatch.setattr(grp, "_run_wrapper", fake)
    assert grp.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["plan"][0]["title"] == "Idea: widen gate a-gate trigger patterns"
    assert calls[0] == ("gate-retirement-eval.sh", ("--output", "json"))
