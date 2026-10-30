""": the interval ARROW is the remedy — drop it where it cannot apply.

The detector's defect (filed from g-335-604, 9-row calibration batch) is not
that it flags low-signal goals that fire reliably — that is exactly its job.
The defect is that the REMEDY it headlines does not follow from the evidence
it gathered: 5 of 8 shared rows in g-335-604 sat at 0.41x-0.66x of their
declared interval — inside it, correctly absent from a 467-candidate
goal-selector list — yet each carried a `36h -> 54h` arrow that reads as a
prescription. Widening them would make a goal MEETING its cadence run less
often (and advance the guard-1015 3x ratchet) while the low signal stayed
untouched, because low signal was never a cadence problem.

Sub-fix 1 (this file's main surface): _goal_is_not_overdue(goal, now)
returns True / False / None (undetermined). None is the FAIL-OPEN answer —
missing lastAchievedAt, invalid interval_hours, unparseable or tz-aware
timestamp — and every caller treats it exactly as pre-g-115-4156 behaviour
(guard-5202 clause (e): a live predicate must not be widened on thin
evidence; the measured population is the 5-of-8 g-335-604 batch, not a
hypothesis).

KEEP THE ROW, DROP THE ARROW: _propose_new_interval returns None for a
not-overdue goal, but cmd_audit_all must NOT drop the row with it (pre-fix
every proposed=None row was deleted, which would have erased g-335-604's
five low-signal findings). The batch re-asks the same helper (single source
of truth) and renders "— (not overdue, no arrow)" in place of the arrow;
remedies (b) change skill/args and (c) retire remain on the table.

LOAD-BEARING EXEMPTION: an exempt goal that is also not overdue must STILL
be dropped — _goal_is_not_overdue does not consult calibration_exempt, so
without the explicit guard the keep-row branch would re-expose the review
rituals g-115-2049 deliberately opted out of the batch.

Second independent sub-fix (bravo 2026-08-30 append): the (1 - signal_ratio)
evidence term of _score_recurring had NO min-samples floor — a row with ONE
routine close scored identically to a row with twenty. Measured exactly on
g-363-113's batch: g-363-37 (achievedCount=1, signal_ratio 0.000) scored 3.5
and RANKED FIRST, ahead of g-115-2658 (achievedCount=6, 0.833, 2.25). Both
rows were OVERDUE, so the not-overdue gate does not cover this defect. The
floor withholds the evidence term below contract_suppress_min_samples
(the module's OWN existing knob, which already gates
_recent_actual_cadence — reusing it, not inventing a second threshold),
applied in cmd_audit_all the way the chronic policy is applied there, so
_score_recurring stays config-free.

The real _score_recurring reproduces both measured rows EXACTLY with
consecutive_routine=1 (signal_ratio = 1 - min(cons,ach)/ach), so the
integration test asserts the actual measured numbers.

Run: python3 -m pytest core/scripts/tests/test_cargo_cult_not_overdue.py -v
"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
DETECTOR_PY = CORE_SCRIPTS / "cargo-cult-detector.py"

CFG = {"multiplier": 1.5, "cap_ratio": 3.0}


def _load_module():
    # Load INSIDE each call, as all sibling cargo-cult tests do: the
    # detector's import is not side-effect free (sys.path.insert,
    # sys.stdout.reconfigure, `import _rt`), so a module-level load would
    # hoist them to pytest COLLECTION time. (test_cargo_cult_materiality_floor)
    spec = importlib.util.spec_from_file_location("cargo_cult_detector_not_overdue",
                                                 DETECTOR_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts(hours_ago: float, now: datetime | None = None) -> str:
    """Naive-UTC ISO timestamp `hours_ago` hours before `now` (default: wall clock).

    A test that injects `now` into the helper under test must build its stamps
    from that same `now`: mixing the two clocks made the exact-boundary case in
    test_helper_overdue_false pass only before 2026-10-19T12:00 of real time.
    """
    return ((now or datetime.now()) - timedelta(hours=hours_ago)).isoformat()


# ---- Sub-fix 1a: the helper itself (pure unit, `now` injected) ----

def test_helper_not_overdue_true():
    mod = _load_module()
    now = datetime(2026, 10, 19, 12, 0, 0)
    # 18h since last fire on a 36h interval = 0.5x — inside the interval.
    assert mod._goal_is_not_overdue(
        {"interval_hours": 36, "lastAchievedAt": _ts(18.0)}, now=now) is True
    print("PASS (elapsed 0.5x interval -> not overdue)")


def test_helper_overdue_false():
    mod = _load_module()
    now = datetime(2026, 10, 19, 12, 0, 0)
    # 50h on a 36h interval = 1.39x — late.
    assert mod._goal_is_not_overdue(
        {"interval_hours": 36, "lastAchievedAt": _ts(50.0, now)}, now=now) is False
    # Boundary: EXACTLY at the interval is not "within" it — the arrow may
    # still apply (conservative: equality is not evidence of meeting cadence).
    assert mod._goal_is_not_overdue(
        {"interval_hours": 36, "lastAchievedAt": _ts(36.0, now)}, now=now) is False
    print("PASS (elapsed >= interval -> overdue, boundary inclusive)")


def test_helper_fail_open():
    mod = _load_module()
    now = datetime(2026, 10, 19, 12, 0, 0)
    # No fire history: nothing has been measured — undetermined, NOT overdue.
    assert mod._goal_is_not_overdue({"interval_hours": 36}, now=now) is None
    # Unparseable timestamp — undetermined.
    assert mod._goal_is_not_overdue(
        {"interval_hours": 36, "lastAchievedAt": "not-a-date"}, now=now) is None
    # Missing / invalid interval — undetermined.
    assert mod._goal_is_not_overdue(
        {"lastAchievedAt": _ts(10.0)}, now=now) is None
    assert mod._goal_is_not_overdue(
        {"interval_hours": 0, "lastAchievedAt": _ts(10.0)}, now=now) is None
    assert mod._goal_is_not_overdue(
        {"interval_hours": "x", "lastAchievedAt": _ts(10.0)}, now=now) is None
    # tz-aware timestamp: not comparable to the naive-UTC wall clock without a
    # policy decision — undetermined (fail-open), never a guessed answer.
    aware = datetime.now().astimezone().isoformat()
    assert mod._goal_is_not_overdue(
        {"interval_hours": 36, "lastAchievedAt": aware}, now=now) is None
    print("PASS (missing/unparseable/aware/invalid -> None, fail-open)")


# ---- Sub-fix 1b: the proposal gate (guard-1943: both branches reachable) ----

def test_propose_none_when_not_overdue():
    mod = _load_module()
    goal = {"recurring": True, "interval_hours": 16.2,
            "original_interval_hours": 16.2, "lastAchievedAt": _ts(10.0)}
    # 10h on a 16.2h interval = 0.62x — inside; the +50% arrow must NOT emit.
    assert mod._propose_new_interval(goal, CFG) is None
    print("PASS (not-overdue goal: arrow suppressed)")


def test_propose_still_works_when_overdue():
    """POSITIVE CONTROL (guard-2219): the gate must not eat legitimate arrows.

    g-249-06 (16.2h, orig 16.2h) fires 20h ago on a 16.2h interval = 1.23x —
    genuinely late. The full +50% step must still propose.
    """
    mod = _load_module()
    goal = {"recurring": True, "interval_hours": 16.2,
            "original_interval_hours": 16.2, "lastAchievedAt": _ts(20.0)}
    proposed = mod._propose_new_interval(goal, CFG)
    assert proposed is not None
    assert abs(proposed - 24.3) < 1e-9
    print("PASS (overdue goal: +50% arrow still emitted)")


def test_propose_undetermined_behaves_as_before():
    """Fail-open at the gate: no fire history = today's behaviour (propose)."""
    mod = _load_module()
    goal = {"recurring": True, "interval_hours": 16.2,
            "original_interval_hours": 16.2}  # no lastAchievedAt
    proposed = mod._propose_new_interval(goal, CFG)
    assert proposed is not None
    assert abs(proposed - 24.3) < 1e-9
    print("PASS (no fire history: pre-g-115-4156 behaviour preserved)")


