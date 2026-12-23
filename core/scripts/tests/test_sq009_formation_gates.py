"""Regression pins for core/scripts/sq009_formation_gates.py (gap-071).

These are the Step 3.6 dogfood fixtures made permanent. The two defects being
pinned are not hypothetical — both shipped silently in this fleet:

  * g-115-4005 tallied the wrong key and tightened the calibration cap a full
    band without returning zero, so nothing looked broken.
  * guard-654: substring-matching "correct" counts CORRECTED (a MISS) as a hit,
    inverting the confirmed/corrected ratio.

The mutation test at the bottom is the load-bearing one: it asserts the suite
DISCRIMINATES at the value the caller actually consumes (the cap), not merely at
an intermediate tally. An earlier draft of these fixtures proved discrimination
at the tally while both variants mapped to the same cap — green through the very
defect it was written to catch (guard-1793).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sq009_formation_gates as gates  # noqa: E402
from sq009_formation_gates import SHAPE_NAME, _tally, cap_for, shape_gate  # noqa: E402


def _substring_tally(records):
    """The guard-654 defect, reproduced. 'CORRECTED' contains 'correct'."""
    hit = sum(1 for r in records if "correct" in (r.get("outcome") or "").lower())
    return hit, len(records) - hit


MIXED = (
    [{"outcome": "CONFIRMED"}] * 2
    + [{"outcome": "CORRECTED"}] * 3
    + [{"outcome": "UNRESOLVABLE"}]
)


def test_tally_matches_outcome_enum_exactly():
    assert _tally(MIXED) == (2, 3)


def test_unresolvable_excluded_from_denominator():
    # 6 records in, 5 scoreable out — UNRESOLVABLE is neither hit nor miss.
    assert sum(_tally(MIXED)) == 5


@pytest.mark.parametrize(
    "accuracy,expected_cap",
    [
        (0.0, 0.55),
        (0.399, 0.55),
        (0.40, 0.65),   # band boundary
        (0.599, 0.65),
        (0.60, 0.80),   # band boundary
        (0.799, 0.80),
        (0.80, None),   # band boundary — no cap at/above 0.80
        (1.0, None),
    ],
)
def test_cap_band_boundaries(accuracy, expected_cap):
    assert cap_for(accuracy) == expected_cap


def test_pass_and_fail_fixtures_drive_distinct_caps():
    """Anti-vacuity: a gate returning one verdict for both inputs is useless."""
    all_hit = [{"outcome": "CONFIRMED"}] * 10
    all_miss = [{"outcome": "CORRECTED"}] * 10
    h, m = _tally(all_hit)
    cap_pass = cap_for(h / (h + m))
    h, m = _tally(all_miss)
    cap_fail = cap_for(h / (h + m))
    assert cap_pass is None
    assert cap_fail == 0.55
    assert cap_pass != cap_fail


def test_substring_mutation_changes_the_consumed_cap():
    """guard-654 + guard-1793: discriminate at the CAP, not just the tally.

    7 CONFIRMED + 1 CORRECTED. Exact match -> 0.875 -> no cap. The substring
    defect inverts it to 1/8 -> 0.125 -> cap 0.55. Chosen precisely because a
    2C/3K fixture moves the tally while leaving BOTH variants in the 0.65 band,
    which would let this suite pass through the live defect.
    """
    fixture = [{"outcome": "CONFIRMED"}] * 7 + [{"outcome": "CORRECTED"}]

    h, m = _tally(fixture)
    correct_cap = cap_for(h / (h + m))

    bh, bm = _tally_broken = _substring_tally(fixture)
    broken_cap = cap_for(bh / (bh + bm))

    assert (h, m) == (7, 1)
    assert _tally_broken == (1, 7)          # fully inverted
    assert correct_cap is None
    assert broken_cap == 0.55
    assert correct_cap != broken_cap        # the defect moves the OUTPUT


# The claim-shape lane (). The specimen is the prediction formed at 0.65 that
# resolved CORRECTED ( description), with its product names made generic.
SPECIMEN_TITLE = "The per-member cache (PR 1409) leaves dashboard first byte at or above 500 ms p50"
SPECIMEN_CLAIM = (
    "After web-app PR 1409 (60 s per-member cache of the gateway reply) is merged to dev and "
    "deployed, dashboard first-byte p50 (N>=7 after one warm-up) is at least 500 ms and under "
    "2000 ms: the cache removes most of the 2653 ms floor but does not reach the under-500 ms target."
)


def test_the_specimen_is_held_to_the_shape_cap():
    v = shape_gate(SPECIMEN_CLAIM, SPECIMEN_TITLE, aggregate_cap=0.8)
    assert v["shape"] == SHAPE_NAME
    assert v["effective_cap"] == 0.5
    assert "guard-900" in v["advice"] and v["posture"] == "advise"


def test_naming_the_decisive_check_lifts_the_shape_cap():
    check = "count the probe reads that reach one cache instance"
    v = shape_gate(SPECIMEN_CLAIM, SPECIMEN_TITLE, check, aggregate_cap=0.8)
    assert v["effective_cap"] == 0.8 and v["advice"] is None and v["decisive_check"] == check
    # A placeholder is not a named check.
    assert shape_gate(SPECIMEN_CLAIM, SPECIMEN_TITLE, "n/a", aggregate_cap=0.8)["effective_cap"] == 0.5


@pytest.mark.parametrize("claim", [
    # current state: no change lands
    "The service uses two-phase scheduling and keeps one queue per tenant.",
    # a metric level with no change behind it
    "The session crash rate is below 2% this week.",
    # a change with no metric effect
    "After PR 12 lands, the team will revisit the design.",
    # a durability claim belongs to the persists lane (guard-1018, guard-1105)
    "After the fix lands the error rate stays eliminated for 30 days; the fix is durable.",
    # a delivery prediction with no metric effect
    "Pull request 699 will be merged before Friday.",
])
def test_a_non_intervention_claim_passes_untouched(claim):
    v = shape_gate(claim, aggregate_cap=0.8)
    assert v["shape"] is None and v["effective_cap"] == 0.8 and v["advice"] is None


def test_the_lower_of_the_two_ceilings_wins():
    assert shape_gate(SPECIMEN_CLAIM, aggregate_cap=0.45)["effective_cap"] == 0.45
    # No track record yet (calibration gate skipped): the shape cap still applies.
    assert shape_gate(SPECIMEN_CLAIM, aggregate_cap=None)["effective_cap"] == 0.5


def test_the_cli_adds_the_shape_block_only_when_a_claim_is_passed(monkeypatch, capsys):
    monkeypatch.setattr(gates, "calibration_gate", lambda: {
        "cap": 0.8, "n_total": 10, "n_resolved": 4, "n_archived": 6, "accuracy_pct": 60.0,
        "cap_basis": "aggregate", "caveat": "", "gate_skipped": False})
    monkeypatch.setattr(gates, "saturation_gate", lambda threshold: {
        "threshold": threshold, "n_in_flight": 0, "saturated": [], "by_category": {}})
    monkeypatch.setattr(sys, "argv", ["sq009", "--json", "--claim", SPECIMEN_CLAIM])
    assert gates.main() == 0
    assert json.loads(capsys.readouterr().out)["shape"]["effective_cap"] == 0.5
    monkeypatch.setattr(sys, "argv", ["sq009", "--claim", SPECIMEN_CLAIM])
    assert gates.main() == 0
    assert "claim shape: intervention-to-metric -> ceiling 0.50" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["sq009", "--json"])
    assert gates.main() == 0
    assert "shape" not in json.loads(capsys.readouterr().out)
