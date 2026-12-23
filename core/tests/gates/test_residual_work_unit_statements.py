"""Tests for the third false-carrier cut and its sibling decline in the residual-work gate (, item 3 leftovers).

Unit 2 of this goal landed two cuts (a work word near a bare noun; quoted text is not asserted). Three
classes of phantom carrier were left, each needing a design choice the corpus had not settled. The corpus
(1,648 outcome_notes, one snapshot, 2026-12-02) and the override ledger (102 rows) settled two of them:

  1. "No code written" says what a UNIT did, not that an outcome is undone. The ledger holds 14 overrides
     for this marker, and no justification in them says work was left undone (each names a unit, a decision,
     preserved history or finished work); two more phantoms were filed since (a pass log's own label, a
     decision sentence). A note that carries an evidence table states each
     outcome in its rows, and gates/closure_evidence.py already refuses a NOT MET row with no live carrier,
     so outside the rows of such a note the phrase no longer counts. It still counts with no table, inside a
     row, and when it is scoped to a named part of the deliverable.
  2. A label whose value is none ("SUCCESSOR: none filed.") declines the bare nouns, as the negated
     deferral already does for "deferred to".

Both only REMOVE hits, so the cases that carry the weight are the ones that must keep firing (guard-4315,
guard-1901): each cut has its true-positive controls here, next to its fixes. The last classes are
DECISIONS, pinned so a later change is deliberate: an unquoted example list and a filing with no cited id
still block (the remedy is wording, and quoting is proved to clear the first); a corrected row still
replaces the row it corrects.

A fixture marked VERBATIM is production text the gate read; the pass-log and decision fixtures are the
same text with product and host names replaced; the others are built to sit on one side of a rule.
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


def _queue(*goals):
    return [{"id": "asp-001", "status": "active", "goals": list(goals)}]


def _goal(gid, status):
    return {"id": gid, "status": status, "title": f"t {gid}", "description": ""}


# --- Production text --------------------------------------------------------------------------------

# G350_178_* and G383_09_* are production text with the product, host and agent names replaced (the
# framework keeps domain terms out of its tests); every word the gate reads is unchanged. The rest is
# verbatim.

# The two pass labels of a note that was a pass log (the gate filed a HIGH carrier from the first one's
# sentence, "No code written."; its group closed it as a phantom). Both labels name a measurement unit.
G350_178_PASS_6 = (
    "=== PASS 6 — worker-a WORKER Body @ box-1, SID 1dc6fc35, 2026-08-28T23:2xZ. ACCEPTANCE 3 IS "
    "UNANSWERABLE ON THE SERVER SURFACE — MEASURED, NOT INFERRED. Unit: item-A-widget-identity-task-detail. "
    "No code written. ==="
)
G350_178_PASS_5 = (
    "=== PASS 5 — worker-a REDUCER @ box-2, SID dd144c1d, 2026-08-28T23:0xZ. WIDGETS ARE RENDERING IN A LIVE DEV "
    "SESSION. Pass 4's \"NOT CLAIMED\" line is FALSIFIED. Unit: observation, no code written. ==="
)
# The first 160 characters of two of that note's four rows (the production rows run several hundred).
G350_178_ROW_1 = (
    "OUTCOME 1: MET — DEV test sessions show widgets rendering in response to a user interaction, the "
    "greeting: in cycle 337 (ses-b3bbc552, build 5883c309) render_wave p"
)
G350_178_ROW_2 = (
    "OUTCOME 2: MET — widget selection follows the widget's own planner state: across three dev test "
    "sessions all 30 mood-lane decisions equal the ladder's predic"
)

# A decision, in the sentence that filed a phantom carrier on the first refused close. The first 260
# characters of its note's first row, then the paragraph the sentence sits in (the sentence is whole).
G383_09_ROW_1 = (
    "OUTCOME 1: MET — the cache-read share of the prompt was measured per request on one scripted session "
    "of 20 requests (4 user messages, 4 tool round trips after each, a per-request tail) replayed through "
    "Acme Code's own provider with the conversation breakpoint o"
)
G383_09_SENTENCE = (
    "No code was written and no Acme-Code pull request was opened: a new test would duplicate guards that "
    "the four mutation proofs show are live, and it would have waited on the Acme-Code DEV merge turn."
)
G383_09_NOTE = (
    G383_09_ROW_1 + "\n\n## What was found\n"
    "The layout this goal asked for was already in Acme-Code main when the goal was claimed. " + G383_09_SENTENCE + "\n"
)

# The clauses of the override ledger's no_code_written rows. In each the closer's justification reads
# false positive or no undone work: the fix had shipped, none was needed, or the unit was a measurement.
LEDGER_UNIT_STATEMENTS = [
    ("g-115-5395", "No code written (none was needed)."),
    ("g-115-5207", "No code written because none was needed."),
    ("g-326-739", "PREMISE SUPERSEDED — no code written because none was needed."),
    ("g-326-427", "No code was written in either repo."),
    ("g-115-6937", "No code was written for this unit —"),
    ("g-350-123", "No code written, no commit, no deploy, no re-run."),
    ("g-368-13", "No code was written: the capability landed in a prior unit, and the one thing it was waiting "
                 "on arrived independently about twenty minutes before this unit began."),
]

# One well-formed row, which is all a note needs to carry a table.
ROW = "OUTCOME 1: MET — the check ran and read 12 of 12. Source: scoped.txt line 3."

# The clause the gate extracted from 's close, as the carrier it filed kept it (400 characters).
# The four negated phrasings in it are already skipped by the deferred_to lookahead; what is left is the
# fifth example and the word "follow-up", neither in quote marks.
G115_16735_CLAUSE = (
    "OUTCOME 1: MET - the deferred_to marker in core/scripts/gates/residual_work.py carries a negative "
    "lookahead; test_residual_deferred_to_negation.py asserts no match for Deferred to none., deferred to "
    "nobody, Deferred to nothing., deferred to no one and a match for Deferred to g-374-001 for the "
    "follow-up.; 7 passed with test_residual_gate_cross_queue_source.py, and run-scoped-suite.sh gave "
    "VERDICT P"
)


# ---------------------------------------------------------------------------
# Cut 3: "no code written" is a fact about the unit when the note has a table
# ---------------------------------------------------------------------------

class TestNoCodeWrittenOutsideTheRowsOfATable:
    def test_the_pass_labels_of_a_pass_log_with_a_table_file_no_carrier(self):
        note = "\n\n".join([G350_178_PASS_6, G350_178_PASS_5, G350_178_ROW_1, G350_178_ROW_2])
        r = _eval(note)
        assert r["matched_markers"] == []
        assert r["would_block"] is False
        assert r["successor_title"] is None

    def test_a_decision_sentence_beside_a_table_files_no_carrier(self):
        r = _eval(G383_09_NOTE)
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    @pytest.mark.parametrize("gid, clause", LEDGER_UNIT_STATEMENTS,
                             ids=[g for g, _ in LEDGER_UNIT_STATEMENTS])
    @pytest.mark.parametrize("where", ["after", "before"])
    def test_a_unit_statement_the_ledger_overrode_files_no_carrier(self, gid, clause, where):
        note = ROW + "\n\n" + clause if where == "after" else clause + "\n\n" + ROW
        assert _eval(note)["matched_markers"] == []

    # --- positive controls: each way the phrase still counts ----------------------------------------

    @pytest.mark.parametrize("gid, clause", LEDGER_UNIT_STATEMENTS,
                             ids=[g for g, _ in LEDGER_UNIT_STATEMENTS])
    def test_the_same_clause_in_a_note_with_no_table_still_fires(self, gid, clause):
        """No table: the prose is the only claim the note makes, so the phrase is read as before."""
        r = _eval(clause)
        assert r["matched_markers"] == ["no_code_written"]
        assert r["would_block"] is True

    def test_the_decision_sentence_without_its_table_still_fires(self):
        assert _eval(G383_09_SENTENCE)["matched_markers"] == ["no_code_written"]

    @pytest.mark.parametrize("row", [
        "OUTCOME 1: NOT MET — no code was written this pass; the work is not done.",
        "OUTCOME 1: MET — the plan is recorded; no code was written yet.",
    ], ids=["not-met-row", "met-row"])
    def test_a_hit_inside_a_row_still_fires(self, row):
        r = _eval(row)
        assert r["matched_markers"] == ["no_code_written"]
        assert r["marker_in_outcome_row"] is True
        assert r["would_block"] is True

    def test_a_hit_inside_a_row_still_fires_when_other_rows_hold_a_table(self):
        """A table does not turn a row's own statement into a unit statement: inside a row, "for this
        unit" still counts, because the row is where the note says what is undone."""
        r = _eval(ROW + "\nOUTCOME 2: NOT MET — no code was written for this unit.")
        assert r["matched_markers"] == ["no_code_written"]
        assert r["marker_in_outcome_row"] is True

    @pytest.mark.parametrize("scope", ["the retry path", "the second half", "lack of time", "a week"])
    def test_an_absence_scoped_to_a_part_of_the_deliverable_still_fires(self, scope):
        r = _eval(ROW + f"\n\nNo code was written for {scope}.")
        assert r["matched_markers"] == ["no_code_written"]
        assert r["would_block"] is True

    @pytest.mark.parametrize("unit", [
        "this unit", "this pass", "this goal", "this iteration", "this cycle", "this session",
        "the current pass", "the current unit", "THIS UNIT",
    ])
    def test_an_absence_scoped_to_the_unit_does_not(self, unit):
        r = _eval(ROW + f"\n\nNo code was written for {unit}.")
        assert r["matched_markers"] == []

    def test_a_scope_that_only_starts_like_the_unit_still_fires(self):
        """"for this unitary" is not "for this unit": the word has to end."""
        assert "no_code_written" in _eval(ROW + "\n\nNo code was written for this unitary check.")["matched_markers"]

    def test_the_first_hit_may_be_a_unit_statement_and_a_later_one_still_fires(self):
        """Every occurrence is tried, so a unit statement ahead of a real claim hides nothing."""
        note = (ROW + "\n\nNo code was written for this unit.\n\n"
                "OUTCOME 2: NOT MET — no code was written for the migration.")
        r = _eval(note)
        assert r["matched_markers"] == ["no_code_written"]
        assert r["marker_in_outcome_row"] is True

    def test_a_scoped_absence_after_a_unit_statement_still_fires(self):
        note = ROW + "\n\nNo code was written for this unit. No code was written for the retry path."
        assert _eval(note)["matched_markers"] == ["no_code_written"]

    def test_a_note_whose_rows_are_all_malformed_has_no_table(self):
        """A row with a status that is neither MET nor NOT MET is not a table (parse_rows keeps it apart)."""
        r = _eval("OUTCOME 1: DONE — the plan.\n\nNo code was written for this unit.")
        assert r["matched_markers"] == ["no_code_written"]

    def test_the_line_under_a_row_header_is_inside_the_row(self):
        r = _eval("OUTCOME 1: MET — the plan is recorded.\nNo code was written for this unit.")
        assert r["matched_markers"] == ["no_code_written"]
        assert r["marker_in_outcome_row"] is True

    @pytest.mark.parametrize("sep", ["\n\n", " "], ids=["own-line", "same-line"])
    def test_a_row_in_the_middle_of_a_line_is_a_row(self, sep):
        """The table reads the second row either way, so its own words count either way ()."""
        note = "The plan is recorded. OUTCOME 1: MET — 3 files." + sep + "OUTCOME 2: MET — a draft, no code written."
        r = _eval(note)
        assert r["matched_markers"] == ["no_code_written"]
        assert r["marker_in_outcome_row"] is True

    def test_the_line_after_a_blank_line_is_outside_the_row(self):
        r = _eval("OUTCOME 1: MET — the plan is recorded.\n\nNo code was written for this unit.")
        assert r["matched_markers"] == []

    @pytest.mark.parametrize("prose, marker", [
        ("The rest is deferred to g-374-9999.", "deferred_to"),
        ("The follow-up for the retry path is not filed.", "follow_up"),
        ("The work was spec only.", "spec_only"),
        ("The remainder of the migration was not attempted.", "remainder"),
        ("A successor goal is still to be filed.", "successor"),
    ], ids=["deferred-to", "follow-up", "spec-only", "remainder", "successor"])
    def test_every_other_marker_still_fires_in_a_note_with_a_table(self, prose, marker):
        r = _eval(ROW + "\n\n" + prose)
        assert marker in r["matched_markers"]
        assert r["would_block"] is True

    def test_a_unit_statement_does_not_hide_another_marker_beside_it(self):
        r = _eval(ROW + "\n\nNo code was written for this unit; the rest is deferred to g-374-9999.")
        assert r["matched_markers"] == ["deferred_to"]
        assert r["would_block"] is True

    def test_a_live_carrier_still_lifts_a_block_the_phrase_no_longer_causes(self):
        note = ROW + "\n\nNo code was written for this unit; the rest is deferred to g-374-9999."
        assert _eval(note)["would_block"] is True  # the block the carrier lifts: refused without it
        r = _eval(note, items=_queue(_goal("g-374-9999", "pending")))
        assert r["would_block"] is False


