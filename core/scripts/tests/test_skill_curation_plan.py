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


# --quality-bar: Step 9.5's quality-bar tightening. Reads are injected and the write goes
# through the real meta-guarded-set.guarded_set with an injected runner, so no test runs a
# wrapper or touches a strategy file.
mspec = importlib.util.spec_from_file_location("meta_guarded_set_t", SCRIPTS / "meta-guarded-set.py")
mgs = importlib.util.module_from_spec(mspec)
mspec.loader.exec_module(mgs)


def reader(report=None, threshold=0.5, fail=None):
    calls = []

    def read(name, *args):
        calls.append((name, args))
        if fail == name:
            raise m.ReadError(f"{name} rc=1: boom")
        if name == "skill-evaluate.sh":
            return json.dumps(report if report is not None else
                              {"summary": {"avg_overall": 0.9706, "total_skills_evaluated": 12}})
        return json.dumps(threshold) + "\n"
    read.calls = calls
    return read


def guard_runner(cooldown=(), dead_end=None, set_rc=0):
    calls = []

    def run(script, *args):
        calls.append((script, args))
        if script == "meta-backpressure.sh":
            return 0, json.dumps({"in_cooldown": list(cooldown), "cooldown_window": 20}), ""
        if script == "meta-dead-ends.sh" and args[0] == "check":
            return 0, json.dumps({"blocked": bool(dead_end), "matches": [dead_end] if dead_end else []}), ""
        if script == "meta-dead-ends.sh":
            return 0, "", ""
        return set_rc, "", "" if set_rc == 0 else "write refused"
    run.calls = calls
    return run


def setter_with(run):
    return lambda *a: mgs.guarded_set(*a, run=run)


def test_quality_bar_met_writes_through_the_guard():
    run = guard_runner()
    qb = m.quality_bar(read=reader(), setter=setter_with(run))
    assert qb["verdict"] == "met" and qb["write"]["result"] == "set"
    assert ("meta-set.sh", ("skill-quality-strategy.yaml", "review_threshold", "0.60",
                            "--reason", "Average quality 0.9706 supports higher bar")) in run.calls
    assert qb["compared"] == {"avg_overall": 0.9706, "total_skills_evaluated": 12, "review_threshold": 0.5}
    assert qb["line"] == ("SKILL CURATION: quality-bar: met (avg_overall 0.9706 > 0.80: yes; "
                          "total_skills_evaluated 12 >= 5: yes; review_threshold 0.5 < 0.60: yes): "
                          "set skill-quality-strategy.yaml review_threshold = 0.60")


def test_quality_bar_not_met_writes_nothing():
    for report, threshold, stop in (
            ({"summary": {"avg_overall": 0.80, "total_skills_evaluated": 12}}, 0.5, "avg_overall 0.8 > 0.80: no"),
            ({"summary": {"avg_overall": 0.95, "total_skills_evaluated": 4}}, 0.5, "4 >= 5: no"),
            (None, 0.6, "review_threshold 0.6 < 0.60: no")):
        run, read = guard_runner(), reader(report, threshold)
        qb = m.quality_bar(read=read, setter=setter_with(run))
        assert qb["verdict"] == "not met" and stop in qb["line"] and "write" not in qb
        assert run.calls == []
    # the strategy is read only when the report clears the bar, as the skill did
    read = reader({"summary": {"avg_overall": 0.5, "total_skills_evaluated": 12}})
    m.quality_bar(read=read, setter=setter_with(guard_runner()))
    assert [c[0] for c in read.calls] == ["skill-evaluate.sh"]


def test_quality_bar_unreadable_input_is_not_evaluated_and_writes_nothing():
    cases = [reader(fail="skill-evaluate.sh"), reader(fail="meta-read.sh"),
             reader({"summary": {"avg_overall": "high", "total_skills_evaluated": 12}}),
             reader({"summary": {"avg_overall": 0.9, "total_skills_evaluated": True}}),
             reader({"skills": {}}), reader([]), reader(threshold=None), reader(threshold="0.5")]
    for read in cases:
        run = guard_runner()
        qb = m.quality_bar(read=read, setter=setter_with(run))
        assert qb["verdict"] == "not evaluated", qb
        assert qb["line"].startswith("SKILL CURATION: quality-bar: not evaluated (")
        assert "not met" not in qb["line"] and "write" not in qb and run.calls == []
    bad = m.quality_bar(read=lambda *a: "not json", setter=setter_with(guard_runner()))
    assert bad["verdict"] == "not evaluated" and "not JSON" in bad["line"]


