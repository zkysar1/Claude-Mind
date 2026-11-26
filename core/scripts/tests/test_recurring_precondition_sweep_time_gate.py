"""test_recurring_precondition_sweep_time_gate.py —  regression.

recurring-precondition-sweep.py shelves a recurring goal whose structured gate
fails: it writes `last_shelved_at`, `last_shelve_reason` and `lastAchievedAt`.
goal-selector.py's recurring time gate then waits a FULL interval from that
stamp. For an `after_time` gate that is wrong: the gate already names when the
goal can run, and the shelve moves the next due time a whole interval past now.
Measured: a 1080 h roll goal gated to open 2026-11-28 was shelved 2026-11-21 and
would not have been due again until 2027-01-05, past its own 2026-12-14 deadline.

Fix under test: a closed `after_time` gate leaves the record untouched (counted
`waiting`), whatever the other gates say and wherever it sits in the list. An
open time gate, or one the evaluator cannot read, changes nothing: the other
gates shelve exactly as before.

Each behavior is pinned as a matched pair (guard-2319): the closed time gate
writes nothing AND a failing non-time gate still shelves, so "wrote nothing"
cannot be a vacuous result of the goal never being evaluated.

Hermetic in the same way as test_recurring_precondition_sweep_box_local.py: the
queue is a tmp file handed in through `_source_paths` and `_update_goal_field` is
monkeypatched, so no write reaches a store.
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

_ABSENT = str(Path(__file__).resolve().parent / "definitely-not-here-time-gate.sentinel")


def _load_sweep_module():
    spec = importlib.util.spec_from_file_location("_rps_time_gate_under_test", SWEEP_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _iso(delta_hours: float) -> str:
    return (datetime.now() + timedelta(hours=delta_hours)).replace(microsecond=0).isoformat()


def _time_gate(*, opens_in_hours: float, pid: str = "pc-time") -> dict:
    return {"type": "after_time", "anchor": _iso(opens_in_hours), "delay_seconds": 0, "id": pid}


def _state_gate(pid: str = "pc-state") -> dict:
    return {"type": "file_check", "path": _ABSENT, "condition": "exists", "id": pid}


def _recurring_goal(goal_id: str, *, preconditions=None, fire_when=None,
                    interval_hours: float = 24, last_achieved=...) -> dict:
    """A recurring goal past its time gate (48 h elapsed on a 24 h interval by default)."""
    g = {
        "id": goal_id,
        "title": "Recurring, past gate",
        "status": "pending",
        "priority": "MEDIUM",
        "recurring": True,
        "interval_hours": interval_hours,
        "achievedCount": 3,
    }
    if last_achieved is ...:
        g["lastAchievedAt"] = _iso(-48)
    elif last_achieved is not None:
        g["lastAchievedAt"] = last_achieved
    if preconditions is not None:
        g["verification"] = {"preconditions": preconditions}
    if fire_when is not None:
        g["fire_when"] = fire_when
    return g


@pytest.fixture()
def run_sweep(monkeypatch, tmp_path):
    def _run(goals: list[dict], capsys):
        queue = tmp_path / "aspirations.jsonl"
        asp = {"id": "asp-test", "title": "Test", "status": "active",
               "scope": "maintenance", "goals": goals}
        queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
        mod = _load_sweep_module()
        writes: list[tuple] = []

        def fake_update(goal_id, source, field, value, dry_run):
            writes.append((goal_id, field, value))
            return True

        monkeypatch.setattr(mod, "_update_goal_field", fake_update)
        monkeypatch.setattr(mod, "_source_paths", lambda: iter([("world", queue)]))
        monkeypatch.setattr(sys, "argv", ["recurring-precondition-sweep.py"])
        rc = mod.main()
        out = capsys.readouterr().out.splitlines()
        return rc, writes, out

    return _run


def _fields_for(writes, goal_id) -> dict:
    return {f: v for g, f, v in writes if g == goal_id}


# ── a closed time gate leaves the record untouched ─────────────────────────────


def test_closed_time_gate_on_a_never_run_long_interval_goal_writes_nothing(run_sweep, capsys):
    """The measured shape: never run, 1080 h interval, gate opens in a week."""
    rc, writes, out = run_sweep(
        [_recurring_goal("g-roll", interval_hours=1080, last_achieved=None,
                         preconditions=[_time_gate(opens_in_hours=24 * 7, pid="pc-roll-window")])],
        capsys,
    )
    assert rc == 0
    # NON-VACUITY: the goal was found and its gate evaluated.
    assert any("waiting g-roll (world)" in ln and "pc-roll-window" in ln for ln in out), out
    assert _fields_for(writes, "g-roll") == {}, (
        f"a closed after_time gate shelved the goal, moving its clock past the unlock: {writes}"
    )


def test_a_failing_state_gate_still_shelves(run_sweep, capsys):
    """Matched control: a non-time gate that fails shelves exactly as before."""
    _rc, writes, out = run_sweep([_recurring_goal("g-state", preconditions=[_state_gate()])], capsys)
    fields = _fields_for(writes, "g-state")
    assert {"lastAchievedAt", "last_shelved_at", "last_shelve_reason"} <= set(fields), writes
    assert fields["last_shelve_reason"] == "precondition:file_check", fields
    assert not any("waiting" in ln for ln in out), out


@pytest.mark.parametrize("time_first", [True, False], ids=["time-gate-first", "state-gate-first"])
def test_closed_time_gate_wins_whatever_the_list_position(run_sweep, capsys, time_first):
    """fail_fast stops at the first failure; a state gate listed first must not shelve the goal."""
    t, s = _time_gate(opens_in_hours=48), _state_gate()
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-order", preconditions=[t, s] if time_first else [s, t])], capsys)
    assert any("waiting g-order (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-order") == {}, writes


def test_closed_time_gate_in_fire_when_writes_nothing(run_sweep, capsys):
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-fw", fire_when=_time_gate(opens_in_hours=48, pid="ignored"))], capsys)
    assert any("waiting g-fw (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-fw") == {}, writes


# ── an open or unreadable time gate changes nothing ────────────────────────────


def test_open_time_gate_lets_the_state_gate_shelve(run_sweep, capsys):
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-open", preconditions=[_time_gate(opens_in_hours=-1), _state_gate()])],
        capsys,
    )
    fields = _fields_for(writes, "g-open")
    assert fields.get("last_shelve_reason") == "precondition:file_check", writes
    assert not any("waiting" in ln for ln in out), out


def test_open_time_gate_alone_lets_the_goal_fire(run_sweep, capsys):
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-fires", preconditions=[_time_gate(opens_in_hours=-1)])], capsys)
    assert _fields_for(writes, "g-fires") == {}, writes
    assert not any("waiting" in ln for ln in out), out


def test_unreadable_time_gate_keeps_the_shelve(run_sweep, capsys):
    """A bad anchor is not a known unlock time: it fails closed and shelves as before."""
    bad = {"type": "after_time", "anchor": "not-a-time", "delay_seconds": 0, "id": "pc-bad"}
    _rc, writes, out = run_sweep([_recurring_goal("g-bad", preconditions=[bad])], capsys)
    assert _fields_for(writes, "g-bad").get("last_shelve_reason") == "precondition:after_time", writes
    assert not any("waiting" in ln for ln in out), out


# ── output compatibility ───────────────────────────────────────────────────────


def test_summary_line_appends_waiting_and_keeps_the_battery_substring(run_sweep, capsys):
    """precheck-deferrable-battery greps `skipped_on_error=[1-9]`; `waiting=N` is appended only when N > 0."""
    _rc, _writes, out = run_sweep(
        [
            _recurring_goal("g-wait", preconditions=[_time_gate(opens_in_hours=48)]),
            _recurring_goal("g-state", preconditions=[_state_gate()]),
        ],
        capsys,
    )
    assert out[-1] == "[precondition-sweep] advanced=1 skipped_on_error=0 waiting=1", out


def test_a_sweep_with_only_waiting_goals_does_not_claim_none_were_found(run_sweep, capsys):
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-wait", preconditions=[_time_gate(opens_in_hours=48)])], capsys)
    assert writes == []
    assert out[-1] == "[precondition-sweep] advanced=0 skipped_on_error=0 waiting=1", out