# ---------------------------------------------------------------------------
# Cut 4: a label whose value is none is a decline
# ---------------------------------------------------------------------------

class TestALabelWhoseValueIsNone:
    def test_the_clause_that_filed_a_phantom_files_no_carrier(self):
        """VERBATIM: the whole clause the gate extracted from a first close attempt."""
        r = _eval("SUCCESSOR: none filed.")
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    @pytest.mark.parametrize("note", [
        "Remainder goal: none.",
        "Successor goal: none needed.",
        "successor goal = n/a",
        "Successor goal (case A): nothing filed.",
        "REMAINDER goal:none.",
    ], ids=["remainder", "label-words", "equals-na", "parenthesis", "no-space"])
    def test_a_label_valued_none_is_a_decline(self, note):
        assert _eval(note)["matched_markers"] == []

    # --- positive controls --------------------------------------------------------------------------

    @pytest.mark.parametrize("note, marker", [
        ("Remainder: none of the work was attempted.", "remainder"),
        ("SUCCESSOR: none of the checks ran, and the goal is still to be filed.", "successor"),
        ("SUCCESSOR: g-374-9999 (pending)", "successor"),
        ("Successor: filed as g-374-9999, pending.", "successor"),
    ], ids=["none-of-remainder", "none-of-successor", "id-value", "filed-value"])
    def test_a_value_that_is_not_none_still_fires(self, note, marker):
        assert marker in _eval(note)["matched_markers"]

    def test_the_label_value_with_a_live_carrier_lifts_the_block(self):
        r = _eval("SUCCESSOR: g-374-9999 (pending)", items=_queue(_goal("g-374-9999", "pending")))
        assert r["would_block"] is False
        assert {"goal_id": "g-374-9999", "live": True, "status": "pending"} in r["carrier_refs_found"]

    def test_the_decline_covers_its_own_sentence_only(self):
        r = _eval("Successor: none filed. The remainder of the migration was not attempted.")
        assert r["matched_markers"] == ["remainder"]

    @pytest.mark.parametrize("gap, declines", [(20, True), (21, False)])
    def test_the_label_may_be_at_most_twenty_characters_long(self, gap, declines):
        note = "Successor " + "a" * (gap - 1) + ": none filed."
        assert (_eval(note)["matched_markers"] == []) is declines

    def test_a_semicolon_between_the_noun_and_the_colon_is_not_a_label(self):
        """The label is the noun's own: a later clause's "reviewer: none" does not decline it. The gap is
        15 characters, inside the 20 a label may have, so only the semicolon keeps it from reading as one."""
        note = "The successor goal; reviewer: none."
        assert "successor" in _eval(note)["matched_markers"]


