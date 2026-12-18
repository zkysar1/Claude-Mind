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
goal while its schedule decides when it is due (a live pull_signal bypasses the schedule, and
then it applies: g-353-13714), or when the goal's deferred_until is at or
after the release (the releaser chose its own time, and the selector's time gate keeps it).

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


def test_a_recurring_goal_with_no_live_pull_signal_is_not_held():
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


def test_an_entry_that_cannot_be_dated_is_skipped_never_counted():
    """A window needs a date: holding a goal on an undated entry would hold it for good."""
    junk = [{"kind": "not-due", "at": "not-a-date"}, {"kind": "not-due"},
            {"kind": "not-due", "at": None}, "prose", None, 7]
    assert R.latest_not_due_release_at(junk, NOW) is None
    for bad in (None, "x", {}, 5):
        assert R.latest_not_due_release_at(bad, NOW) is None


def _cmd_wait(after):
    return {"id": "pc-w", "type": "command_succeeds",
            "command": "bash core/scripts/board-read.sh --channel coordination --after %s --json | grep -q VERDICT" % after}


def test_a_wait_anchored_after_the_release_lifts_the_hold():
    """: a Body releases not-due and stores a wait for an event AFTER the release (a
    review verdict, a CI result, a later time). The selector's own precondition check keeps the goal
    out while that wait fails; once it passes, what the Body waited for has come, so the goal is
    offered at once. Before the fix the hold ran to release + 12 h whatever the wait said."""
    negs = [_neg("not-due", 1.0)]
    for anchor in (_ts(1.0), _ts(0.5)):                    # at and after the release
        assert R.latest_not_due_release_at(negs, NOW, preconditions=[_cmd_wait(anchor)]) is None, anchor
        timed = {"id": "pc-t", "type": "after_time", "anchor": anchor, "delay_seconds": 600}
        assert R.latest_not_due_release_at(negs, NOW, preconditions=[timed]) is None, anchor
    eq = {"id": "pc-e", "type": "command_succeeds", "command": "x.sh --after=%sZ" % _ts(0.5)}
    assert R.latest_not_due_release_at(negs, NOW, preconditions=[eq]) is None


def test_a_wait_anchored_before_the_release_keeps_the_hold_the_spent_control():
    """A wait anchored before the release could already pass when the Body found the goal not due,
    so lifting on it re-admits a spent goal (13 of the 15 pass-now goals in g-378-17146's census).
    It keeps the hold, as does a goal with no anchored wait (a PR-merge gate) or an unreadable one."""
    negs = [_neg("not-due", 1.0)]
    for pcs in ([_cmd_wait(_ts(1.5))],
                [{"id": "pc-t", "type": "after_time", "anchor": _ts(3), "delay_seconds": 60}],
                [{"id": "pc-pr", "type": "pr_merged", "repo": "r", "pr": 5}],
                ["the review is in"],
                [{"id": "pc-bad", "type": "command_succeeds", "command": "x.sh --after not-a-date"}],
                [{"id": "pc-bad2", "type": "after_time", "anchor": "never"}],
                [{"type": "command_succeeds", "command": 7}],
                [], None, "junk"):
        assert R.latest_not_due_release_at(negs, NOW, preconditions=pcs) == _ts(1.0), pcs


def test_the_anchor_is_compared_with_the_newest_release():
    """A wait anchored between two not-due releases was written for the older one, and the newer
    release found the goal not due after it: the hold stays."""
    negs = [_neg("not-due", 3.0), _neg("not-due", 1.0)]
    assert R.latest_not_due_release_at(negs, NOW, preconditions=[_cmd_wait(_ts(2.0))]) == _ts(1.0)
    assert R.latest_not_due_release_at(negs, NOW, preconditions=[_cmd_wait(_ts(0.5))]) is None


def test_score_goal_passes_the_stored_waits_to_the_reader():
    """The selector hands the goal's verification.preconditions to the reader ()."""
    now = datetime.datetime.now()
    goal = {"id": "g-x-6", "title": "t", "priority": "HIGH", "release_negatives": [_neg("not-due", 1.0, now=now)]}
    assert _score(dict(goal))["not_due_release_at"] == _ts(1.0, now)
    assert _score(dict(goal, verification={"preconditions": [_cmd_wait(_ts(1.5, now))]}))["not_due_release_at"] == _ts(1.0, now)
    assert "not_due_release_at" not in _score(dict(goal, verification={"preconditions": [_cmd_wait(_ts(0.5, now))]}))


# ─── 1b. a recurring goal a live pull_signal keeps claimable () ────

def _at(hours_ago, now=NOW):
    return now - datetime.timedelta(hours=hours_ago)


def _sig(hours_ago, now=NOW):
    return {"set_at": _ts(hours_ago, now), "by": "t", "reason": "r"}


def _rec(negs, signal, **extra):
    return dict({"id": "g-x-r", "recurring": True, "interval_hours": 74.67,
                 "release_negatives": negs, "pull_signal": signal}, **extra)


def test_a_recurring_goal_released_not_due_under_a_live_pull_signal_is_held():
    """:  (recurring, 74.67 h) was claimed 15 times in 24 h while its pull_signal was
    live, and each pass re-measured the same gates and handed it back not-due. The signal bypasses the
    schedule, so the schedule decided nothing and nothing held the goal. It is held for the same 12 h
    window as any goal now, and only by a kind not-due release."""
    stamped = _at(20)                                      # live (24 h valve) and older than every release below
    for hours in (0.5, 11.9):
        negs = [_neg("not-due", hours)]
        assert R.latest_not_due_release_at(negs, NOW, recurring=True, pull_signal_set_at=stamped) == _ts(hours)
    assert R.latest_not_due_release_at([_neg("not-due", 12.1)], NOW, recurring=True, pull_signal_set_at=stamped) is None
    for kind in ("role", "locus", "progress", "other", "capability"):
        assert R.latest_not_due_release_at([_neg(kind, 0.5)], NOW, recurring=True, pull_signal_set_at=stamped) is None, kind


def test_the_signal_is_read_for_a_recurring_goal_only():
    """Controls: a non-recurring goal is held whatever its signal says, one stamped after the release too,
    and a recurring goal with no live signal keeps the exemption."""
    negs = [_neg("not-due", 0.5)]
    for stamped in (_at(20), _at(0.1), None):
        assert R.latest_not_due_release_at(negs, NOW, recurring=False, pull_signal_set_at=stamped) == _ts(0.5)
    assert R.latest_not_due_release_at(negs, NOW, recurring=True, pull_signal_set_at=None) is None


def test_a_signal_stamped_at_or_after_the_release_lifts_the_hold_and_the_next_release_restores_it():
    """A stamp after the release is the event the Body waited for, which is what a pull signal exists to
    act on: without this rule the hold would outlive the stamp (the owner seat re-stamped g-370-09's
    signal after a GO so that the legs stay claimable). It costs one claim: the woken claim's own
    release is newer than the stamp."""
    negs = [_neg("not-due", 3.0)]
    assert R.latest_not_due_release_at(negs, NOW, recurring=True, pull_signal_set_at=_at(4)) == _ts(3.0)
    for stamped in (_at(3.0), _at(1.0)):                   # at the release, and after it
        assert R.latest_not_due_release_at(negs, NOW, recurring=True, pull_signal_set_at=stamped) is None, stamped
    again = negs + [_neg("not-due", 0.5)]
    assert R.latest_not_due_release_at(again, NOW, recurring=True, pull_signal_set_at=_at(1.0)) == _ts(0.5)


def test_a_recurring_goal_under_a_live_signal_keeps_the_releasers_own_time_and_anchored_waits():
    negs = [_neg("not-due", 1.0)]
    kw = dict(recurring=True, pull_signal_set_at=_at(20))
    assert R.latest_not_due_release_at(negs, NOW, deferred_until=_ts(0.5), **kw) is None
    assert R.latest_not_due_release_at(negs, NOW, preconditions=[_cmd_wait(_ts(0.5))], **kw) is None
    assert R.latest_not_due_release_at(negs, NOW, preconditions=[_cmd_wait(_ts(1.5))], **kw) == _ts(1.0)


def test_the_record_reader_reads_a_recurring_goals_own_signal_by_the_producers_liveness_rule():
    negs = [_neg("not-due", 0.5)]
    assert R.goal_not_due_release_at(_rec(negs, _sig(5)), NOW) == _ts(0.5)
    for sig in (None, _sig(25), {"set_at": "not-a-date"}, {"by": "t"}, {}, "live", 7):   # no live signal
        assert R.goal_not_due_release_at(_rec(negs, sig), NOW) is None, sig
    # the two inputs the config supplies: the mechanism off, and the valve against the signal's age
    assert R.goal_not_due_release_at(_rec(negs, _sig(5)), NOW, pull_enabled=False) is None
    assert R.goal_not_due_release_at(_rec(negs, _sig(5)), NOW, pull_max_age_hours=2.0) is None
    assert R.goal_not_due_release_at(_rec(negs, _sig(5)), NOW, pull_max_age_hours=6.0) == _ts(0.5)
    # a non-recurring goal never reads its signal, and a recurring goal with no release has no hold
    assert R.goal_not_due_release_at(_rec(negs, _sig(0.1), recurring=False), NOW) == _ts(0.5)
    assert R.goal_not_due_release_at(_rec([], _sig(5)), NOW) is None


def test_the_record_readers_pull_defaults_are_the_shipped_pull_boost_config():
    """The update-goal writers call the reader with no config (they run inside the write lock), so its
    defaults must be the values the selector loads: a config that moved off them would let a defer clear
    miss a hold the selector reads, or add one the selector does not."""
    import inspect
    import yaml
    import _recurring_due
    shipped = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))["pull_boost"]
    mine = inspect.signature(R.goal_not_due_release_at).parameters
    theirs = inspect.signature(_recurring_due.not_due_yet).parameters
    assert mine["pull_enabled"].default is theirs["pull_enabled"].default is bool(shipped["enabled"])
    assert mine["pull_max_age_hours"].default == theirs["pull_max_age_hours"].default == float(shipped["max_age_hours"])
    assert gs._PULL_BOOST_DEFAULTS["max_age_hours"] == mine["pull_max_age_hours"].default


