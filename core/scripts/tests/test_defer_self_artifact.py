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


# ── The stored-wait twin () ────────────────────────────────────────
#  (2026-12-08) stored a pr_merged wait on its OWN pull request, so when the merge
# turn opened no Body could claim the goal and the turn passed unstarted. The record half is
# the clause of its progress_note that tied the PR to its branch, as it stood.
import pytest  # noqa: E402

from gates.defer_self_artifact import (  # noqa: E402
    PRECONDITION_REFUSAL_PREFIX, evaluate_precondition, landing_prs, record_bindings)

G2064_RECORD = {
    "progress_note": (
        "Fixes applied and committed (branch alpha/g-374-2064-unreadable-model-and-record, "
        "PR #1222 open, mergeable). Remaining criterion: PR merge to dev after a seat that "
        "did not write the code approves its head."),
}
WAIT_1222 = {"id": "pc-2064-pr1222-merged", "type": "pr_merged",
             "repo": "example-owner/example-repo", "pr": 1222}
SEAT_TURN = {
    "id": "pc-374-2064-seat-turn", "type": "command_succeeds", "timeout_seconds": 120,
    "cache_ttl_minutes": 5,
    "command": ('source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/dev-sequencer-waits-gate.sh" '
                "check --goal g-374-2064 --after 2026-12-08T08:30:00 --safety-after 2026-12-09T08:30:00"),
    "description": ("WAIT FOR THE SEAT'S TURN FOR g-374-2064: PR 1222 (branch "
                    "alpha/g-374-2064-unreadable-model-and-record) merges at it."),
}
OR_CHAIN = {
    "id": "pc-x", "type": "command_succeeds",
    "command": ('source core/scripts/_paths.sh && bash "$WORLD_PATH/tools/pr-merged-or-safety.sh" '
                "--repo example-owner/example-repo --pr 1222 --safety-after 2026-12-09T00:00:00 "
                '|| bash "$WORLD_PATH/tools/opening-probe.sh" --text-cue TURN'),
}
LONE_PROBE = {
    "id": "pc-x", "type": "command_succeeds",
    "command": ('source core/scripts/_paths.sh && bash "$WORLD_PATH/tools/pr-merged-or-safety.sh" '
                "--repo example-owner/example-repo --pr 1222 --safety-after 2026-12-09T00:00:00"),
}
STACKED_RECORD = {
    "progress_note": ("U1: opened draft PR 58 (branch alpha/g-378-17611-own, "
                      "base alpha/g-387-64-foundation (PR 56))."),
}


def test_a_pr_merged_wait_on_the_goals_own_pr_is_refused():
    r = evaluate_precondition("g-374-2064", WAIT_1222, goal_record=G2064_RECORD)
    assert r["refuse"] is True
    b = r["bindings"][0]
    assert b["ref"] == "PR #1222" and b["token"] == "alpha/g-374-2064-unreadable-model-and-record"
    assert b["wait"] == "pc-2064-pr1222-merged" and b["field"] == "progress_note"
    # the message names the wait, the artifact, what to store instead and the one override
    assert r["reason"].startswith(PRECONDITION_REFUSAL_PREFIX + " g-374-2064")
    assert "pc-2064-pr1222-merged" in r["reason"] and "PR #1222" in r["reason"]
    assert "dev-sequencer-waits-gate.sh" in r["reason"] and "check --goal g-374-2064" in r["reason"]
    assert "--force-defer" in r["reason"]


def test_the_g_374_2365_wait_and_a_pr_ready_wait_on_an_own_pr_are_refused():
    own = {"type": "pr_merged", "id": "pr1014-merged", "repo": "example-owner/example-repo", "pr": 1014}
    assert evaluate_precondition("g-374-2365", own, goal_record=SELF_WAIT_RECORD)["refuse"] is True
    ready = dict(own, type="pr_ready", id="pr1014-ready")
    assert evaluate_precondition("g-374-2365", ready, goal_record=SELF_WAIT_RECORD)["refuse"] is True


def test_a_wait_on_a_foundation_pr_is_allowed_and_the_goals_own_pr_is_not():
    # pr_merged exists to gate a stacked goal on its foundation PR (): the nearest
    # artifact in the clause carries the foundation's id, so PR 56 is not this goal's.
    assert evaluate_precondition("g-378-17611", dict(WAIT_1222, pr=56),
                                 goal_record=STACKED_RECORD)["refuse"] is False
    assert evaluate_precondition("g-378-17611", dict(WAIT_1222, pr=58),
                                 goal_record=STACKED_RECORD)["refuse"] is True
    # the defer gate's own binder is unchanged: it still ties PR 56 to the nearer own token
    assert [b["key"] for b in record_bindings(
        "g-378-17611", {"prs": ["56"], "shas": []}, STACKED_RECORD)] == ["56"]