# ---------------------------------------------------------------------------
# Decisions pinned: no predicate was added, and each says why
# ---------------------------------------------------------------------------

class TestDecisionsPinned:
    def test_an_unquoted_example_list_still_blocks(self):
        """VERBATIM. Unquoted test examples read as deferrals: one note in 1,648 held the idiom and it was
        rewritten, and no cue separates "asserts a match for Deferred to g-374-001" from a real deferral
        without parsing prose (guard-1892: a wording problem). Pinned so adding a predicate is deliberate."""
        r = _eval(G115_16735_CLAUSE)
        assert r["matched_markers"] == ["deferred_to", "follow_up"]
        assert r["would_block"] is True

    def test_quoting_the_examples_is_the_remedy_and_clears_it(self):
        quoted = G115_16735_CLAUSE.replace(
            "Deferred to none., deferred to nobody, Deferred to nothing., deferred to no one and a match for "
            "Deferred to g-374-001 for the follow-up.",
            "\u0060Deferred to none.\u0060, \u0060deferred to nobody\u0060, \u0060Deferred to nothing.\u0060, "
            "\u0060deferred to no one\u0060 and a match for \u0060Deferred to g-374-001 for the follow-up.\u0060")
        assert quoted != G115_16735_CLAUSE
        r = _eval(quoted)
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    def test_a_filing_with_no_cited_id_still_blocks(self):
        """VERBATIM. The gate was right to refuse it: the carrier existed but the note did not name it, and
        the fix is to cite the id (guard-3738), which a past-tense reading would have let slide."""
        r = _eval("Filed as a follow-up verify goal.")
        assert r["matched_markers"] == ["follow_up"]
        assert r["would_block"] is True

    @pytest.mark.parametrize("note", [
        "The follow-up question was whether other producers hide behind the same check; I measured it.",
        "The follow-up question is whether other producers hide behind the same check; it is open.",
    ], ids=["answered", "open"])
    def test_tense_does_not_separate_an_answered_question_from_an_open_one(self, note):
        """The two read the same to a marker, and only the second names work. No tense rule is safe."""
        assert _eval(note)["matched_markers"] == ["follow_up"]


