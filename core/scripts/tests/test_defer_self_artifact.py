"""test_defer_self_artifact.py — a defer that waits on the goal's OWN unlanded
artifact is refused at write time (g-353-109).

The canonical fixture is the g-373-12 defer as it survives: quoted, with bravo's
own ellipses, in the goal's progress_note (2026-09-15T11:09Z) and on the
decisions board (msg-20260915-111404-bravo-840). The unelided original is not
recoverable — every 2026-09-15 history snapshot of the store is dropped and no
board post carries it — so the regression is pinned to the words that were
recorded. The record half is the goal's own progress_note clause, verbatim from
its note archive.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from gates.defer_self_artifact import (  # noqa: E402
    ADVISORY_PREFIX, REFUSAL_PREFIX, evaluate, own_artifact_tokens)

CANON_DEFER = ("precondition_unmet: PR #528 ... is open and unmerged ... Neither gate "
               "is agent-clearable right now: the merge is the named external signal.")
CANON_RECORD = {
    "progress_note": (
        "=== alpha WORKER Body, cc-09, SID fdfc7f97, 2026-09-15T06:0x-06:17Z — OUTCOME 2 "
        "BUILT AND\nTESTED. PR #528 open (example-owner/Ayoai-Environment-Server, base dev, "
        "branch\ng-373-12-finding-through-vessel, commit c8c0a23). Implemented exactly "
        "the design bravo\ndecided at 05:2x; I re-derived nothing."),
}
ENDPOINT = ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"


def test_canonical_g_373_12_defer_is_refused_through_the_goals_own_record():
    r = evaluate("g-373-12", CANON_DEFER, goal_record=CANON_RECORD)
    assert r["refuse"] is True
    b = r["bindings"][0]
    assert b["ref"] == "PR #528" and b["token"] == "g-373-12-finding-through-vessel"
    # the message names the artifact and BOTH legal responses
    assert r["reason"].startswith(REFUSAL_PREFIX + " g-373-12")
    assert "PR #528" in r["reason"] and "g-373-12-finding-through-vessel" in r["reason"]
    assert "LAND IT" in r["reason"] and "STATE WHY YOU CANNOT" in r["reason"]
    assert "--force-defer" in r["reason"]


def test_canonical_passes_once_the_self_reference_is_removed():
    stripped = CANON_DEFER.replace("PR #528 ", "")
    assert evaluate("g-373-12", stripped, goal_record=CANON_RECORD)["refuse"] is False
    # and the PR alone proves nothing: without the goal's own binding it is external
    assert evaluate("g-373-12", CANON_DEFER, goal_record={"progress_note": "PR #528 is a "
                    "sibling's work."})["refuse"] is False
    assert evaluate("g-373-12", CANON_DEFER)["refuse"] is False  # no record: lane 2 skipped


def test_triggers_on_the_field_whatever_the_structured_prefix():
    # the canonical defer is itself precondition_unmet: — the live corpus is all-structured
    for prefix in ("precondition_unmet: ", "human_blocked: ", ""):
        text = prefix + "waiting for branch g-353-109-self-artifact, still open and unmerged."
        assert evaluate("g-353-109", text)["refuse"] is True, prefix


def test_a_goal_past_the_five_digit_sequence_is_still_checked():
    #  is the first id a {1,5} sequence bound rejects. Rejected ids get
    # the no-op ALLOW, so a bound would switch the gate off for every later goal.
    text = "precondition_unmet: waiting for branch g-115-100000-fix-gate, still open and unmerged."
    r = evaluate("g-115-100000", text)
    assert r["checked"] is True and r["refuse"] is True


def test_endpoint_wires_it_on_the_field_before_the_narrative_branch():
    src = ENDPOINT.read_text(encoding="utf-8")
    i_gate = src.find("from gates.defer_self_artifact import evaluate as _self_eval\n")
    i_narr = src.find("if _is_narrative_defer(field, value):")
    assert 0 < i_gate < i_narr, "Layer 0b must run before, and independently of, the narrative branch"
    block = src[src.rfind("if field == \"defer_reason\"", 0, i_gate):i_narr]
    assert '"X-Mind-Force-Defer"' in block, "the one shared override, no private bypass"
    assert '"error": "defer_self_artifact"' in block
    assert "from gates.defer_self_artifact import evaluate as _self_eval2" in src, "advisory half wired"


def test_branch_path_and_commit_scope_tokens_are_artifacts():
    assert own_artifact_tokens("g-353-109", "on branch g-353-109-fix-gate") == ["g-353-109-fix-gate"]
    assert own_artifact_tokens("g-353-109", "fix/g-353-109-gate lands") == ["fix/g-353-109-gate"]
    assert own_artifact_tokens("g-353-109", "commit 'fix(g-353-109): refuse' ") == ["fix(g-353-109):"]
    assert evaluate("g-353-109", "commit 'fix(g-353-109): x' is not yet on main")["refuse"] is True


def test_markers_and_predicate_ids_are_not_artifacts():
    # the measured false positives: '<goal-id>-<slug>' is ALSO the marker/predicate convention
    for text in (
        "precondition_unmet: window not yet open; machine-evaluable as the after_time "
        "predicate g-370-63-dev-row-window in verification.preconditions",
        "precondition_unmet: owned by g-115-8930 (id in progress_note marker "
        "g-115-8891-discharged-dep-provenance-20260922), not yet merged there",
    ):
        gid = "g-370-63" if "g-370-63" in text else "g-115-8891"
        assert own_artifact_tokens(gid, text) == [], text
        assert evaluate(gid, text)["refuse"] is False


def test_a_landed_own_artifact_cited_as_provenance_is_allowed():
    record = {"progress_note": "Shipped: PR #523 \"fix(g-374-15): label\" from branch "
                               "fix/g-374-15-sidecar-agent-label. Commit dde1022."}
    text = ("precondition_unmet: outcomes are launch-gated. Code is SHIPPED: commit dde1022, "
            "PR #523 merged 4bf785a4, deploy run success; needs a real launched instance.")
    r = evaluate("g-374-15", text, goal_record=record)
    assert r["refuse"] is False and r["bindings"] == []


def test_bare_own_id_and_longer_ids_are_prose():
    assert own_artifact_tokens("g-353-109", "g-353-109 waits on the window (g-353-109).") == []
    assert own_artifact_tokens("g-353-109", "see g-353-109/g-353-110 and g-353-109/17/29") == []
    #  must never match inside 's branch
    assert evaluate("g-373-1", "branch g-373-12-foo is still open")["refuse"] is False


def test_grant_verb_advisory_never_refuses_and_a_probe_silences_it():
    r = evaluate("g-353-109", "precondition_unmet: the merge is the named external signal")
    assert r["refuse"] is False and r["advisories"]
    assert r["advisories"][0].startswith(ADVISORY_PREFIX)
    probed = evaluate("g-353-109", "precondition_unmet: the merge waits; probed "
                      "gh pr view -> rc=1, branch protection requires review")
    assert probed["advisories"] == [] and probed["refuse"] is False


#  (2026-11-28): a worker parked the goal on its own draft PR. The defer
# named only the stored predicate id; the release note bound the PR to the goal's branch.
SELF_WAIT_RECORD = {
    "progress_note": (
        "u1-fold-build-20261119 (alpha, pass 91): outcome 1 built and proven. - Draft PR "
        "1014 to dev, branch alpha/g-374-2365-fold-mind-usage-into-env-row, head 31245236 "
        "(base dev beccfdc0). Not READY, no review requested, no merge."),
    "verification": {"outcomes": [], "checks": [], "preconditions": [
        {"type": "pr_merged", "id": "pr1014-merged", "repo": "example-owner/example-repo",
         "pr": 1014}]},
}


def test_a_stored_wait_id_on_the_goals_own_pr_is_refused():
    for text in ("precondition_unmet:pr1014-merged", "precondition_unmet: pr1014-merged",
                 "precondition_unmet: pc-2365-window, pr1014-merged"):
        r = evaluate("g-374-2365", text, goal_record=SELF_WAIT_RECORD)
        assert r["refuse"] is True, text
        b = r["bindings"][0]
        assert b["key"] == "1014" and b["wait"] == "pr1014-merged", text
        assert b["token"] == "alpha/g-374-2365-fold-mind-usage-into-env-row"
        assert "stored wait pr1014-merged" in r["reason"]
    # the id alone decides: the release path writes the defer BEFORE the predicate
    bare = {"progress_note": SELF_WAIT_RECORD["progress_note"]}
    assert evaluate("g-374-2365", "precondition_unmet:pr1014-merged", goal_record=bare)["refuse"] is True
    assert evaluate("g-373-12", "precondition_unmet:pr528-merged", goal_record=CANON_RECORD)["refuse"] is True


def test_a_wait_id_that_is_another_goals_pr_or_not_the_gate_is_allowed():
    # 's live shape: two PRs no line of this record ties to the goal
    assert evaluate("g-374-2365", "precondition_unmet:pr28-merged,pr16-merged",
                    goal_record=SELF_WAIT_RECORD)["refuse"] is False
    # outside the leading id list, or with no prefix, the id is history
    for text in ("precondition_unmet: the DEV re-run has not happened; pr1014-merged passed",
                 "precondition_unmet: the DEV window is shut; earlier gates were "
                 "pc-2365-window, pr1014-merged",
                 "pr1014-merged is the wait"):
        assert evaluate("g-374-2365", text, goal_record=SELF_WAIT_RECORD)["refuse"] is False, text


def test_a_stored_pr_merged_wait_named_first_is_refused_unless_it_merged():
    # 's live shape: the first clause names the PR, the record stores its merge
    rec = {"progress_note": "UNIT (alpha worker Body, 2026-11-13): draft PR 945 -> dev, "
                            "branch alpha/g-374-1863-once-subgoal-idempotent, head 2eb68c76.",
           "verification": {"preconditions": [{"type": "pr_merged", "id": "pr-945-merged",
                                               "repo": "example-owner/example-repo", "pr": 945}]}}
    text = "precondition_unmet: PR 945 (example-repo -> dev) goes in only at its DEV sequencer TURN."
    r = evaluate("g-374-1863", text, goal_record=rec)
    assert r["refuse"] is True and r["bindings"][0]["wait"] == "pr-945-merged"
    # without the stored wait the clause says nothing about landing, and without the
    # prefix the first clause is not a stated gate
    notes_only = {"progress_note": rec["progress_note"]}
    assert evaluate("g-374-1863", text, goal_record=notes_only)["refuse"] is False
    unprefixed = text.replace("precondition_unmet: ", "")
    assert evaluate("g-374-1863", unprefixed, goal_record=rec)["refuse"] is False
    # a clause that says it merged is history, stored wait or not
    merged = "precondition_unmet: PR 945 merged at 4bf785a4; waiting on the launch window."
    assert evaluate("g-374-1863", merged, goal_record=rec)["refuse"] is False
    # a later clause is not the gate
    later = "precondition_unmet: the launch window is shut; PR 945 is named for context."
    assert evaluate("g-374-1863", later, goal_record=rec)["refuse"] is False


#  (2026-12-06): a decomposition successor whose defer waits on the
# merge of its ORIGIN's PR. The origin id (from origin_signal "decomposition:...")
# counts as the goal's own for both ownership lanes;  waited 39 h on a
# merge that was its own step 2 before this existed.
ORIGIN_RECORD = {
    "origin_signal": "decomposition:g-374-2497",
    "progress_note": "Draft PR 1234 open, branch alpha/g-374-2497-fold-x, head abc1234.",
}
ORIGIN_DEFER = "precondition_unmet: PR 1234 is open and unmerged."


def test_a_successor_defer_on_its_origin_unlanded_artifact_is_refused():
    # lane 2: the successor's record ties the ORIGIN's PR to the ORIGIN's branch
    r = evaluate("g-115-16230", ORIGIN_DEFER, goal_record=ORIGIN_RECORD)
    assert r["refuse"] is True
    b = r["bindings"][0]
    assert b["key"] == "1234" and b["token"] == "alpha/g-374-2497-fold-x"
    assert b["owner"] == "g-374-2497"
    # lane 1: the defer names the origin's branch as unlanded in its own text
    r = evaluate("g-115-16230", "precondition_unmet: waiting on branch "
                    "alpha/g-374-2497-fold-x, still open and unmerged.",
                 goal_record=ORIGIN_RECORD)
    assert r["refuse"] is True
    assert r["artifacts"][0]["token"] == "alpha/g-374-2497-fold-x"
    assert r["artifacts"][0]["owner"] == "g-374-2497"
    # and the reason names the origin id, not the successor's
    assert "g-374-2497" in r["reason"] or "g-374-2497" in evaluate(
        "g-115-16230", ORIGIN_DEFER, goal_record=ORIGIN_RECORD)["reason"]


def test_origin_id_binding_does_not_overreach():
    # without origin_signal the origin's artifacts are external: allowed
    no_origin = {"progress_note": ORIGIN_RECORD["progress_note"]}
    assert evaluate("g-115-16230", ORIGIN_DEFER, goal_record=no_origin)["refuse"] is False
    # a malformed origin_signal contributes nothing, fail open
    for bad in ("decomposition:not-a-goal", "decomposition:", "decomposition: g-374-9999999"):
        rec = {"origin_signal": bad, "progress_note": ORIGIN_RECORD["progress_note"]}
        assert evaluate("g-115-16230", ORIGIN_DEFER, goal_record=rec)["refuse"] is False, bad
    # the origin's OWN goal record still sees its own artifacts (no regression)
    assert evaluate("g-373-12", "precondition_unmet: PR #528 ... is open and unmerged ...",
                    goal_record=CANON_RECORD)["refuse"] is True


def test_fail_open_on_bad_input():
    for gid, text, rec in ((None, CANON_DEFER, None), ("not-a-goal", CANON_DEFER, None),
                           ("g-373-12", "", None), ("g-373-12", CANON_DEFER, "garbage")):
        r = evaluate(gid, text, goal_record=rec)
        assert r["refuse"] is False


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
