#!/usr/bin/env python3
"""A goal a Body released not-due within the last 12 h stays out of a worker's walk.

THE DEFECT (measured 2026-11-24 over 7 days of release_negatives). A Body that finds a
goal's gate still holds releases it with `--reason-kind not-due`. The worker-loop recipe
pairs that release with a structured defer, and a goal that carries one never reaches
the walk: the selector's defer arm skips it and the release renews its clock
(g-115-12257). Nothing read the not-due entry itself, so a release with no defer beside
it left the goal exactly as offerable as before. Of 411 not-due releases of
non-recurring goals, 72 were followed by another claim within 2 h, and 53 of those ended
not-due again: the next Body found the same gate. g-374-137-d was released at 21:24 and
claimed and released again at 21:28; g-382-314 went through three Bodies that way
before the fourth wrote the defer.

THE FIX. reducer_selection_policy.latest_not_due_release_at reads the newest in-window
not-due entry (12 h; 2 h until 2026-11-29), score_goal emits it as a SPARSE row key, the brief carries it, and
worker_view drops the row before the cut on every box. It does not apply to a recurring
goal (its schedule decides when it is due), when the goal's deferred_until is at or
after the release (the releaser chose its own time, and the selector's time gate keeps it),
or when that release cites one of the goal's own preconditions (the selector keeps the
goal out while that gate holds, so a row that reaches a walk is one whose gate passed).

HOW THESE RUN: pure functions on literal records and rows, as test_worker_select_walk.py
and test_reducer_selection_policy.py do. No store is read and nothing is written.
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


gs = _load("goal_selector_ndr", "goal-selector.py")
NOW = datetime.datetime(2026, 11, 24, 12, 0, 0)


def _ts(hours_ago, now=NOW):
    return (now - datetime.timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _neg(kind, hours_ago, box="box-a", now=NOW):
    return {"box": box, "agent": "alpha", "kind": kind, "reason": "r", "at": _ts(hours_ago, now)}


def _score(goal):
    gs._ACTIVE_DIRECTIVES = []
    return gs.score_goal({"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}, {}, [], [])


# ─── 1. the reader ─────────────────────────────────────────────────────────

def test_the_newest_in_window_not_due_release_is_returned():
    negs = [_neg("not-due", 1.5), _neg("not-due", 0.25), _neg("not-due", 5)]
    assert R.latest_not_due_release_at(negs, NOW) == _ts(0.25)


def test_only_kind_not_due_counts():
    """A role, locus, progress or untyped release says nothing about WHEN the goal is due."""
    others = [_neg(k, 0.5) for k in ("role", "locus", "progress", "other", "capability")]
    others.append({"box": "x", "at": _ts(0.5)})          # legacy untyped entry
    assert R.latest_not_due_release_at(others, NOW) is None
    assert R.latest_not_due_release_at(others + [_neg("not-due", 0.5)], NOW) == _ts(0.5)


def test_the_window_is_twelve_hours_has_an_edge_and_is_a_parameter():
    assert R.NOT_DUE_RELEASE_WINDOW_HOURS == 12.0
    assert R.latest_not_due_release_at([_neg("not-due", 11.9)], NOW) == _ts(11.9)
    assert R.latest_not_due_release_at([_neg("not-due", 12.1)], NOW) is None
    assert R.latest_not_due_release_at([_neg("not-due", 1.5)], NOW, window_hours=1) is None


def test_a_recurring_goal_is_never_held():
    """Its schedule decides when it is due; a 12 h hold could skip a short-interval occurrence."""
    negs = [_neg("not-due", 0.5)]
    assert R.latest_not_due_release_at(negs, NOW, recurring=True) is None
    assert R.latest_not_due_release_at(negs, NOW, recurring=False) == _ts(0.5)


def test_a_time_the_releaser_chose_wins_and_an_older_gate_does_not():
    """A deferred_until at or after the release is the releaser's own time gate: once it
    passes, the goal is offered again at once. One written BEFORE the release (the stale
    gate a goal keeps after it lapses) is not the releaser's choice."""
    negs = [_neg("not-due", 1.0)]
    for chosen in (_ts(1.0), _ts(0.5), _ts(-3)):          # at, after, and still ahead
        assert R.latest_not_due_release_at(negs, NOW, deferred_until=chosen) is None, chosen
    for not_chosen in (_ts(30), None, "", "not-a-date", 7):
        assert R.latest_not_due_release_at(negs, NOW, deferred_until=not_chosen) == _ts(1.0), not_chosen


def _cites(hours_ago, reason, now=NOW):
    return dict(_neg("not-due", hours_ago, now=now), reason=reason)


