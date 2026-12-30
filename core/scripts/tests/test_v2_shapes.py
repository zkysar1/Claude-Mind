"""The shapes of v2 say what is wrong, and the sample moment that the other tests start from fits them."""
import copy
import json
from pathlib import Path

import _v2_shapes as s  # noqa: E402 — conftest puts core/scripts on sys.path

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "v2-moment.json").read_text(encoding="utf-8"))


def test_the_sample_moment_fits():
    assert s.problems(SAMPLE, s.MOMENT) == []


def test_each_kind_of_fault_is_named():
    for change, said in (
        (lambda m: m.pop("me"), "me: missing"),
        (lambda m: m.update(extra=1), "extra: unknown"),
        (lambda m: m.update(now="soon"), "now: 'soon' is none of float"),
        (lambda m: m["words"][0].update(to_me="yes"), "words[0].to_me: 'yes' is none of bool, None"),
        (lambda m: m["goals"][0].update(until="never"), "goals[0].until: 'never' is none of 'there', 'said', 'they answer', 'state', 'told'"),
        (lambda m: m["people"][0].update(player=1), "people[0].player: 1 is none of bool"),
        (lambda m: m.update(events={}), "events: not a list"),
    ):
        m = copy.deepcopy(SAMPLE)
        change(m)
        assert s.problems(m, s.MOMENT) == [said]


def test_acts():
    ok = [{"do": "say", "to": "Sable", "how": "say", "when": "now", "text": "Hello.", "asks": False, "answers": None},
          {"do": "end", "goal": "g-1", "how": "done", "word": "w3"}]
    assert s.act_problems(ok) == []
    assert s.act_problems([{"do": "fly"}]) == ["acts[0]: no such act 'fly'"]
    assert s.act_problems([{**ok[1], "how": "won"}]) == ["acts[0].how: 'won' is none of 'done', 'given up'"]
