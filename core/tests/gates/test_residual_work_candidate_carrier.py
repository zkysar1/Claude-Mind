"""A parked goal holds what a finished goal left open, but not what the owner asked for
(the residual-work gate).

Until 2026-12-26 only pending and in-progress goals counted, a parked one answered a
free-text sentence but not an OUTCOME row, and a refused close filed a goal of its own.
Now every open goal counts, wherever the sentence sits, and the gate files nothing. On
what the owner asked for only a committed goal counts, and the goals a note names with
"deferred to" or "carried by" are read whether or not the note holds a marker.

Hermetic like test_residual_work_gate.py: in-memory queues, no subprocess.
Production arg shape (guard-920): outcome_note from the goal record, items =
the --source TARGET queue, other_items = THE OTHER queue.
"""
from __future__ import annotations

import json

import pytest

from _goal_source import owner_asked  # via conftest sys.path
from gates.closure_evidence import CARRIER_STATUSES, COMMITTED_STATUSES
from gates.residual_work import REMEDY, _in_outcome_row, evaluate, hand_over, reason, remedy

# The note shape test_runtime_aspirations_gates.py closes with: a marker
# (no_code_written) and a carrier cited inside CARRIER_WINDOW of the vocabulary.
NOTE = ("Premises validated; verification criteria written. No product code "
        "was written this pass. Residual carried by {cid}.")
# The same marker and carrier inside an OUTCOME row, NOT MET and MET.
ROW_NOTE = ("OUTCOME 1: NOT MET \u2014 No product code was written this pass. "
            "Residual carried by {cid}.\n\nPremises validated.")
MET_ROW_NOTE = ("OUTCOME 1: MET \u2014 the check ran. No product code was "
                "written this pass. Residual carried by {cid}.\n\nDone.")
EVERY_NOTE = pytest.mark.parametrize("note", [NOTE, ROW_NOTE, MET_ROW_NOTE],
                                     ids=["free-text", "not-met-row", "met-row"])


def _world(*goals):
    return [{"id": "asp-001", "status": "active", "goals": list(goals)}]


def _goal(gid, status):
    return {"id": gid, "status": status, "title": f"t {gid}", "description": ""}


def _eval(note, *, items=None, other_items=None, override=None, world_dir=None):
    return evaluate(
        goal_id="g-001-99",
        outcome_note=note,
        override=override,
        items=items if items is not None else _world(),
        other_items=other_items,
        world_dir=world_dir,
        agent_name="alpha",
    )


