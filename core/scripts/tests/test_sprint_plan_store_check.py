"""sprint-plan-store-check: /sprint-planning Phase 5 step 1 as one read.

Every store read is replaced: run() takes the query function, and main() is
driven with the module's _query monkeypatched. No test reads the live store.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "sprint-plan-store-check.py"
CMD_SH = SCRIPTS / "sprint-plan-store-check.sh"
SKILL = REPO / ".claude" / "skills" / "sprint-planning" / "SKILL.md"

spec = importlib.util.spec_from_file_location("sprint_plan_store_check", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def table(rows_by_goal):
    def q(gid):
        v = rows_by_goal[gid]
        if isinstance(v, Exception):
            raise v
        return v
    return q


ROW = {"id": "g-1-1", "status": "pending", "priority": "HIGH", "intended_agent": "alpha",
       "defer_reason": None}


def test_matching_row_is_ok():
    r = m.run([{"goal": "g-1-1", "priority": "HIGH", "intended_agent": "alpha"}], table({"g-1-1": [ROW]}))
    assert r == [{"goal": "g-1-1", "verdict": "OK", "problems": []}]


def test_field_mismatch_fails_and_names_both_values():
    row = dict(ROW, priority="MEDIUM", intended_agent="either")
    r = m.run([{"goal": "g-1-1", "priority": "HIGH", "intended_agent": "alpha"}], table({"g-1-1": [row]}))
    assert r[0]["verdict"] == "FAIL"
    assert "priority is MEDIUM (plan: HIGH)" in r[0]["problems"]
    assert "intended_agent is either (plan: alpha)" in r[0]["problems"]


def test_live_defer_fails_unless_the_plan_names_it():
    row = dict(ROW, defer_reason="precondition_unmet: waiting on the window")
    r = m.run([{"goal": "g-1-1", "priority": "HIGH"}], table({"g-1-1": [row]}))
    assert r[0]["verdict"] == "FAIL" and r[0]["problems"][0].startswith("defer_reason is live")
    # control: an entry that names defer_reason compares it like any other field
    r = m.run([{"goal": "g-1-1", "defer_reason": "precondition_unmet: waiting on the window"}],
              table({"g-1-1": [row]}))
    assert r[0]["verdict"] == "OK"


def test_superseded_stub_is_dropped_and_two_live_rows_are_ambiguous():
    stub = dict(ROW, status="superseded", priority="LOW")
    r = m.run([{"goal": "g-1-1", "priority": "HIGH"}], table({"g-1-1": [stub, ROW]}))
    assert r[0]["verdict"] == "OK"
    r = m.run([{"goal": "g-1-1", "priority": "HIGH"}], table({"g-1-1": [ROW, dict(ROW)]}))
    assert r[0]["verdict"] == "AMBIGUOUS"
    r = m.run([{"goal": "g-1-1", "priority": "HIGH"}], table({"g-1-1": [stub]}))
    assert r[0]["verdict"] == "MISSING"


def test_exit_codes_unreadable_wins_over_fail():
    plan = [{"goal": "g-1-1", "priority": "HIGH"}, {"goal": "g-2-1", "priority": "HIGH"}]
    ok = m.run(plan, table({"g-1-1": [ROW], "g-2-1": [dict(ROW, id="g-2-1")]}))
    assert m.summarize(ok)[1] == 0
    fail = m.run(plan, table({"g-1-1": [ROW], "g-2-1": [dict(ROW, priority="LOW")]}))
    assert m.summarize(fail)[1] == 1
    unread = m.run(plan, table({"g-1-1": m.Unreadable("rc=1"), "g-2-1": [dict(ROW, priority="LOW")]}))
    assert m.summarize(unread)[1] == 3
    assert unread[0]["verdict"] == "UNREADABLE"


def test_malformed_plan_is_a_usage_error(tmp_path, capsys):
    for bad in ("{}", "[]", '[{"priority": "HIGH"}]', '[{"goal": "g-1-1"}]', "not json"):
        f = tmp_path / "plan.json"
        f.write_text(bad, encoding="utf-8")
        assert m.main(["--plan", str(f)]) == 2


def test_main_text_output(tmp_path, monkeypatch, capsys):
    f = tmp_path / "plan.json"
    f.write_text(json.dumps([{"goal": "g-1-1", "priority": "HIGH"}]), encoding="utf-8")
    monkeypatch.setattr(m, "_query", table({"g-1-1": [dict(ROW, priority="LOW")]}))
    assert m.main(["--plan", str(f)]) == 1
    out = capsys.readouterr().out
    assert "FAIL       g-1-1: priority is LOW (plan: HIGH)" in out
    assert "PLAN-VS-STORE (read " in out and "1 named, 1 FAIL" in out


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--plan" in proc.stdout


def test_skill_phase5_calls_the_check():
    text = SKILL.read_text(encoding="utf-8")
    p5 = text[text.index("## Phase 5: Publish"):]
    assert "bash core/scripts/sprint-plan-store-check.sh --plan" in p5
