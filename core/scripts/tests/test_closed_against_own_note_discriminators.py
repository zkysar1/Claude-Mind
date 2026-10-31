"""Pins the four discriminators of closed_against_own_note.classify_goal (; the
fourth, `instruction`, is g-115-13657).

The field-precedence rule (g-115-9150) places a progress_note against the close by the record's
timestamps and gives up as soon as anything is written after the close. These rules read the
NOTE instead: a hit that repeats the goal's own verification wording (`echo`), a hit in a dated
REOPENED entry that a later-dated CLOSED entry answers (`answered`), a `reopened` that is
about another goal or an artifact (`other-object`), and a sentence-initial "To reopen:" that
tells a later reader how to undo the close (`instruction`).

The fixture TEXTS are real, taken from the live store on 2026-10-27 and 2026-10-29: g-115-11329
(its whole outcome_note and verification, recovered from the 2026-10-27 history snapshot after
the record left the live store), g-383-14 (the reopen entry and the closing entry of its
outcome_note; vendor and class names are replaced by neutral words, dates, headers and marker
wording are untouched), g-374-992 (two board asks, the close-review block, and the write
history: last written 16751 s after its close), the sentence g-382-98 and g-382-102 share, and
g-115-10014 (a backlog-triage skip note, whole, less the parenthetical that names the sprint
and the agent; the 2026-10-30 reading found its closing sentences byte-identical in 152 rows).
Four decisions here are easy to "tidy" into something wrong:

1. EVERY RULE HAS A POSITIVE CONTROL AND THE CONTROL IS PART OF THE PIN (guard-4166). A test
   that a fixture stops appearing proves nothing alone: a rule that demotes everything passes
   it. Each rule below is pinned with the near-identical genuine case that must NOT move, and
   the mutation tests at the end show both halves: switch the rule off and the fixture goes back
   to `high` while the control does not flip; make it over-broad and the control flips.
2. A DEMOTED HIT IS KEPT. It scores `low`, stays in `fields` and carries `demoted: <code>`, and a
   row that falls below the requested tier is NAMED (a record leaving a flagged set must be
   explainable from the output).
3. THE CLOSE-TIME GATE MUST NOT HONOR ANY OF IT. close-review-gate.py scores scan_note's own
   output, which never carries the flag, so the gate refuses what it always refused.
4. THE RULES DO NOT CLAIM THE SHAPES THEY DO NOT READ. A back-reference inside a closing entry,
   the conditional and negated shapes ("reopen only if it recurs", "nobody reopened them") and an
   undated or unplaceable reopen keep their tier. Those are pinned as "no rule touched this", not
   as a verdict on them. `instruction` reads ONE shape, a sentence-initial "To reopen:", and its
   controls are the infinitives it must not take ("had to reopen"): a lookbehind on "to " would
   drop those too, which is the false negative that pins exist to catch.
"""
import importlib.util
import inspect
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _SCRIPTS)

import closed_against_own_note as cano  # noqa: E402
from closed_against_own_note import (  # noqa: E402
    DEMOTION_REASONS, ECHO_MIN_WORDS, adjudicate, classify_goal, confidence, scan_note,
)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_SCRIPTS, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check = _load("closed_against_own_note_check_disc", "closed-against-own-note-check.py")

CLOSED_AT = datetime(2026, 10, 27, 6, 32, 39)         # 's real close stamp


def _stamp(dt):
    return dt.isoformat(timespec="seconds")


def _goal(gid="g-1", status="completed", after=16751, **fields):
    """A terminal goal whose last write came `after` seconds after its close (default: far
    outside the precedence rule's window, so that rule never explains a result here)."""
    return {"id": gid, "status": status, "title": f"title of {gid}", "asp_id": "asp-1",
            "completed_at": _stamp(CLOSED_AT),
            "last_modified": _stamp(CLOSED_AT + timedelta(seconds=after)), **fields}


def _hits(row):
    return [h for hs in row["fields"].values() for h in hs]


def _demoted(row):
    return [(h["label"], h["demoted"]) for h in _hits(row) if h.get("demoted")]


# --- ECHO: , a closure that recites its own criterion ----------------------------

# The whole real outcome_note (656 chars) and the real verification of  (skipped).
ECHO_NOTE = (
    "Closed as moot by g-115-13149 u7a (echo, 2026-10-24, HEAD d695522da9). Own criterion: "
    "g-115-5025 and g-115-5340 each closed with HEAD evidence or kept open with a named unmet "
    "criterion; g-115-6156 re-measured, then closed or re-scoped; each closure's note cites a "
    "HEAD file symbol or command output; none closed as a duplicate. Met by g-115-13149 u7a: "
    "the three closures carry HEAD d695522da9 evidence (pending-questions-sweep.py, "
    "_pending_question_status.py, pending_questions_migrate.py and a fleet sweep run at 20:41), "
    "g-115-6156 was re-measured (0 needs_transition of 305), and each is closed as moot after "
    "its subject was retired, not as a duplicate.")
