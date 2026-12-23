#!/usr/bin/env python3
"""A box whose locus release is the goal's NEWEST entry is not offered the goal again.

THE DEFECT (g-115-16293, measured on g-115-13788). A one-box-per-pass goal ("install
uv on each remaining fleet box, one box per pass") comes back to a box whose unit is
already DONE every 24 h, because the locus hold is LOCUS_RELEASE_WINDOW_HOURS = 24 h:
a done unit does not stop being done at 24 h. Re-claim gaps after each box's own locus
release were 26-32 h (cc-07 31.6, cc-15 26.1, cc-09 29.6), and five of the passes
since 2026-11-25T02:00Z were no-change re-reads, while the boxes whose unit was still
open were reached by none of them.

THE FIX. reducer_selection_policy.locus_release_boxes_durable reads a stronger signal
than the window: a locus entry whose `at` is the NEWEST across ALL of the goal's
release entries says the release was the goal's last word — for a one-box-per-pass
goal, the box's unit is done there. The hold LIFTS when the goal's record changes
(`last_modified` strictly newer than the entry); an absent or unparseable
`last_modified` fails open to the windowed read alone, so a broken changed-signal
strands nothing. score_goal emits the sparse `locus_durable_boxes` row/brief key, and
worker_execute._walk_drop drops such a row on that box with NO expiry, counted in the
census as `locus_durable_released_skipped`.

HOW THESE RUN: pure functions on literal records and rows, as
test_worker_walk_other_release.py does. No store is read and nothing is written.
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


gs = _load("goal_selector_lrd", "goal-selector.py")
NOW = datetime.datetime(2026, 12, 18, 12, 0, 0)


def _ts(hours_ago, now=NOW):
    return (now - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _neg(kind, hours_ago, box="box-a", now=NOW):
    return {"box": box, "agent": "alpha", "kind": kind, "reason": "r", "at": _ts(hours_ago, now)}


def _score(goal):
    gs._ACTIVE_DIRECTIVES = []
    return gs.score_goal({"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}, {}, [], [])


# ─── 1. the reader ─────────────────────────────────────────────────────────

def test_a_lone_locus_release_holds_its_box_durable():
    """The unit is done: the release is the goal's only (and so newest) entry."""
    assert R.locus_release_boxes_durable([_neg("locus", 30)], NOW) == ["box-a"]


def test_the_hold_has_no_expiry_a_week_old_release_still_holds():
    """The windowed read gives up at 24 h; a done unit does not stop being done."""
    assert R.locus_release_boxes([_neg("locus", 168)], NOW) == []          # window
    assert R.locus_release_boxes_durable([_neg("locus", 168)], NOW) == ["box-a"]


def test_a_later_release_of_any_kind_lifts_the_hold():
    """Another box took the goal after the release: it was not the goal's last word."""
    negs = [_neg("locus", 30, "box-a"), _neg("progress", 2, "box-b")]
    assert R.locus_release_boxes_durable(negs, NOW) == []


def test_a_later_locus_release_from_another_box_lifts_it_too():
    """The newer locus entry names a different box; the older box keeps only the window,
    and the newer box is the one held."""
    negs = [_neg("locus", 30, "box-a"), _neg("locus", 5, "box-b")]
    # box-b's locus release is the NEWEST entry, so box-b is held (box-a is not):
    assert R.locus_release_boxes_durable(negs, NOW) == ["box-b"]


def test_a_changed_record_lifts_the_hold():
    """The goal's text changed after the release — the box may see it again."""
    negs = [_neg("locus", 30, "box-a")]
    # last_modified == release at: no change, hold stays
    assert R.locus_release_boxes_durable(negs, NOW, last_modified=_ts(30)) == ["box-a"]
    # last_modified 1h newer: the record changed, hold lifts
    assert R.locus_release_boxes_durable(negs, NOW, last_modified=_ts(29)) == []
    # last_modified 2h newer: same
    assert R.locus_release_boxes_durable(negs, NOW, last_modified=_ts(28)) == []


def test_the_release_write_itself_does_not_lift_the_hold():
    """The release bumps last_modified to its own `at`; the two are equal, not newer."""
    at = _ts(30)
    assert R.locus_release_boxes_durable(
        [{"box": "box-a", "agent": "alpha", "kind": "locus", "reason": "r", "at": at}],
        NOW, last_modified=at) == ["box-a"]


