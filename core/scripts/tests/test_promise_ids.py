"""Pins gates.promise_ids (): a closure's promise of a follow-up goal or a board ask, and the id beside it.

What must not change:

- BOTH KINDS ARE FOUND. "not filed yet" and its siblings promise a goal and are backed by a goal id or a board post
  id; "the ask is on the board" claims a post and is backed only by a board post id.
- THE ID MUST BE THE PHRASE'S OWN: in the same sentence, within WINDOW characters, and never borrowed from the list
  item, the sentence or the line before it. A hard-wrapped sentence is still one sentence.
- A QUOTED PHRASE IS A MENTION, and a phrase marked "relayed" is a worker's relay: neither is a promise to check, and
  a relay's ids are not looked up.
- evaluate() reports what each lookup found and decides nothing: the board is read at most once and only when a
  board post id is cited, each goal id is looked up once, and a lookup that did not run is None, never False.

Each finding is paired with a control that differs only in the property the test is about (guard-1082).
"""
from __future__ import annotations

import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates import promise_ids as pi  # noqa: E402

GOAL = "g-123-45"
POST = "msg-20260101-000000-agent-1"
OTHER_POST = "msg-20260101-000000-agent-2"


def kinds(text):
    """(line, kind, ids, relayed) for each promise in text."""
    return [(p["line"], p["kind"], p["ids"], p["relayed"]) for p in pi.find_promises(text)]


def test_both_kinds_are_found_and_a_list_item_does_not_borrow_the_id_of_the_item_above():
    text = f"- exporter work: {GOAL}\n- the importer is not filed yet, the ask is on the board\n"
    assert kinds(text) == [(2, "ask", [], False), (2, "filing", [], False)]
    prose = f"exporter work: {GOAL}\nthe importer is not filed yet, the ask is on the board\n"  # the control: no marks
    assert kinds(prose) == [(2, "ask", [], False), (2, "filing", [GOAL], False)]


def test_a_goal_id_does_not_back_an_ask_and_a_board_post_id_backs_both_kinds():
    assert kinds(f"The ask is on the board, for {GOAL}.") == [(1, "ask", [], False)]
    assert kinds(f"The ask is on the board ({POST}).") == [(1, "ask", [POST], False)]
    assert kinds(f"The exporter goal is not filed yet ({GOAL}).") == [(1, "filing", [GOAL], False)]
    assert kinds(f"The exporter goal is not filed yet ({POST}).") == [(1, "filing", [POST], False)]


def test_a_quoted_phrase_is_a_mention_and_not_a_promise():
    assert kinds('The page no longer says "not filed yet; the ask is on the board" anywhere.') == []
    assert kinds("The old line `not filed yet` is gone.") == []
    assert kinds("The page says the goal is not filed yet.") == [(1, "filing", [], False)]  # the control: unquoted


def test_a_relayed_phrase_is_marked_and_its_ids_are_not_looked_up():
    looked = []
    text = f"Relayed to the reducer: the exporter goal is not filed yet ({GOAL})."
    assert kinds(text) == [(1, "filing", [GOAL], True)]
    out = pi.evaluate([("n", text)], resolve_goal=lambda g: looked.append(g) or "live", board_ids=lambda: set())
    assert (out[0]["found"], looked) == ({}, [])
    plain = text.replace("Relayed to the reducer: the", "The")  # the control: no relay word
    out = pi.evaluate([("n", plain)], resolve_goal=lambda g: looked.append(g) or "live", board_ids=lambda: set())
    assert (out[0]["relayed"], out[0]["found"], looked) == (False, {GOAL: True}, [GOAL])


def test_a_hard_wrapped_sentence_is_one_block_and_a_line_that_ends_a_clause_is_not():
    wrapped = f"The exporter fix is not filed yet; the post that asks\nfor it is {POST}.\n"
    assert kinds(wrapped) == [(1, "filing", [POST], False)]
    ended = f"The exporter fix is not filed yet; nothing asks for it;\n{POST} is about the importer.\n"
    assert kinds(ended) == [(1, "filing", [], False)]


def test_an_id_in_the_sentence_before_on_the_same_line_does_not_back_the_phrase():
    row = f"OUTCOME 1: MET - the hash matches {POST}. The importer is not filed yet; ask on the board."
    assert kinds(row) == [(1, "ask", [], False), (1, "filing", [], False)]
    same = f"OUTCOME 1: MET - the hash matches. The importer is not filed yet; ask on the board ({POST})."
    assert kinds(same) == [(1, "ask", [POST], False), (1, "filing", [POST], False)]


def test_an_id_past_the_window_does_not_back_the_phrase():
    far = "word " * 40  # 200 characters and no sentence break
    assert kinds(f"The exporter goal is not filed yet, {far}{GOAL}") == [(1, "filing", [], False)]
    near = "word " * 20  # the control: 100 characters
    assert kinds(f"The exporter goal is not filed yet, {near}{GOAL}") == [(1, "filing", [GOAL], False)]


def test_evaluate_reports_what_each_lookup_found_and_reads_the_board_once():
    calls = {"board": 0, "goals": []}

    def board():
        calls["board"] += 1
        return {POST}

    def goal(gid):
        calls["goals"].append(gid)
        return {GOAL: "live", "g-456-7": "evicted"}.get(gid, "unknown")

    sources = [("a", f"The exporter goal is not filed yet ({GOAL}). The ask is on the board ({POST})."),
               ("b", f"The importer goal is not filed yet (g-456-7, g-789-1). The ask is on the board ({OTHER_POST})."),
               ("c", f"The parser goal is not filed yet ({GOAL}).")]
    out = pi.evaluate(sources, resolve_goal=goal, board_ids=board)
    assert [(p["source"], p["kind"], p["found"]) for p in out] == [
        ("a", "ask", {POST: True}), ("a", "filing", {GOAL: True}),
        ("b", "ask", {OTHER_POST: False}), ("b", "filing", {"g-456-7": True, "g-789-1": False}),
        ("c", "filing", {GOAL: True})]
    assert calls == {"board": 1, "goals": [GOAL, "g-456-7", "g-789-1"]}  # each goal once, the board once


def test_a_lookup_that_did_not_run_is_none_and_no_id_means_no_lookup():
    text = f"The exporter goal is not filed yet ({GOAL}). The ask is on the board ({POST})."
    out = pi.evaluate([("a", text)], resolve_goal=lambda g: None, board_ids=lambda: None)
    assert [p["found"] for p in out] == [{POST: None}, {GOAL: None}]
    out = pi.evaluate([("a", text)], resolve_goal=lambda g: "live", board_ids=lambda: set())  # an empty board read
    assert [p["found"] for p in out] == [{POST: None}, {GOAL: True}]

    def boom(*_):
        raise AssertionError("looked up with no id cited")

    out = pi.evaluate([("a", "The exporter goal is not filed yet; the ask is on the board.")],
                      resolve_goal=boom, board_ids=boom)
    assert [(p["kind"], p["ids"], p["found"]) for p in out] == [("ask", [], {}), ("filing", [], {})]
