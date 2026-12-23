"""pq-surface: /respond Step 4b's pending-question groups from one read.

Pins the grouping (priority-review, fresh-eyes-review, everything else in the
reader's order), non-pending rows dropped, a reader error or non-list output as
an error, that the reader is called once with --status pending, and that respond
uses the script instead of three reads. --user-goals: a listed question's
carrier goal leaves the user-goal list and every other goal stays, reader
warnings are passed through, and an unreadable goal store is `null` with exit 3,
never an empty list. Both legs run through an injected runner. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("pqs", SCRIPTS / "pq-surface.py")
pqs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pqs)


def test_grouping():
    rows = [{"id": "q1", "type": "priority-review", "status": "pending"},
            {"id": "q2", "type": "fresh-eyes-review", "status": "pending"},
            {"id": "q3", "type": "decision", "status": "pending"},
            {"id": "q4", "status": "pending"},
            {"id": "q5", "type": "decision", "status": "answered"},
            "junk"]
    out = pqs.group(rows)
    assert [r["id"] for r in out["priority_review"]] == ["q1"]
    assert [r["id"] for r in out["fresh_eyes"]] == ["q2"]
    assert [r["id"] for r in out["others"]] == ["q3", "q4"]


def test_one_read_and_errors(monkeypatch, capsys, tmp_path):
    calls = []
    monkeypatch.setattr(pqs.subprocess, "run", lambda cmd, **k: calls.append(cmd) or SimpleNamespace(
        returncode=0, stdout=json.dumps([{"id": "q1", "type": "x", "status": "pending"}]), stderr=""))
    assert pqs.main([]) == 0
    assert json.loads(capsys.readouterr().out)["others"][0]["id"] == "q1"
    assert len(calls) == 1 and "--status" in calls[0] and "pending" in calls[0]
    monkeypatch.setattr(pqs.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="PyYAML missing"))
    assert pqs.main([]) == 2
    assert "PyYAML" in json.loads(capsys.readouterr().out)["error"]
    f = tmp_path / "r.json"
    f.write_text("{}")
    assert pqs.main(["--rows-file", str(f)]) == 2


def test_respond_uses_one_call():
    skill = (REPO / ".claude/skills/respond/SKILL.md").read_text(encoding="utf-8")
    assert skill.count("bash core/scripts/pq-surface.sh") == 1
    assert "pending-questions-read.sh --type priority-review" not in skill
    assert "pending-questions-read.sh --type fresh-eyes-review" not in skill


# --- --user-goals: the question / user-goal join (inventory item 396) --------

def _goal(gid, priority="MEDIUM", status="pending"):
    return {"goal_id": gid, "id": gid, "status": status, "priority": priority,
            "participants": ["agent", "user"], "title": f"title {gid}"}


def _runner(pq_rows, goal_rows=None, *, pq_err="", goal_rc=0, goal_out=None):
    """Answers both legs by the script each argv names; records which ran."""
    calls = []

    def run(cmd, **_k):
        script = next(str(c) for c in cmd if str(c).endswith(".sh"))
        calls.append(Path(script).name)
        if script.endswith("pending-questions-read.sh"):
            return SimpleNamespace(returncode=0, stdout=json.dumps(pq_rows), stderr=pq_err)
        assert script.endswith("aspirations-query.sh"), script
        out = goal_out if goal_out is not None else json.dumps(goal_rows or [])
        return SimpleNamespace(returncode=goal_rc, stdout=out, stderr="daemon down" if goal_rc else "")
    return run, calls


QUESTIONS = [{"id": "q1", "type": "decision", "status": "pending", "carrier_goal": "g-1-02"},
             {"id": "q2", "type": "priority-review", "status": "pending", "carrier_goal": "g-1-03"},
             {"id": "q3", "type": "decision", "status": "pending"}]


def test_a_question_carrier_is_dropped_and_other_user_goals_stay(monkeypatch, capsys):
    goals = [_goal("g-1-01"), _goal("g-1-02"), _goal("g-1-03", priority="HIGH"),
             _goal("g-1-04", status="completed")]
    run, calls = _runner(QUESTIONS, goals)
    monkeypatch.setattr(pqs.subprocess, "run", run)
    assert pqs.main(["--user-goals"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [g["goal_id"] for g in out["user_goals"]] == ["g-1-01"]
    assert out["user_goal_count"] == 1 and out["user_goals_returned"] == 4  # the completed row is left out, and it shows
    assert out["carriers_dropped"] == ["g-1-03", "g-1-02"]  # the recap's HIGH -> LOW order
    assert [r["id"] for r in out["others"]] == ["q1", "q3"]
    assert [r["id"] for r in out["priority_review"]] == ["q2"]
    assert calls == ["pending-questions-read.sh", "aspirations-query.sh"]
    assert "pq_warnings" not in out


def test_a_carrier_whose_question_is_not_listed_stays():
    groups = pqs.group([{"id": "q9", "status": "answered", "carrier_goal": "g-1-01"}])
    out = pqs.join_user_goals(groups, [{"goal_id": "g-1-01"}, {"goal_id": "g-1-05"}])
    assert [g["goal_id"] for g in out["user_goals"]] == ["g-1-01", "g-1-05"]
    assert out["carriers_dropped"] == [] and out["user_goal_count"] == 2


@pytest.mark.parametrize("kw", [{"goal_rc": 1}, {"goal_out": "not json"},
                                {"goal_out": '{"error": "x"}'}, {"goal_out": "  "},
                                {"goal_out": '["junk"]'}])
def test_an_unreadable_user_goal_leg_is_null_and_exit_3_with_the_groups_intact(monkeypatch, capsys, kw):
    run, _calls = _runner(QUESTIONS, **kw)
    monkeypatch.setattr(pqs.subprocess, "run", run)
    assert pqs.main(["--user-goals"]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["user_goals"] is None and out["user_goals_error"]
    assert "user_goal_count" not in out and "carriers_dropped" not in out and "user_goals_returned" not in out
    assert [r["id"] for r in out["others"]] == ["q1", "q3"]
    assert [r["id"] for r in out["priority_review"]] == ["q2"]


def test_an_unreadable_question_leg_exits_2_before_the_goal_read(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(pqs.subprocess, "run", lambda cmd, **k: calls.append(cmd) or SimpleNamespace(
        returncode=2, stdout="", stderr="PyYAML missing"))
    assert pqs.main(["--user-goals"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert len(calls) == 1


def test_both_reads_fit_the_time_a_bash_call_gets():
    """120 s is the tool's default. Past it the call is moved to the background and the groups are not printed."""
    assert pqs.TIMEOUT + pqs.USER_GOALS_TIMEOUT < 120


