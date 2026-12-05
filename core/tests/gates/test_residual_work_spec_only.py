"""Tests for the spec_only guard of the residual-work gate ().

The marker means "the deliverable is only a spec or the criteria, and the build remains". It used to match the
WORDS, so "only" used as a restriction ("bid by default with named hard criteria only") was read as that claim:
the gate refused a finished decision and its caller filed a carrier for work that did not exist.
_spec_only_survives drops a hit only on a clear restriction cue, and every ambiguity resolves toward DENY
(guard-4315, guard-1901).

The guard only REMOVES hits, so the cases that carry the weight are the ones that must keep firing. Each cue has
its boundary pinned on both sides: what it drops, and the nearest shape it must not drop. The three tables hold
the 70 sentences the rule was measured on, each labelled by reading it before any predicate ran (guard-3845). A
fixture marked ADAPTED is a sentence read from this world's stores with its product terms replaced; the others are
built to sit on one side of a rule.
"""
from __future__ import annotations

import pytest

from gates.residual_work import evaluate  # via conftest sys.path


def _eval(note, *, items=None):
    """Production arg shape (guard-920): the in-lock call, a queue, no override."""
    return evaluate(
        goal_id="g-001-99",
        outcome_note=note,
        override=None,
        items=items if items is not None else [],
        other_items=None,
        world_dir=None,
        agent_name="alpha",
        goal_priority=None,
        goal_category=None,
    )


def _fires(note):
    return "spec_only" in _eval(note)["matched_markers"]


# --- sentences whose "only" is a restriction or a condition: the guard drops them ---------------------------------
RESTRICTIONS = [
    # the goal's probes, and the sentence of the close that was refused (author and host removed)
    "bid by default with named hard criteria only.",
    "Filter on price criteria only when the list is long.",
    "APPLIED (owner, session 87b5bfa3, 2026-10-27): No agency or values screen; bid by default with named hard criteria only.",
    # ADAPTED from board posts and a knowledge node
    "a reachability filter on the picker, but its dumbness is partly the point of a worst-case baseline; spec only if wanted.",
    "I checked them against production and my own build spec only after posting; I should have read section 7 of the spec first.",
    "The string widgetRef appears in the spec only under Update Widget today, plus the entries PR 12 adds under Create Widget.",
    "Spec only if requested.",
    # built
    "Score on the owner's named criteria only.",
    "Judged using these listed criteria only.",
    "Alerts fire on severity criteria only when paging is enabled.",
    "Applies the spec only if the flag is set.",
    "Accept per documented hard criteria only.",
    "Done: bid by default with named hard criteria only.",
    "BID BY DEFAULT WITH NAMED HARD CRITERIA ONLY.",
    "With named hard criteria only.",
    "Bid by default with the named hard criteria only.",
]

# --- sentences that state the work: every one must still fire ------------------------------------------------------
WORK_STATE_CLAIMS = [
    # the goal's probes, and the fixtures the gate's own tests pin
    "Wrote the acceptance criteria only; implementation not started.",
    "Spec only, no code yet.",
    "Delivered spec only; implementation not started.",
    "Verification criteria only.",
    "No code was written, spec only.",
    "a " * 120 + "the work was spec only " + "a " * 120,
    # ADAPTED from board posts, an experience record and a test fixture
    "Specification only; no framework edit was made from prod.",
    "All are specification only. The fixes are yours under the promotion cycle.",
    "g-001-77 is research/spec only, implementation routed to partners.",
    "Spec only -- no code shipped.",
    "spec only, no test file named here",
    # built: the positions a closing note puts the phrase
    "Spec only.",
    "Criteria only.",
    "Specification only, no implementation.",
    "Wrote spec / criteria only; build not started.",
    "The deliverable was criteria only.",
    "Status: spec only",
    "Completed with acceptance criteria only.",
    "Shipped on spec only.",
    "Delivered the spec only when the build was blocked.",
    "Went with spec only for now.",
    "Criteria only for now; implementation to follow.",
    "Spec only (no code).",
    "Spec only -> g-001-12 carries the build.",
    "Delivered spec only\nimplementation not started",
    "Per the owner, criteria only.",
    "Wrote the criteria only after the review.",
    "Closed with the criteria only.",
    "Went by the spec only.",
    "Criteria only so far, and the check is not wired.",
    "This pass produced spec only on the retry path.",
    "Spec only in this PR; the build lands next.",
    "SPECIFICATION ONLY.",
    "Completed with draft criteria only.",
    "Settled on narrowed criteria only.",
    "Scope was limited to spec only.",
    "Wrote the criteria only drafted, check not wired.",
    "Delivered criteria only for now.",
    "Spec only\nwhen blocked we stop.",
    "Spec only g-001-12 carries the build.",
    "On Monday we met and closed with criteria only.",
    "Went with named criteria only, closed by the owner on Friday.",
    "Score with named, hard criteria only.",
]

