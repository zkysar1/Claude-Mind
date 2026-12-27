"""Two changes to one strategy field, then bad results: the field ends where it stood before both.

DEFECT. Every change is watched on its own, and a rollback writes that change's OLD value. The
applier undid the changes in the order they were made, so the older one was undone first and the
younger one then wrote its own old value back: the value that had just been rolled back. When the
younger change had seen fewer goals, its monitor outlived the rollback and did the same some
goals later. Either way the field ended on a rejected value that nothing watched any more. A lost
experiment variant came back like that, and the old text of a removed heuristic was written into
the heuristic that had been added at its place.

Every test runs the real setter, the real check and the real applier (`_inprocess_meta`) and
reads the strategy file they leave behind.
"""

from __future__ import annotations

import ast
import json

import pytest

from _inprocess_meta import REPO_ROOT, InProcessMeta

SEL = "goal-selection-strategy.yaml"
GEN = "aspiration-generation-strategy.yaml"
WINDOW = 5  # core/config/meta.yaml: regression_window


def _heuristic(n, text):
    return {"id": f"gh-{n:03d}", "description": text, "times_applied": 0}


@pytest.fixture
def h(tmp_path):
    h = InProcessMeta(tmp_path)
    h.seed(SEL, {"version": 5, "weights": {"priority": 0.6, "priority_bias": 0.2}})
    h.seed(GEN, {"version": 3, "generation_heuristics": [
        _heuristic(1, "first"), _heuristic(2, "second")]})
    h.seed_velocity(0.5)
    return h


def _set(h, field, value, file=SEL, **extra):
    status, body = h.set_field(
        file, field, value if isinstance(value, str) else json.dumps(value), reason="tune", **extra)
    assert status == 200, body


def _weight(h, name="priority"):
    return h.load(SEL)["weights"][name]


def _heuristics(h):
    return [(e["id"], e["description"]) for e in h.load(GEN)["generation_heuristics"]]


def _watched(h):
    return [m["field"] for m in h.backpressure()["active_monitors"]]


def _bad_goals(h, monkeypatch, n):
    return h.sweep(monkeypatch, n=n, learning_value=0.0)[0]


# ── one field, changed more than once ────────────────────────────────────────

@pytest.mark.parametrize("between", range(WINDOW))
def test_a_field_changed_twice_ends_on_the_value_before_both(h, monkeypatch, between):
    _set(h, "weights.priority", "0.9")
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, "weights.priority", "1.4")

    last = _bad_goals(h, monkeypatch, WINDOW - between)

    assert _weight(h) == 0.6 and _watched(h) == []
    assert last["rollbacks_applied"] == ["weights.priority"] * 2
    # and it stays there: no monitor is left that could write a rejected value back
    _bad_goals(h, monkeypatch, 2 * WINDOW)
    assert _weight(h) == 0.6


def test_a_field_changed_three_times_ends_on_the_value_before_all(h, monkeypatch):
    for value in ("0.9", "1.4", "2.0"):
        _set(h, "weights.priority", value)
        _bad_goals(h, monkeypatch, 1)
    _bad_goals(h, monkeypatch, WINDOW - 3)
    assert _weight(h) == 0.6 and _watched(h) == []


@pytest.mark.parametrize("goals_on_the_variant", [0, 2, 4])
def test_a_variant_that_was_put_back_does_not_return(h, monkeypatch, goals_on_the_variant):
    """aspirations-evolve Step 0.7 restores the baseline of a lost A/B with a plain meta-set."""
    _set(h, "weights.priority", "0.9")
    if goals_on_the_variant:
        _bad_goals(h, monkeypatch, goals_on_the_variant)
    _set(h, "weights.priority", "0.6")
    _bad_goals(h, monkeypatch, 2 * WINDOW)
    assert _weight(h) == 0.6 and _watched(h) == []


