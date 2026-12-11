"""test_defer_self_holder.py: a precondition_unmet defer that waits on the
goal's OWN holder, while nobody claims the goal, is refused at write time.

The canonical fixture is the g-391-03 defer measured 2026-12-07 (deadlock by
construction: the defer hides the goal from every selector, so no holder can
ever exist to ask — rb-102207). The negatives are the shapes that share a word
with the predicate and must still pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from gates.defer_self_holder import (  # noqa: E402
    REFUSAL_PREFIX, census, evaluate, holder_phrases)

# The clause that makes the  defer a deadlock, verbatim.
CANON_CLAUSE = ("precondition_unmet: no dry run from the lane box has read "
                "would-launch=yes. what remains is gate 1 FAIL (the caps and "
                "prediction posts, which echo posts when the g-391-03 holder "
                "asks with the visit's plan) and gate 5 FAIL.")

UNCLAIMED = {"id": "g-391-03", "status": "pending", "claimed_by": None,
             "claimed_by_sid": None, "defer_reason": CANON_CLAUSE}

ENDPOINT = ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"


def test_the_canonical_incident_defer_is_refused_with_both_ways_out():
    r = evaluate("g-391-03", CANON_CLAUSE, goal_record=UNCLAIMED)
    assert r["refuse"] is True and r["checked"] is True
    assert "holder" in r["phrases"]
    assert r["reason"].startswith(REFUSAL_PREFIX + " g-391-03:")
    # the message names the class, the rb citation and both legal ways out
    assert "rb-102207" in r["reason"]
    assert "CLAIM IT" in r["reason"] and "--force-defer" in r["reason"]
    assert "NAME THE REAL PRECONDITION" in r["reason"]


def test_every_holder_phrase_fires_on_its_own():
    for text in (
        "precondition_unmet: waiting until the holder posts the cap",
        "precondition_unmet: echo posts when the holder asks",
        "precondition_unmet: the next holder must claim first",
        "precondition_unmet: this goal's holder must be the one to post",
        "precondition_unmet: the claimant must verify before re-probe",
        "precondition_unmet: whoever holds the goal must post the result",
        "precondition_unmet: holder of the goal awaits the dry run",
    ):
        r = evaluate("g-353-1", text, goal_record=UNCLAIMED)
        assert r["refuse"] is True, text
        assert r["phrases"], text


def test_another_goals_holder_is_a_real_precondition_and_passes():
    for text in (
        "precondition_unmet: waiting until the g-391-30 holder posts the cap",
        "precondition_unmet: echo posts when the g-383-20 holder asks",
        "precondition_unmet: the holder of g-374-16950 lands first",
    ):
        r = evaluate("g-391-03", text, goal_record=UNCLAIMED)
        assert r["refuse"] is False and r["reason"] is None, text


def test_a_live_claimant_means_the_holder_can_act():
    claimed = {"id": "g-391-03", "status": "in-progress", "claimed_by": "alpha",
               "claimed_by_sid": "sid-1"}
    r = evaluate("g-391-03", CANON_CLAUSE, goal_record=claimed)
    assert r["refuse"] is False and r["checked"] is False


def test_no_record_supplied_skips_never_guesses():
    r = evaluate("g-391-03", CANON_CLAUSE)
    assert r["refuse"] is False and r["checked"] is False
    assert "no goal record" in r["skip_reason"]


def test_without_the_precondition_prefix_the_lane_is_off():
    r = evaluate("g-391-03", "waiting until the holder asks",
                 goal_record=UNCLAIMED)
    assert r["refuse"] is False and r["checked"] is False
    assert "precondition_unmet" in r["skip_reason"]


def test_holder_without_a_dependency_marker_is_provenance():
    r = evaluate("g-391-03",
                 "precondition_unmet: the claimant already posted; re-probing",
                 goal_record=UNCLAIMED)
    assert r["refuse"] is False and r["phrases"] == []


def test_bad_goal_id_is_a_noop():
    r = evaluate("not-a-goal", CANON_CLAUSE, goal_record=UNCLAIMED)
    assert r["refuse"] is False and r["checked"] is False


def test_fail_open_on_bad_input():
    class Boom:
        def __str__(self):
            raise RuntimeError("no text")

    for text in (None, "", "   ", Boom()):
        r = evaluate("g-391-03", text, goal_record=UNCLAIMED)
        assert r["refuse"] is False and r["reason"] is None


def test_phrases_are_deduplicated_in_order():
    assert holder_phrases("the holder; the Holder; the claimant; the claimant") == [
        "the holder", "claimant"]


def test_census_counts_and_routes_the_live_store():
    goals = [
        UNCLAIMED,
        {"id": "g-391-30", "status": "pending", "claimed_by": None,
         "defer_reason": "precondition_unmet: waiting until the g-391-03 holder "
                         "asks with the visit's plan"},  # other goal's holder: passes
        {"id": "g-999-99", "status": "pending", "claimed_by": None,
         "defer_reason": "precondition_unmet: echo posts when the g-999-99 "
                         "holder asks"},  # own goal's holder: deadlocks, refuses
        {"id": "g-374-821", "status": "in-progress", "claimed_by": "alpha",
         "claimed_by_sid": "sid-1",
         "defer_reason": "precondition_unmet: the holder must emit the events"},
        {"id": "g-374-16908", "status": "pending", "claimed_by": None,
         "defer_reason": "not-due: merge window closes at 18:00Z"},
    ]
    c = census(goals)
    assert c["checked"] == 5  # UNCLAIMED carries defer_reason; the not-due record is counted too
    assert sorted(r["id"] for r in c["refusals"]) == ["g-391-03", "g-999-99"]
    passes = {p["id"]: p["reason"] for p in c["passes"]}
    assert passes["g-391-30"] == "no-holder-phrase"  # other goal's holder
    assert passes["g-374-821"] == "claimed"


def test_the_endpoint_wires_the_gate_after_the_budget_lane():
    src = ENDPOINT.read_text(encoding="utf-8")
    assert "gates.defer_self_holder import evaluate as _holder_eval" in src
    i_budget = src.index("gates.defer_self_budget import evaluate as _budget_eval")
    i_holder = src.index("gates.defer_self_holder import evaluate as _holder_eval")
    assert i_budget < i_holder  # the new lane follows the budget lane
    assert '"gate": "defer-self-holder"' in src