def test_score_goal_emits_the_hold_for_a_recurring_goal_under_a_live_signal_by_the_selectors_config():
    """The selector hands the reader its loaded pull config: with the mechanism off, or a valve shorter
    than the signal's age, the schedule decides again and no hold is emitted."""
    now = datetime.datetime.now()
    goal = {"id": "g-x-8", "title": "t", "priority": "HIGH", "recurring": True, "interval_hours": 74.67,
            "release_negatives": [_neg("not-due", 0.5, now=now)]}
    assert "not_due_release_at" not in _score(dict(goal))                                  # control: no signal
    assert _score(dict(goal, pull_signal=_sig(5, now)))["not_due_release_at"] == _ts(0.5, now)
    assert "not_due_release_at" not in _score(dict(goal, pull_signal=_sig(0.1, now)))      # stamped after the release
    saved = gs.PULL_CONFIG
    try:
        for cfg in ({"enabled": False, "max_age_hours": 24.0}, {"enabled": True, "max_age_hours": 2.0}):
            gs.PULL_CONFIG = cfg
            assert "not_due_release_at" not in _score(dict(goal, pull_signal=_sig(5, now))), cfg
    finally:
        gs.PULL_CONFIG = saved


# , measured 2026-12-12: the coordination board's 15 claim posts of the 24 h after its pull_signal was
# stamped (heartbeat-flags read at 14:18Z), how each claim ended in release_negatives, and the stored waits
# whose anchors fall in the window, each placed with the Body that stored it (its own description says which).
_G370_09_SIGNAL_SET_AT = "2026-12-11T14:24:33"
_G370_09_CLAIMS = (
    # (claimed at, how it ended: release kind, released at, anchor of the wait its Body stored)
    ("2026-12-11T14:28:38", "not-due", "2026-12-11T15:05:34", "2026-12-11T15:05:00"),
    ("2026-12-11T17:11:01", "not-due", "2026-12-11T17:20:14", None),
    ("2026-12-11T17:24:45", "not-due", "2026-12-11T18:18:31", None),
    ("2026-12-11T20:46:33", "not-due", "2026-12-11T21:10:58", None),
    ("2026-12-11T21:25:39", "not-due", "2026-12-11T21:34:13", None),
    ("2026-12-11T21:35:26", "not-due", "2026-12-11T21:43:36", None),
    ("2026-12-11T22:02:34", "not-due", "2026-12-11T22:10:00", None),
    ("2026-12-11T22:43:33", "other", "2026-12-11T22:47:52", None),
    ("2026-12-11T22:49:08", "not-due", "2026-12-11T22:58:30", None),
    ("2026-12-12T03:33:36", "not-due", "2026-12-12T04:08:50", "2026-12-12T03:00:33"),
    ("2026-12-12T04:17:04", "not-due", "2026-12-12T04:42:34", None),
    ("2026-12-12T06:51:21", "not-due", "2026-12-12T07:07:08", "2026-12-12T07:05:22"),
    ("2026-12-12T09:17:31", "not-due", "2026-12-12T09:52:15", None),
    ("2026-12-12T14:00:31", "capability", "2026-12-12T14:06:03", None),
    ("2026-12-12T14:09:54", None, None, None),             # still held when it was measured
)


