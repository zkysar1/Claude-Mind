""": the two defer sweeps skip a goal only while its deferred_until is in the FUTURE.

THE DEFECT. precondition-defer-recheck.py and defer-recheck.py each skipped every goal
that carried a `deferred_until`, past or future (`if g.get("deferred_until"): continue`).
The selector treats only a FUTURE date as a structural gate (g-115-3150,
`_has_future_deferred_until`): for a PAST date a live text defer holds the goal until
`defer_reason_timeout_hours` (120 h). So a goal whose date had passed was held by its
defer text, and the one machine that clears a satisfied defer never looked at it. Two
live instances: g-374-720 (cleared by hand) and g-318-113 (released by its owner).

RED-THEN-GREEN. Every pair below drives the SAME goal and changes ONLY the date.
Past or unparseable -> evaluated (cleared, held with its reason, or skipped with its
uncovered gate refs); future -> skipped, as before. Without the fix every past-date
case is red and every future-date case is green, so a fix that merely stopped
skipping everything would fail the future-date half.

WHAT A PAST DATE DOES NOT DO. It does not release a goal by itself: the structured
predicates must all pass (precondition-defer-recheck) or every cited dependency must
be complete (defer-recheck), and the uncovered-gate guard (g-115-10231) still applies.
`test_past_date_with_failing_predicate_is_held_and_reported` and
`test_past_date_with_uncovered_gate_ref_is_skipped_with_its_refs` pin that.

THE PREDICATE ITSELF lives in _deferred_until.py, shared with goal-selector.py; this
file tests the SWEEPS through their real `main()` entry points, and
test_deferred_until_predicate.py tests the predicate and that all three readers
import it.

Hermetic: `_read_goals` is monkeypatched (no daemon, no live store), `_clear_defer`
is monkeypatched in the --apply tests, `--metrics-log ""` disables the metrics JSONL.
Dates are relative to now (guard-4364): no absolute timestamp is compared with now().

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_deferred_until_sweeps.py -v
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


def _load(filename, module_name):
    """Import a hyphenated script (a plain import cannot)."""
    spec = importlib.util.spec_from_file_location(module_name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PRE = _load("precondition-defer-recheck.py", "deferred_until_sweeps_precondition")
DEF = _load("defer-recheck.py", "deferred_until_sweeps_defer")

# A path that provably exists, so the structured predicate deterministically PASSES.
EXISTING_PATH = str(SCRIPT_DIR / "precondition-defer-recheck.py")
ABSENT_PATH = "/nonexistent-g115-14202-regression/absent-*.marker"

PAST = "past"
FUTURE = "future"


def _iso(hours_from_now):
    return (dt.datetime.now() + dt.timedelta(hours=hours_from_now)).strftime(
        "%Y-%m-%dT%H:%M:%S")


def _date(kind):
    """The deferred_until under test: three hours back, or two days ahead."""
    return _iso(-3) if kind == PAST else _iso(48)


# --------------------------------------------------------------------------
# precondition-defer-recheck.py
# --------------------------------------------------------------------------

def _pre_goal(goal_id, deferred_until, *, passing=True, defer_text=None):
    """An aged precondition_unmet defer, pending, ONE structured predicate. The
    default defer text names no goal id, so the uncovered-gate guard has nothing
    to find unless a test puts one there."""
    goal = {
        "id": goal_id,
        "status": "pending",
        "defer_reason": defer_text or (
            "precondition_unmet: waiting for the marker file to land"),
        "defer_reason_set_at": _iso(-5),
        "verification": {"preconditions": [{
            "type": "file_check",
            "id": "pc-g115-14202-marker",
            "path": EXISTING_PATH if passing else ABSENT_PATH,
            "condition": "exists",
        }]},
    }
    if deferred_until is not None:
        goal["deferred_until"] = deferred_until
    return goal


def _run_pre(monkeypatch, capsys, goals, apply=False, clears=None):
    """Drive main() in-process with _read_goals monkeypatched. Returns
    (exit_code, parsed_json). Under --apply every clear it is asked to perform is
    appended to `clears`, so a test asserts on the DESTRUCTIVE call itself and not
    only on the reported counter."""
    def fake_read_goals(source):
        if source != "world":
            return []
        out = []
        for g in goals:
            g = dict(g)
            g["_source"] = "world"
            g["_aspiration_id"] = "asp-test"
            out.append(g)
        return out

    monkeypatch.setattr(PRE, "_read_goals", fake_read_goals)
    argv = ["precondition-defer-recheck.py", "--max-age-hours", "2", "--metrics-log", ""]
    if apply:
        def fake_clear(source, goal_id):
            clears.append((source, goal_id))
            return True, None
        monkeypatch.setattr(PRE, "_clear_defer", fake_clear)
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    rc = PRE.main()
    return rc, json.loads(capsys.readouterr().out)


def _row(data, goal_id):
    rows = [d for d in data["details"] if d["goal_id"] == goal_id]
    assert len(rows) == 1, f"expected one detail row for {goal_id}: {data['details']}"
    return rows[0]


def test_past_date_with_passing_predicates_is_listed_under_would_clear(monkeypatch, capsys):
    rc, data = _run_pre(monkeypatch, capsys, [_pre_goal("g-pre-past", _date(PAST))])
    assert rc == 0
    assert data["would_clear"] == ["g-pre-past"], (
        "a goal whose deferred_until has passed and whose every structured "
        "predicate passes must be listed for clearing (g-115-14202)")
    assert _row(data, "g-pre-past")["action"] == "would_clear"
    assert data["eligible"] == 1 and data["evaluated"] == 1


def test_future_date_with_passing_predicates_is_skipped(monkeypatch, capsys):
    rc, data = _run_pre(monkeypatch, capsys, [_pre_goal("g-pre-future", _date(FUTURE))])
    assert rc == 0
    assert data["would_clear"] == []
    assert data["details"] == [], (
        "a FUTURE deferred_until is the authoritative scheduler signal: the sweep "
        "leaves the goal alone and says nothing, exactly as before")
    assert data["eligible"] == 0 and data["evaluated"] == 0


def test_the_date_is_the_only_difference_between_cleared_and_skipped(monkeypatch, capsys):
    """THE DISCRIMINATOR. One fixture, run twice, the date the only variable."""
    _, past = _run_pre(monkeypatch, capsys, [_pre_goal("g-pre-pair", _date(PAST))])
    _, future = _run_pre(monkeypatch, capsys, [_pre_goal("g-pre-pair", _date(FUTURE))])
    assert past["would_clear"] == ["g-pre-pair"]
    assert future["would_clear"] == []


def test_past_date_with_failing_predicate_is_held_and_reported(monkeypatch, capsys):
    """A past date alone never releases a goal: the predicate still has to pass."""
    rc, data = _run_pre(monkeypatch, capsys,
                        [_pre_goal("g-pre-failing", _date(PAST), passing=False)])
    assert rc == 0
    assert data["would_clear"] == [] and data["cleared"] == 0
    row = _row(data, "g-pre-failing")
    assert row["action"] == "skipped"
    assert row["reason"] == "1/1 structured predicates still failing"
    assert [fp["id"] for fp in row["failing_predicates"]] == ["pc-g115-14202-marker"]


def test_past_date_with_uncovered_gate_ref_is_skipped_with_its_refs(monkeypatch, capsys):
    """The  guard still applies: the predicates pass, but the defer text
    names a goal no predicate mentions, so clearing would erase an untested gate."""
    goal = _pre_goal(
        "g-pre-uncovered", _date(PAST),
        defer_text=("precondition_unmet: gated on g-370-09, the weekly promotion "
                    "ritual, which is still pending"))
    rc, data = _run_pre(monkeypatch, capsys, [goal])
    assert rc == 0
    assert data["would_clear"] == [] and data["cleared"] == 0
    assert data["skipped_uncovered_gate"] == 1
    row = _row(data, "g-pre-uncovered")
    assert row["action"] == "skipped"
    assert row["all_passed"] is True
    assert row["uncovered_gate_refs"] == ["g-370-09"]


@pytest.mark.parametrize("value", [
    pytest.param(None, id="absent"),
    pytest.param("", id="empty"),
    pytest.param("not-a-date", id="unparseable"),
    pytest.param("2020-01-01", id="date-only-in-the-past"),
])
def test_a_date_that_is_not_in_the_future_is_no_structural_gate(monkeypatch, capsys, value):
    _, data = _run_pre(monkeypatch, capsys, [_pre_goal("g-pre-nogate", value)])
    assert data["would_clear"] == ["g-pre-nogate"]


def test_apply_clears_the_past_dated_goal_and_never_the_future_dated_one(monkeypatch, capsys):
    clears = []
    goals = [_pre_goal("g-pre-a-past", _date(PAST)),
             _pre_goal("g-pre-b-future", _date(FUTURE))]
    rc, data = _run_pre(monkeypatch, capsys, goals, apply=True, clears=clears)
    assert rc == 0
    assert clears == [("world", "g-pre-a-past")], (
        f"--apply must clear exactly the past-dated goal: {clears}")
    assert data["cleared"] == 1


# --------------------------------------------------------------------------
# defer-recheck.py
# --------------------------------------------------------------------------

DEP_ID = "g-901-01"
GATED_ID = "g-901-02"


def _dep_goal(status="completed"):
    return {"id": DEP_ID, "status": status, "title": "the dependency"}


def _def_goal(deferred_until, *, defer_text=None):
    """A pending goal deferred on DEP_ID through the structured dependency pattern,
    aged past the floor. `defer_reason_set_at` is the field main() ages against."""
    goal = {
        "id": GATED_ID,
        "status": "pending",
        "title": "the gated goal",
        "defer_reason": defer_text or (
            f"blocked_on_dependency: {DEP_ID} — Auto-clears when {DEP_ID} completes"),
        "defer_reason_set_at": _iso(-5),
    }
    if deferred_until is not None:
        goal["deferred_until"] = deferred_until
    return goal


def _run_def(monkeypatch, capsys, goals, apply=False, clears=None):
    def fake_read_goals(source, asps_out=None):
        if source != "world":
            return []
        out = []
        for g in goals:
            g = dict(g)
            g["_source"] = "world"
            g["_aspiration_id"] = "asp-test"
            out.append(g)
        return out

    monkeypatch.setattr(DEF, "_read_goals", fake_read_goals)
    monkeypatch.setattr(DEF, "_read_archived_goals", lambda source, asps_out=None: [])
    argv = ["defer-recheck.py", "--max-age-hours", "2", "--metrics-log", "",
            "--output", "json"]
    if apply:
        def fake_clear(source, goal_id):
            clears.append((source, goal_id))
            return True, None
        monkeypatch.setattr(DEF, "_clear_defer", fake_clear)
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    rc = DEF.main()
    return rc, json.loads(capsys.readouterr().out)


def test_defer_recheck_lists_a_past_dated_goal_whose_dependency_completed(monkeypatch, capsys):
    rc, data = _run_def(monkeypatch, capsys, [_dep_goal(), _def_goal(_date(PAST))])
    assert rc == 0
    assert data["would_clear"] == [GATED_ID]
    assert _row(data, GATED_ID)["action"] == "would_clear"
    assert data["time_gated_early_candidates"] == [], (
        "the early-completion notice says deferred_until HOLDS the goal; for a "
        "past date that sentence is false, so the notice must not fire")


def test_defer_recheck_skips_a_future_dated_goal_and_still_surfaces_the_early_case(
        monkeypatch, capsys):
    rc, data = _run_def(monkeypatch, capsys, [_dep_goal(), _def_goal(_date(FUTURE))])
    assert rc == 0
    assert data["would_clear"] == []
    assert data["time_gated_early_candidates"] == [GATED_ID], (
        "g-115-2098: a future date with every cited dependency complete is surfaced "
        "for review, never cleared")
    assert _row(data, GATED_ID)["pattern"] == "deps_complete_time_gated"


def test_defer_recheck_date_is_the_only_difference(monkeypatch, capsys):
    _, past = _run_def(monkeypatch, capsys, [_dep_goal(), _def_goal(_date(PAST))])
    _, future = _run_def(monkeypatch, capsys, [_dep_goal(), _def_goal(_date(FUTURE))])
    assert past["would_clear"] == [GATED_ID]
    assert future["would_clear"] == []


def test_defer_recheck_holds_a_past_dated_goal_whose_dependency_is_not_complete(
        monkeypatch, capsys):
    rc, data = _run_def(monkeypatch, capsys,
                        [_dep_goal(status="pending"), _def_goal(_date(PAST))])
    assert rc == 0
    assert data["would_clear"] == []
    row = _row(data, GATED_ID)
    assert row["action"] == "skipped"
    assert row["reason"] == "1/1 deps not completed"


def test_defer_recheck_reports_a_past_dated_goal_it_cannot_recognise(monkeypatch, capsys):
    goal = _def_goal(_date(PAST), defer_text="waiting on the owner's reply")
    rc, data = _run_def(monkeypatch, capsys, [goal])
    assert rc == 0
    assert data["would_clear"] == []
    row = _row(data, GATED_ID)
    assert row["action"] == "skipped"
    assert row["reason"] == "no recognized dependency pattern"


def test_defer_recheck_unparseable_date_is_no_structural_gate(monkeypatch, capsys):
    _, data = _run_def(monkeypatch, capsys, [_dep_goal(), _def_goal("not-a-date")])
    assert data["would_clear"] == [GATED_ID]


def test_defer_recheck_apply_clears_only_the_past_dated_goal(monkeypatch, capsys):
    clears = []
    gated_future = dict(_def_goal(_date(FUTURE)), id="g-901-03")
    goals = [_dep_goal(), _def_goal(_date(PAST)), gated_future]
    rc, data = _run_def(monkeypatch, capsys, goals, apply=True, clears=clears)
    assert rc == 0
    assert clears == [("world", GATED_ID)], f"--apply must clear exactly one goal: {clears}"
    assert data["cleared"] == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