def test_quality_bar_guard_refusing_the_write():
    de = {"id": "de-004", "failure_pattern": "Rolled back 2 times"}
    run = guard_runner(dead_end=de)
    qb = m.quality_bar(read=reader(), setter=setter_with(run))
    assert qb["verdict"] == "met" and qb["write"]["result"] == "blocked-dead-end"
    assert qb["line"].endswith(": blocked-dead-end de-004: Rolled back 2 times")
    assert "meta-set.sh" not in [s for s, _ in run.calls]
    cd = {"strategy_file": "skill-quality-strategy.yaml", "field": "review_threshold", "goals_since_rollback": 3}
    run = guard_runner(cooldown=[cd])
    qb = m.quality_bar(read=reader(), setter=setter_with(run))
    assert qb["write"]["result"] == "blocked-cooldown" and "meta-set.sh" not in [s for s, _ in run.calls]
    run = guard_runner(set_rc=1)
    assert m.quality_bar(read=reader(), setter=setter_with(run))["line"].endswith(": set-failed rc=1")

    def boom(*a):
        raise TimeoutError
    qb = m.quality_bar(read=reader(), setter=boom)
    assert qb["write"]["result"] == "raised" and "outcome unknown" in qb["line"]


def test_cli_quality_bar_is_opt_in_and_keeps_the_exit_code(tmp_path, capsys, monkeypatch):
    up = tmp_path / "u.json"
    up.write_text("[]")
    th = tmp_path / "t.json"
    th.write_text(json.dumps(TH))
    args = ["--underperforming-json", str(up), "--thresholds-json", str(th)]
    read = reader()
    monkeypatch.setattr(m.sdp, "_run_wrapper", lambda name, *a, stdin=None: read(name, *a))
    run = guard_runner(dead_end={"id": "de-004", "failure_pattern": "Rolled back 2 times"})
    real_load = m._load
    monkeypatch.setattr(m, "_load", lambda name, file: type("M", (), {
        "guarded_set": staticmethod(setter_with(run)), "line": staticmethod(mgs.line)})
        if file == "meta-guarded-set.py" else real_load(name, file))
    assert m.main(args) == 0
    assert capsys.readouterr().out == "SKILL CURATION: no underperforming skills\n" and read.calls == []
    assert m.main(args + ["--json"]) == 0
    assert "quality_bar" not in json.loads(capsys.readouterr().out)
    assert m.main(args + ["--quality-bar"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "SKILL CURATION: no underperforming skills"
    assert lines[1].startswith("SKILL CURATION: quality-bar: met (") and lines[1].endswith("de-004: Rolled back 2 times")
    assert m.main(args + ["--quality-bar", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["quality_bar"]["write"]["result"] == "blocked-dead-end"
    monkeypatch.setattr(m.sdp, "_run_wrapper", reader(fail="skill-evaluate.sh"))
    assert m.main(args + ["--quality-bar"]) == 0
    assert "quality-bar: not evaluated (skill-evaluate.sh rc=1" in capsys.readouterr().out
    up.write_text("{}")  # a plan that cannot be read still exits 2, and the bar does not run
    assert m.main(args + ["--quality-bar"]) == 2
    assert "quality-bar" not in capsys.readouterr().out


def test_evolve_step_9_5_calls_the_flag_and_keeps_the_by_hand_fallback():
    text = (SCRIPTS.parents[1] / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md").read_text(encoding="utf-8")
    assert "Bash: skill-curation-plan.sh --aspiration {evolve_asp} --file --quality-bar" in text
    tail = text[text.index("# Quality bar tightening"):text.index("### Skill Discovery Audit")]
    for s in ('"not evaluated"', "Bash: skill-evaluate.sh report", "summary.avg_overall > 0.80",
              "summary.total_skills_evaluated >= 5", "--field review_threshold --json", "IF < 0.60"):
        assert s in tail, s
    doc = CMD_PY.read_text(encoding="utf-8")
    assert "DEAD-END GUARD (g-115-4938, 2026-08-04)" in doc and "de-004" in doc
