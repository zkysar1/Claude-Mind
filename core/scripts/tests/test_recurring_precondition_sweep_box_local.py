"""test_recurring_precondition_sweep_box_local.py —  regression.

recurring-precondition-sweep.py shelves a recurring goal whose structured
precondition fails: it writes `last_shelved_at`, `last_shelve_reason` and
`lastAchievedAt` on the goal record. The world queue is SHARED by every box, so
a sweep running on a box that can NEVER satisfy a box-local gate (a hostname
test, a local daemon, a local file tree) used to shelve the goal anyway and
restart the clock for the one box that can run it. Measured on a goal gated to a
single home box: its shelve trace was rewritten every interval by boxes that were
never eligible, which also hid that no eligible box was running it.

Fix under test: a predicate that declares `box_local: true` says its verdict
depends on WHICH box evaluates it. When one fails here the sweep leaves the goal
untouched. Predicates without the marker keep the shelve behavior, so the
anti-inflation contract still holds on a box that COULD run the goal.

Each behavior is pinned as a matched pair (guard-2319): the marked failure writes
nothing AND the same failure without the marker still shelves, so "wrote nothing"
cannot be a vacuous result of the goal never being discovered.

Hermetic: the queue is a tmp file handed to the sweep through `_source_paths`
(the real world queue is never read) and `_update_goal_field` is monkeypatched,
so no write of any kind reaches a store. DELIBERATELY pytest-VISIBLE (top-level
`def test_`), like test_recurring_precondition_sweep_shelve_trace.py.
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

# A path that certainly exists (this test file) and ones that certainly do not.
_PRESENT = str(Path(__file__).resolve())
_ABSENT_BOX = str(Path(__file__).resolve().parent / "definitely-not-here-box-local.sentinel")
_ABSENT_STATE = str(Path(__file__).resolve().parent / "definitely-not-here-state.sentinel")


def _load_sweep_module():
    """Import the hyphenated sweep script under a clean module name."""
    spec = importlib.util.spec_from_file_location("_rps_box_local_under_test", SWEEP_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _hours_ago_iso(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _gate(path: str, *, pid: str, box_local=None) -> dict:
    g = {"type": "file_check", "path": path, "condition": "exists", "id": pid}
    if box_local is not None:
        g["box_local"] = box_local
    return g


def _recurring_goal(goal_id: str, *, preconditions=None, fire_when=None) -> dict:
    """A recurring goal already past its time gate (48h elapsed on a 24h interval)."""
    g = {
        "id": goal_id,
        "title": "Recurring, past gate",
        "status": "pending",
        "priority": "MEDIUM",
        "recurring": True,
        "interval_hours": 24,
        "lastAchievedAt": _hours_ago_iso(48),
        "achievedCount": 91,
        "last_outcome_origin": "genuine",
    }
    if preconditions is not None:
        g["verification"] = {"preconditions": preconditions}
    if fire_when is not None:
        g["fire_when"] = fire_when
    return g


@pytest.fixture()
def run_sweep(monkeypatch, tmp_path):
    """Run main() over a tmp queue holding `goals`; return (rc, writes, stdout lines)."""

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


# ── outcome 1: a box that cannot satisfy a box-local gate must not shelve ──────


def test_failing_box_local_precondition_writes_nothing(run_sweep, capsys):
    """The defect: a box-local gate fails here, and the shared record was rewritten anyway."""
    rc, writes, out = run_sweep(
        [_recurring_goal("g-box", preconditions=[
            _gate(_ABSENT_BOX, pid="pc-box", box_local=True)])],
        capsys,
    )
    assert rc == 0
    # NON-VACUITY: the goal was discovered, past its gate, and evaluated. Without
    # this the empty write list below is also what "never found it" looks like.
    assert any("ineligible g-box (world)" in ln and "pc-box" in ln for ln in out), out
    assert _fields_for(writes, "g-box") == {}, (
        "a box-local gate failed on this box, yet the sweep wrote to the shared "
        f"record: {writes}"
    )


def test_same_failure_without_the_marker_is_still_shelved(run_sweep, capsys):
    """The matched control: the SAME failing gate, untagged, shelves exactly as before."""
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-plain", preconditions=[_gate(_ABSENT_BOX, pid="pc-plain")])],
        capsys,
    )
    fields = _fields_for(writes, "g-plain")
    assert {"lastAchievedAt", "last_shelved_at", "last_shelve_reason"} <= set(fields), writes
    assert fields["last_shelve_reason"] == "precondition:file_check", fields
    assert not any("ineligible" in ln for ln in out), out


@pytest.mark.parametrize("box_first", [True, False], ids=["box-gate-first", "state-gate-first"])
def test_box_local_failure_wins_whatever_the_list_position(run_sweep, capsys, box_first):
    """Under fail_fast a state gate listed FIRST fails first and would be shelved from the
    wrong box; the box-local gates are evaluated before every other gate."""
    box = _gate(_ABSENT_BOX, pid="pc-box", box_local=True)
    state = _gate(_ABSENT_STATE, pid="pc-state")
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-order", preconditions=[box, state] if box_first else [state, box])],
        capsys,
    )
    assert any("ineligible g-order (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-order") == {}, writes


def test_failing_box_local_fire_when_writes_nothing(run_sweep, capsys):
    """fire_when is copied and gets a sentinel id before evaluation; the marker must survive the copy."""
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-fw", fire_when=_gate(_ABSENT_BOX, pid="ignored", box_local=True))],
        capsys,
    )
    assert any("ineligible g-fw (world)" in ln for ln in out), out
    assert _fields_for(writes, "g-fw") == {}, writes


# ── outcome 2: a box that COULD run the goal still shelves it ──────────────────


def test_passing_box_local_gate_does_not_stop_the_state_shelve(run_sweep, capsys):
    """The anti-inflation contract: this box is eligible (box gate passes) and the state
    gate fails, so the goal is shelved, trace first, advance last."""
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-eligible", preconditions=[
            _gate(_PRESENT, pid="pc-box", box_local=True),
            _gate(_ABSENT_STATE, pid="pc-state"),
        ])],
        capsys,
    )
    order = [f for g, f, _v in writes if g == "g-eligible"]
    assert {"lastAchievedAt", "last_shelved_at", "last_shelve_reason"} <= set(order), writes
    assert order.index("last_shelved_at") < order.index("lastAchievedAt"), order
    assert _fields_for(writes, "g-eligible")["last_shelve_reason"] == "precondition:file_check"
    assert not any("ineligible" in ln for ln in out), out


def test_passing_box_local_gate_alone_lets_the_goal_fire(run_sweep, capsys):
    """Only a box-local gate, and it passes: nothing fails, so nothing is written."""
    _rc, writes, _out = run_sweep(
        [_recurring_goal("g-fires", preconditions=[_gate(_PRESENT, pid="pc-box", box_local=True)])],
        capsys,
    )
    assert _fields_for(writes, "g-fires") == {}, writes


@pytest.mark.parametrize("marker", [False, "false", "true"], ids=repr)
def test_only_a_json_true_marks_a_gate_box_local(run_sweep, capsys, marker):
    """Strict `is True`: a stray string or falsy value must not switch the safety shelve off."""
    _rc, writes, out = run_sweep(
        [_recurring_goal("g-strict", preconditions=[
            _gate(_ABSENT_BOX, pid="pc-box", box_local=marker)])],
        capsys,
    )
    assert "last_shelved_at" in _fields_for(writes, "g-strict"), (marker, writes)
    assert not any("ineligible" in ln for ln in out), out


# ── output compatibility ───────────────────────────────────────────────────────


def test_summary_line_counts_ineligible_and_keeps_the_battery_substring(run_sweep, capsys):
    """precheck-deferrable-battery greps `skipped_on_error=[1-9]` in this output; the
    summary keeps that substring and only appends ` ineligible=N` when N > 0."""
    _rc, _writes, out = run_sweep(
        [
            _recurring_goal("g-box", preconditions=[
                _gate(_ABSENT_BOX, pid="pc-box", box_local=True)]),
            _recurring_goal("g-plain", preconditions=[_gate(_ABSENT_STATE, pid="pc-plain")]),
        ],
        capsys,
    )
    assert out[-1] == "[precondition-sweep] advanced=1 skipped_on_error=0 ineligible=1", out


def test_summary_line_is_unchanged_when_nothing_is_ineligible(run_sweep, capsys):
    _rc, _writes, out = run_sweep(
        [_recurring_goal("g-plain", preconditions=[_gate(_ABSENT_STATE, pid="pc-plain")])],
        capsys,
    )
    assert out[-1] == "[precondition-sweep] advanced=1 skipped_on_error=0", out


def test_quiet_sweep_keeps_the_no_goals_line(run_sweep, capsys):
    _rc, writes, out = run_sweep([], capsys)
    assert writes == []
    assert out[-1] == (
        "[precondition-sweep] no recurring goals with failing preconditions past their time gate"
    ), out