def test_a_release_paired_with_one_of_the_goals_own_preconditions_is_not_held():
    """The release names the gate it waits on as one of the goal's preconditions. The
    selector keeps the goal out while that gate holds and offers it once the gate passes,
    so a hold would only delay the step the gate opened (2026-11-29: nine of the 16 goals
    the zakcode walks dropped were held after their own gate had passed)."""
    for reason in ("READY posted; waits for the TURN; wait pc-g9-turn",
                   "waits for the TURN (pc-g9-turn).", "re-keyed pc-g9-turn, then released"):
        negs = [_cites(1.0, reason)]
        assert R.latest_not_due_release_at(negs, NOW, precondition_ids=["pc-g9-turn"]) is None, reason
        assert R.latest_not_due_release_at(negs, NOW, precondition_ids=("pc-g9-x", "pc-g9-turn")) is None


def test_a_cited_id_the_goal_lacks_or_a_reason_citing_none_pairs_nothing():
    """Control: the hold still holds a bare release, and a release citing a gate the goal
    does not carry (a stale or mistyped id) is as bare as one citing nothing."""
    cited = [_cites(1.0, "waits for the TURN; wait pc-g9-turn")]
    bare = [_cites(1.0, "the TURN gate still holds")]
    assert R.latest_not_due_release_at(cited, NOW, precondition_ids=["pc-g9-other"]) == _ts(1.0)
    assert R.latest_not_due_release_at(cited, NOW, precondition_ids=["pc-g9"]) == _ts(1.0)
    assert R.latest_not_due_release_at(cited, NOW) == _ts(1.0)
    assert R.latest_not_due_release_at(cited, NOW, precondition_ids=[None, ""]) == _ts(1.0)
    assert R.latest_not_due_release_at(bare, NOW, precondition_ids=["pc-g9-turn"]) == _ts(1.0)


def test_only_the_newest_release_decides_whether_it_is_paired():
    """An older paired release does not excuse a newer bare one, and the other way round."""
    pcs = ["pc-g9-turn"]
    older_paired_newer_bare = [_cites(3.0, "wait pc-g9-turn"), _cites(1.0, "still no TURN")]
    older_bare_newer_paired = [_cites(3.0, "still no TURN"), _cites(1.0, "wait pc-g9-turn")]
    assert R.latest_not_due_release_at(older_paired_newer_bare, NOW, precondition_ids=pcs) == _ts(1.0)
    assert R.latest_not_due_release_at(older_bare_newer_paired, NOW, precondition_ids=pcs) is None


def test_an_entry_that_cannot_be_dated_is_skipped_never_counted():
    """A window needs a date: holding a goal on an undated entry would hold it for good."""
    junk = [{"kind": "not-due", "at": "not-a-date"}, {"kind": "not-due"},
            {"kind": "not-due", "at": None}, "prose", None, 7]
    assert R.latest_not_due_release_at(junk, NOW) is None
    for bad in (None, "x", {}, 5):
        assert R.latest_not_due_release_at(bad, NOW) is None


# ─── 2. the emitter and the brief ──────────────────────────────────────────

def test_score_goal_emits_not_due_release_at_only_for_a_recent_not_due_release():
    """guard-1362: the emitter carries the key, and it is sparse, so a goal with no recent
    not-due release keeps the exact key set it had before."""
    now = datetime.datetime.now()
    recent = _ts(0.5, now)
    goal = {"id": "g-x-5", "title": "t", "priority": "HIGH"}
    plain = _score(dict(goal))
    held = _score(dict(goal, release_negatives=[_neg("not-due", 0.5, now=now)]))
    assert held["not_due_release_at"] == recent
    assert set(held) - set(plain) == {"not_due_release_at"} and set(plain) - set(held) == set()
    for extra in ({"release_negatives": [_neg("not-due", 13, now=now)]},
                  {"release_negatives": [_neg("progress", 0.5, now=now)]},
                  {"release_negatives": [_neg("not-due", 0.5, now=now)], "recurring": True},
                  {"release_negatives": [_neg("not-due", 0.5, now=now)], "deferred_until": recent}):
        assert "not_due_release_at" not in _score(dict(goal, **extra)), extra


