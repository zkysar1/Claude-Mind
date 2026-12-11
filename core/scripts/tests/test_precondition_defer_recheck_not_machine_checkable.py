"""test_precondition_defer_recheck_not_machine_checkable.py --  regression.

A `not_machine_checkable` predicate (and each alias of it) returns passed=True by
design (predicate.py): nothing was checked. The sweep read that as a satisfied
gate and cleared the `precondition_unmet:` defer it was holding. It must skip such
a goal instead, whatever else on the goal passes.

Hermetic: the goal read and the clear write are monkeypatched (no daemon, no live
store) and the metrics log is disabled.

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_precondition_defer_recheck_not_machine_checkable.py -v
"""
import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _load_sweep():
    """Import precondition-defer-recheck.py (a hyphen in the name blocks a plain import)."""
    spec = importlib.util.spec_from_file_location(
        "precondition_defer_recheck_nmc_module",
        SCRIPT_DIR / "precondition-defer-recheck.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_sweep()

PASSES = {"type": "file_check", "id": "pc-ok", "condition": "exists",
          "path": str(Path(__file__).resolve())}
JUDGE = {"type": "not_machine_checkable", "id": "pc-judge",
         "description": "someone has to judge this"}


def _deferred_goal(gid, preconditions):
    set_at = (dt.datetime.now() - dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
            "skill": None, "category": "test",
            "defer_reason": "precondition_unmet: fixture waiting on a judgement",
            "defer_reason_set_at": set_at,
            "verification": {"preconditions": preconditions}}


def _run(monkeypatch, capsys, goals, apply=False):
    """Drive main() in-process. Returns (parsed JSON, [goal ids cleared])."""
    cleared = []

    def fake_read_goals(source):
        if source != "world":
            return []
        return [dict(g, _source="world", _aspiration_id="asp-test") for g in goals]

    def fake_clear(source, goal_id):
        cleared.append(goal_id)
        return True, None

    monkeypatch.setattr(M, "_read_goals", fake_read_goals)
    monkeypatch.setattr(M, "_clear_defer", fake_clear)
    argv = ["precondition-defer-recheck.py", "--max-age-hours", "2", "--metrics-log", ""]
    if apply:
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    assert M.main() == 0
    return json.loads(capsys.readouterr().out), cleared


def _assert_kept(data, cleared, gid, predicate_ids):
    assert data["would_clear"] == [] and data["cleared"] == 0 and cleared == []
    row, = [d for d in data["details"] if d["goal_id"] == gid]
    assert row["action"] == "skipped"
    assert "not_machine_checkable" in row["reason"] and "g-378-18123" in row["reason"]
    assert row["unverifiable_predicate_ids"] == predicate_ids
    return row


@pytest.mark.parametrize("apply", [False, True])
def test_a_goal_with_only_an_unverifiable_predicate_is_kept(monkeypatch, capsys, apply):
    data, cleared = _run(monkeypatch, capsys, [_deferred_goal("g-nm-01", [dict(JUDGE)])],
                         apply=apply)
    row = _assert_kept(data, cleared, "g-nm-01", ["pc-judge"])
    assert "pc-judge" in row["reason"]


def test_an_unverifiable_predicate_beside_a_passing_one_keeps_the_defer(monkeypatch, capsys):
    unnamed = {k: v for k, v in JUDGE.items() if k != "id"}
    goal = _deferred_goal("g-nm-02", [dict(PASSES), unnamed])
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    row = _assert_kept(data, cleared, "g-nm-02", [None])
    assert row["struct_pc_count"] == 2 and "<no id>" in row["reason"]


@pytest.mark.parametrize("alias", ["manual", "manual_check", "manual_review",
                                   "narrative", "llm_verify"])
def test_alias_types_are_kept(monkeypatch, capsys, alias):
    goal = _deferred_goal("g-nm-03", [dict(PASSES), dict(JUDGE, type=alias)])
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    _assert_kept(data, cleared, "g-nm-03", ["pc-judge"])


def test_control_a_goal_whose_predicates_were_all_checked_still_clears(monkeypatch, capsys):
    goal = _deferred_goal("g-nm-04", [dict(PASSES), dict(PASSES, id="pc-ok-2")])
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["would_clear"] == ["g-nm-04"], data["details"]
    assert cleared == ["g-nm-04"] and data["cleared"] == 1
