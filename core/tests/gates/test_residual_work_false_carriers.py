"""Tests for the two false-carrier cuts in the residual-work gate (, item 3 of the carrier-door fix).

The gate refuses a completed close whose outcome_note names undone work with no live carrier, and its
caller then files a carrier for that work. Two cuts stop it filing carriers for work that is finished:

  1. A bare-noun marker (remainder, successor) needs a work word NEAR the noun. The clause an unwrapped
     note hands the gate is a whole table row of 300 to 500 characters, and a work word anywhere in it
     used to count.
  2. Text the note QUOTES (a double-quoted phrase of two or more words, a backtick span) is blanked before
     the markers are scanned: a note that names a phrase has not asserted it (guard-4049).

Both cuts only REMOVE hits, so the cases that carry the weight are the ones that must keep firing
(guard-4315, guard-1901). Each cut has its true-positive controls here, next to its fixes. A fixture
marked VERBATIM is production text the gate read; the others are built to sit on one side of a rule.
"""
from __future__ import annotations

import pytest

from gates.residual_work import _mask_quoted_spans, evaluate  # via conftest sys.path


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


def _queue(*goals):
    return [{"id": "asp-001", "status": "active", "goals": list(goals)}]


def _goal(gid, status):
    return {"id": gid, "status": status, "title": f"t {gid}", "description": ""}


# --- VERBATIM clauses -----------------------------------------------------------------------------
# Each is the clause the gate extracted from a real completed goal's outcome_note.

# Two closure rows that each filed a HIGH carrier for finished work. Row 1: "remainder" is the unbilled
# share of a window and the only work word is "goal", 118 characters later ("the goal's progress note").
# Row 2 (the first 400 characters, as the carrier's description kept them): the work words are "carry"
# and "carries", 277 and 191 characters BEFORE "a remainder under one cent".
G363394_ROW = (
    "OUTCOME 1: MET - the unbilled gpt-6-luna remainder of 2026-11-27..28 (24,386,330 input / 36,875 "
    "output) is attributed by class with token counts in the node and in the goal's progress note "
    "(house per-character Minds 24,245,289/31,830 over 314 calls; house server-side 5,283/4,677; "
    "non-PROD 0; unmetered customer 0; unattributed 135,758/368, 0.058 percent of input)."
)
G374_2913_ROW = (
    "OUTCOME 1: MET — The rule is whole-cent flooring with carry in settlement.ts on Vinheim-Web-App "
    "main 35528d7101c3 (PROD; dev 3c925d41ef5c carries the same lines): centsForWindow at line 317 "
    "floors with Math.floor at line 328, and the tick at lines 3344 to 3349 advances the watermark "
    "by secondsForWindowCents(settled, cents) only, so a remainder under one cent stays above the "
    "watermark for the home'"
)

# "unachievable remainder" is a share of a count; "carrier" is the worker's carrier ref, 179 characters on.
G115_16668_CLAUSE = (
    "Completed inline: score_goal's completability share no longer counts parked candidates as "
    "unachievable remainder; 5 new invariants (3 red before, 12 green after), live old-vs-new run "
    "changed exactly the 14 aspirations that hold candidates, 892 targeted tests green; commit "
    "f2d51bb071 on the carrier ref, full suite owed at the drain."
)

# A successor whose write did not land, told in the past tense; "goal" ("add-goal") is 204 characters on.
G383_101_CLAUSE = (
    "The case-A successor was written with origin_signal residual:g-383-101 and the title \"Fix: move "
    "the vessel-thinking-rate-mirror-drift test's pin from PR 761's old head 9d6445e to the merged "
    "squash 4ac15de3dcff\", but the add-goal write did not land: the daemon logged status 499 after "
    "418141 ms for the first POST, a byte-identical resend with a 300 s client timeout also got no "
    "reply, and read-backs by origin_signal and by title returned [] at 00:02Z, 00:07Z, 00:14Z and "
    "00:15Z."
)

# The widest genuine claim in the 1,478 notes measured: "remainder" and "filed" are 88 characters apart.
G374_2330_CLAUSE = (
    "Instance 1: fixed on the specification side by site PR 581 (merged to dev 2026-11-16T19:04:08Z) "
    "and the promotion PR 582 (merged to main 2026-11-16T19:15:42Z); its code-side remainder, that "
    "no Environment Server test pins the ayoType values of GET /reportapi/ayokeys, is filed as "
    "g-374-2665 (Case A, read back from the store: status candidate, created 2026-11-25T09:03:18)."
)

# A real deferral inside a MET row. No window and no quote cut may swallow it.
G374_2943_ROW = (
    "OUTCOME 3: MET — Omni and g-335-1703 were told on the board (msg-20261129-202150-alpha-1487) "
    "where the PROD copy stands; no page serves a retired claim; the / page serves the receipts "
    "sentence while g-374-461 receipt-email liveness on PROD remains open (deferred to g-374-461)."
)