ECHO_VERIFICATION = {
    "outcomes": [
        "g-115-5025 and g-115-5340 are each closed with HEAD evidence, or kept open with a "
        "named unmet criterion",
        "g-115-6156 is re-measured (the current stranded count, per agent) and then closed or "
        "re-scoped"],
    "checks": [
        "each closure's outcome_note cites a HEAD file symbol or a command output",
        "none of the three is closed as a duplicate"]}


def _echo_goal(note=ECHO_NOTE, verification=ECHO_VERIFICATION, **over):
    goal = _goal("g-115-11329", status="skipped", after=0, outcome_note=note, **over)
    if verification is not None:
        goal["verification"] = verification
    return goal


def test_the_recited_criterion_is_the_high_tier_shape_the_goal_was_filed_over():
    hits = scan_note(ECHO_NOTE)
    assert confidence(hits) == "high"
    assert [(h["label"], h["position"], h["in_quotes"]) for h in hits] \
        == [("criteria-unmet", "head", False)]


def test_a_criterion_the_closure_recites_scores_low_and_the_hit_is_kept():
    row = classify_goal(_echo_goal())
    assert row["confidence"] == "low"
    assert _demoted(row) == [("criteria-unmet", "echo")]
    assert row["hit_count"] == 1
    assert row["discriminators"] == {"demoted_hits": 1, "reasons": ["echo"],
                                     "confidence_without_discriminators": "high"}
    assert adjudicate(row, {})["novel_confidence"] == "low"


@pytest.mark.parametrize("verification", [
    None,                                                       # no verification at all
    {"outcomes": ["the retry is shown absent in the live log, with the run id"]},
    {"outcomes": [], "checks": []},
])
def test_without_the_goals_own_wording_there_is_no_echo(verification):
    row = classify_goal(_echo_goal(verification=verification))
    assert row["confidence"] == "high"
    assert "discriminators" not in row


# The first sentence recites the criterion (its hit is an echo); the second is the goal
# reporting a criterion NOT met in words the verification never contains.
BORROWING = ("g-115-5025 is neither closed with HEAD evidence nor kept open with a named "
             "unmet criterion. Criterion 1 not met.")


def test_a_retraction_that_borrows_the_criterion_but_adds_its_own_marker_stays_high():
    row = classify_goal(_echo_goal(note=BORROWING))
    own = [h for h in _hits(row) if h["match"] == "Criterion 1 not met"]
    assert row["confidence"] == "high"
    assert len(own) == 1 and "demoted" not in own[0]


def test_only_the_recited_half_of_a_borrowing_retraction_is_an_echo():
    row = classify_goal(_echo_goal(note=BORROWING))
    assert [(h["match"], h.get("demoted")) for h in sorted(_hits(row), key=lambda h: h["pos"])] \
        == [("unmet criterion", "echo"), ("Criterion 1 not met", None)]


def test_the_same_two_words_outside_the_recited_run_are_not_an_echo():
    row = classify_goal(_echo_goal(note="Closed, but the named unmet criterion was never resolved."))
    assert row["confidence"] == "high"
    assert "discriminators" not in row


def test_the_echo_threshold_is_the_run_length():
    # A six-word verification, so exactly one six-word run exists.
    verification = {"outcomes": ["one two three four unmet criterion"]}
    six = classify_goal(_echo_goal(note="Recited: one two three four unmet criterion.",
                                   verification=verification))
    five = classify_goal(_echo_goal(note="Recited: two three four unmet criterion.",
                                    verification=verification))
    assert ECHO_MIN_WORDS == 6
    assert (six["confidence"], _demoted(six)) == ("low", [("criteria-unmet", "echo")])
    assert (five["confidence"], _demoted(five)) == ("high", [])


@pytest.mark.parametrize("verification", [
    "g-115-5025 and g-115-5340 are each closed with HEAD evidence, or kept open with a named "
    "unmet criterion",
    ["g-115-5025 and g-115-5340 are each closed with HEAD evidence, or kept open with a named "
     "unmet criterion"],
    {"outcomes": "g-115-5025 and g-115-5340 are each closed with HEAD evidence, or kept open "
                 "with a named unmet criterion"},
])
def test_the_verification_may_be_stored_as_text_a_list_or_a_dict(verification):
    row = classify_goal(_echo_goal(verification=verification))
    assert row["confidence"] == "low" and _demoted(row) == [("criteria-unmet", "echo")]


# --- ANSWERED: , a reopen the same note's later closure answers ----------------------

REOPEN_ENTRY = (
    "REOPENED 2026-10-22 (alpha, the same session that closed it at 21:11Z): outcome 1 is NOT "
    "fully met. Shown live on DEV: chat (run 3, 2026-10-22) and classify (run 1, 2026-10-20). "
    "NOT shown live: the prose class. Prose is pinned offline only, by TestRouting."
    "proseReachesSmallModel. Outcome 2 holds: the PROD branch main 4ff3c4eb does not contain "
    "the new arm. Do not close this goal again until one prose call is shown in the log and "
    "the meter. The live failover measurement is carried by g-383-54. Evidence: progress_note "
    "marker alpha-g38314-reopen-prose-20261022.")