def _replay_g370_09(signal_set_at):
    """The claims the hold lets through, walking them in order. A claim it stops never happens, so its
    release and the wait its Body would have stored never exist."""
    signal = datetime.datetime.fromisoformat(signal_set_at) if signal_set_at else None
    releases, waits, kept = [], [], []
    for claimed_at, kind, released_at, anchor in _G370_09_CLAIMS:
        if R.latest_not_due_release_at(releases, datetime.datetime.fromisoformat(claimed_at), recurring=True,
                                       pull_signal_set_at=signal, preconditions=waits):
            continue
        kept.append(claimed_at)
        if kind:
            releases.append({"kind": kind, "at": released_at})
        if anchor:
            waits.append(_cmd_wait(anchor))
    return kept


def test_replaying_g_370_09s_fifteen_claims_leaves_one_claim_per_hold_window():
    """Outcome 2 of : 15 claims in 24 h before, at most one per 12 h window now. The old policy
    is the same call with no live signal read (a recurring goal was never held)."""
    assert len(_replay_g370_09(None)) == 15
    after = _replay_g370_09(_G370_09_SIGNAL_SET_AT)
    assert after == ["2026-12-11T14:28:38", "2026-12-12T03:33:36"]
    first_release = datetime.datetime.fromisoformat("2026-12-11T15:05:34")
    assert datetime.datetime.fromisoformat(after[1]) - first_release > datetime.timedelta(hours=R.NOT_DUE_RELEASE_WINDOW_HOURS)


