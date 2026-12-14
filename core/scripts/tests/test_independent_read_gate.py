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