def test_a_younger_change_that_regresses_alone_goes_back_alone(h, monkeypatch):
    """The older one was accepted long ago, so its value is the one to go back to."""
    _set(h, "weights.priority", "0.9")
    h.sweep(monkeypatch, n=15, learning_value=0.9)
    _set(h, "weights.priority", "1.4")
    _bad_goals(h, monkeypatch, WINDOW)
    assert _weight(h) == 0.9 and _watched(h) == []


# ── a change inside another one ──────────────────────────────────────────────

@pytest.mark.parametrize("between", [0, 2])
@pytest.mark.parametrize("field, value", [
    ("generation_heuristics[2].description", "third, reworded"),
    ("generation_heuristics.2.description", "third, reworded"),   # the same place, spelled otherwise
    ("generation_heuristics[2]", _heuristic(3, "third, as a whole")),
], ids=["reworded", "the other spelling", "set as a whole"])
def test_an_added_element_that_was_edited_goes_out_again(h, monkeypatch, between, field, value):
    before = _heuristics(h)
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, field, value, GEN)

    last = _bad_goals(h, monkeypatch, WINDOW - between)

    assert _heuristics(h) == before and _watched(h) == []
    assert last["rollbacks_failed"] == [] and last["rollbacks_skipped"] == []


def test_the_old_text_of_a_removed_element_is_not_written_into_the_next_one(h, monkeypatch):
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, "generation_heuristics[2].description", "third, reworded", GEN)
    _bad_goals(h, monkeypatch, WINDOW - 2)
    _set(h, "generation_heuristics[2]", _heuristic(4, "quite another rule"), GEN)
    _bad_goals(h, monkeypatch, 2)
    assert _heuristics(h)[2:] == [("gh-004", "quite another rule")]


@pytest.mark.parametrize("between", [0, 2])
def test_a_block_set_as_a_whole_takes_the_changes_inside_it_along(h, monkeypatch, between):
    _set(h, "weights", {"priority": 0.9, "priority_bias": 0.3})
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, "weights.priority_bias", "0.8")
    _bad_goals(h, monkeypatch, WINDOW - between)
    assert h.load(SEL)["weights"] == {"priority": 0.6, "priority_bias": 0.2} and _watched(h) == []


@pytest.mark.parametrize("between", [0, 2])
def test_a_list_set_as_a_whole_and_then_added_to_ends_as_it_was(h, monkeypatch, between):
    """The shorter list first, the element put back at its end: undone the other way round, or
    later, the restored list loses it, because it then ends with the very element to take out."""
    third = _heuristic(3, "third")
    _set(h, "generation_heuristics[2]", third, GEN, repair=True)
    before = _heuristics(h)
    _set(h, "generation_heuristics", h.load(GEN)["generation_heuristics"][:2], GEN)
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, "generation_heuristics[2]", third, GEN)
    last = _bad_goals(h, monkeypatch, WINDOW)
    assert _heuristics(h) == before and last["rollbacks_skipped"] == [] and _watched(h) == []


# ── a later change to a block around it ──────────────────────────────────────
# It stays, on its own time: nobody judged the rest of the block. Its old value holds the value just
# rejected, though, so that is replaced there by what stood before.

@pytest.mark.parametrize("between", [0, 2])
def test_a_block_set_after_a_change_inside_it_goes_back_without_the_rejected_value(h, monkeypatch, between):
    _set(h, "weights.priority", "0.9")
    if between:
        _bad_goals(h, monkeypatch, between)
        _set(h, "weights.priority", "1.1")  # goes along, so the block's old value holds it
    _set(h, "weights", {"priority": 1.4, "priority_bias": 0.3})
    _set(h, "weights.priority_bias", "0.8")

    if between:
        _bad_goals(h, monkeypatch, WINDOW - between)
        assert h.load(SEL)["weights"] == {"priority": 0.6, "priority_bias": 0.8}
        assert _watched(h) == ["weights", "weights.priority_bias"]
        assert h.backpressure()["active_monitors"][0]["old_value"] == {"priority": 0.6, "priority_bias": 0.2}
    _bad_goals(h, monkeypatch, between or WINDOW)

    assert h.load(SEL)["weights"] == {"priority": 0.6, "priority_bias": 0.2} and _watched(h) == []