# ---------------------------------------------------------------------------
# A corrected row replaces the row it corrects, across an append boundary
# ---------------------------------------------------------------------------

class TestACorrectedRowReplacesItsPredecessor:
    NOT_MET = ("OUTCOME 2: NOT MET - the acceptance run is not runnable on a worker's backend; deferred to "
               "g-376-244 (candidate).\n[appended:first-pass]\n\n")

    def test_a_stale_row_in_an_earlier_block_files_no_carrier(self):
        note = (self.NOT_MET + "OUTCOME 2 (corrected): MET - the run read 3 of 3. Source: run.log line 9.\n"
                "[appended:evidence-changed]")
        r = _eval(note)
        assert r["matched_markers"] == []
        assert r["would_block"] is False

    def test_the_stale_row_blocks_until_it_is_corrected(self):
        r = _eval(self.NOT_MET.rstrip("\n"))
        assert r["matched_markers"] == ["deferred_to"]
        assert r["would_block"] is True

    def test_a_correction_that_itself_defers_still_blocks(self):
        note = (self.NOT_MET + "OUTCOME 2 (corrected): NOT MET - still not runnable; deferred to g-376-251.\n"
                "[appended:second-pass]")
        r = _eval(note)
        assert r["matched_markers"] == ["deferred_to"]
        assert r["would_block"] is True
