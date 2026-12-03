"""Candidate-carrier behavior of the residual-work gate ( outcome 3).

A carrier filed under an investigate/idea/maintain origin is born in status
candidate. The gate counts only pending and in-progress goals as live, so such a
carrier still refuses the close (the verdict is unchanged), but the refusal now
names the one-step exit (a groom promote) and Layer D files no twin of it.

Hermetic like test_residual_work_gate.py: in-memory queues, no subprocess.
Production arg shape (guard-920): outcome_note from the goal record, items =
the --source TARGET queue, other_items = THE OTHER queue.
"""
from __future__ import annotations

import pytest

from gates.residual_work import (  # via conftest sys.path
    _in_outcome_row,
    build_successor_goal,
    candidate_carrier_remedy,
    evaluate,
    find_existing_successor,
)

# The note shape test_runtime_aspirations_gates.py closes with: a marker
# (no_code_written) and a carrier cited inside CARRIER_WINDOW of the vocabulary.
NOTE = ("Premises validated; verification criteria written. No product code "
        "was written this pass. Residual carried by {cid}.")


# The same marker and carrier inside an OUTCOME row: a row's own claim, which only
# a live carrier answers ( item 2).
ROW_NOTE = ("OUTCOME 1: NOT MET \u2014 No product code was written this pass. "
            "Residual carried by {cid}.\n\nPremises validated.")
MET_DEFERRAL_NOTE = ("OUTCOME 1: MET \u2014 the check ran. No product code was "
                     "written this pass. Residual carried by {cid}.\n\nDone.")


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
        goal_priority=None,
        goal_category=None,
    )


class TestCandidateCarrierDetection:
    def test_candidate_carrier_still_blocks_and_is_listed(self):
        r = _eval(ROW_NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True
        assert r["carrier_refs_found"] == [
            {"goal_id": "g-001-60", "live": False, "status": "candidate"}]
        assert r["candidate_carriers"] == ["g-001-60"]

    def test_candidate_in_the_other_queue_is_listed(self):
        r = _eval(ROW_NOTE.format(cid="g-001-60"), items=_world(),
                  other_items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True
        assert r["candidate_carriers"] == ["g-001-60"]

    def test_pending_carrier_lifts_the_block_and_lists_no_candidate(self):
        # control: the live set is unchanged by the candidate rule
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "pending")))
        assert r["would_block"] is False
        assert r["candidate_carriers"] == []

    @pytest.mark.parametrize("status", ["completed", "superseded", "skipped",
                                        "expired"])
    def test_only_the_candidate_status_is_listed(self, status):
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", status)))
        assert r["would_block"] is True
        assert r["candidate_carriers"] == [], status

    def test_unknown_carrier_is_not_a_candidate(self):
        r = _eval(NOTE.format(cid="g-001-60"), items=_world())
        assert r["would_block"] is True
        assert r["carrier_refs_found"][0]["status"] is None
        assert r["candidate_carriers"] == []

    def test_override_passes_without_a_block_even_with_a_candidate(self, tmp_path):
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")),
                  override="owner decision", world_dir=tmp_path)
        assert r["would_block"] is False
        assert r["override_applied"] == "owner decision"


class TestCandidateLiftsAFreeTextMarkerOnly:
    def test_a_free_text_marker_closes_with_a_candidate_carrier(self):
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is False
        assert r["candidate_lifted"] is True
        assert r["marker_in_outcome_row"] is False
        assert r["candidate_carriers"] == ["g-001-60"]

    def test_a_not_met_row_is_not_lifted_by_a_candidate(self):
        r = _eval(ROW_NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True
        assert r["candidate_lifted"] is False
        assert r["marker_in_outcome_row"] is True

    def test_a_met_row_that_defers_work_is_not_lifted_by_a_candidate(self):
        r = _eval(MET_DEFERRAL_NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True
        assert r["marker_in_outcome_row"] is True

    def test_a_row_marker_beside_a_free_text_marker_still_blocks(self):
        note = (NOTE.format(cid="g-001-60") + "\n\n"
                "OUTCOME 1: NOT MET \u2014 the check is outstanding; deferred "
                "to g-001-61 for the follow-up.")
        r = _eval(note, items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True

    def test_a_live_carrier_still_lifts_a_row(self):
        r = _eval(ROW_NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "pending")))
        assert r["would_block"] is False
        assert r["candidate_lifted"] is False

    def test_no_carrier_at_all_still_blocks_a_free_text_marker(self):
        r = _eval(NOTE.format(cid="g-001-60"), items=_world())
        assert r["would_block"] is True
        assert r["candidate_lifted"] is False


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


class TestSuccessorFilingTier:
    def _build(self, **gate):
        return build_successor_goal("g-001-99", dict(
            {"residual_clause": "follow up on x"}, **gate), "g-001-100")

    def test_a_free_text_follow_up_files_as_a_candidate(self):
        assert self._build()["status"] == "candidate"

    def test_a_marker_inside_an_outcome_row_files_live(self):
        assert self._build(marker_in_outcome_row=True)["status"] == "pending"

    def test_a_high_priority_successor_is_never_parked(self):
        assert self._build(successor_priority="HIGH")["status"] == "pending"

    def test_a_candidate_successor_is_found_by_the_dedup(self):
        succ = self._build()
        found = find_existing_successor(_world(succ), "g-001-99")
        assert found is not None and found["id"] == "g-001-100"

    def test_a_completed_successor_is_not_found(self):
        succ = dict(self._build(), status="completed")
        assert find_existing_successor(_world(succ), "g-001-99") is None


class TestCandidateCarrierRemedy:
    def test_names_the_promote_command_for_the_candidate(self):
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        text = candidate_carrier_remedy(r, "world")
        assert ("groom-verdict.sh --goal g-001-60 --verdict promote "
                "--source world --dry-run") in text
        # the cap-spent exit is named too, so the closer is not left at rc=5
        assert "rc=5" in text
        assert "--verdict merge --survivor" in text

    def test_the_closing_source_reaches_the_command(self):
        text = candidate_carrier_remedy({"candidate_carriers": ["g-001-60"]},
                                        "agent")
        assert "--source agent" in text

    def test_every_candidate_is_named_and_the_first_is_commanded(self):
        text = candidate_carrier_remedy(
            {"candidate_carriers": ["g-001-60", "g-001-61"]})
        assert "g-001-60, g-001-61" in text
        assert "--goal g-001-60 " in text
        assert "--goal g-001-61" not in text

    def test_empty_when_no_candidate_was_cited(self):
        assert candidate_carrier_remedy({"candidate_carriers": []}) == ""
        assert candidate_carrier_remedy({}) == ""
        r = _eval(NOTE.format(cid="g-001-60"), items=_world())
        assert candidate_carrier_remedy(r) == ""
