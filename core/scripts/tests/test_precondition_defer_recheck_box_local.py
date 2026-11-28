"""test_precondition_defer_recheck_box_local.py --  regression.

Incident (2026-11-24): a goal waiting on a coordination-board post and pinned to
ONE host by a `host_is` precondition (`box_local: true`) carried a
`precondition_unmet:` defer. The structured wait was met, yet no Body was offered
the goal and its place passed unclaimed while the pinned host's Body sat free.
The sweep under test clears a defer only when EVERY structured predicate passes on
the box that runs it, and it runs in aspirations-precheck 0.5b.3, a reducer phase:
the pin was evaluated on the reducer's box, failed at every pass, and the selector's
defer arm then hid the goal on every box, the pinned one included, until the
defer_reason_timeout_hours fail-open (120 h). A second goal in the same shape was
found in the live queue the same day.

Fix under test: a predicate declaring `box_local: true` (only a JSON true does) is
left out of the sweep's clear decision, the way recurring-precondition-sweep.py
leaves it out of its shelve decision (g-115-11190). The defer is a fleet-wide
write, so it may not rest on a verdict that depends on which box evaluated it; the
selector still evaluates every structured precondition per box at selection, so
once the defer is clear the goal is offered only where its box-local gates pass.

Coverage contract:
  1. A failing box_local pin beside passing predicates no longer holds the defer,
     whatever box the sweep runs on (the decision is the same on every box).
  2. --apply writes the clear for that goal.
  3. A failing NON-box-local predicate still holds the defer beside a pin.
  4. A goal whose predicates are ALL box_local has nothing the sweep may decide on:
     it is skipped like a free-form defer, on the pinned box as well.
  5. Only a JSON true marks a predicate box_local.
  6. The uncovered-gate guard does not count a box_local predicate as cover.
  7. Composition with goal-selector.py: before the clear the defer hides the goal
     on every box; after it the goal is offered on the pinned box and on no other.

Hermetic: the goal read and the clear write are monkeypatched (no daemon, no live
store) and the metrics log is disabled.

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_precondition_defer_recheck_box_local.py -v
"""
import datetime as dt
import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _session_telemetry  # noqa: E402