@pytest.mark.parametrize("between", [0, 2])
def test_an_element_reworded_and_then_set_as_a_whole_ends_as_it_was(h, monkeypatch, between):
    before = _heuristics(h)
    _set(h, "generation_heuristics[0].description", "first, reworded", GEN)
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, "generation_heuristics[0]", _heuristic(1, "first, as a whole"), GEN)
    _bad_goals(h, monkeypatch, WINDOW)
    assert _heuristics(h) == before and _watched(h) == []


@pytest.mark.parametrize("added, value, block, new, old", [
    ("knobs.note", "a new text", "knobs", {"a": 5}, {"a": 1}),
    ("knobs.more", {"x": 1}, "knobs", {"a": 5}, {"a": 1}),
    ("knobs.a", {"x": 1}, "knobs", {"a": 5}, {"a": 1}),       # a block in the place of a number
    ("rules[1]", "a new rule", "rules", ["p"], ["r"]),
], ids=["text", "block", "number", "element"])
@pytest.mark.parametrize("between", [0, 2])
def test_a_block_goes_back_without_what_the_applier_could_not_undo(
        h, monkeypatch, between, added, value, block, new, old):
    h.seed(SEL, {"version": 5, "knobs": {"a": 1}, "rules": ["r"]})
    _set(h, added, value)
    if between:
        _bad_goals(h, monkeypatch, between)
    _set(h, block, new)
    _bad_goals(h, monkeypatch, WINDOW)
    assert h.load(SEL)[block] == old and _watched(h) == []


def test_a_block_that_goes_back_keeps_the_owners_value(h, monkeypatch):
    """weights.directive_boost is exempt (core/config/meta.yaml), so no rollback rejects its value."""
    _set(h, "weights.directive_boost", "3.0")
    _bad_goals(h, monkeypatch, 2)
    _set(h, "weights", {"priority": 1.4, "priority_bias": 0.3})
    _bad_goals(h, monkeypatch, WINDOW)
    assert h.load(SEL)["weights"] == {"priority": 0.6, "priority_bias": 0.2, "directive_boost": 3.0}


def test_a_block_goes_back_without_the_parts_of_a_rejected_block_that_was_changed_since(h, monkeypatch):
    """The first change's rollback writes into the block set after it, so that one stands only in part."""
    before = {"in": {"x": 1, "y": 1, "deep": {"u": 1}}, "a": 1}
    h.seed(SEL, {"version": 5, "knobs": before})
    _set(h, "knobs.in.x", "2")
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs.in", {"x": 3, "y": 3, "deep": {"u": 3, "v": 3}, "new": 3})
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert h.load(SEL)["knobs"]["in"]["x"] == 1  # the first change is undone inside the block
    _set(h, "knobs", {"in": {"x": 4, "y": 4}, "a": 4})
    _bad_goals(h, monkeypatch, WINDOW)
    assert h.load(SEL)["knobs"] == before and _watched(h) == []


def test_a_block_in_the_place_of_a_number_is_not_taken_apart(h, monkeypatch):
    """The applier leaves such a block standing, so half of it is no state to go back to."""
    h.seed(SEL, {"version": 5, "knobs": {"a": 1}})
    _set(h, "knobs.a", {"x": 2, "y": 2})
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs.a.x", "3", repair=True)
    _set(h, "knobs", {"a": {"x": 4, "y": 4}})
    _bad_goals(h, monkeypatch, WINDOW)
    assert h.load(SEL)["knobs"] == {"a": {"x": 3, "y": 2}} and _watched(h) == []