# --- non-claims the guard leaves standing on purpose: a verb after "only" cannot be told from "criteria only drafted" --
LEFT_STANDING = [
    "(3) _PATTERN_RE accepts a- and a--b; the spec only needs the one literal, so left alone.",
    "The criteria only make a run decisive if they held.",
    "the pre-registered criteria only required >=24h so the verdict stands, but the within 24h half of the claim is unverified.",
    "THE CLAIM WAS HALF WRONG AND THE CRITERIA ONLY SCORED THE HALF THAT WAS RIGHT.",
    "acceptance criteria only verify upstream change, not the full chain",
    "Apply to verifiable criteria only.",
    "a format spec only constrains each producer against the doc, never against each other",
    "Change the specification only with evidence that the removal was decided.",
    "Match classification criteria ONLY on the goal's category, specific skill tag, or title keywords",
    "I also resolved the read-side discriminator even though the criteria only demanded it before a CORRECTED verdict",
    "--seed-spec only goes with --create (the seed is written with the record)",
]


class TestRestrictionIsNotAClaim:
    @pytest.mark.parametrize("note", RESTRICTIONS, ids=[f"r{i:02d}" for i in range(len(RESTRICTIONS))])
    def test_the_hit_is_dropped_and_no_carrier_is_filed(self, note):
        r = _eval(note)
        assert r["matched_markers"] == []
        assert r["would_block"] is False
        assert r["successor_title"] is None

    def test_a_restriction_inside_a_closure_row_does_not_block(self):
        row = ("OUTCOME 1: MET - the policy bids by default with named hard criteria only. "
               "Source: the owner's decision note.")
        assert _eval(row)["matched_markers"] == []

    def test_a_restriction_on_its_own_line_of_a_longer_note_does_not_block(self):
        note = "Decision recorded in the plan.\nBid by default with named hard criteria only.\nReviewed."
        assert _eval(note)["matched_markers"] == []


class TestWorkStateStillFires:
    @pytest.mark.parametrize("note", WORK_STATE_CLAIMS, ids=[f"w{i:02d}" for i in range(len(WORK_STATE_CLAIMS))])
    def test_the_hit_stands_and_blocks(self, note):
        r = _eval(note)
        assert "spec_only" in r["matched_markers"]
        assert r["would_block"] is True

    @pytest.mark.parametrize("note", LEFT_STANDING, ids=[f"l{i:02d}" for i in range(len(LEFT_STANDING))])
    def test_a_verb_after_only_is_left_standing_on_deny_grounds(self, note):
        """Not a claim that these state work: the guard has no cue it can trust for them."""
        assert _fires(note)


