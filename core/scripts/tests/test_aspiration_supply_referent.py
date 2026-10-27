"""test_aspiration_supply_referent.py — a pending-question referent in the aspiration supply gate.

g-115-13149 u3c. verify_referent() confirms that a cited `pq-` id exists. It read only the
bound agent's session/pending-questions.yaml, so a question filed through
pending-questions-add.sh (a GOAL whose origin_signal is pending_question:<id>) read as a
phantom referent, and the aspiration citing it was refused. These tests pin the goal leg:
where it looks, how exactly it matches, and that the yaml leg still works. The gate runs
inside the daemon, so it scans the world queue files instead of asking the daemon over HTTP.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
# SUPPLY_GATE_UNDER_TEST points the suite at a scratch copy; mutation controls run that way.
_TARGET = os.environ.get("SUPPLY_GATE_UNDER_TEST") or str(CORE_SCRIPTS / "gates" / "aspiration_supply.py")
_spec = importlib.util.spec_from_file_location("aspiration_supply_under_test", _TARGET)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

QUEUE = "aspirations.jsonl"
ARCHIVE = "aspirations-archive.jsonl"
OTHER = json.dumps({"id": "asp-1", "goals": [{"id": "g-1-1", "origin_signal": "user_directed:x"}]}) + "\n"


def _line(*goals):
    return json.dumps({"id": "asp-9", "goals": list(goals)}) + "\n"


def _qgoal(qid, **kw):
    g = {"id": "g-9-1", "origin_signal": "pending_question:" + qid, "title": "Question: x"}
    g.update(kw)
    return g


def _verify(ref, world=None, agent=None):
    return gate.verify_referent(ref, existing_ids=set(), tree_keys=set(), world_dir=world,
                                meta_dir=None, project_root=None, agent_dir=agent)


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    w.mkdir()
    return w


def test_the_gate_uses_the_origin_prefix_the_module_defines():
    assert gate.pqg.ORIGIN_PREFIX == "pending_question:"


def test_a_question_filed_as_a_goal_is_a_real_referent(world):
    # The goal is on the LAST line: a scan that stops at the first line misses it.
    (world / QUEUE).write_text(OTHER + OTHER + _line(_qgoal("pq-g")), encoding="utf-8")
    v = _verify("pq-g", world)
    assert v["kind"] == "pending_question" and v["verified"] is True and v["note"] is None


def test_a_closed_question_goal_in_the_archive_still_exists(world):
    (world / ARCHIVE).write_text(OTHER + _line(_qgoal("pq-g")), encoding="utf-8")
    assert _verify("pq-g", world)["verified"] is True


def test_the_live_queue_counts_when_the_archive_is_absent(world):
    (world / QUEUE).write_text(_line(_qgoal("pq-g")), encoding="utf-8")
    assert not (world / ARCHIVE).exists()
    assert _verify("pq-g", world)["verified"] is True


def test_json_spacing_does_not_matter(world):
    (world / QUEUE).write_text('{"id":"asp-9","goals":[{"origin_signal":"pending_question:pq-g"}]}\n',
                               encoding="utf-8")
    assert _verify("pq-g", world)["verified"] is True


def test_the_id_must_match_exactly(world):
    (world / QUEUE).write_text(_line(_qgoal("pq-g-extra"), _qgoal("pq-gx", id="g-9-2")), encoding="utf-8")
    assert _verify("pq-g", world)["verified"] is False


def test_prose_that_quotes_the_origin_is_not_a_question(world):
    # The description ENDS with the token, so the raw line holds pending_question:pq-g" -- only the
    # key in front of it tells a quotation from an origin.
    prose = _qgoal("pq-other", description="see pending_question:pq-g")
    (world / QUEUE).write_text(_line(prose), encoding="utf-8")
    assert _verify("pq-g", world)["verified"] is False


def test_another_origin_does_not_count(world):
    (world / QUEUE).write_text(_line({"id": "g-9-2", "origin_signal": "pq-g"}), encoding="utf-8")
    assert _verify("pq-g", world)["verified"] is False


def test_a_queue_file_with_invalid_bytes_is_still_scanned(world):
    (world / QUEUE).write_bytes(b'{"junk": "\xff\xfe"}\n' + _line(_qgoal("pq-g")).encode("utf-8"))
    assert _verify("pq-g", world)["verified"] is True


def test_an_unknown_id_is_unverified_and_the_note_names_both_places(world):
    (world / QUEUE).write_text(_line(_qgoal("pq-a")), encoding="utf-8")
    v = _verify("pq-nope", world)
    assert v["verified"] is False
    assert "session/pending-questions.yaml" in v["note"] and "question goal" in v["note"]


def test_no_world_dir_is_unverified_not_an_error():
    assert _verify("pq-g", None)["verified"] is False


def test_an_empty_world_dir_is_unverified_not_an_error(world):
    assert _verify("pq-g", world)["verified"] is False


def test_the_yaml_leg_still_works(tmp_path, world):
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    (agent / "session" / "pending-questions.yaml").write_text(
        "questions:\n  - id: pq-y\n    status: pending\n", encoding="utf-8")
    assert _verify("pq-y", world, agent)["verified"] is True
    assert _verify("pq-g", world, agent)["verified"] is False