CLOSE_ENTRY = (
    "CLOSED 2026-10-26: both outcomes are MET and the reopen of 2026-10-22 above is answered. "
    "Its condition, one prose call shown in the log and the meter, is met by 15 prose calls in "
    "run 1.")
RECLOSED = REOPEN_ENTRY + "\n\n\n" + CLOSE_ENTRY
G38314_CLOSED_AT = datetime(2026, 10, 22, 21, 11, 2)    # the real stamps: closed, then written
G38314_LAST_WRITE = datetime(2026, 10, 26, 22, 19, 45)  # to four days later


def _reclosed_goal(outcome=RECLOSED, progress=None):
    goal = {"id": "g-383-14", "status": "completed", "title": "t", "asp_id": "asp-383",
            "completed_at": _stamp(G38314_CLOSED_AT), "last_modified": _stamp(G38314_LAST_WRITE),
            "outcome_note": outcome}
    if progress is not None:
        goal["progress_note"] = progress
    return goal


def test_the_reopen_entry_alone_is_the_high_tier_shape_the_goal_was_filed_over():
    hits = scan_note(RECLOSED)
    assert confidence(hits) == "high"
    assert [(h["label"], h["position"]) for h in hits if h["position"] == "head"] \
        == [("reopened", "head")]


def test_a_reopen_the_later_dated_closure_answers_leaves_the_high_tier():
    row = classify_goal(_reclosed_goal())
    closing = RECLOSED.index("CLOSED 2026-10-26")
    entry_hits = sorted((h for h in _hits(row) if h["pos"] < closing), key=lambda h: h["pos"])
    assert [h["label"] for h in entry_hits] == ["reopened", "do-not-close", "reopened"]
    assert all(h.get("demoted") == "answered" for h in entry_hits)
    assert row["discriminators"]["reasons"] == ["answered"]
    assert row["discriminators"]["confidence_without_discriminators"] == "high"
    assert row["confidence"] == "medium"


def test_what_the_closing_entry_says_about_the_reopen_keeps_its_tier():
    # The stated limit: a back-reference ("the reopen of 2026-10-22 above") is in the CLOSED
    # entry, where a retraction citing the same date would sit in the same words.
    row = classify_goal(_reclosed_goal())
    closing = RECLOSED.index("CLOSED 2026-10-26")
    after = [h for h in _hits(row) if h["pos"] >= closing]
    assert [(h["label"], h["position"]) for h in after] == [("reopened", "body")]
    assert "demoted" not in after[0]


GENUINE_RETRACTIONS = {
    # outcome_note is the closure; the retraction was appended later, in the progress_note
    "retraction_in_progress_note_dated_after_the_closure": dict(
        outcome="CLOSED 2026-10-26: both outcomes are MET.",
        progress="REOPENED 2026-10-27 (alpha): criteria unmet. Do not re-close."),
    "reopen_with_no_closure_after_it": dict(
        outcome="REOPENED 2026-10-22: outcome 1 is not met."),
    "reopen_and_closure_on_the_same_day": dict(
        outcome="REOPENED 2026-10-26: outcome 1 is not met.\nCLOSED 2026-10-26: met."),
    "undated_reopen": dict(
        outcome="REOPENED (alpha): outcome 1 is not met.\nCLOSED 2026-10-26: met."),
    "closure_is_in_the_other_field": dict(
        outcome="REOPENED 2026-10-22: outcome 1 is not met.",
        progress="CLOSED 2026-10-26: met."),
    "retraction_written_into_the_closing_entry": dict(
        outcome="REOPENED 2026-10-22: outcome 1 is not met.\nCLOSED 2026-10-26: met.\n"
                "REOPENED again: criteria unmet, do not re-close."),
    "reopen_dated_after_the_closure_in_the_same_field": dict(
        outcome="CLOSED 2026-10-26: met.\nREOPENED 2026-10-27: criteria unmet."),
    "reopen_with_an_impossible_date": dict(
        outcome="REOPENED 2026-13-45: outcome 1 is not met.\nCLOSED 2026-10-26: met."),
}


@pytest.mark.parametrize("name", sorted(GENUINE_RETRACTIONS))
def test_a_reopen_nothing_places_before_the_closure_stays_high(name):
    spec = GENUINE_RETRACTIONS[name]
    row = classify_goal(_reclosed_goal(spec["outcome"], spec.get("progress")))
    assert row["confidence"] == "high", name
    assert not [x for x in _demoted(row) if x[0] == "reopened" and x[1] == "answered"
                and name != "retraction_written_into_the_closing_entry"], name