def test_exempt_precedence_unchanged():
    """calibration_exempt fires BEFORE the overdue check (guard-1714 placement).

    An exempt review ritual is out of the batch entirely, overdue or not —
    the exempt early-return must stay ahead of the not-overdue return.
    """
    mod = _load_module()
    goal = {"recurring": True, "interval_hours": 16.2,
            "original_interval_hours": 16.2,
            "lastAchievedAt": _ts(10.0), "calibration_exempt": True}
    assert mod._propose_new_interval(goal, CFG) is None
    # And the exemption must hold for an OVERDUE exempt goal too (unchanged).
    goal2 = dict(goal, lastAchievedAt=_ts(50.0))
    assert mod._propose_new_interval(goal2, CFG) is None
    print("PASS (exempt precedence: suppressed before any overdue arithmetic)")


# ---- Sub-fix 1c: cmd_audit_all keeps the row, drops the arrow ----
#
# The table-building block is inline in cmd_audit_all, so the integration
# tests drive the whole function with boundary dependencies monkeypatched —
# the same shape as test_cargo_cult_chronic_lifetime._run_audit — but with
# the REAL _score_recurring, the REAL _propose_new_interval, and the REAL
# _goal_is_not_overdue. The floor knob is monkeypatched to a controlled
# dict (deterministic threshold; the WIRING to the real config is pinned
# separately below).

