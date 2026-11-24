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
    DISPOSITIONS,
    EXCERPT,
    FIELD,
    REQUIRED_KEYS,
    entry_problems,
    evaluate,
    refusal_text,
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