def test_the_owner_seats_restamp_after_the_last_release_wakes_g_370_09_at_once():
    """At 15:00Z on 12-12 the 04:08:50 release still holds (10.9 h old) under the signal of 12-11 14:24:33. The
    seat's re-stamp at 14:57:47 is after that release: the legs are claimable at once, which was its aim."""
    releases = [{"kind": "not-due", "at": "2026-12-11T15:05:34"}, {"kind": "not-due", "at": "2026-12-12T04:08:50"}]
    waits = [_cmd_wait("2026-12-11T15:05:00"), _cmd_wait("2026-12-12T03:00:33")]
    t = datetime.datetime(2026, 12, 12, 15, 0, 0)
    old_signal = datetime.datetime.fromisoformat(_G370_09_SIGNAL_SET_AT)
    assert R.latest_not_due_release_at(releases, t, recurring=True, pull_signal_set_at=old_signal,
                                       preconditions=waits) == "2026-12-12T04:08:50"
    restamp = datetime.datetime(2026, 12, 12, 14, 57, 47)
    assert R.latest_not_due_release_at(releases, t, recurring=True, pull_signal_set_at=restamp,
                                       preconditions=waits) is None


def test_g_370_09s_shape_end_to_end_record_to_walk():
    """A recurring goal a live pull_signal keeps claimable, released not-due twenty minutes ago, is not
    offered to the next Body. Control: with the signal aged out its schedule decides and it is."""
    now = datetime.datetime.now()
    held = dict(_rec([_neg("not-due", 1 / 3, now=now)], _sig(5, now)), title="t", priority="HIGH")
    held["id"] = "g-370-90009"
    other = {"id": "g-370-90010", "title": "u", "priority": "MEDIUM"}
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-370-90010"]
    assert census["not_due_released_skipped"] == ["g-370-90009"]
    held["pull_signal"] = _sig(25, now)
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-370-90009", "g-370-90010"]
    assert census["not_due_released_skipped"] == []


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


