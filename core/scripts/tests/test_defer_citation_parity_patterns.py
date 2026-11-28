"""test_defer_citation_parity_patterns.py — regression test for .

defer-citation-parity-check.py asserts a dependency from a verb next to a goal
id. Its `after` alternative could not tell 'unblocks after g-X lands' (a future
dependency) from 'RE-DERIVED ... after the g-X close' (a past event the prose
only cites), so it flagged the past shape (g-326-01, g-115-8866, g-376-87) and
every reducer iteration paid a disposition for the same false positives.

Pinned here, on the module's own DEP_PATTERNS tuple (the one main() loops over):
  - the past-event shapes are NOT asserted (negative fixtures, the three live
    sentences and the optional-suffix id);
  - the future/present shapes ARE still asserted (positive fixtures, so the
    narrowing cannot zero the check, guard-4315);
  - the full suffixed id comes back, never a truncated one (the lookahead sits
    before the id group for that reason);
  - the other dependency verbs are untouched;
  - the one recorded cost of the narrowing: the noun form used in the future
    ('re-run after the g-X close') is no longer flagged.

defer-citation-parity-check.py has a hyphenated filename, so it is loaded with
spec_from_file_location, the same shape as test_defer_recheck_patterns.py.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent


def _load():
    path = CORE_SCRIPTS / "defer-citation-parity-check.py"
    spec = importlib.util.spec_from_file_location("defer_citation_parity_under_test", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load()


def _asserted(text: str) -> list[str]:
    """The ids main() would treat as dependency-asserted, in first-seen order."""
    out: list[str] = []
    for pat in MOD.DEP_PATTERNS:
        for m in pat.finditer(text):
            if m.group(1) not in out:
                out.append(m.group(1))
    return out


@pytest.mark.parametrize("text", [
    # the three live past-event sentences
    "RE-DERIVED 2026-09-24T02:26Z (foxtrot, both axes) after the g-326-871 close",
    "Re-probed 2026-09-04 against the store after the g-369-112 close fired a "
    "defer-invalidation advisory",
    "Re-derived the dependency after g-376-120 closed",
    # the other past forms the alternative excludes
    "checked after the g-1-2 closure",
    "rebased after g-1-2 landed",
    "re-measured after g-1-2 shipped",
    "after the goal g-1-2 was closed",
    "after g-1-2 had merged",
    # the optional suffix must not let the engine match a truncated id
    "after g-335-1704-a closed",
])
def test_past_event_is_not_a_dependency(text):
    assert _asserted(text) == []


@pytest.mark.parametrize("text,ids", [
    ("unblocks after g-376-120 lands", ["g-376-120"]),
    ("clears after g-376-120 ships", ["g-376-120"]),
    ("resume after g-376-120 closes", ["g-376-120"]),
    ("retry after the goal g-376-120 completes", ["g-376-120"]),
    ("re-run after g-376-120", ["g-376-120"]),
    ("AFTER THE G-376-120 LANDS", ["G-376-120"]),
    # the full suffixed id comes back, not 
    ("after g-335-1704-a lands", ["g-335-1704-a"]),
])
def test_future_or_present_after_is_still_a_dependency(text, ids):
    assert _asserted(text) == ids


@pytest.mark.parametrize("text,ids", [
    ("once g-1-2 lands", ["g-1-2"]),
    ("waiting on g-1-2 close", ["g-1-2"]),
    ("blocked by the goal g-1-2", ["g-1-2"]),
    ("g-1-2 ships next week", ["g-1-2"]),
])
def test_other_dependency_verbs_are_untouched(text, ids):
    assert _asserted(text) == ids


def test_recorded_cost_noun_form_future_use_is_not_flagged():
    # The ambiguity the narrowing resolves toward 'not asserted'. If this is ever
    # judged the wrong side, flip it HERE and in DEP_AFTER_ID together.
    assert _asserted("re-run after the g-376-120 close") == []


def test_after_is_no_longer_inside_dep_verb_before():
    # A bare `after` in DEP_VERB_BEFORE would re-assert the past shapes and make the
    # lookahead in DEP_AFTER_ID dead code.
    assert MOD.DEP_VERB_BEFORE.search("RE-DERIVED after the g-326-871 close") is None
    assert MOD.DEP_VERB_BEFORE.search("unblocks after g-376-120 lands") is None


# -- : a defer the precondition lane owns is counted, not flagged ----

_TIME_GATE = {"type": "after_time", "id": "pc-three-days",
              "available_at": "2099-01-01T00:00:00",
              "description": "three full days after g-380-05 released"}
_LEG = {"type": "goal_completed_after", "id": "second-leg", "goal_id": "g-382-88",
        "after_ref": "iso:2026-10-26T00:00:00"}


def _goal(gid: str, reason: str, preds: list) -> dict:
    return {"id": gid, "status": "pending", "priority": "LOW", "defer_reason": reason,
            "verification": {"preconditions": preds}, "_source": "world"}


def _report(monkeypatch, capsys, goals: list) -> dict:
    """main() over fixture goals, with the REAL extractor and cover function."""
    real = MOD._load_sibling

    def loader(filename, module_name):
        mod = real(filename, module_name)
        if filename == "defer-recheck.py":
            monkeypatch.setattr(mod, "_read_goals",
                                lambda source: goals if source == "world" else [])
        return mod

    monkeypatch.setattr(MOD, "_load_sibling", loader)
    monkeypatch.setattr(sys, "argv", ["defer-citation-parity-check.py"])
    assert MOD.main() == 0
    return json.loads(capsys.readouterr().out)


def _ids(rows: list) -> list:
    return [r["goal_id"] for r in rows]


def test_covered_precondition_defers_are_counted_not_flagged(monkeypatch, capsys):
    rep = _report(monkeypatch, capsys, [
        _goal("g-374-920", "precondition_unmet: held behind g-380-05 for three days",
              [_TIME_GATE]),
        _goal("g-382-34", "precondition_unmet: second client leg, g-382-88 clears it",
              [{"type": "file_check", "path": "x"}, dict(_LEG, selector_skip=True)]),
    ])
    assert rep["flagged"] == 0
    assert rep["no_capture"] == [] and rep["partial_capture"] == []
    assert rep["covered_by_structured_predicates_count"] == 2
    assert _ids(rep["covered_by_structured_predicates"]) == ["g-374-920", "g-382-34"]
    assert all(r["captured"] == [] for r in rep["covered_by_structured_predicates"])


@pytest.mark.parametrize("reason,preds", [
    # no predicate carries the named id: the prefix alone must never cover it
    ("precondition_unmet: held behind g-380-05",
     [{"type": "after_time", "id": "t", "available_at": "2099-01-01T00:00:00"}]),
    # nothing structured to evaluate (strings never reach the precondition lane)
    ("precondition_unmet: held behind g-380-05", []),
    ("precondition_unmet: held behind g-380-05", ["after g-380-05"]),
    # one named id covered, another not
    ("precondition_unmet: g-382-88 clears it, and it is behind g-1-2", [_LEG]),
    # the precondition lane reads only precondition_unmet: defers
    ("waiting: held behind g-380-05", [_TIME_GATE]),
])
def test_uncovered_dependency_is_still_flagged(monkeypatch, capsys, reason, preds):
    rep = _report(monkeypatch, capsys, [_goal("g-9-9", reason, preds)])
    assert _ids(rep["no_capture"]) == ["g-9-9"]
    assert rep["covered_by_structured_predicates"] == []


@pytest.mark.parametrize("skip,bucket", [
    (True, "partial_capture"), (False, "covered_by_structured_predicates"),
])
def test_partial_capture_needs_selector_enforced_cover(monkeypatch, capsys, skip, bucket):
    # defer-recheck clears this on g-1-2 alone; only the selector then holds the
    # goal, and the selector drops selector_skip predicates.
    preds = [{"type": "goal_completed_after", "id": "first", "goal_id": "g-1-2",
              "after_ref": "iso:2026-10-26T00:00:00"},
             dict(_LEG, selector_skip=skip)]
    rep = _report(monkeypatch, capsys, [_goal(
        "g-9-9", "precondition_unmet: depends on: g-1-2; g-382-88 clears it", preds)])
    assert _ids(rep[bucket]) == ["g-9-9"]
    assert rep[bucket][0]["captured"] == ["g-1-2"]
    assert rep["flagged"] == (1 if skip else 0)


def test_no_structured_predicate_is_never_cover():
    # The precondition lane never clears on zero structured predicates, so an
    # empty list covers nothing even when no id is visible ().
    lane = MOD._load_sibling("precondition-defer-recheck.py", "lane_under_test")
    reason = "precondition_unmet: a delivery window"
    assert MOD._covered_by_structured_predicates(
        lane, _goal("g-9-9", reason, []), reason, []) is False


def test_stays_report_only(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["defer-citation-parity-check.py", "--apply"])
    with pytest.raises(SystemExit):
        MOD.main()