def test_a_wait_on_another_goals_pr_or_with_no_record_is_allowed():
    assert evaluate_precondition("g-374-2064", dict(WAIT_1222, pr=940),
                                 goal_record=G2064_RECORD)["refuse"] is False
    r = evaluate_precondition("g-374-2064", WAIT_1222)  # no record: lane 2 is skipped, never guessed
    assert r["refuse"] is False and "lane 2 skipped" in (r["skip_reason"] or "")


def test_the_waits_own_words_can_bind_the_pr_without_the_record():
    entry = dict(WAIT_1222, description="PR 1222 (branch alpha/g-374-2064-unreadable-model-and-record) must merge")
    r = evaluate_precondition("g-374-2064", entry, goal_record={})
    assert r["refuse"] is True and r["bindings"][0]["field"] == "wait text"
    assert "the wait's own text" in r["reason"]


def test_a_marker_id_or_a_bare_goal_id_is_not_ownership():
    entry = dict(WAIT_1222, id="pc-g-374-2064-pr1222-merged", description="g-374-2064 waits for PR 1222")
    sibling = {"progress_note": "PR #1222 is a sibling's work."}
    assert evaluate_precondition("g-374-2064", entry, goal_record=sibling)["refuse"] is False


def test_the_seat_turn_wait_the_refusal_points_to_is_allowed():
    # it names the goal's own PR and branch in its description, and still waits on the TURN
    assert evaluate_precondition("g-374-2064", SEAT_TURN, goal_record=G2064_RECORD)["refuse"] is False
    # the fleet's alternation idiom (a merge probe OR a TURN cue) clears another way
    assert evaluate_precondition("g-374-2064", OR_CHAIN, goal_record=G2064_RECORD)["refuse"] is False


def test_a_lone_merge_probe_command_on_the_goals_own_pr_is_refused():
    r = evaluate_precondition("g-374-2064", LONE_PROBE, goal_record=G2064_RECORD)
    assert r["refuse"] is True and r["bindings"][0]["key"] == "1222"


@pytest.mark.parametrize("entry, want", [
    (WAIT_1222, ["1222"]),
    (dict(WAIT_1222, type="pr_ready"), ["1222"]),
    (dict(WAIT_1222, pr="1222"), ["1222"]),
    (dict(WAIT_1222, pr=7), []),       # a one-digit number is a list rank, not a PR
    (dict(WAIT_1222, pr=True), []),
    (dict(WAIT_1222, type="after_time"), []),
    (LONE_PROBE, ["1222"]),
    (OR_CHAIN, []),
    (SEAT_TURN, []),
    ({"id": "x", "type": "command_succeeds", "command": "bash -c 'gh pr view 1253 --json mergeCommit'"}, []),
    ({"id": "x", "type": "command_succeeds",
      "command": LONE_PROBE["command"] + "\nbash other.sh"}, []),
    ("not a dict", []),
])
def test_landing_prs_names_only_waits_that_end_on_a_landing(entry, want):
    assert landing_prs(entry) == want


def test_a_successors_wait_on_its_origins_pr_is_refused():
    wait = {"id": "pc-x", "type": "pr_merged", "repo": "example-owner/example-repo", "pr": 1234}
    r = evaluate_precondition("g-115-16230", wait, goal_record=ORIGIN_RECORD)
    assert r["refuse"] is True and r["bindings"][0]["owner"] == "g-374-2497"
    no_origin = {"progress_note": ORIGIN_RECORD["progress_note"]}
    assert evaluate_precondition("g-115-16230", wait, goal_record=no_origin)["refuse"] is False


def test_the_wait_check_fails_open_on_bad_input():
    for gid, entry, rec in ((None, WAIT_1222, G2064_RECORD), ("not-a-goal", WAIT_1222, G2064_RECORD),
                            ("g-374-2064", "garbage", G2064_RECORD), ("g-374-2064", {}, G2064_RECORD),
                            ("g-374-2064", WAIT_1222, "garbage")):
        assert evaluate_precondition(gid, entry, goal_record=rec)["refuse"] is False