# The marker sits inside a quoted description of someone else's plan ("remainder spread over the leading
# ones" is chunk arithmetic, not undone work).
G115_4269_CLAUSE = (
    "WHAT THE REPRO SAYS: \"rebuild the chunking (sorted glob of core/scripts/tests/test_*.py split "
    "into 32 contiguous groups, remainder spread over the leading ones), take chunk 05\" — and the "
    "description elsewhere calls it \"its own 20-file chunk (chunk 05 of 32)\"."
)

# The marker sits inside a commit subject the note pasted in as evidence it had shipped. The override
# ledger kept the clause the gate extracted (it starts mid-quote because the note was hard-wrapped) and the
# justification that read it: "byte-identical to the git COMMIT SUBJECT ... quoted verbatim in the
# outcome_note". The parent note was evicted, so the opening of the quote and the tail are rebuilt around
# the verbatim middle.
COMMIT_SUBJECT_NOTE = (
    'The fix landed as 8115e9e96978 under the subject "fix(mind-sidecar): the\n'
    'agent-id FATAL writes its provenance marker before exiting (g-369-02 follow-up) (#296)", authored by alpha.\n'
)


# ---------------------------------------------------------------------------
# Cut 1: a bare noun needs a work word within the window
# ---------------------------------------------------------------------------

NOUNS = ["remainder", "successor"]


def _noun_then_work(noun, gap):
    """The noun, then exactly gap characters, then "goal": the only work word in the sentence."""
    return f"The {noun} " + "a" * (gap - 2) + " goal."


def _work_then_noun(noun, gap):
    """"goal", then exactly gap characters, then the noun."""
    return "A goal " + "a" * (gap - 2) + f" {noun}."


BUILDERS = pytest.mark.parametrize(
    "build", [_noun_then_work, _work_then_noun], ids=["work-after", "work-before"])


class TestNounNeedsANearbyWorkWord:
    @pytest.mark.parametrize("noun", NOUNS)
    @BUILDERS
    def test_a_work_word_at_the_edge_of_the_window_still_fires(self, noun, build):
        assert noun in _eval(build(noun, 100))["matched_markers"]

    @pytest.mark.parametrize("noun", NOUNS)
    @BUILDERS
    def test_a_work_word_one_character_past_the_window_does_not(self, noun, build):
        r = _eval(build(noun, 101))
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    @pytest.mark.parametrize("row", [G363394_ROW, G374_2913_ROW, G115_16668_CLAUSE, G383_101_CLAUSE],
                             ids=["goal-118-after", "carry-191-before", "carrier-179-after", "goal-204-after"])
    def test_a_far_work_word_files_no_carrier(self, row):
        r = _eval(row)
        assert r["matched_markers"] == []
        assert r["would_block"] is False
        assert r["successor_title"] is None

    # --- positive controls: the cut must not have disabled the markers ------------------------------

    def test_the_widest_genuine_claim_measured_still_fires(self):
        """88 characters apart. A window of 60 or 80 drops it, which is why the window is 100."""
        assert "remainder" in _eval(G374_2330_CLAUSE)["matched_markers"]

    @pytest.mark.parametrize("noun", NOUNS)
    def test_a_near_work_word_counts_when_a_far_one_also_exists(self, noun):
        note = "The goal " + "a" * 150 + f" {noun} was not attempted."
        assert noun in _eval(note)["matched_markers"]

    @pytest.mark.parametrize("noun", NOUNS)
    def test_a_long_unwrapped_row_fires_on_a_work_word_next_to_the_noun(self, noun):
        row = ("OUTCOME 2: NOT MET - " + "b " * 80 + f"the {noun} of the migration was not attempted; "
               + "c " * 80)
        assert noun in _eval(row)["matched_markers"]

    @pytest.mark.parametrize("noun", NOUNS)
    @pytest.mark.parametrize("gap, fires", [(100, True), (101, False)])
    def test_the_window_is_measured_inside_a_later_sentence(self, noun, gap, fires):
        """The clause is not the first sentence of the note, so its offset in the note is not zero."""
        r = _eval("Shipped the parser fix. " + _noun_then_work(noun, gap))
        assert (noun in r["matched_markers"]) is fires

    # --- the phrase markers have no window ---------------------------------------------------------

    def test_a_deferral_inside_a_met_row_still_blocks(self):
        r = _eval(G374_2943_ROW)
        assert r["matched_markers"] == ["deferred_to"]
        assert r["would_block"] is True

    def test_the_same_deferral_lifts_when_its_carrier_is_live(self):
        r = _eval(G374_2943_ROW, items=_queue(_goal("g-374-461", "pending")))
        assert r["would_block"] is False
        assert {"goal_id": "g-374-461", "live": True, "status": "pending"} in r["carrier_refs_found"]

    def test_a_phrase_marker_far_from_any_work_word_still_fires(self):
        r = _eval("a " * 120 + "the work was spec only " + "a " * 120)
        assert r["matched_markers"] == ["spec_only"]


# ---------------------------------------------------------------------------
# Cut 2: quoted text is mentioned, not asserted
# ---------------------------------------------------------------------------