def test_a_value_set_anew_after_a_block_left_it_out_goes_along(h, monkeypatch):
    """Nothing stood there when it was set, so watched on it would put a zero in the old place."""
    h.seed(SEL, {"version": 1, "knobs": {"a": 1, "b": 1}})
    _set(h, "knobs.a", "2")
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs", {"b": 3})
    _set(h, "knobs.a", "5")
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert h.load(SEL)["knobs"] == {"a": 1, "b": 3} and _watched(h) == ["knobs"]
    _bad_goals(h, monkeypatch, 2)
    assert h.load(SEL)["knobs"] == {"a": 1, "b": 1} and _watched(h) == []


@pytest.mark.parametrize("before, field, without_it, block", [
    ({"a": 1}, "knobs.in.a", {"b": 1}, {"a": 3}),
    ({"a": 1}, "knobs.in.a", ["b"], {"a": 3}),
    ({"a": 1}, "knobs.in.a", 7, {"a": 3}),
    ([1, 1], "knobs.in[1]", [1], [3, 3]),
])
def test_a_block_that_held_no_such_field_any_more_is_left_as_it_is(
        h, monkeypatch, before, field, without_it, block):
    """A repair, which nothing watches, took the field out before the block was set."""
    h.seed(SEL, {"version": 5, "knobs": {"in": before}})
    _set(h, field, "2")
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs.in", without_it, repair=True)
    _set(h, "knobs", {"in": block})
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _watched(h) == ["knobs"]
    assert h.backpressure()["active_monitors"][0]["old_value"] == {"in": without_it}


def test_the_corrected_old_value_shares_nothing_with_the_record(h, monkeypatch):
    """Shared, YAML would write an anchor, and correcting the one again would change the other."""
    h.seed(SEL, {"version": 5, "knobs": {"in": {"x": 1}, "a": 1}})
    _set(h, "knobs.in", {"x": 2})
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs", {"in": {"x": 3}, "a": 2})
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert h.backpressure()["active_monitors"][0]["old_value"] == {"in": {"x": 1}, "a": 1}
    assert "&id" not in (h.meta / "backpressure.yaml").read_text(encoding="utf-8")
    _bad_goals(h, monkeypatch, 2)
    assert h.load(SEL)["knobs"] == {"in": {"x": 1}, "a": 1} and _watched(h) == []


# ── a first change that cannot be undone ─────────────────────────────────────
# The applier leaves some changes standing: there is nothing type-safe to write back for a new
# text, switch or block, or for a block in the place of a single value, and an added element
# goes out only from the end of its list. Nothing goes back along with such a change: the later
# one may be its correction. If that fails as well, it does not go back to the rejected value.

VALUES = {  # three values of each kind: the one before both changes, the first and the second change
    "absent": (None,),
    "number": (0.1, 0.2, 0.3),
    "text": ("before", "the first wording", "the second wording"),
    "switch": (False, True, False),
    "block": ({"a": 1}, {"a": 2}, {"a": 3}),
    "list": (["a"], ["b"], ["c"]),
}


@pytest.mark.parametrize("before, then", [
    (before, then) for before in VALUES for then in VALUES
    if then != "absent" and (before, then) not in (("block", "text"), ("list", "text"))  # refused by the setter
])
def test_a_later_change_goes_along_only_if_the_first_is_undone(h, monkeypatch, before, then):
    """Whether it is undone is the applier's own answer, so the check's rule cannot part from it."""
    h.seed(SEL, {"version": 5, "knobs": {} if before == "absent" else {"knob": VALUES[before][0]}})
    _set(h, "knobs.knob", VALUES[then][1])
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs.knob", VALUES[then][2])

    last = _bad_goals(h, monkeypatch, WINDOW - 2)

    knob = lambda: h.load(SEL)["knobs"]["knob"]
    assert last["rollbacks_failed"] == []
    if last["rollbacks_skipped"]:
        assert knob() == VALUES[then][2] and _watched(h) == ["knobs.knob"]
        assert last["rollbacks_applied"] == []
        _bad_goals(h, monkeypatch, 2)
        assert knob() == VALUES[then][2] and _watched(h) == []
    else:
        assert knob() == (0.0 if before == "absent" else VALUES[before][0]) and _watched(h) == []