def _load_sweep():
    """Import precondition-defer-recheck.py (a hyphen in the name blocks a plain import)."""
    spec = importlib.util.spec_from_file_location(
        "precondition_defer_recheck_box_local_module",
        SCRIPT_DIR / "precondition-defer-recheck.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_sweep()

# goal-selector.py needs MIND_AGENT to import; capture-restore so the env cannot
# leak into other tests (same shape as test_goal_selector_host_pin.py).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

PINNED_BOX = "box-pinned"
REDUCER_BOX = "box-reducer"
OTHER_BOX = "box-other"

PASSES = {"type": "file_check", "id": "pc-global-ok", "condition": "exists",
          "path": str(Path(__file__).resolve())}
FAILS = {"type": "file_check", "id": "pc-global-absent", "condition": "exists",
         "path": "/nonexistent-g115-15919/absent-*.marker"}
PIN = {"type": "host_is", "id": "pc-pin", "host": PINNED_BOX, "box_local": True}
PIN_ROW = {"type": "host_is", "id": "pc-pin"}


def _on_box(monkeypatch, name):
    monkeypatch.setattr(_session_telemetry, "_machine_id", lambda: name)


def _deferred_goal(gid, preconditions, reason="precondition_unmet: fixture waiting on a board post",
                   hours_old=5.0):
    """The default reason names no goal id: a foreign id the predicates do not mention
    is an uncovered gate (g-115-10231) and would skip the goal for a reason this file
    is not about."""
    set_at = (dt.datetime.now() - dt.timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
            "skill": None, "category": "test",
            "defer_reason": reason, "defer_reason_set_at": set_at,
            "verification": {"preconditions": preconditions}}


def _run(monkeypatch, capsys, goals, apply=False):
    """Drive main() in-process. Returns (parsed JSON, [(source, goal_id) cleared]).
    The clear stub does what the daemon does to the record: defer_reason and
    defer_reason_set_at both go to None, IN PLACE on the caller's goal dict."""
    cleared = []

    def fake_read_goals(source):
        if source != "world":
            return []
        out = []
        for g in goals:
            c = dict(g)
            c["_source"] = "world"
            c["_aspiration_id"] = "asp-test"
            out.append(c)
        return out

    def fake_clear(source, goal_id):
        cleared.append((source, goal_id))
        for g in goals:
            if g["id"] == goal_id:
                g["defer_reason"] = None
                g["defer_reason_set_at"] = None
        return True, None

    monkeypatch.setattr(M, "_read_goals", fake_read_goals)
    monkeypatch.setattr(M, "_clear_defer", fake_clear)
    argv = ["precondition-defer-recheck.py", "--max-age-hours", "2", "--metrics-log", ""]
    if apply:
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    assert M.main() == 0
    return json.loads(capsys.readouterr().out), cleared


def _row(data, gid):
    rows = [d for d in data["details"] if d["goal_id"] == gid]
    assert len(rows) == 1, f"expected one detail row for {gid}: {data['details']}"
    return rows[0]


@pytest.mark.parametrize("box", [REDUCER_BOX, OTHER_BOX, PINNED_BOX])
def test_a_failing_box_local_pin_does_not_hold_the_defer_on_any_box(monkeypatch, capsys, box):
    """The incident: every other predicate passes, the pin fails on the evaluating
    box. The verdict must be the same on the pinned box and on every other."""
    _on_box(monkeypatch, box)
    data, _ = _run(monkeypatch, capsys, [_deferred_goal("g-bl-01", [dict(PASSES), dict(PIN)])])
    assert data["would_clear"] == ["g-bl-01"], data["details"]
    row = _row(data, "g-bl-01")
    assert row["action"] == "would_clear" and row["all_passed"] is True
    assert row["struct_pc_count"] == 1, "the decision set is the non-box-local predicates"
    assert row["box_local_set_aside"] == [PIN_ROW]
    assert data["skipped_free_form"] == 0


def test_apply_clears_the_defer_of_a_goal_pinned_to_another_box(monkeypatch, capsys):
    _on_box(monkeypatch, REDUCER_BOX)
    goal = _deferred_goal("g-bl-02", [dict(PASSES), dict(PIN)])
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert cleared == [("world", "g-bl-02")]
    assert data["cleared"] == 1 and _row(data, "g-bl-02")["action"] == "cleared"
    assert goal["defer_reason"] is None


@pytest.mark.parametrize("box", [REDUCER_BOX, PINNED_BOX])
def test_a_failing_global_predicate_still_holds_the_defer_beside_a_pin(monkeypatch, capsys, box):
    _on_box(monkeypatch, box)
    data, cleared = _run(monkeypatch, capsys, [_deferred_goal("g-bl-03", [dict(FAILS), dict(PIN)])],
                         apply=True)
    assert data["would_clear"] == [] and cleared == []
    row = _row(data, "g-bl-03")
    assert row["action"] == "skipped"
    assert row["reason"] == "1/1 structured predicates still failing"
    assert [f["id"] for f in row["failing_predicates"]] == ["pc-global-absent"]
    assert row["box_local_set_aside"] == [PIN_ROW]


@pytest.mark.parametrize("box", [REDUCER_BOX, PINNED_BOX])
def test_a_goal_whose_every_predicate_is_box_local_is_never_cleared(monkeypatch, capsys, box):
    """'The pin passes here' says nothing about the gate the defer text names, and
    which box the sweep runs on must not decide whether a fleet-wide write fires."""
    _on_box(monkeypatch, box)
    data, cleared = _run(monkeypatch, capsys, [_deferred_goal("g-bl-04", [dict(PIN)])], apply=True)
    assert data["would_clear"] == [] and cleared == []
    assert data["skipped_free_form"] == 1 and data["evaluated"] == 0
    row = _row(data, "g-bl-04")
    assert row["action"] == "skipped" and row["struct_pc_count"] == 0
    assert "box_local" in row["reason"]
    assert row["box_local_set_aside"] == [PIN_ROW]


@pytest.mark.parametrize("marker", ["true", "True", 1, "yes", 0, False, None])
def test_only_a_json_true_marks_a_predicate_box_local(monkeypatch, capsys, marker):
    _on_box(monkeypatch, REDUCER_BOX)
    pin = dict(PIN, box_local=marker)
    data, _ = _run(monkeypatch, capsys, [_deferred_goal("g-bl-05", [dict(PASSES), pin])])
    assert data["would_clear"] == []
    row = _row(data, "g-bl-05")
    assert row["reason"] == "1/2 structured predicates still failing"
    assert "box_local_set_aside" not in row


def test_the_uncovered_gate_guard_does_not_count_a_box_local_predicate_as_cover(monkeypatch, capsys):
    """A defer naming a foreign goal that only the set-aside predicate mentions is
    still an uncovered gate: the clear must not rest on a predicate it did not test."""
    _on_box(monkeypatch, PINNED_BOX)
    pin = dict(PIN, description="pin for the work gated on g-999-15919")
    goal = _deferred_goal("g-bl-06", [dict(PASSES), pin],
                          reason="precondition_unmet: waiting on g-999-15919 (fixture)")
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert cleared == [] and data["skipped_uncovered_gate"] == 1
    assert _row(data, "g-bl-06")["uncovered_gate_refs"] == ["g-999-15919"]


def _asps(*goals):
    return [{"id": "asp-test", "title": "Test aspiration", "status": "active",
             "scope": "sprint", "goals": list(goals)}]


def _cand_ids(asps):
    return {c["goal"]["id"] for c in
            gs.collect_candidates(asps, source="world", defer_reason_timeout_hours=120)}


def test_the_selector_offers_the_goal_only_on_the_pinned_box_once_the_sweep_clears_its_defer(
        monkeypatch, capsys):
    """Outcome 2 of  and the other half of the incident, in one run."""
    goal = _deferred_goal("g-bl-07", [dict(PASSES), dict(PIN)])
    asps = _asps(goal)
    # The frozen state: a set defer hides the goal on EVERY box, the pinned one too.
    for box in (PINNED_BOX, REDUCER_BOX):
        _on_box(monkeypatch, box)
        assert "g-bl-07" not in _cand_ids(asps), f"a set defer must hide the goal on {box}"
    # The sweep runs where the reducer is: not on the pinned box.
    _on_box(monkeypatch, REDUCER_BOX)
    _, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert cleared == [("world", "g-bl-07")]
    # The selector's own per-box evaluation of the pin now decides.
    for box, offered in ((PINNED_BOX, True), (REDUCER_BOX, False), (OTHER_BOX, False)):
        _on_box(monkeypatch, box)
        assert ("g-bl-07" in _cand_ids(asps)) is offered, box