def _run_audit(monkeypatch, goals, min_samples=3):
    mod = _load_module()
    captured: dict = {}
    monkeypatch.setattr(mod, "_recent_audit_all_batch", lambda hours: False)
    monkeypatch.setattr(mod, "discover_agents", lambda: [])
    monkeypatch.setattr(mod, "is_artifact_producing", lambda g, **_: (False, None))
    monkeypatch.setattr(mod, "_gate_log", lambda *a, **k: None)
    monkeypatch.setattr(
        mod, "_iter_recurring_goals",
        lambda source, agent_override=None: (
            iter([({"id": "asp-001"}, g) for g in goals])
            if source == "world" else iter([])))
    # Real scorer + real proposer + real helper; floor knob controlled.
    monkeypatch.setattr(mod, "_load_contract_config",
                        lambda: {"contract_suppress_min_samples": min_samples})
    monkeypatch.setattr(mod, "source_path", lambda s: Path("nonexistent-zzz-test"))
    monkeypatch.setattr(mod, "file_idea",
                        lambda asp, src, idea: captured.update(idea) or "g-NEW")

    class Args:
        dry_run = False

    rc = mod.cmd_audit_all(Args(), CFG)
    return rc, captured


def _row(desc: str, goal_id: str) -> str:
    for line in desc.splitlines():
        if line.startswith(f"| {goal_id} "):
            return line
    raise AssertionError(f"row for {goal_id} not found:\n{desc}")


def test_batch_keeps_not_overdue_row_without_arrow(monkeypatch):
    # Low-signal, meeting its cadence: 2 routine in 20 fires, last close 18h
    # ago on a 36h interval (0.5x). Pre-fix this row carried a `36h → 54h`
    # arrow; post-fix the row is KEPT with the arrow suppressed.
    low = {"id": "g-keep", "title": "Low-signal on time",
           "interval_hours": 36, "achievedCount": 20, "consecutive_routine": 2,
           "lastAchievedAt": _ts(18.0),
           "substantive_hits": 0, "substantive_runs": 20}
    rc, captured = _run_audit(monkeypatch, [low])
    assert rc in (0, None), f"expected file success, rc={rc}"
    desc = captured.get("description", "")
    assert desc, "no description captured — file_idea not called"
    assert "g-keep" in desc, f"not-overdue row was DELETED from the batch:\n{desc}"
    row = _row(desc, "g-keep")
    assert "→" not in row, f"arrow still emitted on a not-overdue row:\n{row}"
    assert "(not overdue, no arrow)" in row, f"marker missing:\n{row}"
    # Legend explains the marker (a reader must know remedy (a) is off the
    # table for marked rows while (b)/(c) remain).
    assert "g-115-4156" in desc, "legend for the new marker missing"
    print("PASS (not-overdue row kept, arrow dropped, marker + legend present)")


