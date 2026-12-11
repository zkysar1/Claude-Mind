"""test_goal_wait_waits.py -- the wait predicate and the command builders both legs of
g-353-13660 call.

Leg 1 (the stranded-claim sweep's repeat-release finding) and leg 2 (the progress_note
write advisory) must name the same waits and the same remedy, which is why the predicate
and the command live in one module. This file pins that module directly: the sentence
the incident note used, each wait phrase with a negative control beside it, and the
command's exact shape (a JSON list, never a bare string: rb-102517).

Run: python3 -m pytest core/scripts/tests/test_goal_wait_waits.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from _goal_wait_waits import (  # noqa: E402
    advisory_line, blocked_by_value, encode_command, find_named_waits)

# The shape of the hand-off sentence the  note used, domain words dropped.
HANDOFF = ("hand-off: the last read waits on the first leg (g-391-06) "
           "or the second leg (g-391-07)")


def test_the_incident_sentence_names_both_waits():
    waits, unrecorded = find_named_waits(HANDOFF, [])
    assert waits == ["g-391-06", "g-391-07"] and unrecorded == waits


@pytest.mark.parametrize("phrase", [
    "waits on", "Waiting on", "waiting for", "held until", "blocked on", "Blocked By"])
def test_every_wait_phrase_arms_its_sentence(phrase):
    assert find_named_waits(f"parked, {phrase} g-391-06 to land", [])[0] == ["g-391-06"]


@pytest.mark.parametrize("note", [
    "", None, 42,
    "made progress on the leg; no dependency",
    "g-391-06 landed, nothing to wait for",
    "see g-391-06 for the measurement",
    "Waiting on review. g-391-06 is done.",      # the clause break ends the phrase's reach
    "g-391-06 is waiting on nothing",             # the id comes BEFORE the phrase
])
def test_a_note_that_names_no_wait_names_none(note):
    assert find_named_waits(note, []) == ([], [])


@pytest.mark.parametrize("note", [
    "expect red until g-391-06 lands",
    "stale until g-391-06 closes",
    "the hold stands until g-391-06's run ends",
])
def test_bare_until_is_not_a_wait_phrase(note):
    # Measured over the live progress_note corpus (): 96 of the 112 fires
    # this one word armed were narration, so only `held until` arms.
    assert find_named_waits(note, []) == ([], [])


@pytest.mark.parametrize("note", [
    "g-391-09 waits on g-391-06",
    "g-385-03 (head, deferred) waits on g-391-06 and g-391-07",
    "g-391-09 is blocked by g-391-06",
])
def test_another_goal_as_the_subject_is_not_this_goal_waiting(note):
    assert find_named_waits(note, [], self_id="g-391-12") == ([], [])


def test_this_goal_as_the_subject_still_waits():
    note = "so g-391-07 now waits on g-391-03 and g-391-06 only"
    assert find_named_waits(note, [], self_id="g-391-07")[0] == ["g-391-03", "g-391-06"]


@pytest.mark.parametrize("note", [
    "this goal is not blocked on g-391-06",
    "it was waiting on g-391-06 last week",
    "it was still waiting on g-391-06 then",
    "it isn't waiting on g-391-06",
    "this goal no longer waits on g-391-06",
    "it never waits on g-391-06",
])
def test_a_denied_or_past_wait_is_not_a_wait(note):
    assert find_named_waits(note, [], self_id="g-391-12") == ([], [])


def test_a_wait_that_has_been_running_is_a_wait():
    # "has been waiting on" is a live wait, so "been" is deliberately not in the guard.
    note = "it has been waiting on g-391-06 since Monday"
    assert find_named_waits(note, [])[0] == ["g-391-06"]


def test_a_phrase_whose_object_is_this_goal_reverses_the_edge():
    note = "the arming decision that waits on this fix is g-391-15"
    assert find_named_waits(note, [], self_id="g-391-14") == ([], [])


def test_an_id_more_than_seven_words_past_the_phrase_is_a_mention():
    near = "waits on " + " ".join(["w"] * 7) + " g-391-06"
    far = "waits on " + " ".join(["w"] * 8) + " g-391-06"
    assert find_named_waits(near, [])[0] == ["g-391-06"]
    assert find_named_waits(far, []) == ([], [])


def test_a_list_is_measured_id_to_id_not_from_the_phrase():
    gap = " ".join(["w"] * 7)
    assert find_named_waits(f"waits on {gap} g-391-06 {gap} g-391-07", [])[0] == [
        "g-391-06", "g-391-07"]
    assert find_named_waits(f"waits on g-391-06 {gap} w g-391-07", [])[0] == ["g-391-06"]


def test_a_child_goal_id_keeps_its_letter_suffix():
    note = "WAITS ON: g-374-137-e completing"
    assert find_named_waits(note, []) == (["g-374-137-e"], ["g-374-137-e"])
    # The parent is another goal: recording it does not record the child.
    assert find_named_waits(note, ["g-374-137"])[1] == ["g-374-137-e"]
    assert find_named_waits(note, ["g-374-137-e"])[1] == []


def test_a_wait_already_in_blocked_by_is_not_unrecorded():
    assert find_named_waits(HANDOFF, ["g-391-06"]) == (
        ["g-391-06", "g-391-07"], ["g-391-07"])


def test_a_goal_never_waits_on_itself():
    assert find_named_waits("waits on g-391-12 and g-391-06", [], self_id="g-391-12") == (
        ["g-391-06"], ["g-391-06"])


def test_repeated_mentions_collapse_in_order_of_first_mention():
    assert find_named_waits("waits on g-1-1, then waits on g-2-2 and g-1-1", [])[0] == [
        "g-1-1", "g-2-2"]


@pytest.mark.parametrize("blocked_by", [None, "g-391-06", {"g": 1}, 7])
def test_a_blocked_by_that_is_not_a_list_records_nothing(blocked_by):
    assert find_named_waits("waits on g-391-06", blocked_by)[1] == ["g-391-06"]


def test_blocked_by_value_is_the_union_as_a_json_list():
    assert blocked_by_value(["g-9-9"], ["g-1-1", "g-2-2"]) == '["g-9-9","g-1-1","g-2-2"]'
    assert blocked_by_value(None, ["g-1-1"]) == '["g-1-1"]'
    assert blocked_by_value(["g-1-1"], ["g-1-1", "g-2-2"]) == '["g-1-1","g-2-2"]'


def test_an_existing_entry_is_kept_whatever_its_type():
    merged = json.loads(blocked_by_value([{"id": "g-9-9"}, "g-8-8"], ["g-1-1"]))
    assert merged == [{"id": "g-9-9"}, "g-8-8", "g-1-1"]


def test_the_command_passes_a_json_list_not_a_bare_string():
    assert encode_command("g-391-12", "world", ["g-9-9"], ["g-391-06"]) == (
        "bash core/scripts/aspirations-update-goal.sh --source world g-391-12 "
        "blocked_by '[\"g-9-9\",\"g-391-06\"]'")


def test_the_advisory_is_one_line_naming_the_waits_and_ending_in_the_command():
    line = advisory_line("g-391-12", "world", [], ["g-391-06", "g-391-07"])
    assert line.startswith("ADVISORY [g-353-13660]: this progress_note names wait(s) "
                           "g-391-06 g-391-07 that g-391-12.blocked_by does not record.")
    assert line.endswith(encode_command("g-391-12", "world", [], ["g-391-06", "g-391-07"]))
    assert "\n" not in line
