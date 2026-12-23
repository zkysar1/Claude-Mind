"""Regression tests for : the selector can see a stored wait's declared window.

The day-granular deadline ladder in ``score_goal`` (``days_until`` slices the date part) cannot
see a NOTICE clock of tens of minutes, so a goal admitted by a place-opening cue, a stored wait
that PASSED with a window declared on its entry, scored deadline_urgency 0 and its place passed
unseen. The term under test is ``_deadline_from_passed_wait``, folded into the same raw key.

What this file pins:
  * OUTCOME 1: the same goal scores higher 12 minutes into a 60-minute window than with no
    window, and gains nothing once the window has lapsed (61 minutes, and a day later).
  * The carrier: the declared window is ``deadline_after_pass_minutes`` on a precondition
    entry. Its pass time is the entry's own ``passed_at`` stamp, or else the wake marker a
    handoff-watch wake writes onto a woken wait (a parseable anchor, delay_seconds 0), the
    signature predicate.py honors as "ended". No declared window, no pull. A wait that has not
    passed, a clock still counting down, a corrupt or future stamp and a bool, string or zero
    window give none, and a window is read as at most a day.
  * OUTCOME 2: a lapsed window neither expires nor hides the goal: the real predicate
    evaluator still passes the woken wait, collect_candidates still offers the goal, and
    scoring changes nothing in the goal record.
  * OUTCOME 3: the g-115-11004 floor reads the goal's OWN resolves_by/deadline only, so a live
    window never holds a row and never changes the floor key a deadline-carrying goal emits;
    folded by max, the window does not add to the day ladder.
"""
from __future__ import annotations

import copy
import importlib
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so the env cannot leak into
# other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

FLOOR_CFG = {"enabled": True, "window_days": 1, "margin": 0.5, "priorities": ["HIGH", "MEDIUM"]}


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """No board read for directives, no utility scorer, a roster-free routing predicate."""
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    monkeypatch.setitem(gs.IAUS_CONFIG, "use_iaus", False)
    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    monkeypatch.setattr(gs, "routes_away_from",
                        lambda ia, me: ia not in (None, "", "either", "any", me))


def _ts(minutes_ago):
    return (datetime.now() - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def _stamped(window, minutes_ago):
    """A wait entry whose producer stamped the pass time."""
    return {"id": "pc-test", "deadline_after_pass_minutes": window, "passed_at": _ts(minutes_ago)}


def _woken(window, minutes_ago):
    """A wait entry as a handoff-watch wake leaves it: the stored wait plus the wake marker
    (anchor = wake time, delay_seconds 0). The real predicate evaluator passes it WITHOUT
    running the command, so the command below is never run."""
    return {"id": "pc-test", "type": "command_succeeds", "command": "bash core/scripts/never-run.sh",
            "anchor": _ts(minutes_ago), "delay_seconds": 0, "deadline_after_pass_minutes": window}


def _goal(*waits, **over):
    g = {"id": "g-test", "title": "t", "status": "pending", "priority": "MEDIUM",
         "skill": None, "category": "test", "achievedCount": 0}
    if waits:
        g["verification"] = {"preconditions": list(waits)}
    g.update(over)
    return g


def _row(goal):
    cand = {"goal": goal, "aspiration": {"id": "asp-test"}, "source": "world"}
    return gs.score_goal(cand, {}, [], [], epsilon=0.85, noise_scale=0.0)


def _offered(goal):
    asps = [{"id": "asp-test", "title": "t", "status": "active", "scope": "sprint", "goals": [goal]}]
    return [c["goal"]["id"] for c in gs.collect_candidates(asps, source="world")]


# --- OUTCOME 1 ---------------------------------------------------------------

@pytest.mark.parametrize("make", [_stamped, _woken], ids=["stamped", "woken"])
def test_a_live_window_scores_higher_than_no_window(make):
    """12 minutes into a 60-minute window."""
    base, live = _row(_goal()), _row(_goal(make(60, 12)))
    assert base["raw"]["deadline_urgency"] == 0
    assert live["raw"]["deadline_urgency"] == 3
    assert live["score"] > base["score"]


@pytest.mark.parametrize("make", [_stamped, _woken], ids=["stamped", "woken"])
@pytest.mark.parametrize("minutes", [61, 90, 60 * 12, 60 * 25])
def test_a_lapsed_window_gains_nothing(make, minutes):
    """One minute past the window already reads as no window (no fading tail), and so does a day later."""
    base, lapsed = _row(_goal()), _row(_goal(make(60, minutes)))
    assert lapsed["raw"]["deadline_urgency"] == 0
    assert lapsed["score"] == base["score"]


# --- the carrier -------------------------------------------------------------

# Each entry is a factory the test calls when it RUNS. A stamp built at collection ages inside a long
# full-suite chunk: the future-stamp entry stopped being one 10 minutes in and read as a live window (guard-566).
@pytest.mark.parametrize("make_pc", [
    pytest.param(lambda: {"id": "x", "type": "command_succeeds", "command": "c",
                          "deadline_after_pass_minutes": 60}, id="not-passed"),
    pytest.param(lambda: {"id": "x", "type": "after_time", "anchor": _ts(5), "delay_seconds": 3600,
                          "deadline_after_pass_minutes": 60}, id="clock-counting-down"),
    pytest.param(lambda: {"id": "x", "anchor": _ts(5), "deadline_after_pass_minutes": 60},
                 id="anchor-without-delay"),
    pytest.param(lambda: {"id": "x", "anchor": _ts(5), "delay_seconds": 0}, id="no-declared-window"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": 60, "passed_at": "not-a-date"},
                 id="corrupt-stamp"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": 60, "passed_at": _ts(-10)},
                 id="future-stamp"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": 0, "passed_at": _ts(1)}, id="zero-window"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": True, "passed_at": _ts(0)},
                 id="bool-window"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": "60", "passed_at": _ts(1)},
                 id="string-window"),
    pytest.param(lambda: {"id": "x", "deadline_after_pass_minutes": 60, "anchor": _ts(1), "delay_seconds": False},
                 id="bool-delay"),
])
def test_an_entry_without_a_declared_window_and_a_readable_pass_time_gives_no_pull(make_pc):
    assert gs._deadline_from_passed_wait(_goal(make_pc())) == 0


