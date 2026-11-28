"""_merge_goal unions goal.deferred_outcomes across two copies ()."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import coordination_merge as cm  # noqa: E402


def _entry(index, **kw):
    return {"from_goal": "g-1-01", "outcome_index": index, "text": f"outcome {index}", **kw}


def _goal(entries, modified):
    return {"id": "g-9-01", "status": "pending", "last_modified": modified,
            "deferred_outcomes": entries}


def _both_orders(a, b):
    first, second = cm._merge_goal(a, b), cm._merge_goal(b, a)
    # bytes, not values: _dump_jsonl keeps key order, so a value-equal pair can still
    # be two different outputs (guard-907, guard-3055)
    assert json.dumps(first) == json.dumps(second)
    return first["deferred_outcomes"]


def test_two_appends_to_one_base_list_both_survive():
    a = _goal([_entry(1), _entry(2)], "2026-01-01T10:00:00")
    b = _goal([_entry(1), _entry(3)], "2026-01-01T11:00:00")
    assert [e["outcome_index"] for e in _both_orders(a, b)] == [1, 2, 3]
    # entries with no index are told apart by their text
    loose = [{"from_goal": "g-1-01", "text": t} for t in ("left", "right")]
    got = _both_orders(_goal(loose[:1], "2026-01-01T10:00:00"),
                       _goal(loose[1:], "2026-01-01T11:00:00"))
    assert sorted(e["text"] for e in got) == ["left", "right"]


def test_one_sided_and_superset_lists_are_kept():
    held = _goal([_entry(1)], "2026-01-01T10:00:00")
    bare = {"id": "g-9-01", "status": "pending", "last_modified": "2026-01-01T11:00:00"}
    assert _both_orders(held, bare) == [_entry(1)]
    longer = _goal([_entry(1), _entry(2)], "2026-01-01T09:00:00")
    assert _both_orders(held, longer) == [_entry(1), _entry(2)]


def test_the_answered_copy_of_one_entry_wins_even_on_the_older_side():
    answered = _entry(1, disposition="met", evidence="42", addressed_at="2026-01-01T09:30:00")
    a = _goal([answered], "2026-01-01T09:00:00")
    b = _goal([_entry(1)], "2026-01-01T11:00:00")
    assert _both_orders(a, b) == [answered]


def _flipped(entry):
    return {k: entry[k] for k in reversed(list(entry))}


def test_value_equal_copies_in_another_key_order_do_not_pick_a_side():
    entry = _entry(1)
    answered = _entry(2, disposition="met", addressed_at="2026-01-01T09:30:00")
    # equal lists, one of them written in the other key order
    got = _both_orders(_goal([entry], "2026-01-01T10:00:00"),
                       _goal([_flipped(entry)], "2026-01-01T11:00:00"))
    assert got == [entry]
    # unequal lists that share an entry written in two key orders
    got = _both_orders(_goal([entry, _entry(3)], "2026-01-01T10:00:00"),
                       _goal([_flipped(entry), _entry(4)], "2026-01-01T11:00:00"))
    assert [e["outcome_index"] for e in got] == [1, 3, 4]
    # the same answered copy in two key orders
    got = _both_orders(_goal([answered], "2026-01-01T10:00:00"),
                       _goal([_flipped(answered)], "2026-01-01T11:00:00"))
    assert got == [answered]
