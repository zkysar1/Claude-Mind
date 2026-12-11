"""Tests for detector-audit-resolution-sweep.py + _detector_audit_registry.py
(g-115-13452, finding [2] of g-115-10258 / g-001-869).

The defect: two detector producers (reason-less-blocked-check.py,
cadence-stale-canary.py) file Investigate goals with a lifecycle nothing ever
closes, because the two existing auto-close sweeps each key on ONE producer's
exact signal. The fix is a REGISTRY keyed on each detector's exact producer
signal (option (a) of the finding) plus a sweep that closes a detector-filed
audit when that detector's OWN resolution measurement reports the condition
cleared.

These tests pin the four properties the outcome names:

  1. A stale reason-less audit CLOSES when the detector reports zero
     (reason_less_count == 0).
  2. An unrelated 'Investigate:' goal STAYS OPEN — the sweep never matches
     title prose, only the registry's exact origin_signal keys.
  3. A stale cadence audit CLOSES when its cadence check no longer FIREs.
  4. FAIL-CLOSED: an unmeasurable resolution measurement closes NOTHING and
     is surfaced in `unmeasurable`.

Pattern: importlib + sys.path shape as test_completed_not_committed_sweep.py
(the script name has hyphens, so it cannot be a plain `import`). The queue
read and the detectors are INJECTED, so the eligibility ladder, the exact-match
rule and the fail-closed branch are unit-testable with zero daemon/spawn.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
SWEEP = SCRIPTS / "detector-audit-resolution-sweep.py"
REGISTRY = SCRIPTS / "_detector_audit_registry.py"


def _import(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(SCRIPTS))
sweep = _import("detector_audit_resolution_sweep", SWEEP)
registry = _import("_detector_audit_registry", REGISTRY)


# --- fixtures ---------------------------------------------------------------

def _reason_less_audit(gid="g-999-0001", status="pending", note=""):
    """A reason-less-blocked audit goal: exact producer origin_signal."""
    return {
        "id": gid,
        "status": status,
        "origin_signal": registry.REASON_LESS_ORIGIN_SIGNAL,
        "title": f"Investigate: reconcile 1 reason-less-blocked goal(s) (...)",
        "outcome_note": note,
    }


def _cadence_audit(cadence="felt-sense", gid="g-999-0002", status="pending",
                   note=""):
    return {
        "id": gid,
        "status": status,
        "origin_signal": f"{registry.CADENCE_ORIGIN_PREFIX}{cadence}",
        "title": f"Investigate: {cadence} dispatch likely bypassed",
        "outcome_note": note,
    }


def _unrelated_investigate(gid="g-999-0003", status="pending"):
    """An 'Investigate:' goal with NO registry origin_signal — the shape a
    title-prose matcher would wrongly sweep."""
    return {
        "id": gid,
        "status": status,
        "origin_signal": "investigate:some-other-producer",
        "title": "Investigate: something worth looking at",
        "outcome_note": "",
    }


def _asp(goals):
    return {"id": "asp-999", "status": "active", "goals": goals}


# --- injection harness ------------------------------------------------------

_UNSET = object()


def _run_scan(goals, reason_less=_UNSET, cadence_checks=None):
    """Run sweep.run() with the daemon read and both detectors injected.

    reason_less: (count, err) tuple the reason-less detector would report, or
                 the sentinel _UNSET to leave that measurement untouched (and
                 unmeasured — used when the fixture carries no reason-less goal).
    cadence_checks: {cadence_name: (resolved, err)} per-cadence measurement.
    """
    aspir = [(_asp(goals), "world")]

    def fake_read(source):
        return aspir if source == "world" else []

    orig = {
        "read": sweep._read_aspirations,
        "rl": sweep._measure_reason_less,
        "cad": sweep._measure_cadence,
        "mark": sweep._mark_skipped,
        "metric": sweep._append_metric,
    }

    sweep._read_aspirations = fake_read

    if reason_less is not _UNSET:
        def fake_measure_rl():
            return reason_less
        sweep._measure_reason_less = fake_measure_rl

    cadence_checks = cadence_checks or {}

    def fake_measure_cadence(check_cmd):
        name = check_cmd[0] if check_cmd else ""
        # map check_cmd[0] back to a cadence name via the registry rows
        for row in registry.rows():
            if row.get("resolution") == registry.RESOLVE_BY_CADENCE_CHECK and \
                    row.get("check_cmd") and row["check_cmd"][0] == name:
                cn = row.get("cadence")
                return cadence_checks.get(cn, (None, f"unmeasured cadence {cn}"))
        return None, f"unknown check {name}"

    sweep._measure_cadence = fake_measure_cadence

    # no writes / metrics in these tests
    sweep._mark_skipped = lambda *a, **k: True
    sweep._append_metric = lambda *a, **k: None

    try:
        return sweep.run(apply=False)
    finally:
        sweep._read_aspirations = orig["read"]
        sweep._measure_reason_less = orig["rl"]
        sweep._measure_cadence = orig["cad"]
        sweep._mark_skipped = orig["mark"]
        sweep._append_metric = orig["metric"]


# --- 1. registry: exact producer signals, never prose ----------------------

def test_registry_rows_cover_both_detectors():
    rows = registry.rows()
    detectors = {r["detector"] for r in rows}
    assert "reason-less-blocked-check.py" in detectors
    assert "cadence-stale-canary.py" in detectors
    # one reason-less row, >=1 cadence row (derived from _cadence_registry)
    rl = [r for r in rows if r["resolution"] == registry.RESOLVE_BY_DETECTOR_COUNT]
    cad = [r for r in rows if r["resolution"] == registry.RESOLVE_BY_CADENCE_CHECK]
    assert len(rl) == 1
    assert len(cad) >= 1


def test_registry_signal_is_exact_not_prose():
    assert registry.reason_less_match(registry.REASON_LESS_ORIGIN_SIGNAL) is True
    # a title-prose string that merely CONTAINS the signal is not a match
    assert registry.reason_less_match(f"see {registry.REASON_LESS_ORIGIN_SIGNAL} x") is False
    assert registry.reason_less_match("Investigate: reconcile reason-less-blocked") is False


def test_registry_cadence_match_rejects_unknown_suffix():
    assert registry.cadence_match(registry.CADENCE_ORIGIN_PREFIX + "felt-sense") == "felt-sense"
    assert registry.cadence_match(registry.CADENCE_ORIGIN_PREFIX + "not-a-cadence") is None
    assert registry.cadence_match("Investigate: felt-sense bypassed") is None


# --- 2. stale reason-less audit closes on zero -----------------------------

def test_stale_reason_less_audit_closes_when_detector_reports_zero():
    goals = [_reason_less_audit()]
    rep = _run_scan(goals, reason_less=(0, None))
    assert "g-999-0001" in rep["candidates"]
    assert rep["resolved"] == 1


def test_reason_less_audit_stays_open_when_detector_still_reports():
    goals = [_reason_less_audit()]
    rep = _run_scan(goals, reason_less=(3, None))
    assert rep["candidates"] == []
    assert rep["eligible"] == 1
    kept = [d for d in rep["details"] if d["goal_id"] == "g-999-0001"]
    assert kept and kept[0]["action"] == "kept-open"


# --- 3. unrelated 'Investigate:' goal stays open (outcome 2) ---------------

def test_unrelated_investigate_goal_never_swept():
    goals = [_unrelated_investigate()]
    rep = _run_scan(goals, reason_less=(0, None),
                    cadence_checks={})
    # scanned 0: nothing carries a registry origin_signal
    assert rep["scanned"] == 0
    assert rep["candidates"] == []
    assert rep["resolved"] == 0


def test_mixed_queue_sweeps_only_registry_keyed_goals():
    goals = [
        _reason_less_audit(gid="g-999-0001"),
        _unrelated_investigate(gid="g-999-0003"),
        _cadence_audit(cadence="felt-sense", gid="g-999-0002"),
    ]
    rep = _run_scan(goals, reason_less=(0, None),
                    cadence_checks={"felt-sense": (True, None)})
    # only the 2 registry-keyed goals are scanned; the unrelated 'Investigate:'
    # goal (no registry origin_signal) is never swept.
    assert rep["scanned"] == 2
    assert set(rep["candidates"]) == {"g-999-0001", "g-999-0002"}
    # the unrelated goal is not a candidate (candidates is a list of id strings)
    assert "g-999-0003" not in rep["candidates"]


# --- 4. stale cadence audit closes when check no longer fires --------------

def test_stale_cadence_audit_closes_when_check_stops_firing():
    goals = [_cadence_audit(cadence="felt-sense")]
    rep = _run_scan(goals, reason_less=(0, None),
                    cadence_checks={"felt-sense": (True, None)})
    assert "g-999-0002" in rep["candidates"]


def test_cadence_audit_stays_open_while_check_fires():
    goals = [_cadence_audit(cadence="felt-sense")]
    rep = _run_scan(goals, reason_less=(0, None),
                    cadence_checks={"felt-sense": (False, None)})
    assert rep["candidates"] == []


# --- 5. fail-closed: unmeasurable closes nothing ---------------------------

def test_unmeasurable_reason_less_closes_nothing_and_is_surfaced():
    goals = [_reason_less_audit()]
    rep = _run_scan(goals, reason_less=(None, "detector missing"))
    assert rep["candidates"] == []
    assert rep["resolved"] == 0
    assert registry.REASON_LESS_ORIGIN_SIGNAL in rep["unmeasurable"]


def test_unmeasurable_cadence_closes_nothing_and_is_surfaced():
    goals = [_cadence_audit(cadence="felt-sense")]
    rep = _run_scan(goals, reason_less=(0, None),
                    cadence_checks={"felt-sense": (None, "check spawn failed")})
    assert rep["candidates"] == []
    assert registry.CADENCE_ORIGIN_PREFIX + "felt-sense" in rep["unmeasurable"]


# --- 6. idempotency: already-swept (note AND terminal) is left alone -------

def test_already_swept_audit_not_rescanned():
    note = sweep.OUTCOME_NOTE_PREFIX + " (detector=...)"
    goals = [_reason_less_audit(status="skipped", note=note)]
    rep = _run_scan(goals, reason_less=(0, None))
    assert rep["scanned"] == 1
    assert rep["candidates"] == []   # already swept -> left alone


def test_note_without_terminal_status_still_qualifies():
    #  guard: note alone must NOT latch; a note-bearing but pending
    # goal must still be able to close.
    note = sweep.OUTCOME_NOTE_PREFIX + " (partial write)"
    goals = [_reason_less_audit(status="pending", note=note)]
    rep = _run_scan(goals, reason_less=(0, None))
    assert "g-999-0001" in rep["candidates"]
