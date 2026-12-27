"""skill-curation-plan: aspirations-evolve Step 9.5's curation goals, planned by script.

Inputs come from tmp JSON files or in-memory rows, so no test reads a live
store, runs skill-evaluate or files a goal.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "skill-curation-plan.py"
CMD_SH = SCRIPTS / "skill-curation-plan.sh"

spec = importlib.util.spec_from_file_location("skill_curation_plan", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

TH = {"retirement_floor": 0.30, "min_evaluations": 5}


def rec(skill, overall, n=10, forged=True, dims=()):
    return {"skill": skill, "overall": overall, "total_evaluations": n, "forged": forged,
            "dimensions_below": [{"dimension": d, "value": 0.1} for d in dims]}


def actions(plan):
    return {e["skill"]: e["action"] for e in plan}


def test_hold_base_retire_and_improve():
    recs = [rec("few", 0.1, n=3), rec("base", 0.1, forged=False), rec("weak", 0.2),
            rec("one-dim", 0.9, dims=["efficiency"]), rec("used", 0.2)]
    skill_rows = [{"goal_id": "g-1", "skill": "/used", "status": "pending"},
                  {"goal_id": "g-2", "skill": "weak", "status": "completed"}]
    plan = m.build_plan(recs, TH, goals_rows=[], skill_rows=skill_rows)
    assert actions(plan) == {"few": "hold", "base": "base", "weak": "retire", "one-dim": "improve",
                             "used": "improve"}
    by = {e["skill"]: e for e in plan}
    assert by["weak"]["goal"]["title"] == "Retire forged skill: weak"
    assert by["one-dim"]["goal"]["title"] == "Improve forged skill: one-dim (quality 0.90; low: efficiency)"
    assert by["used"]["pending_skill_goals"] == ["g-1"]
    assert by["weak"]["goal"]["origin_signal"] == "detector:skill-curation:weak:retire"


def test_an_active_follow_up_skips_the_skill_so_retire_is_not_refiled():
    rows = [{"goal_id": "g-9", "title": "Retire forged skill: weak", "status": "pending"},
            {"goal_id": "g-8", "title": "Improve forged skill: other", "status": "completed"}]
    plan = m.build_plan([rec("weak", 0.2), rec("other", 0.2)], TH, goals_rows=rows, skill_rows=[])
    assert actions(plan) == {"weak": "skip", "other": "retire"}
    assert plan[0]["existing_goals"] == ["g-9"]


def test_render_uses_the_journal_words():
    plan = m.build_plan([rec("base", 0.1, forged=False), rec("weak", 0.2)], TH, goals_rows=[], skill_rows=[])
    text = m.render(plan, ["weak"])
    assert text.splitlines()[0].startswith("SKILL ALERT: Base skill base quality 0.10")
    assert "SKILL CURATION: RETIRE weak" in text and text.endswith("SKILL CURATION: filed 1 goal(s)")
    assert m.render([], None) == "SKILL CURATION: no underperforming skills"


def test_file_plan_sends_only_retire_and_improve(monkeypatch):
    calls = []
    monkeypatch.setattr(m.sdp, "_run_wrapper", lambda name, *a, stdin=None: calls.append((name, a, stdin)) or "")
    monkeypatch.setattr(m.sdp, "_source_for", lambda asp: "agent")
    plan = m.build_plan([rec("weak", 0.2), rec("base", 0.1, forged=False), rec("few", 0.1, n=1)], TH,
                        goals_rows=[], skill_rows=[])
    assert m.file_plan(plan, "asp-7", "2026-12-19") == ["weak"]
    assert calls[0][:2] == ("aspirations-add-goal.sh", ("--source", "agent", "asp-7"))
    assert json.loads(calls[0][2])["title"] == "Retire forged skill: weak"


def test_cli_with_files_and_read_failures(tmp_path, capsys):
    up = tmp_path / "u.json"
    up.write_text(json.dumps([rec("weak", 0.2)]))
    th = tmp_path / "t.json"
    th.write_text(json.dumps(TH))
    g = tmp_path / "g.json"
    g.write_text("[]")
    args = ["--underperforming-json", str(up), "--thresholds-json", str(th), "--goals-json", str(g),
            "--skill-goals-json", str(g)]
    assert m.main(args) == 0
    assert "SKILL CURATION: RETIRE weak" in capsys.readouterr().out
    up.write_text("{}")
    assert m.main(args) == 2
    assert m.main(["--file"]) == 2


def test_wrapper_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--aspiration" in proc.stdout