def test_the_retraction_inside_the_closing_entry_is_the_hit_that_holds_the_row():
    row = classify_goal(_reclosed_goal(GENUINE_RETRACTIONS[
        "retraction_written_into_the_closing_entry"]["outcome"]))
    held = [h for h in _hits(row) if not h.get("demoted")]
    assert row["confidence"] == "high"
    assert {h["label"] for h in held} == {"reopened", "criteria-unmet", "do-not-close"}
    assert [h["label"] for h in _hits(row) if h.get("demoted")] == ["reopened"]


def test_two_reopens_before_one_later_closure_are_both_answered():
    note = ("REOPENED 2026-10-20: outcome 1 is not met.\nREOPENED 2026-10-22: outcome 2 is not "
            "met.\nCLOSED 2026-10-26: both met.")
    row = classify_goal(_reclosed_goal(note))
    assert row["confidence"] == "low"
    assert [h.get("demoted") for h in _hits(row)] == ["answered", "answered"]


# --- OTHER-OBJECT:  and the sentence  /  share ----------------------

ASK_1 = ("Board post msg-1 is covered by this goal. Its ask in substance: reopen g-374-815 or "
         "file its successor, and land the change as a PR against dev that names the goal, "
         "with a test that fails on 64a2e50, before the goal closes again; g-374-818 should "
         "not start on the closed status.")
ASK_2 = ("Board post msg-2 is covered by this goal as well. Facts it adds: GitHub answers HTTP "
         "422 'No commit found' for the commit_sha. It asks to reopen g-374-815 and land the "
         "change on dev, or to name where the change lives.")
CLOSE_REVIEW = ("- q4 provenance skipped (fresh-context reviewer, empty manifest; NOT a pass per "
                "guard-1760). clusters_total=2, sampled_count=2, verdict=skipped.")
PROGRESS_WITH_LATER_APPEND = (
    ASK_1 + "\n[appended:board-msg-1]\n\n" + ASK_2 + "\n[appended:board-msg-2]\n\n"
    + CLOSE_REVIEW + "\n[appended:close-review-notes:85deac741c]")
CLOSURE_ROWS = "OUTCOME 1: MET - PR #1027 merged 2026-10-27T05:56:08Z. Source: git log origin/dev."
# 's progress_note and 's outcome_note both carry this reading.
DOCUMENT_REOPENED = (
    "OUTCOME 1: MET. TextChatService.ChatVersion read on the dev place (read "
    "2026-10-29T15:04:35Z, and again 2026-10-29T15:09:59Z on a document reopened from the "
    "cloud) and on the ppe place (read 2026-10-29T15:08:13Z on a document opened from the "
    "cloud).")


def _ask_goal(**over):
    return _goal("g-374-992", progress_note=PROGRESS_WITH_LATER_APPEND,
                 outcome_note=CLOSURE_ROWS, **over)


def test_the_ask_to_reopen_another_goal_is_the_high_tier_shape_the_goal_was_filed_over():
    hits = scan_note(PROGRESS_WITH_LATER_APPEND)
    assert confidence(hits) == "high"
    assert [(h["label"], h["position"]) for h in hits] == [("reopened", "head"),
                                                          ("reopened", "body")]


def test_an_ask_about_another_goal_scores_low_after_a_later_append():
    # The record this goal was filed over: last written 16751 s after its close, by an
    # automated close-review append. The precedence rule gives up there; this rule does not.
    row = classify_goal(_ask_goal())
    assert row["precedence"]["progress_note_older_than_close"] is False
    assert "16751 s after completed_at" in row["precedence"]["why"]
    assert row["confidence"] == "low"
    assert _demoted(row) == [("reopened", "other-object")] * 2
    assert row["precedence"]["confidence_without_precedence"] == "low"
    assert row["discriminators"]["confidence_without_discriminators"] == "high"


def test_a_hit_the_precedence_rule_already_demoted_is_left_to_it():
    # Nothing written after the close: the ask is older than the closure, which is the
    # precedence rule's case. Exactly one rule owns the hit, so the row is named once.
    row = classify_goal(_ask_goal(after=3))
    assert all(h.get("superseded") and "demoted" not in h for h in _hits(row)
               if h["label"] == "reopened")
    assert row["precedence"]["confidence_without_precedence"] == "high"
    assert "discriminators" not in row


def test_a_document_reopened_from_the_cloud_is_not_the_goal_reopening():
    row = classify_goal(_goal("g-382-102", outcome_note=DOCUMENT_REOPENED))
    assert [(h["label"], h["position"]) for h in _hits(row)] == [("reopened", "head")]
    assert confidence(scan_note(DOCUMENT_REOPENED)) == "high"
    assert (row["confidence"], _demoted(row)) == ("low", [("reopened", "other-object")])