def test_batch_drops_exempt_not_overdue_row(monkeypatch):
    """LOAD-BEARING EXEMPTION: exempt means out of the batch, period.

    Without the explicit calibration_exempt guard in the keep-row branch,
    _goal_is_not_overdue (which ignores the flag) would answer True and this
    row would re-appear — re-exposing g-115-2049's review rituals.
    """
    exempt = {"id": "g-exempt", "title": "Review ritual",
              "interval_hours": 24, "achievedCount": 20, "consecutive_routine": 3,
              "lastAchievedAt": _ts(10.0), "calibration_exempt": True}
    rc, captured = _run_audit(monkeypatch, [exempt])
    desc = captured.get("description", "")
    assert "g-exempt" not in desc, (
        f"exempt not-overdue row was re-exposed in the batch:\n{desc}")
    print("PASS (exempt + not-overdue still dropped — g-115-2049 intact)")


def test_batch_still_drops_non_overdue_none_rows(monkeypatch):
    """A proposed=None for ANY OTHER reason still drops the row (pre-fix rule).

    Zero-delta cap residue: interval == original*cap_ratio, so proposed ==
    interval and both the materiality floor and the explicit
    proposed<=interval_h check return None. The helper answers None
    (undetermined), so the keep-row branch must NOT rescue this row.
    """
    residue = {"id": "g-residue", "title": "At cap, zero delta",
               "interval_hours": 300.0, "original_interval_hours": 100.0,
               "achievedCount": 20, "consecutive_routine": 2}
    rc, captured = _run_audit(monkeypatch, [residue])
    desc = captured.get("description", "")
    assert "g-residue" not in desc, (
        f"zero-delta residue row wrongly kept:\n{desc}")
    print("PASS (non-overdue None rows still dropped — no over-rescue)")


# ---- Sub-fix 2: the min-samples floor on the evidence term ----

def test_score_floor_reorders_low_sample_row(monkeypatch):
    """The measured  case, reproduced exactly by the real scorer.

    g-363-37:  achievedCount=1, one routine close, cons=1 -> signal 0.000.
               Pre-fix score 1*2.0 + 1.5*1.0 = 3.5 — RANKED FIRST.
    g-115-2658: achievedCount=6, cons=1 -> signal 1 - 1/6 = 0.833.
               Score 2.0 + 1.5*0.167 = 2.25 — ranked second.
    Both rows OVERDUE (last close 5x and 4x their interval), so the
    not-overdue gate does not fire on either — the floor is the ONLY thing
    that reorders them. Post-fix: the n=1 row withholds its evidence term
    (1 < 3) and scores 2.0, behind the n=6 row's 2.25.
    """
    n1 = {"id": "g-363-37", "title": "One routine close",
          "interval_hours": 24, "achievedCount": 1, "consecutive_routine": 1,
          "lastAchievedAt": _ts(24 * 5)}  # 5x interval — overdue
    n6 = {"id": "g-115-2658", "title": "Six closes, one routine streak",
          "interval_hours": 24, "achievedCount": 6, "consecutive_routine": 1,
          "lastAchievedAt": _ts(24 * 4)}  # 4x interval — overdue
    rc, captured = _run_audit(monkeypatch, [n1, n6], min_samples=3)
    assert rc in (0, None), f"expected file success, rc={rc}"
    desc = captured.get("description", "")
    assert desc, "no description captured — file_idea not called"
    row1 = _row(desc, "g-363-37")
    row6 = _row(desc, "g-115-2658")
    assert row1 in desc and row6 in desc
    # The measured pre-fix scores, for the record: 3.5 (n=1) vs 2.25 (n=6).
    assert "3.5" not in row1, (
        f"n=1 row still carries the unfloored 3.5 evidence score:\n{row1}")
    # Post-fix: n=1 scores cons-only (2.0); n=6 keeps its full 2.25.
    assert row1.rstrip().endswith("| 2.0 |"), row1
    assert row6.rstrip().endswith("| 2.25 |"), row6
    # Order: the MORE-observed row now ranks first.
    assert desc.index("g-115-2658") < desc.index("g-363-37"), (
        f"least-observed row still ranks first:\n{desc}")
    # The denominator is visible in the table (bravo's ask).
    assert "achievedCount" in desc
    print("PASS (g-363-113 reproduced: n=1 withheld below floor, order fixed)")


