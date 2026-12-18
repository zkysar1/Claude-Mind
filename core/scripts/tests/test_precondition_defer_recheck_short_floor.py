"""test_precondition_defer_recheck_short_floor.py —  regression.

THE DEFECT. A goal released while a stored wait was unmet sits behind the
recheck sweep's age floor. The floor is --max-age-hours (default 2h), and the
sweep is sparse, so a wait that opens minutes after the release is held up to
2h before the sweep may look at it. MEASURED on g-391-210 (the Mind proof's
reader goal): released not-due at 05:49:18Z on a wait for zeta's verdict; the
verdict posted 05:56:52Z; the stored wait passed from 05:57Z; the sweep could
not look before 07:49Z; the defer was cleared by hand at 06:23:52Z. The flag
name says max, the help says minimum.

THE FIX. goal-precondition-set.py now stamps `unmet_at_store` on a wait it
stores while that wait was UNMET (a real gate). The sweep gives a goal whose
every structured wait carries that stamp a 10-minute floor instead of
--max-age-hours, so a gate that opens minutes after the release is cleared at
the next sweep. Every other goal keeps the full floor: for it the floor is the
only protection, and the history shows a blanket-shortened floor speeds up
clear-bouncing (67 of 347 same-goal successive clears came under 3 h apart).
A wait that already passed when stored is NOT stamped — only the age floor
holds the goal, so it keeps the full floor.

COVERAGE CONTRACT:
  1. Replay of the g-391-210 timeline: a wait unmet at store time that passes
     8 minutes after the release is cleared by the next sweep (short floor).
  2. An already-passing wait (unmet_at_store absent) keeps the full floor:
     the goal is not a candidate before 2h.
  3. Mixed marking: one marked + one unmarked wait keeps the full floor (the
     short floor applies only when EVERY structured wait was unmet at store).
  4. --apply writes the clear for a short-floor goal; the clear still runs the
     uncovered-gate guard and the free-form skip.
  5. The writer stamps unmet_at_store ONLY on the unmet-at-store case, keeps
     it through plan_store, and equality ignores it (the mark is a writer mark,
     never caller content).

Hermetic: the goal read and the clear write are monkeypatched (no daemon, no
live store) and the metrics log is disabled. The writer tests stub the store
and the evaluator exactly as test_goal_precondition_set.py does.

Run: STORAGE_BACKEND=local py -3 -m pytest \
    core/scripts/tests/test_precondition_defer_recheck_short_floor.py -v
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
        "precondition_defer_recheck_short_floor_module",
        SCRIPT_DIR / "precondition-defer-recheck.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_sweep()

# The clock is read PER TEST at execution (test_no_import_time_clock_read.py,
# guard-566): a fixture built at import goes stale when a 41-63 min chunk runs
# this file late, and an anchor an hour in the future would then be in the past.


def _past_anchor():
    return (dt.datetime.now() - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")


def _future_anchor():
    return (dt.datetime.now() + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")


def _passing_pc(pc_id="pc-g378-18900-pass", marked=False):
    pc = {"type": "after_time", "id": pc_id, "anchor": _past_anchor(), "delay_seconds": 0}
    if marked:
        pc["unmet_at_store"] = True
    return pc


def _failing_pc(pc_id="pc-g378-18900-fail", marked=False):
    pc = {"type": "after_time", "id": pc_id, "anchor": _future_anchor(), "delay_seconds": 0}
    if marked:
        pc["unmet_at_store"] = True
    return pc


def _deferred_goal(gid, preconditions, reason="precondition_unmet: fixture gate",
                   minutes_old=8.0):
    """A goal deferred minutes_old minutes ago. The default reason names no goal id,
    so the uncovered-gate guard (g-115-10231) does not fire on it."""
    set_at = (dt.datetime.now() - dt.timedelta(minutes=minutes_old)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    return {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "HIGH",
            "skill": None, "category": "test",
            "defer_reason": reason, "defer_reason_set_at": set_at,
            "verification": {"preconditions": preconditions}}


def _run(monkeypatch, capsys, goals, apply=False, max_age_hours=2.0):
    """Drive main() in-process. Returns (parsed JSON, [(source, goal_id) cleared])."""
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
    argv = ["precondition-defer-recheck.py", "--max-age-hours", str(max_age_hours),
            "--metrics-log", ""]
    if apply:
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    assert M.main() == 0
    return json.loads(capsys.readouterr().out), cleared


def _row(data, gid):
    rows = [d for d in data["details"] if d["goal_id"] == gid]
    assert len(rows) == 1, f"expected one detail row for {gid}: {data['details']}"
    return rows[0]


# ── 1. The  replay: short floor clears a satisfied gate at 8 minutes ──

def test_replay_g391210_satisfied_wait_is_cleared_at_the_next_sweep(monkeypatch, capsys):
    """The measured incident. Release 05:49:18Z, gate opens 05:57Z, defer cleared by
    hand 06:23:52Z because the sweep could not look before 07:49Z. With the short
    floor the 15-minute-old defer (the gate satisfied 8 minutes in) is a candidate
    and the passing wait clears it — the hand-clear at ~34 min becomes a sweep
    clear at ~15 min."""
    goal = _deferred_goal("g-378-18900-a", [_passing_pc(marked=True)], minutes_old=15.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["would_clear"] == ["g-378-18900-a"], data["details"]
    assert cleared == [("world", "g-378-18900-a")]
    assert data["cleared"] == 1 and _row(data, "g-378-18900-a")["action"] == "cleared"
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None


def test_a_marked_wait_still_failing_is_not_cleared_even_under_the_short_floor(monkeypatch, capsys):
    """The short floor decides when the sweep may LOOK, not that it clears. A wait
    that is still failing at 8 minutes stays held."""
    goal = _deferred_goal("g-378-18900-b", [_failing_pc(marked=True)], minutes_old=15.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["would_clear"] == [] and cleared == []
    row = _row(data, "g-378-18900-b")
    assert row["action"] == "skipped" and "still failing" in row["reason"]


# ── 2. An already-passing wait (no stamp) keeps the full floor ──

def test_an_already_passed_wait_keeps_the_two_hour_floor(monkeypatch, capsys):
    """A wait that passed when stored is not a gate: only the age floor holds the
    goal, so it is not a candidate before 2h. The g-391-210 wait was unmet at store
    and marked; an UNMARKED wait of the same age must stay out of the sweep."""
    goal = _deferred_goal("g-378-18900-c", [_passing_pc()], minutes_old=8.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    # Not a candidate at all: no detail row, not scanned into evaluated.
    assert data["eligible"] == 0
    assert data["would_clear"] == [] and cleared == []
    assert [d["goal_id"] for d in data["details"]] == []


def test_an_already_passed_wait_is_a_candidate_once_two_hours_have_passed(monkeypatch, capsys):
    """The same goal at 2.1h old IS a candidate and clears: the full floor is a
    minimum, not a wall."""
    goal = _deferred_goal("g-378-18900-d", [_passing_pc()], minutes_old=126.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["eligible"] == 1
    assert data["would_clear"] == ["g-378-18900-d"]
    assert cleared == [("world", "g-378-18900-d")]


# ── 3. Mixed marking keeps the full floor ──

def test_one_marked_and_one_unmarked_wait_keeps_the_full_floor(monkeypatch, capsys):
    """The short floor applies only when EVERY structured wait was unmet at store
    time. One marked + one unmarked wait is a mix: the goal keeps the 2h floor."""
    goal = _deferred_goal("g-378-18900-e",
                          [_passing_pc("pc-a", marked=True), _passing_pc("pc-b")],
                          minutes_old=8.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["eligible"] == 0
    assert data["would_clear"] == [] and cleared == []


def test_one_marked_and_one_failing_marked_wait_under_the_short_floor(monkeypatch, capsys):
    """Both marked, one still failing: the goal is a candidate (short floor) but is
    not cleared because a predicate still fails."""
    goal = _deferred_goal("g-378-18900-f",
                          [_passing_pc("pc-a", marked=True), _failing_pc("pc-b", marked=True)],
                          minutes_old=15.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["eligible"] == 1
    assert data["would_clear"] == [] and cleared == []
    row = _row(data, "g-378-18900-f")
    assert row["action"] == "skipped" and "still failing" in row["reason"]


# ── 4. The short floor does not bypass the existing guards ──

def test_the_short_floor_goal_still_respects_the_uncovered_gate_guard(monkeypatch, capsys):
    """A defer naming a gate none of its structured predicates mentions is skipped
    (g-115-10231) even under the short floor: the tested gate is not the named gate."""
    goal = _deferred_goal(
        "g-378-18900-g", [_passing_pc(marked=True)],
        reason="precondition_unmet: waiting on g-115-99999", minutes_old=15.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    assert data["would_clear"] == [] and cleared == []
    row = _row(data, "g-378-18900-g")
    assert row["action"] == "skipped" and row["uncovered_gate_refs"] == ["g-115-99999"]


def test_the_short_floor_goal_still_skips_a_free_form_defer(monkeypatch, capsys):
    """A goal with no structured predicates is free-form and skipped: it never gets
    the short floor (an empty struct list keeps the full floor), so it only becomes
    a candidate past 2h — and then the vacuous-truth guard skips it, never clears."""
    goal = _deferred_goal("g-378-18900-h", ["free-form string only"], minutes_old=150.0)
    data, cleared = _run(monkeypatch, capsys, [goal], apply=True)
    # Past 2h it IS a candidate, but the vacuous-truth guard skips it and never
    # evaluates or clears (same shape as g-bl-04 in the box-local suite).
    assert data["eligible"] == 1
    assert data["skipped_free_form"] == 1 and data["evaluated"] == 0
    assert data["would_clear"] == [] and cleared == []
    row = _row(data, "g-378-18900-h")
    assert row["action"] == "skipped" and row["struct_pc_count"] == 0


# ── 5. The writer stamps unmet_at_store correctly ──

def _load_writer():
    spec = importlib.util.spec_from_file_location(
        "goal_precondition_set_short_floor_module",
        SCRIPT_DIR / "goal-precondition-set.py",
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PCS = _load_writer()
UNMET = "unmet_at_store"


def test_without_stamp_strips_both_writer_marks():
    e = {"id": "x", "type": "host_is", "host": "b", "stored_at": "t",
         "unmet_at_store": True, "held_since": "t"}
    stripped = PCS._without_stamp(e)
    assert UNMET not in stripped and "stored_at" not in stripped
    assert stripped["host"] == "b" and stripped["held_since"] == "t"


def test_same_wait_ignores_the_unmet_mark_on_both_sides():
    stored = {"id": "x", "type": "host_is", "host": "b", "stored_at": "t", UNMET: True}
    given = {"id": "x", "type": "host_is", "host": "b"}
    assert PCS.same_wait(stored, given) is True


def test_plan_store_keeps_the_unmet_mark_on_the_stored_entry():
    entry = {"id": "x", "type": "host_is", "host": "b", UNMET: True}
    new, action = PCS.plan_store({"preconditions": []}, entry, "2026-12-16T00:00:00")
    assert action == "added"
    stored = new["preconditions"][0]
    assert stored[UNMET] is True and stored["stored_at"] == "2026-12-16T00:00:00"


def test_plan_store_refresh_keeps_the_unmet_mark():
    """A wait the current claim has crossed is refreshed, not dropped: the mark rides
    along so the sweep still sees it as an unmet-at-store gate."""
    pre = {"preconditions": [{"id": "x", "type": "host_is", "host": "b",
                              "stored_at": "2026-12-16T00:00:00", UNMET: True}]}
    entry = {"id": "x", "type": "host_is", "host": "b", UNMET: True}
    new, action = PCS.plan_store(pre, entry, "2026-12-16T01:00:00",
                                 claimed_at="2026-12-16T00:30:00")
    assert action == "refreshed"
    assert new["preconditions"][0][UNMET] is True


# ── 6. The short-floor constant is what the docstring says ──

def test_short_floor_is_ten_minutes():
    assert M.SHORT_FLOOR_HOURS == pytest.approx(10.0 / 60.0)