def test_the_correction_of_a_block_in_the_place_of_a_number_goes_back_to_the_number(h, monkeypatch):
    h.seed(SEL, {"version": 5, "knobs": {"a": 1}})
    _set(h, "knobs.a", {"x": 9})
    _bad_goals(h, monkeypatch, 2)
    _set(h, "knobs.a", "2")
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert h.load(SEL)["knobs"] == {"a": 2} and _watched(h) == ["knobs.a"]
    _bad_goals(h, monkeypatch, 2)
    assert h.load(SEL)["knobs"] == {"a": 1} and _watched(h) == []


def test_the_correction_inside_a_new_block_stays(h, monkeypatch):
    _set(h, "extra", {"a": 1, "b": 2})
    _bad_goals(h, monkeypatch, 2)
    _set(h, "extra.a", "3")
    last = _bad_goals(h, monkeypatch, WINDOW - 2)
    assert h.load(SEL)["extra"] == {"a": 3, "b": 2} and _watched(h) == ["extra.a"]
    assert [s["field"] for s in last["rollbacks_skipped"]] == ["extra"]


@pytest.mark.parametrize("reworded_first", [True, False])
@pytest.mark.parametrize("n", [2, 9])  # at 9 the one behind has an index of two digits
def test_the_new_wording_of_an_element_with_another_one_behind_it_stays(h, monkeypatch, n, reworded_first):
    h.seed(GEN, {"version": 3, "generation_heuristics": [_heuristic(i, "there before") for i in range(n)]})
    element, behind = f"generation_heuristics[{n}]", f"generation_heuristics[{n + 1}]"
    _set(h, element, _heuristic(n, "added"), GEN)
    _bad_goals(h, monkeypatch, 2)
    later = [(f"{element}.description", "added, reworded"), (behind, _heuristic(n + 1, "one more"))]
    for field, value in later if reworded_first else later[::-1]:
        _set(h, field, value, GEN)

    last = _bad_goals(h, monkeypatch, WINDOW - 2)

    assert [text for _, text in _heuristics(h)[n:]] == ["added, reworded", "one more"]
    assert [s["field"] for s in last["rollbacks_skipped"]] == [element]
    assert sorted(_watched(h)) == sorted([f"{element}.description", behind])


@pytest.mark.parametrize("taken_out", [False, True])
def test_an_element_added_before_it_does_not_hold_it(h, monkeypatch, taken_out):
    """It stands before it in the list, or stood at its very place and was taken out by hand."""
    h.seed_velocity(0.1)  # a low baseline, so this one never regresses here
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    if taken_out:
        assert h.remove(GEN, "generation_heuristics[2]", _heuristic(3, "third"), reason="wrong rule")[0] == 200
    h.seed_velocity(0.5)
    before = _heuristics(h)
    place = f"generation_heuristics[{len(before)}]"
    _set(h, place, _heuristic(4, "fourth"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, f"{place}.description", "fourth, reworded", GEN)
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _heuristics(h) == before and _watched(h) == ["generation_heuristics[2]"]


def test_an_element_added_to_another_list_does_not_hold_it(h, monkeypatch):
    h.seed(SEL, {"version": 5, "rules": ["p", "q", "r"]})
    before = _heuristics(h)
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, "generation_heuristics[2].description", "third, reworded", GEN)
    _set(h, "rules[3]", "s")
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _heuristics(h) == before and _watched(h) == ["rules[3]"]