class TestCueAfterOnly:
    @pytest.mark.parametrize("word", ["when", "whenever", "if", "unless", "where", "after", "under"])
    @pytest.mark.parametrize("arm", ["criteria", "spec", "specification", "spec / criteria"])
    def test_a_condition_word_after_only_drops_the_hit(self, arm, word):
        assert not _fires(f"Applies the {arm} only {word} the list is long.")

    @pytest.mark.parametrize("word", ["for", "in", "with", "on", "to", "as", "so", "and", "now", "at", "because"])
    def test_any_other_word_after_only_leaves_the_hit(self, word):
        assert _fires(f"Spec only {word} this pass.")

    @pytest.mark.parametrize("note", [
        "Spec only\nwhen blocked we stop.",
        "Spec only. When blocked we stop.",
        "Spec only, when blocked we stop.",
    ], ids=["next-line", "next-sentence", "after-a-comma"])
    def test_the_cue_must_follow_on_the_same_line(self, note):
        assert _fires(note)

    @pytest.mark.parametrize("note", ["Spec only iffy.", "Spec only underline.", "Criteria only whereas the rest stands."])
    def test_the_cue_is_a_whole_word(self, note):
        assert _fires(note)

    def test_the_cue_is_case_insensitive(self):
        assert not _fires("FILTER ON PRICE CRITERIA ONLY WHEN THE LIST IS LONG.")
        assert not _fires("APPLIES THE SPEC ONLY WHEN THE LIST IS LONG.")
        assert not _fires("Applies The Criteria Only If The List Is Long.")


class TestCueBeforeTheCriteriaArm:
    @pytest.mark.parametrize("prep", ["with", "by", "on", "using", "against", "per"])
    def test_a_restriction_word_before_named_criteria_drops_the_hit(self, prep):
        assert not _fires(f"Score {prep} named hard criteria only.")

    @pytest.mark.parametrize("word", ["from", "to", "for", "in", "of", "under", "via", "within"])
    def test_any_other_word_before_named_criteria_leaves_the_hit(self, word):
        assert _fires(f"Score {word} named hard criteria only.")

    @pytest.mark.parametrize("prep", ["with", "by", "on", "using", "against", "per"])
    def test_the_word_directly_before_the_arm_is_not_a_cue(self, prep):
        assert _fires(f"Score {prep} criteria only.")

    @pytest.mark.parametrize("det", ["the", "a", "an", "these", "those", "this", "that", "its", "their", "our",
                                     "all", "each", "any"])
    def test_a_determiner_alone_between_is_not_a_cue(self, det):
        assert _fires(f"Score with {det} criteria only.")

    def test_a_determiner_then_a_plain_word_is_a_cue(self):
        assert not _fires("Score with the named criteria only.")
        assert _fires("Score with all the criteria only.")

    def test_a_determiner_is_read_in_any_case(self):
        assert _fires("Score With The criteria only.")
        assert _fires("SCORE WITH THESE CRITERIA ONLY.")

    @pytest.mark.parametrize("gap, fires", [(6, False), (7, True)])
    def test_the_words_between_are_bounded_at_six(self, gap, fires):
        assert _fires("Score with " + " ".join(["alpha"] * gap) + " criteria only.") is fires

    @pytest.mark.parametrize("note", [
        "Per the owner, criteria only.",
        "Score with named hard; criteria only.",
        "Score with named: criteria only.",
        "Score with named (hard) criteria only.",
    ], ids=["comma", "semicolon", "colon", "parenthesis"])
    def test_punctuation_between_the_cue_and_the_hit_leaves_it(self, note):
        assert _fires(note)

    def test_the_nearest_restriction_word_is_the_one_that_counts(self):
        assert _fires("On Monday we met and closed with criteria only.")
        assert not _fires("Bid on Monday with named hard criteria only.")

    @pytest.mark.parametrize("verb", ["closed", "completed", "done", "finished", "shipped", "landed", "went",
                                      "ended", "stopped", "stayed", "settled", "left"])
    def test_a_restriction_word_right_after_a_completion_verb_leaves_the_hit(self, verb):
        assert _fires(f"{verb.capitalize()} with draft criteria only.")

    def test_the_same_shape_without_the_completion_verb_is_dropped(self):
        assert not _fires("Score with draft criteria only.")

    def test_the_verb_is_the_last_word_before_the_restriction_word(self):
        assert _fires("The task was closed with draft criteria only.")
        assert not _fires("The task was reviewed with draft criteria only.")

    @pytest.mark.parametrize("word", ["owner's", "owner\u2019s", "named/hard", "well-known"])
    def test_a_word_between_may_carry_an_apostrophe_a_slash_or_a_hyphen(self, word):
        assert not _fires(f"Score on the {word} criteria only.")

    def test_a_completion_verb_is_read_in_any_case_and_across_punctuation(self):
        assert _fires("CLOSED WITH DRAFT CRITERIA ONLY.")
        assert _fires("Closed: with draft criteria only.")

    def test_only_the_criteria_arm_has_this_cue(self):
        assert _fires("Score with named hard spec only.")
        assert _fires("Score with named hard specification only.")
        assert _fires("Score with named hard spec / criteria only.")
        assert _fires("Score with named hard spec/criteria only.")

    def test_a_hard_wrap_between_the_cue_and_the_hit_leaves_it(self):
        """A clause is a line (see _split_sentences): a wrapped note keeps the hit, the DENY side."""
        assert _fires("Bid by default with named\nhard criteria only.")