def test_an_absent_or_broken_last_modified_fails_open_to_nothing():
    """A broken changed-signal must not strand: the durable hold is not invented,
    and the windowed read above it still applies on its own terms."""
    negs = [_neg("locus", 2, "box-a")]
    assert R.locus_release_boxes_durable(negs, NOW, last_modified=None) == ["box-a"]
    assert R.locus_release_boxes_durable(negs, NOW, last_modified="not-a-date") == ["box-a"]
    assert R.locus_release_boxes_durable(negs, NOW, last_modified=7) == ["box-a"]


def test_an_entry_with_no_usable_box_or_date_is_skipped_never_counted():
    junk = [_neg("locus", 1, box="unknown"), _neg("locus", 1, box=""),
            {"kind": "locus", "box": "box-b", "at": "not-a-date"},
            {"kind": "locus", "box": "box-b"}, "prose", None, 7]
    assert R.locus_release_boxes_durable(junk, NOW) == []
    for bad in (None, "x", {}, 5):
        assert R.locus_release_boxes_durable(bad, NOW) == []


def test_only_kind_locus_counts_and_only_the_newest_entry():
    others = [_neg(k, 1) for k in ("progress", "not-due", "other", "capability", "role")]
    others.append({"box": "box-b", "at": _ts(1)})          # legacy untyped entry
    assert R.locus_release_boxes_durable(others, NOW) == []
    # The newest overall is a locus entry: it holds, whatever came before it.
    negs = [_neg("role", 9), _neg("locus", 1, "box-q")]
    assert R.locus_release_boxes_durable(negs, NOW) == ["box-q"]


# ─── 2. the emitter and the brief ──────────────────────────────────────────

def test_score_goal_emits_locus_durable_boxes_only_where_there_are_some():
    """guard-1362: the emitter carries the key, and it is sparse, so a goal with no
    durable locus hold keeps the exact key set it had before."""
    now = datetime.datetime.now()
    goal = {"id": "g-x-7", "title": "t", "priority": "HIGH"}
    plain = _score(dict(goal))
    held = _score(dict(goal, release_negatives=[_neg("locus", 30, "box-q", now=now)]))
    assert held["locus_durable_boxes"] == ["box-q"]
    assert set(held) - set(plain) == {"locus_durable_boxes"} and set(plain) - set(held) == set()
    # A release another box made after it is not the goal's last word: no key.
    lifted = _score(dict(goal, release_negatives=[_neg("locus", 30, "box-q", now=now),
                                                  _neg("progress", 1, "box-r", now=now)]))
    assert "locus_durable_boxes" not in lifted


def test_the_brief_carries_locus_durable_boxes_only_where_there_is_one():
    """The worker's walk reads only the brief, so a key left out here never fires."""
    held = _brief_row(1, 9.0, locus_durable_boxes=["box-q"])
    brief, plain = gs._brief_rows([held, _brief_row(2, 8.0)], 2)
    assert brief["locus_durable_boxes"] == ["box-q"]
    assert "locus_durable_boxes" not in plain


# ─── 3. the walk ───────────────────────────────────────────────────────────

def test_a_row_with_a_durable_hold_is_dropped_only_on_the_done_box():
    ranked = [_walk_row(0, locus_durable_boxes=["box-a"]), _walk_row(1),
              _walk_row(2, locus_durable_boxes=["box-a", "box-b"]), _walk_row(3)]
    kept, census = we.worker_view(ranked, 10, box="box-a")
    assert [r["goal_id"] for r in kept] == ["g-900-01", "g-900-03"]
    assert census["locus_durable_released_skipped"] == ["g-900-00", "g-900-02"]


def test_the_durable_drop_survives_past_the_window():
    """The census is the record the fix is measured on: the drop is NOT time-bound, so
    a row the windowed reader would have let back in is still dropped here."""
    ranked = [_walk_row(0, locus_durable_boxes=["box-a"])]
    kept, census = we.worker_view(ranked, 10, box="box-a")
    assert kept == []
    assert census["locus_durable_released_skipped"] == ["g-900-00"]


def test_another_box_still_sees_the_goal():
    ranked = [_walk_row(0, locus_durable_boxes=["box-a"]), _walk_row(1)]
    kept, census = we.worker_view(ranked, 10, box="box-b")
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01"]
    assert census["locus_durable_released_skipped"] == []


def test_an_empty_box_name_drops_nothing():
    ranked = [_walk_row(0, locus_durable_boxes=["box-a"])]
    kept, _ = we.worker_view(ranked, 10, box="")
    assert [r["goal_id"] for r in kept] == ["g-900-00"]
