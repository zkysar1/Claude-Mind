"""Tests for chat-goal.py (chat-goal digest leg 1 and adoption census). Injected runner."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("cg", HERE.parent / "chat-goal.py")
cg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cg)


class Runner:
    def __init__(self, rc=0, out=None, rows=None):
        self.rc, self.out, self.rows, self.calls = rc, out, rows, []

    def __call__(self, script, *args, stdin=None, timeout=180):
        self.calls.append((script, args, stdin, timeout))
        if script == "aspirations-add-goal.sh":
            return self.rc, self.out if self.out is not None else json.dumps({"id": "g-310-07"}), "boom"
        return self.rc, json.dumps(self.rows) if self.rows is not None else "", "query down"


def test_file_builds_the_fixed_shape_and_files_it():
    r = Runner()
    res = cg.file_goal("asp-310", "world", "Add retry to deploy.sh", "Please add a retry to deploy.sh",
                       ["deploy.sh retries 3 times"], run=r)
    assert res == {"goal_id": "g-310-07", "origin_signal": "chat-goal:add-retry-to-deploy-sh",
                   "status": "in-progress", "filed": True}
    script, args, stdin, _ = r.calls[0]
    assert script == "aspirations-add-goal.sh" and args == ("asp-310", "--source", "world")
    goal = json.loads(stdin)
    assert goal["priority"] == "MEDIUM" and goal["participants"] == ["agent"]
    assert goal["goal_source"] == "user" and goal["status"] == "in-progress"
    assert goal["description"] == "Please add a retry to deploy.sh. Filed by the chat-goal lane (respond Step 5.0b)."
    assert goal["verification"] == {"outcomes": ["deploy.sh retries 3 times"]}


def test_file_reports_the_status_the_writer_gave_and_passes_its_words_on(capsys):
    """A request that quotes nothing the owner typed is parked. The lane said "in-progress"
    whatever the writer had answered, and threw its warning away."""
    parked = json.dumps({"id": "g-310-08", "status": "candidate"})
    res = cg.file_goal("asp-310", "world", "T", "req", ["x"], run=Runner(out=parked))
    assert res["status"] == "candidate" and res["goal_id"] == "g-310-08"
    assert capsys.readouterr().err == "boom"       # what the runner above says on stderr


def test_file_refuses_without_up_front_criteria():
    with pytest.raises(ValueError):
        cg.file_goal("asp-1", "agent", "T", "req", [], run=Runner())


def test_file_reports_a_failed_write():
    with pytest.raises(RuntimeError):
        cg.file_goal("asp-1", "agent", "T", "req", ["x"], run=Runner(rc=1))


def test_file_passes_an_override_to_the_writer():
    r = Runner()
    cg.file_goal("asp-310", "world", "T", "req", ["x"], run=r, override_duplication="distinct from g-1: it amends g-1")
    assert r.calls[0][1] == ("asp-310", "--source", "world", "--override-duplication", "distinct from g-1: it amends g-1")


def test_a_duplication_refusal_names_the_matched_goals():
    refusal = {"error": "goal_duplication_blocked", "gate_output": {"would_block": True, "checks": [
        {"name": "recent_completions", "passed": True, "matches": []},
        {"name": "pending_queue", "passed": False, "matches": [{"goal_id": "g-370-12421", "title": "Keeper of the train"}]}]}}
    with pytest.raises(RuntimeError) as e:
        cg.file_goal("asp-1", "world", "T", "req", ["x"], run=Runner(rc=1, out=json.dumps(refusal)))
    msg = str(e.value)
    assert "pending_queue matched g-370-12421 (Keeper of the train)" in msg and "--override-duplication" in msg
    assert "recent_completions" not in msg


def test_main_passes_the_override_flag(tmp_path, monkeypatch, capsys):
    req = tmp_path / "req.txt"
    req.write_text("please")
    seen = {}
    monkeypatch.setattr(cg, "file_goal", lambda *a, **k: seen.update(k) or {"filed": True})
    assert cg.main(["file", "--asp", "asp-1", "--source", "world", "--title", "T", "--request-file", str(req),
                    "--outcome", "x", "--override-duplication", "why"]) == 0
    assert seen == {"override_duplication": "why"}


def test_slug_is_bounded_and_never_empty():
    assert cg.slug("!!!") == "request"
    s = cg.slug("word " * 30)
    assert len(s) <= cg.SLUG_MAX and not s.endswith("-")


def test_census_counts_by_prefix_with_a_control():
    rows = [{"id": "g-1", "status": "completed", "origin_signal": "chat-goal:a"},
            {"id": "g-2", "status": "in-progress", "origin_signal": "chat-goal:b"},
            {"id": "g-3", "status": "pending", "origin_signal": "unblock:x"},
            {"id": "g-4", "status": "pending", "origin_signal": None}]
    r = Runner(rows=rows)
    res = cg.census(run=r)
    assert res["goals_scanned"] == 4 and res["hits"] == 2 and res["control_hits"] == 1
    assert res["by_status"] == {"completed": 1, "in-progress": 1} and res["verdict"] == "counted"
    script, args, _, timeout = r.calls[0]
    assert script == "aspirations-query.sh" and "--full" in args and "completed" in args[1]
    assert "--goal-field" not in args and timeout == 600


def test_census_zero_reads_against_the_control():
    live = cg.census(run=Runner(rows=[{"status": "pending", "origin_signal": "unblock:x"}]))
    assert live["verdict"] == "zero-with-live-control"
    dead = cg.census(run=Runner(rows=[]))
    assert dead["verdict"] == "zero-control-dead"


def test_census_refuses_an_unreadable_answer():
    with pytest.raises(RuntimeError):
        cg.census(run=Runner(rc=1))
    with pytest.raises(RuntimeError):
        cg.census(run=Runner(rows={"not": "a list"}))


def test_main_exits_1_on_a_dead_control(monkeypatch, capsys):
    monkeypatch.setattr(cg, "census", lambda p, c: {"verdict": "zero-control-dead"})
    assert cg.main(["census"]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "zero-control-dead"