class TestAnyOpenGoalHoldsTheRest:
    def test_a_parked_goal_is_one_of_them(self):
        assert set(COMMITTED_STATUSES) == {"pending", "in-progress", "blocked"}
        assert set(CARRIER_STATUSES) == {*COMMITTED_STATUSES, "candidate"}

    @EVERY_NOTE
    @pytest.mark.parametrize("status", CARRIER_STATUSES)
    def test_an_open_goal_lifts_the_refusal(self, note, status):
        r = _eval(note.format(cid="g-001-60"), items=_world(_goal("g-001-60", status)))
        assert "no_code_written" in r["matched_markers"]  # the sentence still counts as one
        assert r["would_block"] is False
        assert r["carrier_refs_found"] == [
            {"goal_id": "g-001-60", "live": True, "status": status}]

    @EVERY_NOTE
    @pytest.mark.parametrize("status", ["completed", "superseded", "skipped",
                                        "expired", "decomposed"])
    def test_a_finished_goal_does_not(self, note, status):
        r = _eval(note.format(cid="g-001-60"), items=_world(_goal("g-001-60", status)))
        assert r["would_block"] is True
        assert r["carrier_refs_found"] == [
            {"goal_id": "g-001-60", "live": False, "status": status}]

    @EVERY_NOTE
    def test_a_parked_goal_in_the_other_queue_counts(self, note):
        r = _eval(note.format(cid="g-001-60"), items=_world(),
                  other_items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is False

    @EVERY_NOTE
    def test_a_goal_neither_queue_holds_does_not(self, note):
        r = _eval(note.format(cid="g-001-60"), items=_world())
        assert r["would_block"] is True
        assert r["carrier_refs_found"][0]["status"] is None

    def test_an_override_beside_a_parked_goal_is_still_recorded(self, tmp_path):
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")),
                  override="owner decision", world_dir=tmp_path)
        assert r["would_block"] is False
        assert r["override_applied"] == "owner decision"
        (row,) = (tmp_path / "residual-work-overrides.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(row)["justification"] == "owner decision"


def _closing(**fields):
    """The goal being closed, as the queue holds it."""
    return {**_goal("g-001-99", "in-progress"), **fields}


OWNERS = _closing(origin_signal="user_directive",
                  owner_ask_provenance={"kind": "interactive", "quotes_owner": True})
FLEETS = _closing(origin_signal="maintain:a fix")
LIVE, PARKED, DONE = _goal("g-001-60", "pending"), _goal("g-001-61", "candidate"), _goal("g-001-62", "completed")

# Ways to say that a goal holds the rest. None of them holds a marker except "deferred to".
SAYS_SO = [
    "Done A. Residual carried by {cid}.",
    "Done A. The rest is carried by {cid} (its title).",
    "A is done, B is deferred to `{cid}`.",
    "B: carried by the live successor {cid}.",
    "Done A. B is carried by a new goal, {cid}.",
    "Done A.\n- B is carried\n  by {cid}",
    "B is carried by **{cid}**, C is done.",
    "Carried by: {cid}",
    "carried-by: {cid}",
    "Done A. **Residual carried by** {cid}.",
    "**Residual carried by:** {cid}",
    "Done A. Residual _carried by_ {cid}.",
    "Done A. B is carried by its successor ({cid}).",
    "Residual carried by:\n- {cid} (B)",
    "OUTCOME 1: MET \u2014 A is in, 12 lines. The rest is carried by {cid}.",
    "OUTCOME 1: NOT MET \u2014 B is left; deferred to {cid}",
    "OUTCOME 1: NOT MET \u2014 B is left; deferred to whoever takes the next pass over it, {cid}",
]


class TestTheOwnersAskIsNotLeftWithAParkedGoal:
    @EVERY_NOTE
    def test_a_parked_goal_does_not_hold_it_wherever_the_sentence_sits(self, note):
        r = _eval(note.format(cid="g-001-61"), items=_world(OWNERS, PARKED))
        assert r["would_block"] is True and r["parked_holders"] == ["g-001-61"]
        assert r["carrier_refs_found"] == [
            {"goal_id": "g-001-61", "live": False, "status": "candidate"}]
        # Control: the same note once that goal is raised, which commits it.
        r = _eval(note.format(cid="g-001-61"), items=_world(OWNERS, _goal("g-001-61", "pending")))
        assert r["would_block"] is False and r["parked_holders"] == []

    @pytest.mark.parametrize("note", SAYS_SO)
    @pytest.mark.parametrize("others", [(), (LIVE,)], ids=["alone", "beside-a-live-one"])
    def test_a_goal_the_note_names_as_the_holder_has_to_be_committed(self, note, others):
        """A marker is not needed, and a live goal cited for something else does not stand in."""
        said = note.format(cid="g-001-61") + "".join(f"\n\nA follow-up filed as {g['id']}." for g in others)
        r = _eval(said, items=_world(OWNERS, PARKED, *others))
        assert r["would_block"] is True and r["parked_holders"] == ["g-001-61"], said
        assert "g-001-61" in r["residual_clause"]
        for status in COMMITTED_STATUSES:
            assert _eval(said, items=_world(OWNERS, _goal("g-001-61", status), *others))["would_block"] is False
        # Controls: the fleet's own rest may sit with a parked goal.
        r = _eval(said, items=_world(FLEETS, PARKED, *others))
        assert r["would_block"] is False and r["parked_holders"] == []

    @pytest.mark.parametrize("note", [
        "Shipped. Found while reading {cid}.",
        "Shipped, the same defect as {cid}.",
        "Shipped. {cid} was carried by nobody.",
        'Shipped. The old text said "the rest is deferred to {cid}".',
        "Shipped. `carried by {cid}` is the form the gate reads.",
        "Shipped. The cost is carried by the member, who pays for it in the end. See {cid}.",
        "Filed {cid} for B.",                              # said in other words: not seen
    ])
    def test_a_goal_it_only_mentions_is_no_holder(self, note):
        r = _eval(note.format(cid="g-001-61"), items=_world(OWNERS, PARKED))
        assert r["would_block"] is False and r["parked_holders"] == []

    @pytest.mark.parametrize("listed", [
        "{a} (server half), {b} (client half)", "{a} (server half) and {b} (client half)",
        "{a} (PR 12, draft. Not read yet), the client half by {b}", "{a} and the client half by {b}",
        "{a}, outcome 6 by {b}", "{a}, and the time limit left from the earlier read by {b}", "{a}/{b}", "{a} and/or {b}",
        "{a} and goal {b}", "{a} and by {b}", "{a} (its step 2) and to {b}", "{a} and also {b}", "{a}, then {b}",
        "{a} plus {b}", "{a} (the API) & {b}", "{a} and ({b})", "**{a}**, **{b}**", "`{a}` and `{b}`", "{a},\n{b}",
        "its successors ({a} and {b})"])
    @pytest.mark.parametrize("sentence", ["Done A. Residual carried by {}.", "Done A (the rest is carried by {})."])
    def test_a_list_is_read_to_its_end(self, sentence, listed):
        """An independent reader closed a goal of the owner's with the first form, 2026-12-27."""
        note = sentence.format(listed)
        world = _world(OWNERS, LIVE, PARKED)
        for a, b in (("g-001-60", "g-001-61"), ("g-001-61", "g-001-60")):
            assert _eval(note.format(a=a, b=b), items=world)["parked_holders"] == ["g-001-61"]

    @pytest.mark.parametrize("rest", [
        " (beside the parked {b})", ", which waits for {b}", ", with its reads {b} and {b}", ". Read by {b}",
        ", see also {b}", ", found by {b}", ", which is blocked by {b}", " and reviewed by {b}", ", a follow-on to {b}",
        ", sibling to {b}", ", the one found by {b}", ", which came out of goal {b}", "; {b} is a different question",
        ", and the bug was first seen by {b}", ", and the measurements were done by {b}",
        ": {b} only measured it", "\n- {b} stays parked", "\n- read by {b}", "\nBy the way, noticed by {b}",
        "\n\n{b} is another matter", "\nOUTCOME 2: MET - 3 lines, read by {b}"])
    def test_what_follows_the_list_is_no_holder(self, rest):
        note = "Done A.\n- Residual carried by g-001-60" + rest.format(b="g-001-61")
        r = _eval(note, items=_world(OWNERS, LIVE, PARKED))
        assert r["would_block"] is False and r["parked_holders"] == [], note

    def test_each_named_holder_answers_for_its_own_part(self):
        world = _world(OWNERS, LIVE, PARKED, DONE, _goal("g-001-63", "candidate"))
        r = _eval("B, C and D are carried by g-001-60, g-001-61 and g-001-63.", items=world)
        assert r["parked_holders"] == ["g-001-61", "g-001-63"]
        for named in ("g-001-60, g-001-62", "g-001-62"):    # a closed goal is no parked one
            assert _eval(f"B is carried by {named}.", items=world)["would_block"] is False

    @pytest.mark.parametrize("row, parked", [
        ("deferred to g-001-60, found with g-001-61", []),
        ("deferred to g-001-61, found with g-001-60", ["g-001-61"]),
        ("deferred to g-001-60 and g-001-61", ["g-001-61"]),       # each of these two holds a part
        ("deferred to g-001-62, which closed, then to g-001-61", ["g-001-61"]),
        ("deferred to g-001-62, which closed, then to g-001-60", []),
    ])
    def test_one_committed_goal_in_a_row_answers_it(self, row, parked):
        """As in the closure table, where any open goal the row names answers it."""
        r = _eval(f"OUTCOME 1: NOT MET - B is left; {row}", items=_world(OWNERS, LIVE, PARKED, DONE))
        assert r["parked_holders"] == parked and r["would_block"] is bool(parked)

    def test_an_outcome_it_handed_on_counts_like_a_sentence(self):
        """The goal was committed when the outcome went to it, and was parked since."""
        entry = {"from_goal": "g-001-90", "outcome_index": 1, "text": "x", "deferred_at": "2026-12-27T04:00:00",
                 "deferred_by": "alpha", "disposition": "re-deferred", "re_deferred_to": "g-001-61"}
        r = _eval("All done.", items=_world({**OWNERS, "deferred_outcomes": [entry]}, PARKED))
        assert r["would_block"] is True and r["parked_holders"] == ["g-001-61"]
        assert "All done" not in r["residual_clause"]
        for goal, held in (({**OWNERS, "deferred_outcomes": [{**entry, "disposition": "met"}]}, PARKED),
                           ({**FLEETS, "deferred_outcomes": [entry]}, PARKED),
                           ({**OWNERS, "deferred_outcomes": [entry]}, _goal("g-001-61", "pending"))):
            assert _eval("All done.", items=_world(goal, held))["would_block"] is False

    def test_it_is_seen_in_the_other_queue_and_never_on_itself(self):
        note = "Done A. The rest is carried by {cid}."
        assert _eval(note.format(cid="g-001-61"), items=_world(OWNERS), other_items=_world(PARKED))["would_block"]
        assert not _eval(note.format(cid="g-001-99"), items=_world({**OWNERS, "status": "candidate"}))["would_block"]
        assert not _eval(note.format(cid="g-001-70"), items=_world(OWNERS))["would_block"]    # no such goal

    @pytest.mark.parametrize("fields,asked", [
        ({"origin_signal": "user_directive"}, True),   # filed before the stamps
        ({"origin_signal": "chat-goal:fix the door", "owner_ask_provenance": {"kind": "cited"}}, True),
        ({"origin_signal": "user_directive", "owner_ask_provenance": {"kind": "none"}}, False),
        ({"origin_signal": "user_directive",
          "owner_ask_provenance": {"kind": "interactive", "quotes_owner": False}}, False),
        ({"origin_signal": "pending_question:which one", "owner_ask_provenance": {"kind": "question"}}, False),
        ({"origin_signal": "residual:g-1-1", "owner_ask_provenance": {"kind": "inherited"}}, True),
        ({"origin_signal": "residual:g-1-1"}, False),
        ({"origin_signal": "investigate:x"}, False),
        ({}, False),
    ])
    @pytest.mark.parametrize("note", [NOTE, "Done A. The rest is carried by {cid}.",
                                      "Follow-up: B, filed as {cid}."])
    def test_whose_ask_it_is(self, fields, asked, note):
        assert owner_asked(_closing(**fields)) is asked
        r = _eval(note.format(cid="g-001-61"), items=_world(_closing(**fields), PARKED))
        assert r["would_block"] is asked

    @pytest.mark.parametrize("note", [
        "This is what g-1-1 left open: no product code was written for its last part. Residual carried by {cid}.",
        "No product code was written this pass, it was already merged as PR #12. Residual carried by {cid}.",
        "The follow-up is declined by the owner. Residual carried by {cid}.",
    ], ids=["explains-its-parent", "credits-a-change", "says-it-was-declined"])
    def test_no_reading_of_the_prose_lifts_it(self, note):
        left_over = _closing(origin_signal="residual:g-1-1")
        marked = {**left_over, "owner_ask_provenance": {"kind": "inherited"}}
        assert _eval(note.format(cid="g-001-61"), items=_world(marked, PARKED))["would_block"] is True
        # Controls: the reading still lifts the same note without a parked goal, and the fleet's own.
        assert _eval(note.format(cid="nobody"), items=_world(marked))["would_block"] is False
        assert _eval(note.format(cid="g-001-61"), items=_world(left_over, PARKED))["would_block"] is False

    def test_the_audited_override_lets_it_through_without_a_marker_too(self, tmp_path):
        r = _eval("Done A. The rest is carried by g-001-61.", items=_world(OWNERS, PARKED),
                  override="the owner parked it", world_dir=tmp_path)
        assert r["would_block"] is False and r["override_applied"] == "the owner parked it"
        (row,) = map(json.loads, (tmp_path / "residual-work-overrides.jsonl").read_text(encoding="utf-8").splitlines())
        assert (row["parked_holders"], row["matched_markers"]) == (["g-001-61"], [])
        assert row["residual_clause"] == "The rest is carried by g-001-61."

    def test_the_refusal_names_the_goal_and_the_command_that_raises_it(self):
        r = _eval("Done A. The rest is carried by g-001-61.", items=_world(OWNERS, PARKED))
        assert reason(r) == ("leaves what the owner asked for with g-001-61, which is parked, so nobody is due "
                             "to do it")
        assert remedy(r).startswith("Raise it to HIGH, which commits it (aspirations-update-goal.sh --source "
                                    "<its queue> g-001-61 priority HIGH), and retry.")
        # Control: a refusal that met no parked goal says the other thing.
        r = _eval("Shipped. No product code was written this pass.", items=_world(OWNERS))
        assert reason(r) == "names undone work (markers: no_code_written) and no open goal that holds it"
        assert remedy(r) == REMEDY


class TestAMovedGoalIsReadFromItsLiveCopy:
    """A re-homed goal is stored twice under one id, and the `superseded` pointer it leaves behind
    came first in the file in all 58 pairs of 2026-12-27."""

    POINTER = _goal("g-001-60", "superseded")

    @pytest.mark.parametrize("status", CARRIER_STATUSES)
    @pytest.mark.parametrize("pointer_first", [True, False])
    def test_it_holds_the_rest_wherever_the_pointer_sits(self, status, pointer_first):
        copies = [self.POINTER, _goal("g-001-60", status)]
        r = _eval(NOTE.format(cid="g-001-60"), items=_world(*(copies if pointer_first else copies[::-1])))
        assert r["carrier_refs_found"] == [{"goal_id": "g-001-60", "live": True, "status": status}]
        assert r["would_block"] is False

    def test_the_same_id_in_the_other_queue_is_another_goal(self):
        r = _eval(NOTE.format(cid="g-001-60"), items=_world(self.POINTER),
                  other_items=_world(_goal("g-001-60", "pending")))
        assert r["would_block"] is True and r["carrier_refs_found"][0]["status"] == "superseded"

    def test_the_mark_of_the_goal_being_closed_is_read_there_too(self):
        marked = {**OWNERS, "origin_signal": "residual:g-1-1", "owner_ask_provenance": {"kind": "inherited"}}
        before = {k: v for k, v in marked.items() if k != "owner_ask_provenance"}
        r = _eval(NOTE.format(cid="g-001-61"), items=_world({**before, "status": "superseded"}, marked, PARKED))
        assert r["would_block"] is True


class TestWhatACloseLeaves:
    """hand_over: the owed entry and the owner's mark, on the goals that hold the rest."""

    def _close(self, note, closing, *others, accepted=True, **fields):
        """Close the goal with `note`: the goals beside it as they are then stored, and the lines printed."""
        items = json.loads(json.dumps(_world({**closing, **fields, "outcome_note": note}, *others)))
        if accepted:
            r = _eval(note, items=items)
            assert r["would_block"] is False, r
        goals = items[0]["goals"]
        lines = hand_over(goals[0], items)
        return {g["id"]: g for g in goals[1:]}, lines

    @staticmethod
    def _marked(goal):
        return (goal.get("owner_ask_provenance") or {}).get("kind") == "inherited"

    @pytest.mark.parametrize("note", [NOTE, ROW_NOTE, MET_ROW_NOTE, *SAYS_SO])
    def test_a_goal_that_holds_a_piece_of_the_owners_ask_is_marked(self, note):
        stored, _ = self._close(note.format(cid="g-001-60"), OWNERS, LIVE)
        assert self._marked(stored["g-001-60"]), note
        assert "g-001-99" in stored["g-001-60"]["owner_ask_provenance"]["reason"]
        stored, _ = self._close(note.format(cid="g-001-60"), FLEETS, LIVE)
        assert "owner_ask_provenance" not in stored["g-001-60"]

    def test_every_goal_of_a_list_is_marked(self):
        stored, _ = self._close("Residual carried by g-001-60 (server half), g-001-63 (client half), found by "
                                "g-001-64.", OWNERS, LIVE, _goal("g-001-63", "blocked"), _goal("g-001-64", "pending"))
        assert [g for g in stored if self._marked(stored[g])] == ["g-001-60", "g-001-63"]

    def test_a_goal_the_note_only_mentions_is_not(self):
        for note in ("Shipped. Found while reading g-001-60.", "Shipped. A follow-up is filed as g-001-60.",
                     "OUTCOME 1: NOT MET - B is left; deferred to g-001-63, found with g-001-60"):
            stored, _ = self._close(note, OWNERS, LIVE, _goal("g-001-63", "blocked"))
            assert not self._marked(stored["g-001-60"]), note
        assert self._marked(stored["g-001-63"])

    def test_only_a_committed_goal_is_marked(self):
        """Under the override the rest stays parked, and a mark would call it committed."""
        stored, _ = self._close("The rest is carried by g-001-61 and g-001-62.", OWNERS, PARKED, DONE, accepted=False)
        assert not self._marked(stored["g-001-61"]) and not self._marked(stored["g-001-62"])

    @pytest.mark.parametrize("closing, named, taker", [
        (OWNERS, "g-001-62, now g-001-60", "g-001-60"), (OWNERS, "g-001-60, found with g-001-61", "g-001-60"),
        (FLEETS, "g-001-61 and g-001-60", "g-001-61"), (FLEETS, "g-001-62, now g-001-61", "g-001-61")])
    def test_the_entry_goes_to_the_first_goal_that_can_hold_it(self, closing, named, taker):
        stored, lines = self._close(f"OUTCOME 1: NOT MET - half is left; deferred to {named}",
                                    closing, LIVE, PARKED, DONE)
        assert [g for g in stored if "deferred_outcomes" in stored[g]] == [taker]
        assert [g for g in stored if self._marked(stored[g])] == ([taker] if closing is OWNERS else [])
        assert lines == []

    def test_a_goal_only_the_row_shows_is_marked_too(self):
        """A quoted "deferred to" is no claim of the note's. The table reads the row."""
        stored, _ = self._close("OUTCOME 1: NOT MET - half is left; `deferred to g-001-60`", OWNERS, LIVE)
        assert self._marked(stored["g-001-60"]) and "deferred_outcomes" in stored["g-001-60"]

    def test_the_goal_an_entry_was_deferred_on_to_is_marked(self):
        entry = {"from_goal": "g-001-90", "outcome_index": 1, "text": "x", "deferred_at": "2026-12-27T04:00:00",
                 "deferred_by": "alpha", "disposition": "re-deferred", "re_deferred_to": "g-001-60"}
        for closing, marked in ((OWNERS, True), (FLEETS, False)):
            stored, _ = self._close("Shipped.", closing, LIVE, deferred_outcomes=[entry])
            assert self._marked(stored["g-001-60"]) is marked

    def test_a_goal_of_the_other_queue_gets_a_line_and_nothing_else(self):
        note = "OUTCOME 1: NOT MET - half is left; deferred to g-001-70"
        items = _world({**OWNERS, "outcome_note": note})
        lines = hand_over(items[0]["goals"][0], items)
        assert lines == ["carrier g-001-70 not in this queue: left to goal-deferred-outcome-append.sh"]
        assert len(items[0]["goals"]) == 1

    def test_the_goal_that_answered_from_the_other_queue_comes_before_a_parked_one_here(self):
        note = "OUTCOME 1: NOT MET - half is left; deferred to g-001-61 and g-001-70"
        items = _world({**OWNERS, "outcome_note": note}, dict(PARKED))
        lines = hand_over(items[0]["goals"][0], items)
        assert lines == ["carrier g-001-70 not in this queue: left to goal-deferred-outcome-append.sh"]
        assert items[0]["goals"][1] == PARKED

    def test_an_entry_it_holds_already_is_not_doubled_and_the_line_says_so(self):
        note = "OUTCOME 1: NOT MET - half is left; deferred to g-001-60"
        once, _ = self._close(note, OWNERS, LIVE)
        held = once["g-001-60"]["deferred_outcomes"]
        twice, lines = self._close(note, OWNERS, {**LIVE, "deferred_outcomes": held})
        assert twice["g-001-60"]["deferred_outcomes"] == held and self._marked(twice["g-001-60"])
        assert len(lines) == 1 and "entry not appended" in lines[0]


class TestTheRefusalNamesNoGoalToFile:
    def test_a_refusal_hands_back_the_sentence_and_no_goal(self):
        r = _eval("Shipped. No product code was written this pass.")
        assert r["would_block"] is True
        assert r["residual_clause"] == "No product code was written this pass."
        assert not [k for k in r if "successor" in k or "candidate" in k], sorted(r)

    def test_the_remedy_asks_whether_anyone_needs_it_before_it_says_file(self):
        """The order is the point: the old text led with the goal it had just filed."""
        ask, cite, file_it, bypass = (REMEDY.index(s) for s in (
            "Nothing more is needed?", "An open goal holds it?", "File it first", "--override-residual"))
        assert ask < cite < file_it < bypass
        assert "A parked one counts, but when this goal holds what the owner asked for, raise it to HIGH" in REMEDY
        assert "an OUTCOME row that says NOT MET still names a goal" in REMEDY


class TestInOutcomeRow:
    TEXT = ("free prose\n\nOUTCOME 1: MET \u2014 ok\ncontinued line\n\n"
            "back to prose\nOUTCOME 2: NOT MET \u2014 x\n")

    def test_header_and_continuation_lines_are_in_the_row(self):
        assert _in_outcome_row(self.TEXT, self.TEXT.index("OUTCOME 1")) is True
        assert _in_outcome_row(self.TEXT, self.TEXT.index("continued")) is True

    def test_prose_around_the_rows_is_outside(self):
        assert _in_outcome_row(self.TEXT, self.TEXT.index("free prose")) is False
        assert _in_outcome_row(self.TEXT, self.TEXT.index("back to prose")) is False

    def test_the_last_row_runs_to_the_end(self):
        assert _in_outcome_row(self.TEXT, self.TEXT.index("NOT MET")) is True