class TestWorkStateVeto:
    WORDS = ["wrote", "written", "drafted", "delivered", "defined", "produced", "implemented", "implementation",
             "built", "code", "started", "remain", "remains", "remaining", "pending", "acceptance", "verification"]

    @pytest.mark.parametrize("word", WORDS)
    def test_a_work_state_word_in_the_sentence_keeps_the_hit(self, word):
        assert _fires(f"({word}) Filter on price criteria only when the list is long.")

    def test_the_same_sentence_without_one_is_dropped(self):
        assert not _fires("Filter on price criteria only when the list is long.")

    def test_the_vocabulary_is_read_as_whole_words(self):
        assert not _fires("Filter on price criteria only when the barcode list is long.")
        assert not _fires("Filter on price criteria only when the unstarted list is long.")
        assert not _fires("Filter on price criteria only when the remainder list is long.")
        assert not _fires("Filter on price criteria only when the codec list is long.")

    def test_the_vocabulary_is_read_from_the_sentence_alone(self):
        note = "Wrote the parser. Filter on price criteria only when the list is long."
        assert _eval(note)["matched_markers"] == []

    def test_a_quoted_work_word_still_counts(self):
        assert _fires('Filter on price criteria only when the list is long ("we wrote it").')


class TestInTheNote:
    def test_a_restriction_does_not_mask_a_claim_later_in_the_note(self):
        r = _eval("Filter on price criteria only when the list is long. Spec only, no code yet.")
        assert r["matched_markers"] == ["spec_only"]
        assert r["residual_clause"] == "Spec only, no code yet."

    def test_a_claim_before_a_restriction_is_the_residual_clause(self):
        r = _eval("Spec only, no code yet. Filter on price criteria only when the list is long.")
        assert r["matched_markers"] == ["spec_only"]
        assert r["residual_clause"] == "Spec only, no code yet."

    def test_a_dropped_hit_leaves_every_other_marker_alone(self):
        r = _eval("Filter on price criteria only when the list is long. No code was written.")
        assert r["matched_markers"] == ["no_code_written"]
        assert r["would_block"] is True

    def test_a_live_carrier_still_lifts_a_standing_hit(self):
        items = [{"id": "asp-001", "status": "active",
                  "goals": [{"id": "g-001-05", "status": "pending", "title": "t", "description": ""}]}]
        r = _eval("Spec only; residual carried by g-001-05.", items=items)
        assert r["matched_markers"] == ["spec_only"]
        assert r["would_block"] is False