OBJECT_CONTROLS = {
    # the reopen is of THIS goal, or of nothing nameable: every one of these must stay high
    "this_goals_own_id_after_the_verb": ("g-374-992", "Verdict: reopen g-374-992, outcome 1 failed."),
    "no_object_at_all": ("g-374-992", "REOPENED: outcome 1 is not met."),
    "the_id_follows_by_not_the_verb": ("g-374-992", "REOPENED BY g-374-815, whose fix did not land."),
    "another_goal_reopened_this_one": ("g-374-992", "g-374-815 reopened g-374-992 after the revert."),
    "this_goal_as_the_passive_subject": ("g-374-992", "g-374-992 was reopened by the revert."),
    "reopen_this_goal": ("g-374-992", "Reopen this goal: the retry is still absent."),
    "a_goal_noun_is_not_an_artifact_noun": ("g-374-992", "The goal was reopened after the revert."),
    # a list of reopened things that INCLUDES this goal: the first id alone would call it another's
    "this_goal_listed_after_an_aspiration": ("g-374-992", "Reopen asp-374 g-374-992 together."),
    "this_goal_listed_after_another_goal": ("g-374-992", "Reopen g-374-815 and g-374-992 together."),
    "this_goal_listed_before_another_goal_passive": (
        "g-374-992", "g-374-992 and g-374-815 were reopened by the revert."),
}


@pytest.mark.parametrize("name", sorted(OBJECT_CONTROLS))
def test_a_reopen_of_this_goal_or_of_nothing_nameable_stays_high(name):
    gid, text = OBJECT_CONTROLS[name]
    row = classify_goal(_goal(gid, outcome_note=text))
    assert row["confidence"] == "high", name
    assert not _demoted(row), name


OBJECT_SHAPES = {
    "object_is_another_goal": "Please reopen g-374-815 before landing the change.",
    "object_follows_a_determiner": "Please reopen the parent g-374-815 first.",
    "subject_is_another_goal_passive": "g-374-815 was reopened by the revert.",
    "subject_is_another_goal_bare": "g-374-815 reopened after the revert.",
    "subject_is_an_aspiration": "asp-115 was reopened by the revert.",
    "subject_is_a_document": "The document was reopened from the cloud.",
}


def test_an_artifact_noun_nobody_measured_is_not_in_the_list():
    # "place" was in the first draft, taken from a goal's description of two evicted records
    # whose shape ("reopened for a ... place", the noun AFTER the verb) the rule could not
    # match anyway. A noun enters the list from a record in hand, not from a description.
    for noun in ("place", "file", "tab"):
        row = classify_goal(_goal("g-374-992", outcome_note=f"The {noun} was reopened."))
        assert row["confidence"] == "high" and not _demoted(row), noun


@pytest.mark.parametrize("name", sorted(OBJECT_SHAPES))
def test_the_shapes_about_another_goal_or_an_artifact_are_demoted(name):
    row = classify_goal(_goal("g-374-992", outcome_note=OBJECT_SHAPES[name]))
    assert (row["confidence"], _demoted(row)) == ("low", [("reopened", "other-object")]), name


def test_only_a_reopen_can_be_about_another_object():
    # "do not close " is a hold on a different goal, but this rule does not read it.
    row = classify_goal(_goal("g-374-992", outcome_note="Do not close g-374-815 until it lands."))
    assert row["confidence"] == "high" and not _demoted(row)


def test_the_conditional_and_negated_shapes_are_outside_every_rule_here():
    # "reopen only if it recurs" says WHEN a goal would be reopened and "nobody reopened them" is
    # about other records. Neither is boilerplate, so no rule reads them and each keeps whatever
    # tier it had. The ten skipped rows that carried them on 2026-10-30 were settled one by one
    # through `closure_stands`, which is where a judgment about a closure belongs.
    for text in ("Drop; reopen only if the retry is shown absent.",
                 "45 days with no conversion and nobody reopened them; premises are stale."):
        row = classify_goal(_goal("g-1", status="skipped", outcome_note=text))
        assert row["confidence"] == "high", text
        assert not _demoted(row) and "discriminators" not in row, text


# --- INSTRUCTION: the backlog-triage skip note (; 152 rows on 2026-10-30) ----------

TRIAGE_SENTENCE = ("To reopen: set status back to pending with the update-goal script, or file "
                   "a fresh goal if the need returns.")
# The whole real outcome_note of  (skipped), less the parenthetical "(sprint pass by
# <agent>; owner: ...)" after its first sentence. Everything from "Filed" on is verbatim.
TRIAGE_SKIP_NOTE = (
    "Closed as stale on the owner's word, 2026-10-29. Filed 2026-09-15 and never worked since: "
    "no progress note, never started, no executor. No open goal depended on it or named it at "
    "close time. " + TRIAGE_SENTENCE + " The full record stays in the store, and in the archive "
    "after eviction.")


def _triage_goal(note=TRIAGE_SKIP_NOTE, **over):
    return _goal("g-115-10014", status="skipped", outcome_note=note, **over)


def test_the_triage_sentence_is_the_high_tier_shape_the_goal_was_filed_over():
    hits = scan_note(TRIAGE_SKIP_NOTE)
    assert confidence(hits) == "high"
    assert [(h["label"], h["match"], h["position"], h["in_quotes"]) for h in hits] \
        == [("reopened", "reopen", "head", False)]