class TestQuotedTextIsNotAsserted:
    def test_a_commit_subject_wrapped_across_two_lines_is_not_a_follow_up(self):
        r = _eval(COMMIT_SUBJECT_NOTE)
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    def test_a_quoted_description_naming_a_remainder_is_not_a_residual(self):
        r = _eval(G115_4269_CLAUSE)
        assert r["matched_markers"] == []

    @pytest.mark.parametrize("note, marker", [
        ('The old plan said "deferred to a later cycle" and was replaced.', "deferred_to"),
        ('The record reads {"note": "no code written yet"} and is stale.', "no_code_written"),
        ("The marker is spelled \u0060follow-up\u0060 in the rule table.", "follow_up"),
        ("Pasted \u0060Deferred to g-374-001\u0060 and \u0060deferred to nobody\u0060 as inputs.", "deferred_to"),
    ], ids=["double-quoted-phrase", "quoted-json-value", "code-span-one-word", "two-code-spans"])
    def test_a_quoted_marker_is_not_a_finding(self, note, marker):
        r = _eval(note)
        assert marker not in r["matched_markers"]
        assert r["would_block"] is False

    # --- positive controls: a marker the note asserts must still fire ------------------------------

    def test_an_unquoted_marker_beside_a_quoted_one_still_fires(self):
        r = _eval(COMMIT_SUBJECT_NOTE.rstrip("\n") + " The follow-up for the retry path is not filed.\n")
        assert r["matched_markers"] == ["follow_up"]
        assert r["would_block"] is True

    @pytest.mark.parametrize("note", [
        'He wrote "all done" and then deferred to a later cycle.',
        'Deferred to a later cycle: "see the plan".',
        'Read "the plan" first, deferred to a later cycle, then "the log".',
    ], ids=["after-a-span", "before-a-span", "between-two-spans"])
    def test_a_marker_next_to_a_quoted_span_still_fires(self, note):
        assert "deferred_to" in _eval(note)["matched_markers"]

    def test_a_lone_quoted_word_is_not_blanked(self):
        """Scare quotes around an assertion read the same as a quoted mention: resolve toward DENY."""
        assert "follow_up" in _eval('A "follow-up" is needed for the retry path.')["matched_markers"]
        assert "remainder" in _eval('The "remainder" of the work was not attempted.')["matched_markers"]

    def test_a_quoted_work_word_still_counts_as_evidence_of_work(self):
        """The mask decides which hits exist; the work-word check reads the note as written (DENY side)."""
        assert "remainder" in _eval('The remainder is "still undone" in the report.')["matched_markers"]

    def test_an_unclosed_quote_blanks_nothing(self):
        assert "deferred_to" in _eval('He said "deferred to a later cycle')["matched_markers"]

    def test_a_double_quote_wider_than_the_bound_blanks_nothing(self):
        note = '"' + "word " * 61 + 'then deferred to a later cycle"'
        assert len(note) > 300
        assert "deferred_to" in _eval(note)["matched_markers"]

    def test_a_line_with_an_odd_number_of_backticks_blanks_nothing(self):
        """The stray mark would pair with the opening of the real span and blank the text between them."""
        r = _eval("A stray \u0060 deferred to a later cycle, then \u0060x\u0060.")
        assert "deferred_to" in r["matched_markers"]

    @pytest.mark.parametrize("note", [
        'Cut the 5"x bracket, deferred to a later cycle, then the 7"',
        'A stray " mark, deferred to a later cycle, c" ends.',
        'He said "deferred to a later cycle " and left.',
        'He said "deferred to a later cycle"and left.',
    ], ids=["opener-after-a-digit", "opener-before-a-space", "closer-after-a-space", "closer-before-a-letter"])
    def test_a_quote_mark_that_is_not_shaped_like_one_blanks_nothing(self, note):
        assert "deferred_to" in _eval(note)["matched_markers"]

    def test_a_code_span_wider_than_the_bound_blanks_nothing(self):
        note = "\u0060" + "x" * 190 + " deferred to a later cycle " + "y" * 10 + "\u0060"
        assert len(note) > 202
        assert "deferred_to" in _eval(note)["matched_markers"]

    # --- what the successor is built from is the note as written -----------------------------------

    def test_the_residual_clause_keeps_the_quoted_text(self):
        r = _eval('Per the plan "see the old spec" the rest is deferred to a later cycle.')
        assert r["matched_markers"] == ["deferred_to"]
        assert '"see the old spec"' in r["residual_clause"]
        assert '"see the old spec"' in r["successor_description"]


class TestMaskKeepsOffsets:
    @pytest.mark.parametrize("text", [
        COMMIT_SUBJECT_NOTE,
        G115_4269_CLAUSE,
        'a "two words" b \u0060x\u0060 c\nand "a phrase\nover two lines" end',
    ], ids=["commit-subject", "quoted-description", "mixed"])
    def test_length_and_newlines_are_unchanged(self, text):
        masked = _mask_quoted_spans(text)
        assert len(masked) == len(text)
        assert [i for i, c in enumerate(masked) if c == "\n"] == [i for i, c in enumerate(text) if c == "\n"]

    def test_a_quoted_phrase_is_blanked_and_the_text_around_it_is_not(self):
        assert _mask_quoted_spans('a "two words" b') == "a " + " " * 11 + " b"
        assert _mask_quoted_spans('a "word" b') == 'a "word" b'