def test_reader_warnings_are_passed_through_not_swallowed(monkeypatch, capsys):
    warn = "[pending-questions-read] goal store unreadable (x) — question goals are NOT in this result"
    run, _calls = _runner(QUESTIONS[2:], [_goal("g-1-02")], pq_err="noise\n" + warn + "\n")
    monkeypatch.setattr(pqs.subprocess, "run", run)
    assert pqs.main(["--user-goals"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["pq_warnings"] == [warn]
    assert [g["goal_id"] for g in out["user_goals"]] == ["g-1-02"]  # not dropped: its question is unread


def test_without_the_flag_the_goal_store_is_not_read(monkeypatch, capsys):
    run, calls = _runner(QUESTIONS, [_goal("g-1-01")])
    monkeypatch.setattr(pqs.subprocess, "run", run)
    assert pqs.main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "user_goals" not in out and calls == ["pending-questions-read.sh"]


def test_respond_reads_user_goals_from_the_join():
    skill = (REPO / ".claude/skills/respond/SKILL.md").read_text(encoding="utf-8")
    assert "bash core/scripts/pq-surface.sh --user-goals" in skill
    block = skill[skill.index("### User Goal Reminders"):skill.index("## Step 4c")]
    assert all(key in block for key in ("`user_goals`", "`null`", "`error`", "`pq_warnings`"))
    assert "Run `open-user-goals.sh`" not in block and "Drop a question's" not in block