def test_the_triage_sentence_scores_low_and_the_hit_is_kept():
    row = classify_goal(_triage_goal())
    assert row["confidence"] == "low"
    assert _demoted(row) == [("reopened", "instruction")]
    assert row["hit_count"] == 1
    assert row["discriminators"] == {"demoted_hits": 1, "reasons": ["instruction"],
                                     "confidence_without_discriminators": "high"}
    assert adjudicate(row, {})["novel_confidence"] == "low"


INSTRUCTION_SHAPES = {
    # the same instruction, reformatted: a pin on one literal sentence would be 100% sensitive
    # and arbitrarily fragile (guard-1660), so the anchors are pinned across harmless variants
    "the_sentence_alone": TRIAGE_SENTENCE,
    "comma_after_the_verb": "Skipped as moot. To reopen, set status back to pending.",
    "after_a_newline": "Skipped as moot.\nTo reopen: file a fresh goal.",
    "after_a_bullet": "Skipped as moot.\n- To reopen: file a fresh goal.",
    "bold": "Skipped as moot. **To reopen:** file a fresh goal.",
    "lower_case": "skipped as moot. to reopen: file a fresh goal.",
    "upper_case": "SKIPPED AS MOOT. TO REOPEN: FILE A FRESH GOAL.",
    "extra_spaces": "Skipped as moot.  To   reopen : file a fresh goal.",
}


@pytest.mark.parametrize("name", sorted(INSTRUCTION_SHAPES))
def test_the_instruction_shapes_are_demoted(name):
    row = classify_goal(_goal("g-1", status="skipped", outcome_note=INSTRUCTION_SHAPES[name]))
    assert (row["confidence"], _demoted(row)) == ("low", [("reopened", "instruction")]), name


INSTRUCTION_CONTROLS = {
    # the SAME infinitive in a sentence that reports the goal reopened: a lookbehind on "to "
    # would drop every one of these (rb-2996, the false-negative twin of the false positive)
    "had_to_reopen": "We had to reopen: the fix regressed.",
    "needs_to_reopen": "Outcome 1 failed, so this needs to reopen, not close.",
    "decided_to_reopen": "Decided to reopen: the retry is still absent.",
    "to_after_a_colon_is_not_a_sentence_start": "Verdict: to reopen, the fix regressed.",
    # the finite and bare forms of the verb
    "reopened_because": "Reopened because the fix regressed.",
    "reopened_head": "REOPENED: outcome 1 is not met.",
    "bare_imperative": "Reopen this goal: the retry is still absent.",
    "bare_imperative_after_a_sentence": "Skipped. Reopen: the retry is still absent.",
    "gerund": "Reopening: the fix regressed.",
}


@pytest.mark.parametrize("name", sorted(INSTRUCTION_CONTROLS))
def test_an_infinitive_or_finite_reopen_outside_the_instruction_shape_stays_high(name):
    row = classify_goal(_goal("g-1", status="skipped", outcome_note=INSTRUCTION_CONTROLS[name]))
    assert row["confidence"] == "high", name
    assert not _demoted(row), name


def test_a_sentence_initial_to_reopen_with_no_colon_or_comma_is_outside_the_rule():
    # The tail is part of the anchor. This is almost certainly the same instruction, but the rule
    # does not guess: it keeps its tier, and that is the stated limit, not a verdict.
    row = classify_goal(_goal("g-1", status="skipped",
                              outcome_note="To reopen the goal set status back to pending."))
    assert row["confidence"] == "high" and not _demoted(row)


def test_only_a_reopen_can_be_an_instruction():
    # The rule explains "To reopen:" and nothing else that happens to follow a sentence-initial
    # "To": this hit is a different marker (criteria-unmet) in the same lead-in and tail.
    row = classify_goal(_goal("g-1", status="skipped",
                              outcome_note="Skipped as moot. To unmet criteria: see the list."))
    assert [h["label"] for h in _hits(row)] == ["criteria-unmet"]
    assert row["confidence"] == "high" and not _demoted(row)


def test_the_instruction_beside_a_real_retraction_demotes_only_itself():
    note = ("To reopen: set status back to pending. "
            "REOPENED BY ITS OWN CRITERIA - do not re-close on a diagnosis.")
    row = classify_goal(_goal("g-1", status="skipped", outcome_note=note))
    assert row["confidence"] == "high"
    assert [(h["label"], h.get("demoted")) for h in sorted(_hits(row), key=lambda h: h["pos"])] \
        == [("reopened", "instruction"), ("reopened", None), ("do-not-close", None)]


def test_a_quoted_instruction_is_left_to_the_quote_rule():
    # Exactly one rule owns each hit: a quoted hit is already `low`, so no code is set on it.
    note = 'The note ends "To reopen: set status back to pending."'
    row = classify_goal(_goal("g-1", status="skipped", outcome_note=note))
    assert row["confidence"] == "low" and not _demoted(row)


