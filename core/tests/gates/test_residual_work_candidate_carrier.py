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
    candidate_carrier_remedy,
    evaluate,
)

# The note shape test_runtime_aspirations_gates.py closes with: a marker
# (no_code_written) and a carrier cited inside CARRIER_WINDOW of the vocabulary.
NOTE = ("Premises validated; verification criteria written. No product code "
        "was written this pass. Residual carried by {cid}.")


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
        r = _eval(NOTE.format(cid="g-001-60"),
                  items=_world(_goal("g-001-60", "candidate")))
        assert r["would_block"] is True
        assert r["carrier_refs_found"] == [
            {"goal_id": "g-001-60", "live": False, "status": "candidate"}]
        assert r["candidate_carriers"] == ["g-001-60"]

    def test_candidate_in_the_other_queue_is_listed(self):
        r = _eval(NOTE.format(cid="g-001-60"), items=_world(),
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