# ─── 4. a reopen ends the hold ('s shape) ─────────────────────────

def test_a_reopen_after_the_release_lifts_the_hold():
    """Released not-due, then claimed, closed, rejected by its close review and reopened:
    the release judged the goal before its close, and the reopen starts a new epoch."""
    goal = {"release_negatives": [_neg("not-due", 9)], "reopened_at": _ts(3.5)}
    assert R.goal_not_due_release_at(goal, NOW) is None
    assert R.latest_not_due_release_at([_neg("not-due", 9)], NOW,
                                       reopened_at=NOW - datetime.timedelta(hours=3.5)) is None


def test_without_a_reopen_the_same_release_still_holds():
    assert R.goal_not_due_release_at({"release_negatives": [_neg("not-due", 9)]}, NOW) == _ts(9)


def test_a_release_written_after_the_reopen_holds_again():
    """The next Body that finds the reworked goal not due holds it again: a reopen costs one claim."""
    goal = {"release_negatives": [_neg("not-due", 2)], "reopened_at": _ts(5)}
    assert R.goal_not_due_release_at(goal, NOW) == _ts(2)


def test_a_reopen_at_the_release_instant_lifts_it():
    goal = {"release_negatives": [_neg("not-due", 4)], "reopened_at": _ts(4)}
    assert R.goal_not_due_release_at(goal, NOW) is None


def test_a_malformed_reopen_stamp_keeps_the_hold():
    """_reopen_stamp.read is the one reader of the stamp: what it refuses lifts nothing."""
    for bad in ("yesterday", _ts(3.5) + ".123456", 17, None):
        goal = {"release_negatives": [_neg("not-due", 9)], "reopened_at": bad}
        assert R.goal_not_due_release_at(goal, NOW) == _ts(9), bad


def test_the_reopened_goal_reaches_the_walk_end_to_end():
    """Record to walk: the same held record is offered once its reopen is newer than the release."""
    now = datetime.datetime.now()
    held = {"id": "g-374-90003", "title": "t", "priority": "HIGH",
            "release_negatives": [_neg("not-due", 9, now=now)]}
    other = {"id": "g-374-90004", "title": "u", "priority": "MEDIUM"}
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert census["not_due_released_skipped"] == ["g-374-90003"]
    held["reopened_at"] = _ts(3.5, now)
    kept, census = we.worker_view(gs._brief_rows([_score(held), _score(other)], 2), 10, box="box-c")
    assert [r["goal_id"] for r in kept] == ["g-374-90003", "g-374-90004"]
    assert census["not_due_released_skipped"] == []
