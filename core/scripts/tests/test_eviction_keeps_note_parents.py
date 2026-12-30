"""Eviction keeps a terminal goal that a live goal still reads a note from.

A goal filed for what another left open says little more than "Read <parent>
progress_note and outcome_note" (gates/closure_evidence.py remedy_lines). Eviction
keeps an evicted record nowhere queryable, so evicting the parent left that goal
unexecutable: on 2026-11-27, 19 of 25 open ones pointed at an evicted parent.
_pointed_at keeps every goal id that a live goal's description names just before a
note field. Such a goal is born parked, so a parked one keeps its parent too.

Pure unit test of the evictor modifier and the dry-run planner, fed the goal the
close gate's own filing command makes. No store, no daemon."""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from gates.closure_evidence import evaluate, remedy_lines  # noqa: E402


def _load(mod_name, file_name):
    spec = importlib.util.spec_from_file_location(mod_name, str(SCRIPTS / file_name))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_evict = _load("aspirations_evict_completed_note_parents", "aspirations-evict-completed.py")

CUTOFF = datetime(2026, 6, 1, 12, 0, 0) - timedelta(days=45)
OLD = "2026-01-02T00:00:00"   # far past the cutoff


def _goal(gid, status, completed_at=None, **kw):
    g = {"id": gid, "status": status, "title": f"t-{gid}", "recurring": False,
         "created_at": "2026-01-01T00:00:00"}
    if completed_at:
        g["completed_at"] = completed_at
    g.update(kw)
    return g


def _carrier(parent_id, carrier_id, status="candidate"):
    """The goal the close gate's filing command makes when parent_id closes with an
    outcome not met. It is born parked."""
    parent = {"id": parent_id, "verification": {"outcomes": ["the cleanup is done"]}}
    r = evaluate(parent, "OUTCOME 1: NOT MET - the cleanup was not reached.")
    lines = remedy_lines(parent_id, r, goal=parent)
    (at,) = [i for i, ln in enumerate(lines) if "aspirations-add-goal.sh" in ln]
    g = dict(json.loads(lines[at + 1]), id=carrier_id, status=status, recurring=False,
             created_at="2026-01-01T00:00:00")
    if status == "completed":
        g["completed_at"] = OLD
    return g


def _ids(asps):
    return sorted(g["id"] for a in asps for g in a.get("goals", []))


@pytest.mark.parametrize("status", ["candidate", "pending"])
def test_an_open_carrier_keeps_its_aged_parent(status):
    asp = {"id": "asp-021", "title": "t", "goals": [
        _goal("g-021-01", "completed", completed_at=OLD),
        _goal("g-021-02", "completed", completed_at=OLD),   # control: nothing names it
        _carrier("g-021-01", "g-021-03", status),
    ]}
    out = _evict._make_evictor(CUTOFF)([asp])
    assert _ids(out) == ["g-021-01", "g-021-03"]
    assert out[0]["archived_census"]["evicted_ids"] == {"completed": ["g-021-02"]}


def test_the_parent_evicts_once_its_carrier_is_terminal():
    asp = {"id": "asp-022", "title": "t", "goals": [
        _goal("g-022-01", "completed", completed_at=OLD),
        _carrier("g-022-01", "g-022-02", status="completed"),
    ]}
    out = _evict._make_evictor(CUTOFF)([asp])
    assert _ids(out) == []


def test_a_carrier_in_another_aspiration_keeps_the_parent():
    parent_asp = {"id": "asp-023", "title": "t",
                  "goals": [_goal("g-023-01", "completed", completed_at=OLD)]}
    carrier_asp = {"id": "asp-024", "title": "t", "goals": [_carrier("g-023-01", "g-024-01")]}
    out = _evict._make_evictor(CUTOFF)([parent_asp, carrier_asp])
    assert _ids(out) == ["g-023-01", "g-024-01"]


def test_the_dry_run_plan_counts_only_what_the_evictor_removes():
    asp = {"id": "asp-025", "title": "t", "goals": [
        _goal("g-025-01", "completed", completed_at=OLD),
        _goal("g-025-02", "completed", completed_at=OLD),
        _carrier("g-025-01", "g-025-03"),
    ]}
    _report, n, _freed, violations = _evict._plan([asp], CUTOFF)
    assert (n, violations) == (1, [])


def test_a_hand_written_note_reference_keeps_the_record():
    asp = {"id": "asp-026", "title": "t", "goals": [
        _goal("g-026-01", "completed", completed_at=OLD),
        _goal("g-026-02", "completed", completed_at=OLD),
        _goal("g-026-03-b", "completed", completed_at=OLD),
        _goal("g-026-04", "completed", completed_at=OLD),
        _goal("g-026-05", "completed", completed_at=OLD),   # control: named, but no note field after it
        _goal("g-026-07", "completed", completed_at=OLD),
        _goal("g-026-06", "pending", description=(
            "Read g-026-01 progress_note and outcome_note first. The trace is in the "
            "g-026-02 outcome_note, and g-026-03-b's outcome_note names the file. See "
            "g-026-04-pr-12 review outcome_note for the fix. g-026-05 is only a sibling, "
            "and the steps already taken sit in g-026-07's progress_note.")),
    ]}
    out = _evict._make_evictor(CUTOFF)([asp])
    assert _ids(out) == ["g-026-01", "g-026-02", "g-026-03-b", "g-026-04", "g-026-06",
                         "g-026-07"]


def test_a_pointer_in_progress_note_or_verification_keeps_the_record():
    asp = {"id": "asp-027", "title": "t", "goals": [
        _goal("g-027-01", "completed", completed_at=OLD),
        _goal("g-027-02", "completed", completed_at=OLD),
        _goal("g-027-03", "completed", completed_at=OLD),   # control: only a terminal goal names it
        _goal("g-027-04", "in-progress", description="Finish the migration.",
              progress_note="Handed over: read g-027-01's outcome_note before step 2.",
              verification={"outcomes": ["The g-027-02 progress_note step list is all done."]}),
        _goal("g-027-05", "completed", completed_at=OLD,
              progress_note="Read g-027-03's outcome_note."),
    ]}
    out = _evict._make_evictor(CUTOFF)([asp])
    assert _ids(out) == ["g-027-01", "g-027-02", "g-027-04"]