def test_score_goal_reads_the_goals_own_precondition_ids():
    """The emitter passes the ids from verification.preconditions, and a malformed field
    holds the goal as before rather than raising inside the scorer."""
    now = datetime.datetime.now()
    goal = {"id": "g-x-6", "title": "t", "priority": "HIGH",
            "release_negatives": [_cites(0.5, "READY posted; wait pc-g9-turn", now=now)]}
    own = {"preconditions": [{"id": "pc-g9-turn", "type": "command_succeeds"}]}
    other = {"preconditions": [{"id": "pc-g9-other", "type": "command_succeeds"}]}
    assert "not_due_release_at" not in _score(dict(goal, verification=own))
    assert "not_due_release_at" in _score(dict(goal, verification=other))
    assert "not_due_release_at" in _score(dict(goal))
    for odd in (None, "x", {"preconditions": "pc-g9-turn"}, {"preconditions": [None, "pc-g9-turn"]}):
        assert "not_due_release_at" in _score(dict(goal, verification=odd)), odd


def test_the_brief_carries_not_due_release_at_only_where_there_is_one():
    """The worker's walk reads only the brief, so a key left out here is a filter that
    never fires."""
    held = _brief_row(1, 9.0, not_due_release_at="2026-11-24T02:06:00")
    brief, plain = gs._brief_rows([held, _brief_row(2, 8.0)], 2)
    assert brief["not_due_release_at"] == "2026-11-24T02:06:00"
    assert "not_due_release_at" not in plain


# ─── 3. the walk ───────────────────────────────────────────────────────────

def test_a_row_released_not_due_is_dropped_before_the_cut_on_every_box():
    """Due-ness is not a property of the box: every box skips it, unlike a locus release."""
    at = "2026-11-24T02:06:00"
    ranked = [_walk_row(0, not_due_release_at=at), _walk_row(1),
              _walk_row(2, not_due_release_at=at), _walk_row(3), _walk_row(4)]
    for box in ("box-a", "box-b"):
        kept, census = we.worker_view(ranked, 2, box=box)
        assert [r["goal_id"] for r in kept] == ["g-900-01", "g-900-03"], box
        assert census["not_due_released_skipped"] == ["g-900-00", "g-900-02"], box
        assert census["scorer_top"] == "g-900-00" and census["scorer_top_dropped"] is True


def test_a_worker_stamp_does_not_keep_a_row_released_not_due():
    """The stamp says a worker may run the goal, not that it is due."""
    ranked = [_walk_row(0, executable_by_role="worker", not_due_release_at="2026-11-24T02:06:00"),
              _walk_row(1)]
    kept, census = we.worker_view(ranked, 10)
    assert [r["goal_id"] for r in kept] == ["g-900-01"]
    assert census["not_due_released_skipped"] == ["g-900-00"]


def test_control_a_row_with_no_not_due_release_is_kept():
    ranked = [_walk_row(0), _walk_row(1, not_due_release_at=None), _walk_row(2, not_due_release_at="")]
    kept, census = we.worker_view(ranked, 10)
    assert [r["goal_id"] for r in kept] == ["g-900-00", "g-900-01", "g-900-02"]
    assert census["not_due_released_skipped"] == [] and census["scorer_top_dropped"] is False


def test_the_measured_shape_end_to_end_record_to_walk():
    """A goal released not-due four minutes ago with no defer and a lapsed deferred_until
    (the g-374-1623 shape) is not offered again; the goal beside it is."""
    now = datetime.datetime.now()
    held = {"id": "g-374-90001", "title": "t", "priority": "HIGH",
            "deferred_until": "2026-11-22T12:00:00",
            "release_negatives": [_neg("not-due", 4 / 60, now=now)]}
    other = {"id": "g-374-90002", "title": "u", "priority": "MEDIUM"}
    brief = gs._brief_rows([_score(held), _score(other)], 2)
    kept, census = we.worker_view(brief, 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90002"]
    assert census["not_due_released_skipped"] == ["g-374-90001"]
    # Control: the same record twelve and a half hours later is offered.
    held["release_negatives"] = [_neg("not-due", 12.5, now=now)]
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90001", "g-374-90002"]
    assert census["not_due_released_skipped"] == []


def test_end_to_end_a_release_paired_with_its_gate_is_offered_and_a_bare_one_is_not():
    """Two goals released not-due an hour ago: the one whose release cites its own
    precondition reaches the walk (its gate passed, or the selector would not rank it);
    the bare one beside it is dropped."""
    now = datetime.datetime.now()
    paired = {"id": "g-374-90003", "title": "t", "priority": "HIGH",
              "verification": {"preconditions": [{"id": "pc-90003-turn", "type": "command_succeeds"}]},
              "release_negatives": [_cites(1.0, "READY posted; wait pc-90003-turn", now=now)]}
    bare = {"id": "g-374-90004", "title": "u", "priority": "HIGH",
            "release_negatives": [_cites(1.0, "no TURN yet", now=now)]}
    kept, census = we.worker_view(gs._brief_rows([_score(paired), _score(bare)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90003"]
    assert census["not_due_released_skipped"] == ["g-374-90004"]