def test_the_daemon_and_the_cli_run_the_one_test():
    src = ENDPOINT.read_text(encoding="utf-8")
    i_gate = src.find("evaluate_precondition as _wait_eval")
    i_narr = src.find("if _is_narrative_defer(field, value):")
    assert 0 < i_gate < i_narr, "Layer 0e runs on the field, ahead of the narrative-defer branch"
    block = src[src.rfind('if field == "verification"', 0, i_gate):i_narr]
    assert '"X-Mind-Force-Defer"' in block, "the one shared override, no private bypass"
    assert '"error": "precondition_self_artifact"' in block
    cli = (ROOT / "core" / "scripts" / "goal-precondition-set.py").read_text(encoding="utf-8")
    assert "from gates.defer_self_artifact import evaluate_precondition" in cli


# ── Lane 3: what the code host says about the PR () ───────────────
# A Body records a PR against its head commit as often as against its branch, so the goal's own
# words bind 2 of the 11 own-PR waits in the live store (measured 2026-12-08); the PR's own head
# branch binds all 11. The CLI reads it with gh; the daemon never does.

SHA_ONLY_RECORD = {"progress_note": "PR 1222 (head 7203bc4bccfa280fed754d4e4a002c77a644a563, 3 files) is an "
                                    "open draft, mergeable and CLEAN."}
HOST_2064 = {"1222": {"headRefName": "alpha/g-374-2064-unreadable-model-and-record",
                      "title": "fix(g-374-2064): an unreadable model path leaves the chat intent alone"}}


def test_the_code_host_binds_a_pr_the_goals_own_words_do_not():
    blind = evaluate_precondition("g-374-2064", WAIT_1222, goal_record=SHA_ONLY_RECORD)
    assert blind["refuse"] is False, "the record names a head commit and no branch: lane 2 binds nothing"
    r = evaluate_precondition("g-374-2064", WAIT_1222, goal_record=SHA_ONLY_RECORD, pr_facts=HOST_2064)
    assert r["refuse"] is True
    b = r["bindings"][0]
    assert (b["field"], b["token"], b["owner"], b["ref"]) == (
        "PR head branch", "alpha/g-374-2064-unreadable-model-and-record", "g-374-2064", "PR #1222")
    assert "the code host's record of that PR (its head branch)" in r["reason"]


def test_the_pr_title_decides_when_the_head_branch_names_no_goal():
    facts = {"1222": {"headRefName": "fix/handle-probe", "title": "fix(g-374-2064): the probe"}}
    r = evaluate_precondition("g-374-2064", WAIT_1222, goal_record=SHA_ONLY_RECORD, pr_facts=facts)
    assert r["refuse"] is True and r["bindings"][0]["field"] == "PR title"
    assert "(its title)" in r["reason"]


def test_a_head_branch_that_names_another_goal_is_that_goals_pr():
    # the foundation of a stacked goal: its head carries the foundation's id, whatever the title says
    facts = {"1222": {"headRefName": "alpha/g-374-2842-training-start", "title": "feat(g-374-2064): stacked on it"}}
    assert evaluate_precondition("g-374-2064", WAIT_1222, goal_record=SHA_ONLY_RECORD,
                                 pr_facts=facts)["refuse"] is False


@pytest.mark.parametrize("facts", [
    None, {}, "garbage", {"1222": "garbage"}, {"1222": {}}, {"999": HOST_2064["1222"]},
    {"1222": {"headRefName": "alpha/g-374-20640-other-goal", "title": "x"}},
    {"1222": {"headRefName": None, "title": None}},
], ids=["none", "empty", "string", "string-facts", "empty-facts", "other-pr", "longer-id", "nulls"])
def test_the_code_host_lane_allows_what_it_cannot_tie_to_the_goal(facts):
    assert evaluate_precondition("g-374-2064", WAIT_1222, goal_record=SHA_ONLY_RECORD,
                                 pr_facts=facts)["refuse"] is False


def test_the_code_host_binds_a_decomposition_origins_pr():
    facts = {"1234": {"headRefName": "alpha/g-374-2497-fold-x", "title": "fold x"}}
    wait = {"id": "pc-x", "type": "pr_merged", "repo": "example-owner/example-repo", "pr": 1234}
    r = evaluate_precondition("g-115-16230", wait, goal_record={"origin_signal": "decomposition:g-374-2497"},
                              pr_facts=facts)
    assert r["refuse"] is True and r["bindings"][0]["owner"] == "g-374-2497"


def test_the_goals_own_words_are_named_first_when_both_lanes_bind():
    r = evaluate_precondition("g-374-2064", WAIT_1222, goal_record=G2064_RECORD, pr_facts=HOST_2064)
    assert len(r["bindings"]) == 1 and r["bindings"][0]["field"] == "progress_note"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