# --- the close-time gate is untouched --------------------------------------------------------

def test_scan_note_never_sets_the_flag_so_the_gate_scores_what_it_always_scored():
    for text in (ECHO_NOTE, RECLOSED, PROGRESS_WITH_LATER_APPEND, DOCUMENT_REOPENED,
                 TRIAGE_SKIP_NOTE):
        assert all("demoted" not in h for h in scan_note(text))
        assert confidence(scan_note(text)) == "high"


def test_the_flag_is_what_demotes_and_discriminators_false_ignores_it():
    hits = scan_note(DOCUMENT_REOPENED)
    for h in hits:
        h["demoted"] = "other-object"
    assert confidence(hits) == "low"
    assert confidence(hits, discriminators=False) == "high"
    assert confidence(hits, precedence=False) == "low"      # the two switches are independent


def test_the_gate_imports_the_scanner_and_scorer_only():
    with open(os.path.join(_SCRIPTS, "close-review-gate.py"), encoding="utf-8") as fh:
        gate_src = fh.read()
    assert "from closed_against_own_note import scan_note, confidence" in gate_src
    for name in ("classify_goal", '.get("demoted")', '["demoted"]', "DEMOTION_REASONS",
                 "ECHO_MIN_WORDS", "_discriminate", "_is_instruction", "discriminators="):
        assert name not in gate_src, f"close-review-gate.py must not honor {name}"


def test_both_scoring_switches_default_to_on_for_every_existing_caller():
    sig = inspect.signature(confidence)
    assert sig.parameters["precedence"].default is True
    assert sig.parameters["discriminators"].default is True


# --- the CLI: a row that falls below the tier is NAMED ----------------------------------------

def _run(monkeypatch, capsys, by_status, *argv):
    monkeypatch.setattr(check, "load_status", lambda status, timeout: by_status.get(status, []))
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", *argv])
    rc = check.main()
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _population():
    return {"completed": [
        _ask_goal(),                                                    # demoted below high
        _goal("g-9", outcome_note="REOPENED BY ITS OWN CRITERIA - do not re-close on a "
                                  "diagnosis."),                          # must stay high
    ]}


def test_the_cli_names_the_row_the_discriminators_moved_below_the_tier(monkeypatch, capsys):
    rc, out, err = _run(monkeypatch, capsys, _population(), "--min-confidence", "high")
    lines = out.splitlines()
    assert (rc, err) == (0, "")
    assert "TOTAL flagged=1 " in out
    assert not any(ln.startswith("  [  high] g-374-992") for ln in lines)
    named = next(ln for ln in lines if ln.startswith("[closed-against-own-note] discriminators:"))
    assert "1 row(s) fell below >=high" in named
    assert "g-374-992 (high -> low: other-object)" in named
    assert all(code in named and why in named for code, why in DEMOTION_REASONS.items())
    assert "precedence:" not in out        # the precedence rule did not move this row


def test_the_cli_lists_the_row_tagged_at_the_low_tier(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "low")
    assert "[closed-against-own-note] discriminators:" not in out    # nothing fell below low
    row = next(ln for ln in out.splitlines() if ln.startswith("  [   low] g-374-992"))
    assert row.endswith(" [demoted (other-object): high -> low]")


def test_the_cli_json_carries_the_membership_and_the_rule_that_moved_each_row(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "high", "--json")
    d = json.loads(out)
    assert d["discriminator_reconciled"] == [{
        "goal_id": "g-374-992", "status": "completed", "was": "high", "now": "low",
        "reasons": ["other-object"],
        "why": "other-object: reopens another goal or an artifact, not this goal"}]
    assert [r["goal_id"] for r in d["flagged"]] == ["g-9"]
    assert d["precedence_reconciled"] == []


def test_a_population_the_rules_do_not_touch_prints_no_discriminators_line(monkeypatch, capsys):
    pop = {"completed": [_goal("g-9", outcome_note="REOPENED BY ITS OWN CRITERIA - do not "
                                                   "re-close on a diagnosis.")]}
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high")
    assert "discriminators:" not in out and "TOTAL flagged=1 " in out
    _, jout, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high", "--json")
    assert json.loads(jout)["discriminator_reconciled"] == []


def test_the_cli_drops_the_triage_row_from_the_flagged_set_and_names_it(monkeypatch, capsys):
    pop = {"skipped": [_triage_goal(),
                       _goal("g-9", status="skipped",
                             outcome_note="Reopened because the fix regressed.")]}
    rc, out, err = _run(monkeypatch, capsys, pop, "--min-confidence", "high")
    assert (rc, err) == (0, "")
    assert "TOTAL flagged=1 " in out
    assert "g-115-10014 (high -> low: instruction)" in out
    assert not any(ln.startswith("  [  high] g-115-10014") for ln in out.splitlines())
    _, jout, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high", "--json")
    d = json.loads(jout)
    assert [r["goal_id"] for r in d["flagged"]] == ["g-9"]
    assert d["discriminator_reconciled"] == [{
        "goal_id": "g-115-10014", "status": "skipped", "was": "high", "now": "low",
        "reasons": ["instruction"], "why": "instruction: " + DEMOTION_REASONS["instruction"]}]