def test_score_floor_only_touches_below_threshold(monkeypatch):
    """POSITIVE CONTROL (guard-2219): at/above the floor the score is untouched.

    Two rows at achievedCount=3 (== threshold) and 20, both cons=2, both
    overdue: signal 1 - 2/3 = 0.333 and 1 - 2/20 = 0.9. Both must keep the
    FULL formula: 2*2.0 + 1.5*0.667 = 5.0 and 4.0 + 0.15 = 4.15.
    """
    at = {"id": "g-at-floor", "title": "Exactly at threshold",
          "interval_hours": 24, "achievedCount": 3, "consecutive_routine": 2,
          "lastAchievedAt": _ts(24 * 3)}
    above = {"id": "g-above", "title": "Well observed",
             "interval_hours": 24, "achievedCount": 20, "consecutive_routine": 2,
             "lastAchievedAt": _ts(24 * 3)}
    rc, captured = _run_audit(monkeypatch, [at, above], min_samples=3)
    desc = captured.get("description", "")
    assert desc, "no description captured — file_idea not called"
    row_at = _row(desc, "g-at-floor")
    row_above = _row(desc, "g-above")
    assert row_at.rstrip().endswith("| 5.0 |"), row_at
    assert row_above.rstrip().endswith("| 4.15 |"), row_above
    print("PASS (rows at/above the floor keep the full formula)")


def test_score_floor_wiring_is_single_sourced():
    """The floor must read the module's OWN knob, not a second threshold.

    (a) The real _load_contract_config is what cmd_audit_all consults —
        its returned dict's contract_suppress_min_samples is the threshold.
    (b) Behaviour tracks the knob's VALUE: with the floor raised to 30,
        an achievedCount=20 row withholds its evidence term; at 3 it does
        not. A hardcoded literal (or a new parallel knob) would pass (a)
        and fail (b) — the same falsifiability test as the materiality
        floor's config-key wiring (g-335-1415).
    """
    mod = _load_module()
    import yaml
    cfg_all = yaml.safe_load(
        (CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text()) or {}
    block = (cfg_all or {}).get("recurring") or {}
    # The knob is optional in the live config (absent -> default 3); when
    # absent the loader MUST return the default the floor reuses.
    live = mod._load_contract_config()["contract_suppress_min_samples"]
    if "contract_suppress_min_samples" in block:
        assert live == int(block["contract_suppress_min_samples"]), (
            f"loader does not honour the config value: {live}")
    else:
        assert live == 3, f"default should be 3, got {live}"

    # (b) value-tracking through cmd_audit_all.
    # 20 closes, 2 routine, overdue -> full score 4.15; floored score 4.0.
    g = {"id": "g-wiring", "title": "Wiring probe",
         "interval_hours": 24, "achievedCount": 20, "consecutive_routine": 2,
         "lastAchievedAt": _ts(24 * 3)}

    class Args:
        dry_run = False

    def drive(monkeypatch, floor):
        monkeypatch.setattr(mod, "_recent_audit_all_batch", lambda hours: False)
        monkeypatch.setattr(mod, "discover_agents", lambda: [])
        monkeypatch.setattr(mod, "is_artifact_producing", lambda x, **_: (False, None))
        monkeypatch.setattr(mod, "_gate_log", lambda *a, **k: None)
        monkeypatch.setattr(
            mod, "_iter_recurring_goals",
            lambda source, agent_override=None: (
                iter([({"id": "asp-001"}, g)])
                if source == "world" else iter([])))
        monkeypatch.setattr(
            mod, "_load_contract_config",
            lambda: {"contract_suppress_min_samples": floor})
        monkeypatch.setattr(mod, "source_path",
                            lambda s: Path("nonexistent-zzz-test"))
        captured: dict = {}
        monkeypatch.setattr(mod, "file_idea",
                            lambda asp, src, idea:
                            captured.update(idea) or "g-NEW")
        mod.cmd_audit_all(Args(), CFG)
        return _row(captured.get("description", ""), "g-wiring")

    import pytest
    mp = pytest.MonkeyPatch()
    try:
        row_hi = drive(mp, 30)   # 20 < 30 -> evidence term withheld
        mp.undo()
        mp = pytest.MonkeyPatch()
        row_lo = drive(mp, 3)    # 20 >= 3 -> full formula
    finally:
        mp.undo()
    assert row_hi.rstrip().endswith("| 4.0 |"), row_hi
    assert row_lo.rstrip().endswith("| 4.15 |"), row_lo
    print("PASS (floor single-sourced from contract_suppress_min_samples, value-tracked)")
