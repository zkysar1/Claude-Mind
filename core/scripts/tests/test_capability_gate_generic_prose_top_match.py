"""test_capability_gate_generic_prose_top_match.py —  / rb-4783.

Three measured Layer-D false-Unblock filings, ALL one shape: the top match is
a SOLE shared token that is a COMMON ENGLISH WORD (surface/studio/scan), not a
structural or domain identifier, and it false-matched a multi-word forged-skill
trigger on that one token.

  FP1 2026-12-07T16:13:30  trigger=scan   -> access-email             (g-115-17162)
  FP2 2026-12-13T18:52:26  trigger=surface-> audit-public-web-surface (g-383-136)
  FP3 2026-12-13T02:52:37  trigger=studio -> access-roblox-studio     (g-391-165)

Fix under test (rb-4783 pattern — exemption detector, NOT a de-match): the
consequence of a generic-prose top match is suppressed (the auto-filed Unblock
is not emitted) while would_block + matches still stand for the audit ledger.
The matching direction is untouched, so the g-248-105 / g-115-1883 recall
pins ("cannot access EFS", genuine commit/push) keep firing.

SAFETY DIRECTION (why both ways): the FP half is load-bearing — an unsuppressed
Unblock files a spurious HIGH goal that tops the selector queue. The RECALL half
is equally load-bearing — suppressing a genuine capability reference would
re-open the g-115-792 anti-pattern (wrongly user-gating agent work).

Tests are PURE-function level with the LIVE registry (the three FP tokens were
measured against the canonical gate invocation on this box). The defer texts
below are the verbatim parent defer_reasons that triggered the real filings.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from _frontier_world import requires_frontier_world
from _paths import WORLD_DIR

SCRIPT_DIR = Path(__file__).resolve().parent
GATES_CAPABILITY_PY = SCRIPT_DIR.parent / "gates" / "capability.py"
SKILLS_DIR = SCRIPT_DIR.parent.parent.parent / ".claude" / "skills"

# The FP and recall cases below run the live registry; the detector unit cases at the end do not, so only
# the first group is skipped in a world that is not the frontier origin's.
_LIVE_REGISTRY = requires_frontier_world(
    "its cases name forged skills that only the frontier origin's registry holds")


def _load_mod():
    spec = importlib.util.spec_from_file_location(
        "capability_gate_gptm", GATES_CAPABILITY_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load_mod()


def _evaluate(text: str) -> dict:
    return M.evaluate(text, suggest_unblock=True, for_goal_id="g-test",
                      world_dir=WORLD_DIR, skills_dir=SKILLS_DIR,
                      caller_context="defer", agent_name="alpha")


# ---------------------------------------------------------------------------
# FP half: the three measured false-Unblock defer texts must SUPPRESS the
# auto-filed Unblock consequence (unblock_suggested False) while keeping
# would_block True and the telemetry flag set.
# ---------------------------------------------------------------------------

_FP_SCAN = ("waiting for the scan classifier sites to be reviewed before "
            "this can proceed")

_FP_SURFACE = (
    "precondition_unmet: pc-g383129-resolver-llmconfig-merged — outcome 3 "
    "(a DEV start of an openai-standard character logs that config at the "
    "resolver) is not due until the resolver (g-383-125) and llmConfig "
    "(ManageCharacters PR #52 / g-383-128) land on dev. Web-app surface for "
    "outcomes 1+2 is green on PR #1455 at 11643c1d."
)

_FP_STUDIO = (
    "precondition_unmet: pc-g391132-pr497-merge-turn. The PR 497 independent "
    "non-alpha verdict arrived — verdict-reader role discharged. The wait is on "
    "a named external gate, not a capability: the Roblox-plane DEV merge TURN "
    "naming PR 497 is not in flight. Downstream ordered gates: (1) Collect "
    "production promotion still OPEN; (2) the DEV merge turn names PR 497; "
    "(3) foxtrot STUDIO HELD reply; (4) billed pinned run."
)


@_LIVE_REGISTRY
def test_fp_scan_suppresses_unblock():
    r = _evaluate(_FP_SCAN)
    assert r["unblock_suggested"] is False, (
        "scan false-Unblock must be suppressed (g-378-17832 FP1)")
    assert r["would_block"] is True, "refusal direction preserved"
    assert r["generic_prose_top_match_detected"] is True
    assert r["generic_prose_top_match_skill"] == "access-email"


@_LIVE_REGISTRY
def test_fp_surface_suppresses_unblock():
    r = _evaluate(_FP_SURFACE)
    assert r["unblock_suggested"] is False, (
        "surface false-Unblock must be suppressed (g-378-17832 FP2)")
    assert r["would_block"] is True
    assert r["generic_prose_top_match_detected"] is True
    assert r["generic_prose_top_match_skill"] == "audit-public-web-surface"


@_LIVE_REGISTRY
def test_fp_studio_suppresses_unblock():
    r = _evaluate(_FP_STUDIO)
    assert r["unblock_suggested"] is False, (
        "studio false-Unblock must be suppressed (g-378-17832 FP3)")
    assert r["would_block"] is True
    assert r["generic_prose_top_match_detected"] is True
    assert r["generic_prose_top_match_skill"] == "access-roblox-studio"


# ---------------------------------------------------------------------------
# RECALL half: genuine capability references must NOT be suppressed by the
# guard. These are the  /  pins — domain identifiers and
# imperative verbs that name a real action.
# ---------------------------------------------------------------------------

@_LIVE_REGISTRY
def test_recall_efs_not_suppressed_by_guard():
    r = _evaluate("cannot access EFS")
    assert r["generic_prose_top_match_detected"] is False, (
        "efs is a domain identifier, not a common-prose token")
    assert r["would_block"] is True, "refusal direction preserved"


@_LIVE_REGISTRY
def test_recall_roblox_not_suppressed_by_guard():
    r = _evaluate("the roblox bridge is down")
    assert r["generic_prose_top_match_detected"] is False
    assert r["would_block"] is True


@_LIVE_REGISTRY
def test_recall_commit_still_fires_unblock():
    r = _evaluate("commit the hotfix and push")
    assert r["generic_prose_top_match_detected"] is False, (
        "commit is an imperative verb naming a real action")
    assert r["unblock_suggested"] is True, (
        "genuine commit reference must still emit an Unblock")


@_LIVE_REGISTRY
def test_recall_push_still_fires_unblock():
    r = _evaluate("push the fix to main")
    assert r["generic_prose_top_match_detected"] is False
    assert r["unblock_suggested"] is True


# ---------------------------------------------------------------------------
# Detector unit: _is_generic_prose_top_match is deliberately narrow.
# ---------------------------------------------------------------------------

def test_detector_empty_matches():
    assert M._is_generic_prose_top_match([]) is False


def test_detector_multi_token_top_not_suppressed():
    # A top match carried by 2+ tokens is never a sole common-prose token.
    top = {"matched_keyword": "surface", "all_matched_keywords": ["surface", "web"]}
    assert M._is_generic_prose_top_match([top]) is False


def test_detector_non_generic_top_not_suppressed():
    # 'efs' is a domain identifier, not in _GENERIC_PROSE_TOPWORDS.
    top = {"matched_keyword": "efs", "all_matched_keywords": ["efs"]}
    assert M._is_generic_prose_top_match([top]) is False


def test_detector_sole_common_word_is_suppressed():
    # The positive half, on a match made up here: it needs no registry, so a detector that never fires is seen everywhere.
    top = {"matched_keyword": "surface", "all_matched_keywords": ["surface"]}
    assert M._is_generic_prose_top_match([top]) is True