def test_the_cli_names_the_first_rows_only_and_points_at_json_for_the_rest(monkeypatch, capsys):
    # One rule moved 152 rows at once on 2026-10-30; naming them all put a 6.5 KB line in the
    # lane's output on every run. The JSON still carries every row.
    shown = check.DISCRIMINATOR_NAMES_SHOWN
    pop = {"skipped": [_goal(f"g-115-{10000 + i}", status="skipped", outcome_note=TRIAGE_SKIP_NOTE)
                       for i in range(shown + 3)]}
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high")
    named = next(ln for ln in out.splitlines()
                 if ln.startswith("[closed-against-own-note] discriminators:"))
    assert f"{shown + 3} row(s) fell below >=high" in named
    assert named.count("(high -> low: instruction)") == shown
    assert "… 3 more (all in --json discriminator_reconciled)" in named
    _, jout, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high", "--json")
    assert len(json.loads(jout)["discriminator_reconciled"]) == shown + 3


def test_the_cli_help_describes_the_rules(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", "--help"])
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 0
    helptext = " ".join(capsys.readouterr().out.split())
    assert "DISCRIMINATORS (g-115-13416)" in helptext and "discriminator_reconciled" in helptext


# --- the mutation proof, kept in the suite (guard-4166) --------------------------------------
#
# Each rule is switched OFF (the fixture must go back to `high`, and its control, which was
# high all along, must not move) and made OVER-BROAD (the control must flip). A fixture that
# stays low with the rule off, or a control that stays high when the rule is over-broad, would
# mean the pin proves nothing.

def _off(monkeypatch):
    monkeypatch.setattr(cano, "_discriminate", lambda *a, **k: None)


def test_with_the_rules_off_every_fixture_is_high_again_and_the_controls_did_not_move(monkeypatch):
    fixtures = [_echo_goal(), _reclosed_goal(), _ask_goal(),
                _goal("g-382-102", outcome_note=DOCUMENT_REOPENED), _triage_goal()]
    controls = [_echo_goal(note="Closed, but the named unmet criterion was never resolved."),
                _reclosed_goal(GENUINE_RETRACTIONS["reopen_with_no_closure_after_it"]["outcome"]),
                _goal("g-374-992", outcome_note=OBJECT_CONTROLS["no_object_at_all"][1]),
                _goal("g-1", status="skipped", outcome_note=INSTRUCTION_CONTROLS["had_to_reopen"])]
    on = [classify_goal(g)["confidence"] for g in fixtures + controls]
    _off(monkeypatch)
    off = [classify_goal(g)["confidence"] for g in fixtures + controls]
    assert on == ["low", "medium", "low", "low", "low", "high", "high", "high", "high"]
    assert off == ["high"] * 9


def test_an_over_broad_echo_flips_the_control(monkeypatch):
    control = _echo_goal(note="Closed, but the named unmet criterion was never resolved.")
    assert classify_goal(control)["confidence"] == "high"
    monkeypatch.setattr(cano, "ECHO_MIN_WORDS", 1)         # every shared word is an "echo"
    assert classify_goal(control)["confidence"] == "low"


def test_an_over_broad_answered_flips_the_controls(monkeypatch):
    monkeypatch.setattr(cano, "_answered_spans", lambda text: [(0, len(text))])
    names = ("reopen_with_no_closure_after_it", "reopen_and_closure_on_the_same_day",
             "retraction_written_into_the_closing_entry")
    for name in names:
        row = classify_goal(_reclosed_goal(GENUINE_RETRACTIONS[name]["outcome"]))
        assert row["confidence"] != "high", name


def test_an_over_broad_other_object_flips_the_controls(monkeypatch):
    monkeypatch.setattr(cano, "_about_another", lambda text, hit, own: True)
    for name in ("no_object_at_all", "this_goals_own_id_after_the_verb", "reopen_this_goal"):
        gid, text = OBJECT_CONTROLS[name]
        assert classify_goal(_goal(gid, outcome_note=text))["confidence"] == "low", name


def test_with_only_the_instruction_rule_off_its_fixture_is_high_again(monkeypatch):
    assert classify_goal(_triage_goal())["confidence"] == "low"
    monkeypatch.setattr(cano, "_is_instruction", lambda text, hit: False)
    assert classify_goal(_triage_goal())["confidence"] == "high"
    assert classify_goal(_ask_goal())["confidence"] == "low"       # the other rules did not move


def test_an_over_broad_instruction_flips_the_controls(monkeypatch):
    monkeypatch.setattr(cano, "_is_instruction", lambda text, hit: True)
    for name, text in INSTRUCTION_CONTROLS.items():
        row = classify_goal(_goal("g-1", status="skipped", outcome_note=text))
        assert row["confidence"] == "low", name
