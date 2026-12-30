"""test_owner_approval.py -- .

The owner_approval marker (core/scripts/_owner_approval.py): a goal field that lets the
strategic-focus floor treat ONE goal the owner approved by name as focus work, in place of an
edit to the owner's own directive text.

The module has two halves, and each is pinned at its seam:
  READ   shape_problem, lapse_problem, resolve_problem and verdict decide whether the floor may
         honor a marker. A marker that does not hold is ignored, never an exclusion.
  WRITE  write_refusal decides who may set one: an interactive session, or any session whose cite
         is the owner's own typed message in THAT session's owner-prompt log. A board record is
         the audit trail and never the proof (the P7 review of 2026-12-01 removed a board
         message as proof of an owner's ask: the board takes a post's author from its caller).
The selector's use of the verdict is test_goal_selector_owner_approval_floor.py; the update-goal
twins and the add and rewrite paths are in test_owner_ask_provenance.py.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _owner_approval as oa  # noqa: E402
from _typed_prompt import typed  # noqa: E402

NOW = datetime(2026, 12, 10, 20, 0, 0)
REF = "msg-20261210-182123-agent-693"
QUOTE = "yes, go ahead and run the update"
OWNER_MESSAGE = "yes, go ahead and run the update now please"
RECORD = {"id": REF, "channel": "decisions",
          "text": 'The owner said: "Yes,  go ahead and run the UPDATE" (chat)'}


def _ts(moment):
    return moment.strftime(oa.TS_FORMAT)


def _marker(**over):
    m = {"ref": REF, "quote": QUOTE, "approved_at": _ts(NOW - timedelta(hours=2))}
    m.update(over)
    return m


# -- shape ---------------------------------------------------------------------------------

def test_a_whole_marker_has_no_shape_problem_with_or_without_a_cite():
    assert oa.shape_problem(_marker()) is None
    assert oa.shape_problem(_marker(cite="prompt:p-0123456789ab")) is None


@pytest.mark.parametrize("value", [None, "", [], "msg-1", 7, {}], ids=repr)
def test_a_value_that_is_not_a_filled_object_has_a_shape_problem(value):
    assert oa.shape_problem(value)


@pytest.mark.parametrize("change, word", [
    ({"ref": "board-1"}, "ref"),
    ({"ref": "msg-"}, "ref"),
    ({"ref": 5}, "ref"),
    ({"quote": "yes"}, "quote"),
    ({"quote": "   yes   do   "}, "quote"),
    ({"quote": "x" * (oa.MAX_QUOTE_CHARS + 1)}, "quote"),
    ({"quote": None}, "quote"),
    ({"approved_at": "2026-12-10"}, "approved_at"),
    ({"approved_at": "2026-12-10T15:09:00Z"}, "approved_at"),
    ({"cite": "board:msg-1"}, "cite"),
    ({"cite": "prompt:p-xyz"}, "cite"),
    ({"extra": 1}, "extra"),
], ids=lambda v: str(v)[:30])
def test_the_shape_problem_names_the_part_that_is_wrong(change, word):
    why = oa.shape_problem(_marker(**change))
    assert why and word in why, why


def test_a_quote_is_measured_after_whitespace_collapses():
    padded = "yes,     go\n ahead   and run  the update"
    assert oa.shape_problem(_marker(quote=padded)) is None
    assert oa.shape_problem(_marker(quote="a" + " " * 40 + "b")) is not None   # 3 characters


# -- lapse ---------------------------------------------------------------------------------

def test_a_marker_holds_for_the_ttl_and_lapses_after_it():
    assert oa.DEFAULT_TTL_DAYS == 14
    inside = _marker(approved_at=_ts(NOW - timedelta(days=13, hours=23)))
    past = _marker(approved_at=_ts(NOW - timedelta(days=15)))
    assert oa.lapse_problem(inside, NOW) is None
    assert "lapsed" in oa.lapse_problem(past, NOW)
    assert oa.lapse_problem(past, NOW, ttl_days=30) is None
    assert "lapsed" in oa.lapse_problem(inside, NOW, ttl_days=1)


def test_a_marker_dated_ahead_of_the_clock_holds_only_inside_the_skew():
    assert oa.lapse_problem(_marker(approved_at=_ts(NOW + timedelta(minutes=30))), NOW) is None
    assert "future" in oa.lapse_problem(_marker(approved_at=_ts(NOW + timedelta(hours=2))), NOW)


# -- the record ----------------------------------------------------------------------------

def test_the_record_holds_the_words_whatever_their_case_and_spacing():
    assert oa.resolve_problem(_marker(), RECORD) is None


def test_a_record_that_is_missing_elsewhere_or_silent_does_not_hold_the_words():
    assert "not on this box" in oa.resolve_problem(_marker(), None)
    assert "channel" in oa.resolve_problem(_marker(), dict(RECORD, channel="coordination"))
    assert "channel" in oa.resolve_problem(_marker(), {"id": REF, "text": QUOTE})
    assert "does not contain" in oa.resolve_problem(_marker(), dict(RECORD, text="nothing relevant"))
    assert "does not contain" in oa.resolve_problem(_marker(), dict(RECORD, text=None))


def test_verdict_reads_the_record_only_for_a_marker_that_is_well_shaped_and_unlapsed():
    asked = []

    def find(ref):
        asked.append(ref)
        return RECORD

    assert oa.verdict(_marker(ref="not-a-ref"), find, NOW)[0] is False
    assert oa.verdict(_marker(approved_at=_ts(NOW - timedelta(days=30))), find, NOW)[0] is False
    assert asked == []
    assert oa.verdict(_marker(), find, NOW) == (True, "")
    assert asked == [REF]


def test_verdict_says_why_a_marker_does_not_hold():
    ok, why = oa.verdict(_marker(), lambda ref: None, NOW)
    assert ok is False and REF in why


# -- who may write it ----------------------------------------------------------------------

def _session(tmp_path, text=OWNER_MESSAGE, when=NOW, **how):
    d = tmp_path / "sessions" / "s1"
    d.mkdir(parents=True)
    pid = typed(d, text, now=when, **how)
    assert pid, "the fixture message must qualify as an owner prompt"
    return d, pid


def test_a_clear_is_open_to_every_session():
    for value in (None, "", {}):
        assert oa.write_refusal(value, False) is None


def test_an_interactive_session_may_write_a_well_shaped_marker_and_only_that():
    assert oa.write_refusal(_marker(), True) is None
    assert oa.write_refusal(_marker(ref="board-1"), True)
    assert oa.write_refusal("approved", True)


def test_a_loop_may_not_approve_a_goal_on_its_own():
    why = oa.write_refusal(_marker(), False)
    assert why and "interactive" in why and "prompt" in why


def test_a_prompt_cite_proves_the_owners_own_message_in_the_writing_session(tmp_path):
    d, pid = _session(tmp_path)
    assert oa.write_refusal(_marker(cite=f"prompt:{pid}"), False, session_dir=d, now=NOW) is None
    # the quote is compared with whitespace collapsed and case folded, as the record check does
    assert oa.write_refusal(_marker(cite=f"prompt:{pid}", quote="YES,   go ahead and run the update"),
                            False, session_dir=d, now=NOW) is None


def test_a_prompt_cite_that_does_not_prove_the_words_is_refused(tmp_path):
    d, pid = _session(tmp_path)
    cite = f"prompt:{pid}"
    assert "no session" in oa.write_refusal(_marker(cite=cite), False, session_dir=None, now=NOW)
    assert "no owner prompt" in oa.write_refusal(
        _marker(cite="prompt:p-000000000000"), False, session_dir=d, now=NOW)
    assert "does not contain" in oa.write_refusal(
        _marker(cite=cite, quote="a thing the owner never typed here"), False, session_dir=d, now=NOW)
    # a prompt of ANOTHER session is not found: the lookup is the writing session's log only
    other = tmp_path / "sessions" / "s2"
    other.mkdir()
    assert "no owner prompt" in oa.write_refusal(_marker(cite=cite), False, session_dir=other, now=NOW)


def test_a_text_the_session_scheduled_for_itself_approves_nothing(tmp_path):
    d, pid = _session(tmp_path, origin=None)
    typed(d, "whatever else a person typed into this session", now=NOW)
    assert "no person" in oa.write_refusal(_marker(cite=f"prompt:{pid}"), False, session_dir=d, now=NOW)


def test_a_prompt_cite_for_a_message_older_than_a_day_is_refused(tmp_path):
    d, pid = _session(tmp_path, when=NOW - timedelta(hours=25))
    assert "older than 24 h" in oa.write_refusal(
        _marker(cite=f"prompt:{pid}"), False, session_dir=d, now=NOW)
    d2, pid2 = _session(tmp_path.parent / (tmp_path.name + "-b"), when=NOW - timedelta(hours=23))
    assert oa.write_refusal(_marker(cite=f"prompt:{pid2}"), False, session_dir=d2, now=NOW) is None
