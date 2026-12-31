"""Behavior tests for the deferred-outcomes completion gate ().

Hermetic: every input is passed in; no subprocess, no store. Each refusal is
paired with a control on the same fixture that must pass (guard-1082: a bare
"refused" is also what a gate that always refuses would produce).

The behavior of the two WRITE PATHS that call this gate is pinned where they
live: core/scripts/tests/test_deferred_outcomes_close_paths.py (the CLI mirror)
and mind_api/tests/test_update_goal_deferred_outcomes.py (the daemon, the live
path). The wiring pins at the bottom of this file only keep the two call sites
from drifting apart (guard-742, guard-2323); they prove no behavior.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from gates.deferred_outcomes import (  # via conftest sys.path
    ALLOWED_KEYS,
    ANSWER_KEYS,
    APPEND_KEY,
    DISPOSITIONS,
    EXCERPT,
    FIELD,
    REQUIRED_KEYS,
    append_problems,
    entry_problems,
    evaluate,
    liveness_problems,
    refusal_text,
    remedy_lines,
    resolve_append,
    validate_value,
)

REPO = Path(__file__).resolve().parents[3]


def _entry(**over):
    e = {"from_goal": "g-377-07", "outcome_index": 2,
         "text": "the live run reads the withhold line",
         "deferred_at": "2026-09-26T15:17:31", "deferred_by": "alpha"}
    e.update(over)
    return e


def _goal(*entries, **over):
    g = {"id": "g-377-16", "status": "in-progress", FIELD: list(entries)}
    g.update(over)
    return g


ADDRESSED = {
    "met": {"disposition": "met", "evidence": "87/537 = 16.2 %. Source: msg-20260930-040549"},
    "not-met": {"disposition": "not-met", "evidence": "no Mind aspiration ran; owner g-377-77"},
    "re-deferred": {"disposition": "re-deferred", "re_deferred_to": "g-377-77"},
}


# ---------------------------------------------------------------------------
# One entry
# ---------------------------------------------------------------------------

class TestEntryShape:
    def test_a_complete_entry_has_no_problems(self):
        assert entry_problems(_entry()) == []

    @pytest.mark.parametrize("key", REQUIRED_KEYS)
    def test_each_required_key_is_required(self, key):
        e = _entry()
        del e[key]
        problems = entry_problems(e)
        assert any(key in p for p in problems), problems
        assert entry_problems(_entry()) == []  # control: the same entry whole

    @pytest.mark.parametrize("blank", ["", "   ", None, 7])
    def test_a_blank_required_value_is_refused(self, blank):
        assert any("text" in p for p in entry_problems(_entry(text=blank)))

    def test_an_unknown_key_is_refused_and_the_allowed_ones_are_listed(self):
        problems = entry_problems(_entry(dispostion="met"))  # the typo this exists to catch
        assert len(problems) == 1 and "dispostion" in problems[0]
        assert all(k in problems[0] for k in ALLOWED_KEYS)

    @pytest.mark.parametrize("bad", ["377-07", "goal-1", "g-377-07 and more", "", "G-377-07"])
    def test_from_goal_must_be_a_goal_id(self, bad):
        assert entry_problems(_entry(from_goal=bad)), bad

    @pytest.mark.parametrize("good", ["g-377-07", "g-115-13725", "g-1-1"])
    def test_a_goal_id_is_accepted(self, good):
        assert entry_problems(_entry(from_goal=good)) == []

    @pytest.mark.parametrize("bad", [0, -1, "2", 2.0, True, [1]])
    def test_outcome_index_is_a_one_based_integer(self, bad):
        assert any("outcome_index" in p for p in entry_problems(_entry(outcome_index=bad))), bad

    @pytest.mark.parametrize("good", [None, 1, 7])
    def test_outcome_index_may_be_null_or_positive(self, good):
        assert entry_problems(_entry(outcome_index=good)) == []

    @pytest.mark.parametrize("bad", ["done", "MET", "not met", "", 1])
    def test_a_disposition_outside_the_vocabulary_is_refused(self, bad):
        assert any("disposition" in p for p in entry_problems(_entry(disposition=bad))), bad

    @pytest.mark.parametrize("good", [None, *DISPOSITIONS])
    def test_the_vocabulary_and_null_are_accepted(self, good):
        assert entry_problems(_entry(disposition=good)) == []

    @pytest.mark.parametrize("bad", ["a string", None, ["list"], 3])
    def test_an_entry_must_be_an_object(self, bad):
        assert entry_problems(bad), bad


# ---------------------------------------------------------------------------
# The write check on the field
# ---------------------------------------------------------------------------

class TestValidateValue:
    def test_null_and_empty_are_valid_for_a_goal_with_nothing_stored(self):
        assert validate_value(None) == [] and validate_value([]) == []

    @pytest.mark.parametrize("bad", [{}, "[]", 3, {"from_goal": "g-1-1"}])
    def test_a_non_list_is_refused(self, bad):
        problems = validate_value(bad)
        assert problems and FIELD in problems[0]

    def test_problems_are_numbered_by_entry(self):
        problems = validate_value([_entry(), _entry(text=""), _entry(from_goal="x")])
        assert [p.split(":")[0] for p in problems] == ["entry 2", "entry 3"]

    def test_appending_an_entry_is_valid(self):
        old = [_entry()]
        assert validate_value(old + [_entry(from_goal="g-377-12", outcome_index=1)], old) == []

    def test_giving_an_entry_its_disposition_is_valid(self):
        old = [_entry()]
        assert validate_value([_entry(**ADDRESSED["met"])], old) == []

    def test_dropping_an_entry_is_refused(self):
        old = [_entry(), _entry(from_goal="g-377-12", outcome_index=1)]
        problems = validate_value([_entry()], old)
        assert len(problems) == 1 and "g-377-12" in problems[0] and "never removed" in problems[0]
        assert validate_value(list(old), old) == []  # control: the same list kept whole

    def test_clearing_a_non_empty_list_is_a_drop(self):
        assert validate_value(None, [_entry()]) and validate_value([], [_entry()])

    def test_identity_falls_back_to_the_text_when_there_is_no_outcome_index(self):
        a = _entry(outcome_index=None, text="first deferred check")
        b = _entry(outcome_index=None, text="second deferred check")
        assert validate_value([a], [a, b])
        assert validate_value([a, b], [a, b]) == []

    @pytest.mark.parametrize("old", [None, "garbage", 5, {"x": 1}, [None, "x"]])
    def test_an_unreadable_stored_value_does_not_crash_the_write_check(self, old):
        assert validate_value([_entry()], old) == []


# ---------------------------------------------------------------------------
# The completion check
# ---------------------------------------------------------------------------

class TestEvaluate:
    @pytest.mark.parametrize("goal", [{"id": "g-1-1"}, {"id": "g-1-1", FIELD: None},
                                      {"id": "g-1-1", FIELD: []}])
    def test_a_goal_with_nothing_deferred_to_it_is_untouched(self, goal):
        r = evaluate(goal)
        assert r["would_block"] is False and r["decision_path"] == "no-entries"

    def test_an_unaddressed_entry_blocks(self):
        r = evaluate(_goal(_entry()))
        assert r["would_block"] is True and r["decision_path"] == "unaddressed"
        assert r["entry_count"] == 1
        assert r["unaddressed"] == [{"entry": 1, "reason": "no disposition yet", "from_goal": "g-377-07",
                                     "outcome_index": 2, "text": "the live run reads the withhold line"}]

    @pytest.mark.parametrize("disposition", DISPOSITIONS)
    def test_each_disposition_with_what_it_needs_passes(self, disposition):
        r = evaluate(_goal(_entry(**ADDRESSED[disposition])))
        assert r["would_block"] is False and r["decision_path"] == "all-addressed"
        assert r["unaddressed"] == []

    @pytest.mark.parametrize("disposition", ["met", "not-met"])
    @pytest.mark.parametrize("evidence", [None, "", "   "])
    def test_met_and_not_met_need_evidence(self, disposition, evidence):
        r = evaluate(_goal(_entry(disposition=disposition, evidence=evidence)))
        assert r["would_block"] is True
        assert "needs evidence" in r["unaddressed"][0]["reason"]

    @pytest.mark.parametrize("target", [None, "", "not-an-id", 7])
    def test_re_deferred_needs_a_goal_id(self, target):
        r = evaluate(_goal(_entry(disposition="re-deferred", re_deferred_to=target)))
        assert r["would_block"] is True and "re_deferred_to" in r["unaddressed"][0]["reason"]

    def test_re_deferred_to_the_goal_itself_is_no_answer(self):
        r = evaluate(_goal(_entry(disposition="re-deferred", re_deferred_to="g-377-16")))
        assert r["would_block"] is True and "itself" in r["unaddressed"][0]["reason"]
        ok = evaluate(_goal(_entry(disposition="re-deferred", re_deferred_to="g-377-17")))
        assert ok["would_block"] is False  # control: the same entry pointing elsewhere

    def test_one_unaddressed_entry_among_addressed_ones_blocks_and_is_the_only_row(self):
        r = evaluate(_goal(_entry(**ADDRESSED["met"]), _entry(from_goal="g-377-12", outcome_index=1)))
        assert r["would_block"] is True and r["entry_count"] == 2
        assert [row["entry"] for row in r["unaddressed"]] == [2]

    def test_a_recurring_goal_is_not_checked(self):
        assert evaluate(_goal(_entry(), recurring=True))["decision_path"] == "recurring-skip"
        assert evaluate(_goal(_entry()))["would_block"] is True  # control: same fixture, one-shot

    def test_a_non_list_value_blocks_as_malformed(self):
        r = evaluate({"id": "g-1-1", FIELD: "see the progress note"})
        assert r["would_block"] is True and r["decision_path"] == "malformed"
        assert "not a list" in r["problem"]

    def test_a_malformed_entry_blocks_even_when_it_carries_a_valid_disposition(self):
        r = evaluate(_goal(_entry(dispostion="x", **ADDRESSED["met"])))
        assert r["would_block"] is True and "unknown key" in r["unaddressed"][0]["reason"]

    def test_the_text_excerpt_is_bounded(self):
        r = evaluate(_goal(_entry(text="x" * 500)))
        assert len(r["unaddressed"][0]["text"]) == EXCERPT

    @pytest.mark.parametrize("value", [5, True, {}, [None], [[]], ["a"], [{"disposition": ["met"]}],
                                      [{"from_goal": {"k": 1}}]])
    def test_an_odd_record_never_raises(self, value):
        # The daemon calls this in-lock on every close; an exception here would
        # refuse every completion on the fleet, not just a carrier's.
        r = evaluate({"id": "g-1-1", FIELD: value})
        assert isinstance(r, dict) and "would_block" in r


# ---------------------------------------------------------------------------
# What the refusal says
# ---------------------------------------------------------------------------

class TestRefusalText:
    def _text(self, *entries, source="world"):
        return refusal_text("g-377-16", evaluate(_goal(*entries)), source)

    def test_it_names_the_goal_the_entry_and_the_reason(self):
        t = self._text(_entry())
        assert "g-377-16" in t and "g-377-07 outcome 2" in t and "no disposition yet" in t
        assert "the live run reads the withhold line" in t

    def test_it_counts_in_the_right_number(self):
        assert "1 unaddressed entry of 1" in self._text(_entry())
        assert "2 unaddressed entries of 2" in self._text(_entry(), _entry(from_goal="g-377-12"))

    def test_every_script_it_tells_the_reader_to_run_exists(self):
        # exp-: a remedy the refusal names but cannot be carried out is a dead end.
        scripts = re.findall(r"bash core/scripts/([\w.-]+\.sh)", self._text(_entry()))
        assert scripts, "the refusal must name the commands that fix it"
        for name in scripts:
            assert (REPO / "core" / "scripts" / name).exists(), name

    def test_it_carries_the_source_into_the_write_command(self):
        assert "--source agent g-377-16 deferred_outcomes" in self._text(_entry(), source="agent")

    def test_it_offers_no_override_flag(self):
        # The remedy is data. A flag would be a second remedy to plumb through iteration-close.sh.
        assert "--override" not in self._text(_entry())

    def test_the_malformed_variant_says_what_is_wrong(self):
        t = refusal_text("g-1-1", evaluate({"id": "g-1-1", FIELD: "prose"}))
        assert "not a list" in t and "Nothing on this write landed" in t


# ---------------------------------------------------------------------------
# re_deferred_to liveness ()
# ---------------------------------------------------------------------------

def _statuses(table):
    """A status_of over a dict. An id the table lacks is a goal that does not exist (None)."""
    calls = []

    def status_of(goal_id):
        calls.append(goal_id)
        return table.get(goal_id)

    status_of.calls = calls
    return status_of


def _redefer(target, **over):
    return _entry(disposition="re-deferred", re_deferred_to=target, **over)


OWN = "g-377-16"


class TestLiveness:
    @pytest.mark.parametrize("status", ["pending", "in-progress", "blocked"])
    def test_a_committed_target_passes(self, status):
        got = liveness_problems([_redefer("g-377-77")], [], OWN, _statuses({"g-377-77": status}))
        assert got == ([], [])

    def test_an_outcome_handed_on_once_already_is_not_handed_on_to_a_parked_goal(self):
        problems, notes = liveness_problems([_redefer("g-377-77")], [], OWN, _statuses({"g-377-77": "candidate"}))
        assert notes == [] and len(problems) == 1
        assert "g-377-77 is parked, so nobody is due to do it" in problems[0]
        assert "raising a parked one to HIGH commits it" in problems[0] and "not-met" in problems[0]

    def test_a_target_no_goal_has_is_refused_and_named(self):
        problems, notes = liveness_problems([_redefer("g-377-99")], [], OWN, _statuses({}))
        assert notes == [] and len(problems) == 1
        assert "entry 1" in problems[0] and "g-377-99" in problems[0] and "names no goal" in problems[0]

    @pytest.mark.parametrize("status", ["completed", "skipped", "expired", "superseded", "decomposed"])
    def test_a_target_that_is_not_live_is_refused_with_its_status(self, status):
        problems, notes = liveness_problems([_redefer("g-377-77")], [], OWN, _statuses({"g-377-77": status}))
        assert notes == [] and len(problems) == 1
        assert f"is {status}" in problems[0] and "g-377-77" in problems[0]

    def test_which_goals_are_committed_has_one_home(self):
        import gates.closure_evidence as closing
        import gates.deferred_outcomes as here
        import gates.residual_work as rw
        assert here.COMMITTED_STATUSES is closing.COMMITTED_STATUSES is rw.COMMITTED_STATUSES

    def test_an_entry_the_record_already_holds_is_not_looked_up_again(self):
        held = _redefer("g-377-77")
        lookup = _statuses({"g-377-77": "completed"})  # it has closed since the entry was accepted
        new = [held, _entry(from_goal="g-377-12", outcome_index=1)]
        assert liveness_problems(new, [held], OWN, lookup) == ([], [])
        assert lookup.calls == []
        # control: the same target, offered as a NEW entry, is refused
        fresh = [held, _redefer("g-377-77", from_goal="g-377-12", outcome_index=1)]
        problems, _ = liveness_problems(fresh, [held], OWN, lookup)
        assert len(problems) == 1 and "entry 2" in problems[0]

    def test_a_changed_target_is_looked_up(self):
        lookup = _statuses({"g-377-77": "pending", "g-377-78": "completed"})
        problems, _ = liveness_problems([_redefer("g-377-78")], [_redefer("g-377-77")], OWN, lookup)
        assert lookup.calls == ["g-377-78"] and len(problems) == 1 and "g-377-78" in problems[0]

    def test_an_entry_answered_some_other_way_is_not_looked_up(self):
        lookup = _statuses({})
        new = [_entry(**ADDRESSED["met"]), _entry(from_goal="g-377-12", **ADDRESSED["not-met"]), _entry(from_goal="g-377-15")]
        assert liveness_problems(new, [], OWN, lookup) == ([], [])
        assert lookup.calls == []

    def test_this_goal_and_a_value_that_is_no_goal_id_are_left_to_evaluate(self):
        lookup = _statuses({})
        new = [_redefer(OWN), _redefer("later", from_goal="g-377-12")]
        assert liveness_problems(new, [], OWN, lookup) == ([], [])
        assert lookup.calls == []
        assert evaluate(_goal(*new))["would_block"] is True  # control: the completion check does name both

    def test_each_target_is_looked_up_once(self):
        lookup = _statuses({"g-377-99": None})
        new = [_redefer("g-377-99"), _redefer("g-377-99", from_goal="g-377-12")]
        problems, _ = liveness_problems(new, [], OWN, lookup)
        assert lookup.calls == ["g-377-99"] and len(problems) == 2

    def test_a_lookup_that_fails_never_refuses_and_leaves_a_sentinel(self):
        def broken(goal_id):
            raise RuntimeError("store unreadable")
        problems, notes = liveness_problems([_redefer("g-377-99")], [], OWN, broken)
        assert problems == [] and len(notes) == 1
        assert "NOT CHECKED" in notes[0] and "g-377-99" in notes[0] and "RuntimeError" in notes[0]
        assert "the write proceeds" in notes[0]
        # control: the same entry with a lookup that works is refused
        assert len(liveness_problems([_redefer("g-377-99")], [], OWN, _statuses({"g-377-99": "completed"}))[0]) == 1

    def test_a_stored_entry_that_cannot_be_hashed_does_not_crash_the_check(self):
        garbage = [{"from_goal": ["g-377-07"], "text": "x"}]
        problems, _ = liveness_problems([_redefer("g-377-99")], garbage, OWN, _statuses({}))
        assert len(problems) == 1

    def test_a_non_list_is_left_to_validate_value(self):
        assert liveness_problems("prose", [], OWN, _statuses({})) == ([], [])
        assert validate_value("prose")  # control: that is where it is refused


class TestRemedyLines:
    def test_the_refusal_prints_the_remedy_lines_and_carries_the_source(self):
        text = refusal_text(OWN, evaluate(_goal(_entry())), "agent")
        assert "\n".join(remedy_lines(OWN, "agent")) in text
        assert "--source agent g-377-16 deferred_outcomes" in "\n".join(remedy_lines(OWN, "agent"))
        assert "--source world g-377-16 deferred_outcomes" in "\n".join(remedy_lines(OWN))


class TestAppend:
    """: the append form. {"append": <entry>} adds one entry to the stored list."""

    def test_an_entry_is_added_after_the_ones_held_and_a_held_answer_is_untouched(self):
        held = [_entry(from_goal="g-377-12", outcome_index=1, **ADDRESSED["met"])]
        value, problems = resolve_append({APPEND_KEY: _entry()}, held)
        assert problems == []
        assert value == held + [_entry()]

    def test_the_stored_list_is_not_changed_in_place(self):
        held = [_entry(from_goal="g-377-12", outcome_index=1)]
        before = [dict(e) for e in held]
        resolve_append({APPEND_KEY: _entry()}, held)
        assert held == before

    def test_an_absent_field_is_an_empty_list(self):
        assert resolve_append({APPEND_KEY: _entry()}, None) == ([_entry()], [])

    @pytest.mark.parametrize("value", [[_entry()], None, "prose", {"value": 1}, {}, 7])
    def test_any_other_value_comes_back_as_it_came(self, value):
        assert resolve_append(value, [_entry(from_goal="g-377-12")]) == (value, [])

    def test_the_append_key_carries_the_whole_value(self):
        problems = resolve_append({APPEND_KEY: _entry(), "also": 1}, [])[1]
        assert len(problems) == 1 and "one key" in problems[0]
        assert resolve_append({APPEND_KEY: _entry()}, [])[1] == []  # control: the key alone

    @pytest.mark.parametrize("bad, fragment", [
        (_entry(dispostion="met"), "unknown key"),
        ({k: v for k, v in _entry().items() if k != "text"}, "text is missing"),
        (_entry(from_goal="not-an-id"), "not a goal id"),
        (_entry(outcome_index=0), "1-based integer"),
        ("a string", "not an object"),
    ])
    def test_a_malformed_entry_is_refused_and_named(self, bad, fragment):
        value, problems = resolve_append({APPEND_KEY: bad}, [])
        assert problems and all(p.startswith("append: ") for p in problems)
        assert any(fragment in p for p in problems), problems
        assert value == {APPEND_KEY: bad}, "a refusal composes nothing"

    @pytest.mark.parametrize("key", ANSWER_KEYS)
    def test_an_entry_born_answered_is_refused(self, key):
        answer = {"disposition": "met", "evidence": "87/537 = 16.2 %", "re_deferred_to": "g-377-77",
                  "addressed_at": "2026-10-01T00:00:00", "addressed_by": "alpha"}[key]
        problems = resolve_append({APPEND_KEY: _entry(**{key: answer})}, [])[1]
        assert len(problems) == 1 and key in problems[0] and "no answer" in problems[0]
        assert resolve_append({APPEND_KEY: _entry()}, [])[1] == []  # control: the same entry, unanswered

    def test_a_repeat_of_a_held_obligation_is_refused_whatever_else_differs(self):
        held = [_entry()]
        repeat = _entry(deferred_at="2026-11-01T00:00:00", deferred_by="bravo", text="reworded")
        problems = append_problems(repeat, held)
        assert len(problems) == 1 and "already holds an entry from g-377-07 (outcome 2)" in problems[0]
        assert resolve_append({APPEND_KEY: repeat}, held)[1] == ["append: " + problems[0]]
        # controls: another outcome of that goal, and the same outcome of another goal, are other obligations
        assert append_problems(_entry(outcome_index=3), held) == []
        assert append_problems(_entry(from_goal="g-377-12"), held) == []

    def test_without_an_outcome_index_the_text_is_what_makes_it_the_same_obligation(self):
        held = [_entry(outcome_index=None)]
        assert len(append_problems(_entry(outcome_index=None, deferred_by="bravo"), held)) == 1
        assert append_problems(_entry(outcome_index=None, text="another outcome"), held) == []

    @pytest.mark.parametrize("stored", ["junk", {"a": 1}, 3, ""])
    def test_a_stored_value_that_is_not_a_list_is_refused(self, stored):
        problems = resolve_append({APPEND_KEY: _entry()}, stored)[1]
        assert len(problems) == 1 and "not a list" in problems[0]
        assert resolve_append({APPEND_KEY: _entry()}, [])[1] == []  # control: a list

    def test_the_composed_list_passes_the_write_check_and_is_an_open_obligation(self):
        held = [_entry(from_goal="g-377-12", outcome_index=1, **ADDRESSED["met"])]
        value, problems = resolve_append({APPEND_KEY: _entry()}, held)
        assert problems == [] and validate_value(value, held) == []
        result = evaluate(_goal(*value))
        assert result["would_block"] is True and [r["entry"] for r in result["unaddressed"]] == [2]
        assert evaluate(_goal(*held))["would_block"] is False  # control: before the append the goal could close


# ---------------------------------------------------------------------------
# Registration, documentation and call-site pins
# ---------------------------------------------------------------------------

class TestRegistrationAndWiring:
    def test_the_field_is_a_registered_goal_field(self):
        from _goal_fields import GOAL_KNOWN_FIELDS  # via conftest sys.path
        assert FIELD in GOAL_KNOWN_FIELDS

    def test_the_documented_schema_matches_the_code(self):
        doc = (REPO / "core" / "config" / "conventions" / "goal-schemas.md").read_text(encoding="utf-8")
        section = doc.split("# Deferred Outcomes", 1)[1].split("\n---\n", 1)[0]
        for key in ALLOWED_KEYS:
            assert "`" + key + "`" in section, "undocumented key: " + key
        for d in DISPOSITIONS:
            assert d in section, "undocumented disposition: " + d
        for code in ("deferred_outcomes_unaddressed", "deferred_outcomes_invalid"):
            assert code in section, "undocumented error code: " + code

    @pytest.mark.parametrize("path", ["mind_api/src/endpoints/aspirations_write.py",
                                      "core/scripts/aspirations.py"])
    def test_both_write_paths_call_the_one_gate(self, path):
        src = (REPO / path).read_text(encoding="utf-8")
        assert "from gates.deferred_outcomes import" in src
        assert "_deferred_outcomes_eval(goal)" in src
        assert "_deferred_outcomes_validate(value, goal.get(field))" in src

    @pytest.mark.parametrize("path", ["mind_api/src/endpoints/aspirations_write.py",
                                      "core/scripts/aspirations.py"])
    def test_both_write_paths_check_the_liveness_of_a_redeferral(self, path):
        # rb-3200 / rb-5156: a check on one door is half a check. Each path imports the one
        # function, hands it its own lookup, and logs the sentinel the check returns.
        src = (REPO / path).read_text(encoding="utf-8")
        assert "liveness_problems as _deferred_outcomes_liveness" in src
        assert "_deferred_outcomes_liveness(" in src and "_deferred_outcomes_status_of(" in src
        assert "[deferred-outcomes-gate]" in src

    @pytest.mark.parametrize("path", ["mind_api/src/endpoints/aspirations_write.py",
                                      "core/scripts/aspirations.py"])
    def test_both_write_paths_resolve_an_append_before_they_validate(self, path):
        # An append that reached validate_value as the {"append": ...} dict would be refused as "not a
        # list", and one resolved AFTER it would be validated as a dict: the order is the contract.
        src = (REPO / path).read_text(encoding="utf-8")
        assert "resolve_append as _deferred_outcomes_resolve_append" in src
        call = "value, _do_problems = _deferred_outcomes_resolve_append(value, goal.get(field))"
        assert call in src
        assert src.index(call) < src.index("_deferred_outcomes_validate(value, goal.get(field))")
