"""test_recurring_precondition_sweep_shelve_one.py — the --shelve mode.

aspirations-select's STRING-PC-FAIL branch shelves a recurring goal whose
STRING precondition the model judged unmet. It used to hand-write only
lastAchievedAt, so the record carried no shelve trace and read as a genuine
close (the g-005-28 trap the sweep's own shelve already closes). The branch now
calls `recurring-precondition-sweep.py --shelve <goal-id> --source <src>`,
which applies the time gate and writes the trace before lastAchievedAt.

Hermetic: `_update_goal_field` is monkeypatched, so nothing reaches a real
store. The temp agent lives at the real PROJECT_ROOT (the sibling shelve-trace
test explains why) and MIND_AGENT is bound to it.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SWEEP_PY = CORE_SCRIPTS / "recurring-precondition-sweep.py"
SKILL = CORE_SCRIPTS.parent.parent / ".claude/skills/aspirations-select/SKILL.md"

sys.path.insert(0, str(CORE_SCRIPTS))

from _paths import agent_dir as _agent_dir  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location("_rps_shelve_one_under_test", SWEEP_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


@pytest.fixture()
def queue(monkeypatch):
    made = []

    def _make(goals):
        name = f"_shelve-one-test-{uuid.uuid4().hex[:8]}"
        monkeypatch.setenv("MIND_AGENT", name)
        adir = _agent_dir(name)
        adir.mkdir(parents=True, exist_ok=True)
        made.append(adir)
        asp = {"id": "asp-test", "title": "T", "status": "active", "goals": goals}
        (adir / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
        return adir

    yield _make
    for d in made:
        shutil.rmtree(d, ignore_errors=True)


def _goal(**kw):
    g = {"id": "g-s1", "status": "pending", "recurring": True,
         "interval_hours": 24, "lastAchievedAt": _ago(30), "achievedCount": 7}
    g.update(kw)
    return g


def _run(monkeypatch, mod, goal_id="g-s1", source="agent", extra=()):
    calls = []

    def fake(goal_id, source, field, value, dry_run):
        calls.append((goal_id, source, field, value))
        return True

    monkeypatch.setattr(mod, "_update_goal_field", fake)
    monkeypatch.setattr(sys, "argv", ["x", "--shelve", goal_id, "--source", source, *extra])
    return calls


def test_shelve_writes_trace_then_advance(monkeypatch, queue, capsys):
    queue([_goal()])
    mod = _load()
    calls = _run(monkeypatch, mod)
    assert mod.main() == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out["shelved"] is True
    assert [c[2] for c in calls] == ["last_shelved_at", "last_shelve_reason", "lastAchievedAt"]
    vals = {c[2]: c[3] for c in calls}
    assert vals["last_shelved_at"] == vals["lastAchievedAt"] == out["lastAchievedAt"]
    assert vals["last_shelve_reason"] == "precondition:string"
    assert all(c[0] == "g-s1" and c[1] == "agent" for c in calls)
    assert out["interval_hours"] == 24 and out["elapsed_hours"] >= 24


def test_time_gate_not_elapsed_writes_nothing(monkeypatch, queue, capsys):
    queue([_goal(lastAchievedAt=_ago(3))])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    out = json.loads(capsys.readouterr().out.strip())
    assert out["shelved"] is False and out["skipped"] == "time gate not elapsed"
    assert calls == []


def test_never_ran_is_not_shelved(monkeypatch, queue, capsys):
    queue([_goal(lastAchievedAt=None)])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    assert json.loads(capsys.readouterr().out.strip())["shelved"] is False
    assert calls == []


def test_interval_fallback_remind_days(monkeypatch, queue, capsys):
    # no interval_hours: remind_days 2 -> 48h gate; 30h elapsed stays unshelved
    queue([_goal(interval_hours=None, remind_days=2)])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    out = json.loads(capsys.readouterr().out.strip())
    assert out["interval_hours"] == 48 and out["shelved"] is False and calls == []


def test_interval_fallback_default_24(monkeypatch, queue, capsys):
    queue([_goal(interval_hours=None)])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    out = json.loads(capsys.readouterr().out.strip())
    assert out["interval_hours"] == 24 and out["shelved"] is True and len(calls) == 3


@pytest.mark.parametrize("kw,why", [
    ({"recurring": False}, "not recurring"),
    ({"status": "in-progress"}, "status in-progress"),
    ({"status": "completed"}, "status completed"),
])
def test_ineligible_goal_untouched(monkeypatch, queue, capsys, kw, why):
    queue([_goal(**kw)])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    out = json.loads(capsys.readouterr().out.strip())
    assert out["skipped"] == why and calls == []


def test_unknown_goal_reports_not_found(monkeypatch, queue, capsys):
    queue([_goal()])
    mod = _load()
    calls = _run(monkeypatch, mod, goal_id="g-nope")
    mod.main()
    assert json.loads(capsys.readouterr().out.strip())["skipped"] == "goal not found"
    assert calls == []


def test_never_touches_achieved_count_or_routine(monkeypatch, queue, capsys):
    queue([_goal()])
    mod = _load()
    calls = _run(monkeypatch, mod)
    mod.main()
    capsys.readouterr()
    fields = {c[2] for c in calls}
    assert not fields & {"achievedCount", "consecutive_routine", "currentStreak"}


def test_select_skill_uses_the_script_not_a_hand_write():
    text = SKILL.read_text(encoding="utf-8")
    i = text.index("SHAPE-RECURRING TRAP")
    block = text[i:text.index("remove from ranked_goals", i)]
    assert "recurring-precondition-sweep.py --shelve {goal.id} --source {goal.source}" in block
    assert "lastAchievedAt \"<now-iso>\"" not in block
    assert "aspirations-update-goal.sh" not in block
