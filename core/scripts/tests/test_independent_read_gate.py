"""test_independent_read_gate.py -- unit coverage for the independent-read
claim gate (gates/independent_read.py), g-378-18062.

Contract under test: evaluate() refuses an ALPHA claim on a goal carrying the
'independent-read' tag, and ALLOWS everything else.

  - alpha + tag 'independent-read'            -> BLOCK (would_block=True).
  - non-alpha (bravo/zeta/either/...) + tag   -> ALLOW (the read is independent).
  - alpha + no tag / tag absent              -> ALLOW (not an independent read).
  - missing tags field / None / scalar tags  -> ALLOW (fail open).
  - non-dict goal                            -> ALLOW (fail open).
  - comma/semicolon-separated tags string    -> BLOCK when it contains the tag.
  - case/whitespace variants of the tag      -> BLOCK (normalised).

Pattern: direct evaluate() unit tests; _gate_log is monkeypatched to a no-op so
telemetry is not written to the real meta/gate-firings.jsonl during the run
(same pattern as test_operator_offload_gate.py / test_lane_pin_gate.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates import independent_read  # noqa: E402

# Neutralize telemetry (module-global reassignment; evaluate() resolves
# _gate_log from module namespace at call time).
independent_read._gate_log = lambda *a, **k: None  # noqa: E305

evaluate = independent_read.evaluate


def _goal(**extra):
    g = {"id": "g-test-1", "title": "Review: independent non-alpha read",
         "category": "pr-independent-review"}
    g.update(extra)
    return g


# ─── The ONE blocking path: alpha + the tag ───────────────────────────────

def test_alpha_with_tag_blocks():
    r = evaluate("alpha", _goal(tags=["framework-fix", "independent-read"]))
    assert r["would_block"] is True
    assert r["fired"] is True
    assert r["verdict"] == "out-of-independence"
    assert "independent-read" in r["reason"]


def test_alpha_with_only_tag_blocks():
    r = evaluate("alpha", _goal(tags=["independent-read"]))
    assert r["would_block"] is True


def test_alpha_block_is_case_and_whitespace_insensitive():
    r = evaluate("alpha", _goal(tags=[" Independent-Read "]))
    assert r["would_block"] is True


def test_alpha_block_accepts_comma_string_tags():
    r = evaluate("alpha", _goal(tags="framework-fix,independent-read"))
    assert r["would_block"] is True


# ─── Non-alpha claims PASS (the read stays independent) ───────────────────

def test_non_alpha_with_tag_allows():
    for agent in ("bravo", "zeta", "foxtrot", "echo", "charlie"):
        r = evaluate(agent, _goal(tags=["independent-read"]))
        assert r["would_block"] is False, f"{agent} should be allowed"
        assert r["fired"] is False


def test_non_alpha_block_message_not_used():
    r = evaluate("bravo", _goal(tags=["independent-read"]))
    assert r["reason"] == "no-tag"


# ─── Untagged goals ALLOW (not an independent read) ───────────────────────

def test_alpha_without_tag_allows():
    r = evaluate("alpha", _goal(tags=["framework-fix", "claim-gate"]))
    assert r["would_block"] is False


def test_alpha_with_empty_tags_allows():
    r = evaluate("alpha", _goal(tags=[]))
    assert r["would_block"] is False
    assert r["fired"] is False


def test_alpha_missing_tags_field_allows():
    g = {"id": "g-test-2", "title": "Review: some read"}
    r = evaluate("alpha", g)
    assert r["would_block"] is False


def test_alpha_none_tags_allows():
    r = evaluate("alpha", _goal(tags=None))
    assert r["would_block"] is False


def test_alpha_scalar_tags_allows():
    r = evaluate("alpha", _goal(tags="just-a-string-no-separator"))
    # A scalar with no separator is treated as a single tag; 'just-a-string-no-separator'
    # is not the marker, so it allows.
    assert r["would_block"] is False


# ─── Malformed input fails OPEN (a broken gate never wedges claims) ───────

def test_non_dict_goal_allows():
    r = evaluate("alpha", None)
    assert r["would_block"] is False


def test_non_dict_goal_with_tag_list_allows():
    r = evaluate("alpha", ["not", "a", "goal"])
    assert r["would_block"] is False


def test_empty_agent_allows():
    r = evaluate("", _goal(tags=["independent-read"]))
    assert r["would_block"] is False


# ─── : not_by, the suffix tag, and the text flag ──────────────
#
# The founding case:  asked for a read "not alpha, not the author",
# carried the tag 'use-reader-independent-read' (the exact tag missed it) and
# was claimed by alpha. not_by is the structured exclusion; text only flags.

def test_not_by_refuses_the_named_agent():
    r = evaluate("bravo", _goal(not_by=["bravo"]))
    assert r["would_block"] is True and r["fired"] is True
    assert r["verdict"] == "not-by"
    assert "not_by" in r["reason"] and r["evidence"] == ["not_by=['bravo']"]


def test_not_by_allows_every_other_agent():
    for agent in ("alpha", "zeta", "echo"):
        r = evaluate(agent, _goal(not_by=["bravo"]))
        assert r["would_block"] is False, agent


def test_not_by_is_normalised_and_read_leniently():
    assert evaluate("alpha", _goal(not_by=[" Alpha "]))["would_block"] is True
    # A string can only come from a hand-made or merged row (the writers refuse
    # it), so it is read as its names rather than ignored.
    assert evaluate("alpha", _goal(not_by="bravo, alpha"))["would_block"] is True


def test_empty_not_by_keeps_the_marker_tag_refusal():
    r = evaluate("alpha", _goal(not_by=[], tags=["independent-read"]))
    assert r["would_block"] is True and r["verdict"] == "out-of-independence"


def test_suffix_tag_refuses_alpha_in_the_founding_case():
    g = {"id": "g-391-253", "title": "Delta read of the use reader",
         "tags": ["use-reader-independent-read", "g-391-251", "delta-read"],
         "description": "An independent read of the rework (not alpha, not the author)."}
    r = evaluate("alpha", g)
    assert r["would_block"] is True and r["verdict"] == "out-of-independence"
    assert r["evidence"] == ["use-reader-independent-read"]
    assert evaluate("zeta", g)["would_block"] is False


def test_a_tag_that_only_contains_the_marker_does_not_refuse():
    r = evaluate("alpha", {"id": "g-t-0", "title": "Notes",
                           "tags": ["independent-reader-notes", "independent-read-x"]})
    assert r["would_block"] is False and r["verdict"] == "no-tag"


def test_text_exclusion_flags_and_never_refuses():
    g = {"id": "g-t-1", "title": "Review: PR 1460",
         "description": "An independent read, not by alpha."}
    r = evaluate("alpha", g)
    assert r["would_block"] is False and r["fired"] is False
    assert r["verdict"] == "text-names-agent"
    assert "g-t-1" in r["flag"] and "'alpha'" in r["flag"]
    assert r["reason"] == r["flag"]
    assert "flag" not in evaluate("zeta", g)


def test_conditional_text_exclusion_only_flags():
    #  shape: the exclusion holds only for risk-class diffs, and the
    # same goal asks alpha by name. A refusal here would wedge a legitimate claim.
    g = {"id": "g-394-41", "title": "Review: PR 1439",
         "description": "The captain wants a NON-alpha read where the diff is "
                        "risk class, and asks that alpha's Bodies read 1439."}
    r = evaluate("alpha", g)
    assert r["would_block"] is False and "flag" in r


def test_empty_not_by_silences_the_text_flag():
    g = {"id": "g-t-2", "title": "Review: PR 1460", "not_by": [],
         "description": "An independent read, not by alpha."}
    r = evaluate("alpha", g)
    assert r["would_block"] is False and "flag" not in r


def test_text_flag_needs_a_read_goal():
    g = {"id": "g-t-3", "title": "Fix the parser",
         "description": "Must be done by someone other than alpha."}
    r = evaluate("alpha", g)
    assert r["would_block"] is False and "flag" not in r


def test_possessive_and_numbered_mentions_are_not_exclusions():
    hits = independent_read.text_exclusions(
        {"title": "Review: x", "description": "not alpha's call; not alpha-769"},
        ["alpha"])
    assert hits == []


def test_text_exclusions_reads_each_phrase_shape():
    for phrase in ("a non-alpha read", "not by alpha", "not from the alpha",
                   "anyone other than alpha", "neither alpha nor bravo"):
        hits = independent_read.text_exclusions(
            {"title": "Review: x", "description": phrase}, ["alpha", "either", "Bad Name"])
        assert [a for a, _ in hits] == ["alpha"], phrase


def test_not_by_problem_shapes():
    p = independent_read.not_by_problem
    assert p(None) is None
    assert p([]) is None
    assert p(["alpha", "zeta"]) is None
    assert "JSON list" in p("alpha")
    assert "JSON list" in p({"alpha": 1})
    assert "agent names" in p(["Al pha"])
    assert "agent names" in p([7])
    assert "routing value" in p(["either"])


def test_not_by_problem_refuses_a_goal_nobody_could_claim():
    p = independent_read.not_by_problem
    assert "intended_agent 'alpha'" in p(["alpha"], intended_agent="alpha")
    assert "intended_agent 'alpha'" in p(["alpha"], intended_agent=" Alpha ")
    assert p(["alpha"], intended_agent="either") is None
    assert p(["alpha"], intended_agent="zeta") is None
    assert "every active agent" in p(["alpha", "bravo"],
                                      active_agents={"alpha", "bravo", "either"})
    assert p(["alpha"], active_agents={"alpha", "bravo", "either"}) is None


def test_not_by_problem_does_not_check_names_against_the_roster():
    # rb-1700: a name later dropped from the roster must still validate.
    assert independent_read.not_by_problem(
        ["charlie"], active_agents={"alpha", "bravo"}) is None


def test_is_read_goal():
    f = independent_read.is_read_goal
    assert f({"title": "Review: PR 12"})
    assert f({"title": "  review : PR 12"})
    assert f({"title": "Independent read of the use reader"})
    assert f({"title": "Delta pass", "tags": ["x-independent-read"]})
    assert not f({"title": "Fix: reviewer bug"})
    assert not f({"title": "Previewing review: no"})
    assert not f(None)


def test_telemetry_false_writes_no_record(monkeypatch):
    calls = []
    monkeypatch.setattr(independent_read, "_gate_log",
                        lambda gate_id, decision, **kw: calls.append(decision))
    g = _goal(not_by=["bravo"])
    quiet = evaluate("bravo", g, telemetry=False)
    assert calls == []
    loud = evaluate("bravo", g)
    assert calls == ["block"]
    assert quiet == loud