def test_an_element_added_before_its_place_since_does_not_hold_it(h, monkeypatch):
    """The list was shortened by hand. The old wording must not get into what comes to its place."""
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, "generation_heuristics[2].description", "third, reworded", GEN)
    for n, element in ((2, _heuristic(3, "third, reworded")), (1, _heuristic(2, "second"))):
        assert h.remove(GEN, f"generation_heuristics[{n}]", element, reason="wrong rule")[0] == 200
    _set(h, "generation_heuristics[1]", _heuristic(4, "fourth"), GEN)
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _watched(h) == ["generation_heuristics[1]"]
    _set(h, "generation_heuristics[2]", _heuristic(5, "fifth"), GEN)
    _bad_goals(h, monkeypatch, 1)
    assert _heuristics(h)[1:] == [("gh-004", "fourth"), ("gh-005", "fifth")]


@pytest.mark.parametrize("set_again", [False, True])
def test_the_wording_goes_along_when_the_one_behind_goes_out_too(h, monkeypatch, set_again):
    """The rewording measures against a low baseline of its own, so it never regresses alone; the
    added elements both do, the second one counted after the rewording. A new version of the
    second one goes along with it, so it doesn't hold the first one either."""
    before = _heuristics(h)
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    h.seed_velocity(0.1)
    _set(h, "generation_heuristics[2].description", "third, reworded", GEN)
    h.seed_velocity(0.5)
    _set(h, "generation_heuristics[3]", _heuristic(4, "fourth"), GEN)
    if set_again:
        h.seed_velocity(0.1)
        _set(h, "generation_heuristics[3]", _heuristic(4, "fourth, again"), GEN)
    last = _bad_goals(h, monkeypatch, WINDOW)
    assert _heuristics(h) == before and _watched(h) == []
    assert last["rollbacks_skipped"] == [] and last["rollbacks_failed"] == []


# ── what does not go along ───────────────────────────────────────────────────

