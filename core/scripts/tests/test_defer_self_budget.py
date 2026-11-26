"""test_defer_self_budget.py: a defer that rests on the WRITER's own context
budget is refused at write time.

The canonical fixture is the defer one worker box wrote on 38 of the 40 budget
defers pending on 2026-11-24, verbatim but for the clock time. The negatives
are the shapes that share a word with the predicate and must still pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from gates.defer_self_budget import REFUSAL_PREFIX, budget_phrases, evaluate  # noqa: E402

CANON = ("precondition_unmet: released unstarted for context budget; a fresh-window "
         "Body re-derives; gated to 19:40Z")
ENDPOINT = ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"


def test_the_canonical_budget_defer_is_refused_with_both_ways_out():
    r = evaluate("g-115-1", CANON)
    assert r["refuse"] is True and r["checked"] is True
    assert r["phrases"] == ["context budget", "fresh-window body"]
    assert r["reason"].startswith(REFUSAL_PREFIX + " g-115-1:")
    # the message names the cost and the release the worker loop asks for
    assert "120 h" in r["reason"] and "EVERY Body" in r["reason"]
    assert "aspirations-release.sh g-115-1" in r["reason"] and "--reason-kind other" in r["reason"]
    assert "--force-defer" in r["reason"]


def test_every_alternative_fires_on_its_own():
    for text, phrase in (
        ("precondition_unmet: context window too tight to finish", "context window"),
        ("precondition_unmet: 9k tokens left to compact", "tokens left to compact"),
        ("precondition_unmet: few tokens before autocompact", "tokens before autocompact"),
        ("precondition_unmet: zone is tight here", "zone is tight"),
        ("precondition_unmet: zone reads tight", "zone reads tight"),
        ("precondition_unmet: zone tight", "zone tight"),
        ("precondition_unmet: a fresh-window Body should take it", "fresh-window body"),
        ("precondition_unmet: CONTEXT BUDGET", "context budget"),
    ):
        r = evaluate("g-115-1", text)
        assert r["refuse"] is True and r["phrases"] == [phrase], text


def test_triggers_on_the_field_whatever_the_structured_prefix():
    for prefix in ("precondition_unmet: ", "human_blocked: ", "blocked_on_dependency: ", ""):
        assert evaluate("g-115-1", prefix + "released for context budget")["refuse"] is True, prefix


def test_shared_words_and_real_preconditions_pass():
    for text in (
        "precondition_unmet: window not yet open; after_time 2026-11-25T03:00Z",
        "precondition_unmet: maintenance window opens at 03:00Z",
        "precondition_unmet: waits on the monthly budget review",
        "precondition_unmet: the deploy zone is offline until the fix lands",
        "precondition_unmet: the API token rotation lands first",
        "precondition_unmet: needs the context from g-115-2 before it can start",
        "human_blocked: the owner approves the spend",
        "precondition_unmet: a fresh window opens at 04:00Z",
    ):
        r = evaluate("g-115-1", text)
        assert r["refuse"] is False and r["phrases"] == [] and r["reason"] is None, text


def test_phrases_are_deduplicated_in_order():
    assert budget_phrases("Context budget; context budget; zone tight") == [
        "context budget", "zone tight"]


def test_fail_open_on_bad_input():
    class Boom:
        def __str__(self):
            raise RuntimeError("no text")

    for text in (None, "", "   ", Boom()):
        r = evaluate("g-115-1", text)
        assert r["refuse"] is False and r["checked"] is False, repr(text)
    # the goal id does not decide: the premise is in the text
    r = evaluate(None, CANON)
    assert r["refuse"] is True and "this goal" in r["reason"]


def test_endpoint_wires_it_on_the_field_before_the_narrative_branch():
    src = ENDPOINT.read_text(encoding="utf-8")
    i_prev = src.find("from gates.defer_self_artifact import evaluate as _self_eval\n")
    i_gate = src.find("from gates.defer_self_budget import evaluate as _budget_eval\n")
    i_narr = src.find("if _is_narrative_defer(field, value):")
    assert 0 < i_prev < i_gate < i_narr, "Layer 0c runs after 0b and before the narrative branch"
    block = src[src.rfind("if field == \"defer_reason\"", 0, i_gate):i_narr]
    assert '"X-Mind-Force-Defer"' in block, "the one shared override, no private bypass"
    assert '"error": "defer_self_budget"' in block


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
