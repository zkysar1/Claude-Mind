#!/usr/bin/env python3
"""A goal a box released with kind other within the hour stays out of THAT box's walk only.

THE DEFECT (measured 2026-11-24). The worker loop tells a Body whose goal will not fit to
release it unstarted with `--reason-kind other` and keep looping. Nothing read kind other,
so the next walk on the same box handed the same goal straight back. One Body routed
around that by releasing `not-due` with a structured defer instead, which hides the goal
from EVERY box (the not-due walk hold, plus the defer): that box released 204 goals in one
day, 151 of them for its own context budget, and held 38 of the 40 budget defers then
pending, some goals four times a day.

THE FIX. reducer_selection_policy.other_release_boxes reads the in-window kind=other
entries (1 h) per box, score_goal emits them as a SPARSE row key, the brief carries it,
and worker_view drops the row before the cut on the releasing box only. Any other box may
take the goal at once, which is the point: the reason was that one Body's.

HOW THESE RUN: pure functions on literal records and rows, as
test_worker_walk_not_due_release.py does. No store is read and nothing is written.
"""
from __future__ import annotations

import datetime
import importlib.util
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

import reducer_selection_policy as R  # noqa: E402
import worker_execute as we  # noqa: E402
from test_goal_selector_top_brief import _row as _brief_row  # noqa: E402
from test_worker_select_walk import _row as _walk_row  # noqa: E402


def _load(alias, filename):
    """A private copy of the hyphenated module, so setting its directive cache here
    leaves every other test's copy alone."""
    saved = os.environ.get("MIND_AGENT")
    os.environ.setdefault("MIND_AGENT", "alpha")
    try:
        spec = importlib.util.spec_from_file_location(alias, CORE_SCRIPTS / filename)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if saved is None:
            os.environ.pop("MIND_AGENT", None)
        else:
            os.environ["MIND_AGENT"] = saved


gs = _load("goal_selector_orb", "goal-selector.py")
NOW = datetime.datetime(2026, 11, 24, 12, 0, 0)