def test_a_goal_with_no_or_malformed_preconditions_gets_no_pull():
    for g in ({}, {"verification": None}, {"verification": {"preconditions": None}},
              {"verification": {"preconditions": ["text", 5, None]}}):
        assert gs._deadline_from_passed_wait(g) == 0


def test_a_window_is_read_as_at_most_a_day():
    assert gs._deadline_from_passed_wait(_goal(_stamped(100000, 60 * 12))) == 3
    assert gs._deadline_from_passed_wait(_goal(_stamped(100000, 60 * 25))) == 0


def test_any_live_entry_decides_whatever_the_others_say():
    assert gs._deadline_from_passed_wait(_goal(_stamped(60, 600), _woken(30, 5))) == 3
    assert gs._deadline_from_passed_wait(_goal(_woken(30, 5), _stamped(60, 600))) == 3


def test_the_window_folds_into_the_day_ladder_by_max_not_by_sum():
    in_two_days = (date.today() + timedelta(days=2)).isoformat()     # the day ladder reads 2
    tomorrow = (date.today() + timedelta(days=1)).isoformat()        # the day ladder reads 3
    assert _row(_goal(resolves_by=in_two_days))["raw"]["deadline_urgency"] == 2
    assert _row(_goal(_woken(60, 12), resolves_by=in_two_days))["raw"]["deadline_urgency"] == 3
    assert _row(_goal(_woken(60, 61), resolves_by=in_two_days))["raw"]["deadline_urgency"] == 2   # lapsed: the ladder stands
    assert _row(_goal(_woken(60, 12), resolves_by=tomorrow))["raw"]["deadline_urgency"] == 3      # 3, never 6


# --- OUTCOME 2 ---------------------------------------------------------------

@pytest.mark.parametrize("minutes", [5, 61, 60 * 25], ids=["live", "just-lapsed", "a-day-later"])
def test_a_woken_goal_stays_offered_live_or_lapsed(minutes):
    """The real predicate evaluator ends the woken wait without running its command, so the goal
    is offered while the window is live AND after it lapsed. Eligibility is tested apart from
    lift (rb-9584)."""
    assert _offered(_goal(_woken(60, minutes))) == ["g-test"]


def test_scoring_a_goal_with_a_window_changes_nothing_in_its_record():
    """The term reads, never writes: no resolves_by, no deadline, no status change, no stamp."""
    goal = _goal(_woken(60, 5))
    before = copy.deepcopy(goal)
    _row(goal)
    assert goal == before
    assert "resolves_by" not in goal and "deadline" not in goal


# --- OUTCOME 3 ---------------------------------------------------------------

def test_the_floor_reads_the_goals_own_deadline_only(monkeypatch):
    """'s apply_deadline_floor reads the sparse row key deadline_floor_days, which
    score_goal emits from the goal's OWN resolves_by/deadline only. A live window sets neither,
    so it never holds a row, and it does not move the key a deadline-carrying goal emits."""
    monkeypatch.setattr(gs, "DEADLINE_FLOOR_CONFIG", FLOOR_CFG)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    window_only = _row(_goal(_woken(60, 12), priority="HIGH"))
    own_plain = _row(_goal(resolves_by=tomorrow, priority="HIGH"))
    own_window = _row(_goal(_woken(60, 12), resolves_by=tomorrow, priority="HIGH"))
    assert "deadline_floor_days" not in window_only
    assert own_window["deadline_floor_days"] == own_plain["deadline_floor_days"] == 1
    pool = [window_only, _row(_goal(id="g-other"))]
    scored = copy.deepcopy(pool)
    assert gs.apply_deadline_floor(scored, FLOOR_CFG, "alpha") is scored
    assert not any(s.get("deadline_floor_held") for s in scored)
    assert [s["score"] for s in scored] == [s["score"] for s in pool]