def test_its_neighbours_keep_their_own_time(h, monkeypatch):
    """A longer name, an index that begins with the same digit, the same field of another file."""
    h.seed("evolution-strategy.yaml", {"version": 1, "weights": {"priority": 1.0}})
    h.seed(GEN, {"version": 3, "generation_heuristics": [_heuristic(n, "text") for n in range(12)]})
    _set(h, "weights.priority", "0.9")
    _set(h, "generation_heuristics[1]", _heuristic(1, "changed"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, "weights.priority_bias", "0.8")
    _set(h, "generation_heuristics[10].description", "changed too", GEN)
    _set(h, "weights.priority", "1.5", "evolution-strategy.yaml")

    last = _bad_goals(h, monkeypatch, WINDOW - 2)

    assert last["rollbacks_applied"] == ["generation_heuristics[1]", "weights.priority"]
    assert _watched(h) == ["weights.priority_bias", "generation_heuristics[10].description",
                           "weights.priority"]
    assert _weight(h, "priority_bias") == 0.8 and _heuristics(h)[10][1] == "changed too"
    assert h.load("evolution-strategy.yaml")["weights"]["priority"] == 1.5


def test_a_new_element_at_the_place_of_one_taken_out_by_hand_keeps_its_own_time(h, monkeypatch):
    """It was not made on top of the other one, and neither was a change inside it."""
    third, fourth = _heuristic(3, "third"), _heuristic(4, "fourth")
    _set(h, "generation_heuristics[2]", third, GEN)
    _bad_goals(h, monkeypatch, 2)
    assert h.remove(GEN, "generation_heuristics[2]", third, reason="wrong text")[0] == 200
    _set(h, "generation_heuristics[2]", fourth, GEN)
    _set(h, "generation_heuristics[2].description", "fourth, reworded", GEN)
    _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _heuristics(h)[2:] == [("gh-004", "fourth, reworded")]
    assert _watched(h) == ["generation_heuristics[2]", "generation_heuristics[2].description"]


def test_the_wording_of_one_taken_out_by_hand_is_not_written_into_the_new_one(h, monkeypatch):
    """The applier finds another element at the place, so it leaves that one standing."""
    _set(h, "generation_heuristics[2]", _heuristic(3, "third"), GEN)
    _bad_goals(h, monkeypatch, 2)
    _set(h, "generation_heuristics[2].description", "third, reworded", GEN)
    assert h.remove(GEN, "generation_heuristics[2]", _heuristic(3, "third, reworded"),
                    reason="wrong rule")[0] == 200
    _set(h, "generation_heuristics[2]", _heuristic(4, "fourth"), GEN)
    last = _bad_goals(h, monkeypatch, WINDOW - 2)
    assert _heuristics(h)[2:] == [("gh-004", "fourth")]
    assert [s["field"] for s in last["rollbacks_skipped"]] == ["generation_heuristics[2]"]
    assert _watched(h) == ["generation_heuristics[2].description", "generation_heuristics[2]"]


# ── the record it leaves ─────────────────────────────────────────────────────

def test_a_change_that_only_went_along_is_no_evidence_against_its_value(h, monkeypatch):
    _set(h, "weights.priority", "0.9")
    _bad_goals(h, monkeypatch, 2)
    _set(h, "weights.priority", "1.4")
    last = _bad_goals(h, monkeypatch, WINDOW - 2)
    first, second = h.backpressure()["rollback_history"]
    assert "undone_with" not in first and first["failed_value"] == 0.9
    assert second["undone_with"] == first["meta_change_id"] and second["goals_measured"] == WINDOW - 2
    assert first["meta_change_id"] in second["reason"] and "consecutive goals" not in second["reason"]
    assert last["dead_ends"] == []

    _set(h, "weights.priority", "0.8")  # a second value that had its five goals makes the dead end
    assert _bad_goals(h, monkeypatch, WINDOW)["dead_ends"] == ["weights.priority"]
    assert len([c for c in h.calls if c[:2] == ["meta-dead-ends.sh", "add"]]) == 1

    _set(h, "weights", {"priority": 0.7, "priority_bias": 0.4})
    _set(h, "weights.priority", "1.1")  # going along is no third one either
    _bad_goals(h, monkeypatch, 1)
    state = h.backpressure()
    state["active_monitors"][1]["consecutive_below_baseline"] = 0
    h.seed("backpressure.yaml", state)
    last = _bad_goals(h, monkeypatch, WINDOW - 1)
    assert last["rollbacks_applied"] == ["weights.priority", "weights"] and last["dead_ends"] == []


def test_a_later_change_with_its_own_bad_goals_is_evidence_like_the_first(h, monkeypatch):
    _set(h, "weights.priority", "0.9")
    _set(h, "weights.priority", "1.4")
    last = _bad_goals(h, monkeypatch, WINDOW)
    first, second = h.backpressure()["rollback_history"]
    assert "undone_with" not in second and second["reason"] == first["reason"]
    assert last["dead_ends"] == ["weights.priority"]


@pytest.mark.parametrize("name", ["_place", "_made_on_top_of", "_forget", "_can_be_undone"])
def test_the_two_copies_of_the_rule_are_the_same(name):
    """The service and the command line may not import each other (core/BOUNDARY.md)."""
    def body(path):
        tree = ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"))
        rule = next(n for n in tree.body if getattr(n, "name", "") == name)
        return [ast.dump(n) for n in rule.body[1:]]  # without the docstring, which names the other
    assert body("mind_api/src/meta/meta_backpressure.py") == body("core/scripts/meta-backpressure.py")


def test_a_monitor_without_a_field_does_not_stop_the_check(h, monkeypatch):
    """backpressure.yaml is merged between machines, so a row with a null in it is reachable."""
    _set(h, "weights.priority", "0.9")
    _set(h, "weights.priority_bias", "0.8")
    state = h.backpressure()
    state["active_monitors"].insert(1, {
        **state["active_monitors"][0], "meta_change_id": "mc-900", "field": None,
        "strategy_file": None, "old_value": None, "consecutive_below_baseline": -9})
    h.seed("backpressure.yaml", state)
    _bad_goals(h, monkeypatch, WINDOW)
    assert (_weight(h), _weight(h, "priority_bias")) == (0.6, 0.2)