def _ts(hours_ago, now=NOW):
    return (now - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _neg(kind, hours_ago, box="box-a", now=NOW):
    return {"box": box, "agent": "alpha", "kind": kind, "reason": "r", "at": _ts(hours_ago, now)}


def _score(goal):
    gs._ACTIVE_DIRECTIVES = []
    return gs.score_goal({"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}, {}, [], [])


# ─── 1. the reader ─────────────────────────────────────────────────────────

def test_the_boxes_that_released_kind_other_inside_the_hour_are_returned():
    negs = [_neg("other", 0.5, "box-b"), _neg("other", 0.25, "box-a"),
            _neg("other", 0.75, "box-a"), _neg("other", 2, "box-c")]
    assert R.other_release_boxes(negs, NOW) == ["box-a", "box-b"]


def test_only_kind_other_counts():
    """A not-due, role, locus, progress or untyped release has its own reader or none."""
    others = [_neg(k, 0.5) for k in ("not-due", "role", "locus", "progress", "capability")]
    others.append({"box": "box-a", "at": _ts(0.5)})          # legacy untyped entry
    assert R.other_release_boxes(others, NOW) == []
    assert R.other_release_boxes(others + [_neg("other", 0.5)], NOW) == ["box-a"]


def test_the_window_is_one_hour_has_an_edge_and_is_a_parameter():
    assert R.OTHER_RELEASE_WINDOW_HOURS == 1.0
    assert R.other_release_boxes([_neg("other", 0.9)], NOW) == ["box-a"]
    assert R.other_release_boxes([_neg("other", 1.1)], NOW) == []
    assert R.other_release_boxes([_neg("other", 0.75)], NOW, window_hours=0.5) == []


def test_an_entry_with_no_usable_box_or_date_is_skipped_never_counted():
    junk = [_neg("other", 0.5, box="unknown"), _neg("other", 0.5, box=""),
            {"kind": "other", "at": _ts(0.5)}, {"kind": "other", "box": "box-a", "at": "x"},
            {"kind": "other", "box": "box-a"}, "prose", None, 7]
    assert R.other_release_boxes(junk, NOW) == []
    for bad in (None, "x", {}, 5):
        assert R.other_release_boxes(bad, NOW) == []


def test_the_locus_reader_is_unchanged_by_the_shared_helper():
    """Control for the refactor: locus still reads only locus, per box, for 24 h."""
    negs = [_neg("locus", 20, "box-a"), _neg("other", 0.5, "box-b"), _neg("locus", 30, "box-c")]
    assert R.locus_release_boxes(negs, NOW) == ["box-a"]
    assert R.other_release_boxes(negs, NOW) == ["box-b"]


# ─── 2. the emitter and the brief ──────────────────────────────────────────

def test_score_goal_emits_other_release_boxes_only_for_a_recent_other_release():
    """guard-1362: the emitter carries the key, and it is sparse, so a goal with no recent
    kind-other release keeps the exact key set it had before."""
    now = datetime.datetime.now()
    goal = {"id": "g-x-6", "title": "t", "priority": "HIGH"}
    plain = _score(dict(goal))
    held = _score(dict(goal, release_negatives=[_neg("other", 0.25, "box-q", now=now)]))
    assert held["other_release_boxes"] == ["box-q"]
    assert set(held) - set(plain) == {"other_release_boxes"} and set(plain) - set(held) == set()
    for negs in ([_neg("other", 1.5, now=now)], [_neg("progress", 0.25, now=now)]):
        assert "other_release_boxes" not in _score(dict(goal, release_negatives=negs)), negs


def test_the_brief_carries_other_release_boxes_only_where_there_is_one():
    """The worker's walk reads only the brief, so a key left out here never fires."""
    held = _brief_row(1, 9.0, other_release_boxes=["box-q"])
    brief, plain = gs._brief_rows([held, _brief_row(2, 8.0)], 2)
    assert brief["other_release_boxes"] == ["box-q"]
    assert "other_release_boxes" not in plain


# ─── 3. the walk ───────────────────────────────────────────────────────────

def test_a_row_released_other_is_dropped_only_on_the_releasing_box():
    ranked = [_walk_row(0, other_release_boxes=["box-a"]), _walk_row(1),
              _walk_row(2, other_release_boxes=["box-a", "box-b"]), _walk_row(3)]
    kept, census = we.worker_view(ranked, 10, box="box-a")
    assert [r["goal_id"] for r in kept] == ["g-900-01", "g-900-03"]
    assert census["other_released_skipped"] == ["g-900-00", "g-900-02"]
    assert census["scorer_top"] == "g-900-00" and census["scorer_top_dropped"] is True
    kept, census = we.worker_view(ranked, 10, box="box-c")       # any other box keeps all
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01", "g-900-02", "g-900-03"]
    assert census["other_released_skipped"] == [] and census["scorer_top_dropped"] is False


def test_an_unnamed_box_drops_nothing():
    """Fails open, as the locus drop does: a box the walk cannot name skips no row."""
    ranked = [_walk_row(0, other_release_boxes=["box-a"]), _walk_row(1)]
    for box in ("", "unknown"):
        kept, census = we.worker_view(ranked, 10, box=box)
        assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01"], box
        assert census["other_released_skipped"] == [], box


def test_the_measured_shape_end_to_end_record_to_walk():
    """A goal this box let go of five minutes ago for its own context is not handed back
    to it, while another box is offered it at once; an hour and a half later it is back."""
    now = datetime.datetime.now()
    held = {"id": "g-374-90011", "title": "t", "priority": "HIGH",
            "release_negatives": [_neg("other", 5 / 60, "box-c", now=now)]}
    other = {"id": "g-374-90012", "title": "u", "priority": "MEDIUM"}
    brief = gs._brief_rows([_score(held), _score(other)], 2)
    kept, census = we.worker_view(brief, 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90012"]
    assert census["other_released_skipped"] == ["g-374-90011"]
    kept, census = we.worker_view(brief, 10, box="box-d")
    assert [r["goal_id"] for r in kept] == ["g-374-90011", "g-374-90012"]
    held["release_negatives"] = [_neg("other", 1.5, "box-c", now=now)]
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90011", "g-374-90012"]
    assert census["other_released_skipped"] == []
