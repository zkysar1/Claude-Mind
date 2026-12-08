"""test_recurring_precondition_sweep_launch_failure.py -- fresh-eyes review, 2026-12-06.

recurring-precondition-sweep.py shelved a recurring goal on ANY failed gate, so a gate whose
command could not launch (rc 126/127: a missing script or interpreter) stamped a fresh
lastAchievedAt every interval. The goal never ran, yet its record read as kept, out of sight of
the starvation checks. Fix under test: a launch failure leaves the record untouched, is printed
as `unmeasured` and counted in the summary. A gate that ran and failed still shelves (the matched
pair, guard-2319), so "wrote nothing" cannot be a vacuous result of the goal never being evaluated.

Hermetic like test_recurring_precondition_sweep_time_gate.py: the queue is a tmp file handed in
through `_source_paths` and `_update_goal_field` is monkeypatched, so no write reaches a store.
The launch failure is real: bash is asked to run a gate script that does not exist (rc 127).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SWEEP_PY = CORE_SCRIPTS / "recurring-precondition-sweep.py"

sys.path.insert(0, str(CORE_SCRIPTS))

_ABSENT = str(Path(__file__).resolve().parent / "definitely-not-here-launch-failure.sentinel")
_NO_SUCH_GATE = "bash world/scripts/definitely-not-here-launch-failure-gate.sh"


def _load_sweep_module():
    spec = importlib.util.spec_from_file_location("_rps_launch_failure_under_test", SWEEP_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _iso(delta_hours: float) -> str:
    return (datetime.now() + timedelta(hours=delta_hours)).replace(microsecond=0).isoformat()


def _recurring_goal(goal_id: str, preconditions: list) -> dict:
    """A recurring goal past its time gate (48 h elapsed on a 24 h interval)."""
    return {"id": goal_id, "title": "Recurring, past gate", "status": "pending", "priority": "MEDIUM",
            "recurring": True, "interval_hours": 24, "achievedCount": 3, "lastAchievedAt": _iso(-48),
            "verification": {"preconditions": preconditions}}


@pytest.fixture()
def run_sweep(monkeypatch, tmp_path):
    def _run(goals, capsys):
        queue = tmp_path / "aspirations.jsonl"
        asp = {"id": "asp-test", "title": "Test", "status": "active", "scope": "maintenance", "goals": goals}
        queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
        mod = _load_sweep_module()
        writes = []

        def fake_update(goal_id, source, field, value, dry_run):
            writes.append((goal_id, field, value))
            return True

        monkeypatch.setattr(mod, "_update_goal_field", fake_update)
        monkeypatch.setattr(mod, "_source_paths", lambda: iter([("world", queue)]))
        monkeypatch.setattr(sys, "argv", ["recurring-precondition-sweep.py"])
        rc = mod.main()
        return rc, writes, capsys.readouterr().out.splitlines()

    return _run


def test_a_gate_that_cannot_launch_leaves_the_record_untouched(run_sweep, capsys):
    gate = {"type": "command_succeeds", "command": _NO_SUCH_GATE, "id": "pc-missing"}
    rc, writes, out = run_sweep([_recurring_goal("g-990-01", [gate])], capsys)
    assert rc == 0
    assert [w for w in writes if w[0] == "g-990-01"] == []
    line = next(x for x in out if "g-990-01" in x)
    assert "unmeasured g-990-01 (world)" in line and "pc-missing could not launch" in line, line
    assert "not shelved, clock untouched" in line
    assert out[-1].endswith("unmeasured=1"), out[-1]


def test_a_gate_that_ran_and_failed_still_shelves(run_sweep, capsys):
    gate = {"type": "file_check", "path": _ABSENT, "condition": "exists", "id": "pc-state"}
    rc, writes, out = run_sweep([_recurring_goal("g-990-02", [gate])], capsys)
    assert rc == 0
    fields = {f: v for g, f, v in writes if g == "g-990-02"}
    assert "lastAchievedAt" in fields and "last_shelved_at" in fields
    assert not any("unmeasured" in x for x in out)
