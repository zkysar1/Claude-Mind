""": the starvation Unblock must name the drain lane's own clock.

DEFECT (relayed from g-115-15142, spark_capture 2026-11-19): the detector
fires at DEFAULT_MULTIPLIER 3.0 while the selector's drain lane
(goal-selector.py apply_drain_lane) admits a recurring goal only past
overdue_exemption_level >= 1.0 — with the shipped
substantive_demotion_overdue_exempt_ratio 5.0 on the selector's excess
scale, age >= 6 x interval_hours. The Unblock description steered its reader
to correcting the declared cadence — the one remedy that MOVES that admission
LATER — without naming the rescue's own clock. Measured on g-115-1434
(interval 74.67h): editing interval_hours to 168 moved admission 23.3 days
later and silenced the detector.

FIX SHAPE (the goal's verification outcomes):
  1. The rendered description names the subject's drain-lane admission time
     (age >= 6 x interval_hours) and states that lengthening interval_hours
     moves that admission later.
  2. The 'cadence corrected' verification branch carries the delay
     trade-off or points at the description sentence; no other branch text
     changes.

These tests pin BOTH sentences through the real _file_unblock payload
construction (only the daemon boundary is stubbed, the same shape as
test_recurring_starvation_apply.py), plus the degrade-to-quiet contract for
hand-built rows the module's other notes follow.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
RECURRING_STARVATION_PATH = SCRIPT_DIR / "recurring-starvation-check.py"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "recurring_starvation_check_drain_admission", RECURRING_STARVATION_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


rsc = _load_module()


def _row(gid: str = "g-115-1434", interval: float = 74.67,
         anchor: str = "2026-11-17T13:43:00", age_hours: float = 190.0,
         **extra) -> dict:
    """A hand-built starved row, the shape scan() emits ( anchor).

    interval/anchor may be None to exercise the degrade-to-quiet path; the
    derived ratio fields then carry sentinel values the renderer ignores
    (it reads interval_hours/anchor directly, not the ratios)."""
    iv = interval if isinstance(interval, (int, float)) and interval > 0 else 1.0
    row = {
        "goal_id": gid,
        "aspiration_id": "asp-115",
        "source": "world",
        "title": "recurring drain-admission probe",
        "age_hours": age_hours,
        "unevaluatable_preconditions": [],
        "anchor_field": "lastAchievedAt",
        "anchor": anchor,
        "interval_hours": interval,
        "basis_hours": iv,
        "basis_reason": "interval",
        "ratio": round(age_hours / iv, 2),
        "declared_ratio": round(age_hours / iv, 2),
        "basis_measured": False,
        "selector_excess_ratio": round(max(age_hours - iv, 0.0) / iv, 2),
        "intended_agent": "either",
        "dispatch_lane": None,
    }
    row.update(extra)
    return row


@pytest.fixture
def filed_payload(monkeypatch):
    """Run _file_unblock against a stubbed daemon; return the payload."""
    captured = {}

    def _stub_add_goal(asp_id, payload, source=None):
        captured["asp_id"] = asp_id
        captured["payload"] = payload
        return "g-115-9999"

    monkeypatch.setattr(rsc._rt, "aspirations_add_goal", _stub_add_goal)
    return captured


def test_description_names_admission_time_and_lengthening_tradeoff(filed_payload):
    """Outcome 1, sentence A: the admission clock is named, with the bar."""
    rsc._file_unblock(_row())
    desc = filed_payload["payload"]["description"]
    assert "drain lane" in desc, (
        "the description must name the selector's drain lane as the rescue clock")
    assert "6 x interval_hours" in desc, (
        "the admission bar must be stated as age >= 6 x interval_hours "
        "(shipped exempt_ratio 5.0 on the selector's excess scale)")
    assert "2026-12-06" in desc, (
        "the subject's own admission timestamp must be rendered "
        "(anchor 2026-11-17T13:43 + 6 x 74.67h = 2026-12-06T05:44)")
    assert "lengthening interval_hours moves that" in desc and "LATER" in desc, (
        "the description must warn that lengthening the cadence moves "
        "admission later")


def test_verification_outcome_carries_the_delay_tradeoff(filed_payload):
    """Outcome 2: the 'cadence corrected' branch carries the trade-off.

    The branch text is g-115-15745's cadence-edit wording (a correction does
    NOT close the Unblock), and it still carries this goal's delay
    trade-off — the merge of the two goals keeps both sentences.
    """
    rsc._file_unblock(_row())
    outcomes = filed_payload["payload"]["verification"]["outcomes"]
    assert len(outcomes) == 1, "no other branch text changes"
    branch = outcomes[0]
    assert "cadence" in branch
    assert "drain-lane admission" in branch and "later" in branch, (
        "the cadence-correction branch must carry the delay trade-off "
        "(or point at the description sentence)")


def test_description_renders_admission_for_a_short_interval_row(filed_payload):
    """The admission time tracks the subject's OWN interval, not a constant."""
    rsc._file_unblock(_row(gid="g-001-08", interval=6.0,
                           anchor="2026-12-01T00:00:00", age_hours=40.0))
    desc = filed_payload["payload"]["description"]
    assert "6 x interval_hours" in desc
    # 6.0h interval -> admission at anchor + 36h = 2026-12-02T12:00:00
    assert "2026-12-02T12:00:00" in desc


def test_row_without_usable_fields_degrades_to_no_admission_sentence(filed_payload):
    """Degrade-to-quiet: a hand-built row with no interval/anchor gets the
    pre-g-115-15652 text, never a wrong claim (same discipline as
    basis_note / routing_note)."""
    row = _row(interval=None, anchor=None)
    rsc._file_unblock(row)
    desc = filed_payload["payload"]["description"]
    assert "drain lane" not in desc
    # The rest of the description still renders.
    assert "last ran" in desc


def test_unreadable_config_omits_the_number_not_the_clock(filed_payload, monkeypatch):
    """When the exemption bar cannot be read, the sentence omits the number
    instead of asserting one — but a hand-built row still degrades quietly
    when the config itself is unreadable (no phantom admission time)."""
    def _boom(_filename):
        raise FileNotFoundError("aspirations.yaml missing")

    monkeypatch.setattr(rsc, "merged_config", _boom)
    note = rsc._drain_admission_note(_row())
    assert note == "", (
        "an unreadable config must degrade to the old text, not assert a bar")


def test_offset_bearing_anchor_renders_a_naive_admission_instant():
    """guard-1398: the parse goes through parse_naive_iso, so an anchor that
    carries a trailing Z or a numeric offset still renders a NAIVE instant.
    The sentence prints "<instant> UTC", and an aware datetime would print
    "<instant>+00:00 UTC" (and break naive age math in any later consumer)."""
    pattern = r"that is \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2} UTC"
    for anchor in ("2026-12-19T05:00:00",
                   "2026-12-19T05:00:00Z",
                   "2026-12-19T05:00:00+00:00"):
        note = rsc._drain_admission_note(_row(interval=24.0, anchor=anchor))
        assert re.search(pattern, note), (
            f"anchor {anchor!r} must render a naive admission instant, got: "
            f"{note[:260]!r}")


def test_unparseable_anchor_degrades_to_no_admission_sentence():
    """The anchor-unreadable branch returns the old text, never a wrong claim."""
    assert rsc._drain_admission_note(_row(anchor="not-a-timestamp")) == ""