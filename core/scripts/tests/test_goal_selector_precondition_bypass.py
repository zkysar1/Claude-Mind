"""test_goal_selector_precondition_bypass.py —  (2026-12-16).

Pins the open-turn bypass at the PRECONDITION staging gate in collect_candidates.
When a goal's verification.preconditions are unmet AND the goal has an open,
unstarted merge TURN, the goal IS a candidate — the TURN overrides the
precondition gate so apply_open_turn_floor has a row to lift.

Origin (g-370-12364 description): the g-370-12303 floor did not hold for
goals hidden by their own precondition. Measured 2026-12-15: PR 1438 /
g-378-18344, TURN alpha-1170 opened 22:10Z, expired 22:40Z, lapsed unstarted.
The goal was hidden by precondition pc-g378-18344-pr1438-unrefused; the
floor operates on the scored list, so it had no row to lift. Seven misses of
this class exist (handoff-watch 30-day window); six prior fixes closed,
g-370-12364 is the seventh.

The fix mirrors the pull-signal bypass (L3864) and the early-claim retry in
worker_execute.py (L3229): a TURN is the signal to act now, so the
precondition verdict is overridden for a goal whose id is in open_turn_ids.

Contracts pinned:
  * OUTCOME 1: a goal with an unmet precondition AND an open TURN IS a
    candidate. Positive controls (so the test cannot pass vacuously):
      - the same goal WITHOUT an open TURN stays dropped (the gate still fires);
      - a DIFFERENT goal's open TURN does not admit it;
      - an EXPIRED TURN does not admit it;
      - a TURN with a TURN STARTED reply does not admit it.
  * Fail-open: a board fault degrades to the pre-fix state.
  * Composition: the admitted goal's scored row is lifted by
    apply_open_turn_floor (the two halves compose).

Pattern mirrors test_goal_selector_open_turn_gate_bypass.py (g-370-12306).
"""
from __future__ import annotations

import importlib
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

AGENT = "alpha"


def _iso(minutes):
    """An ISO stamp `minutes` from now (negative = in the past)."""
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _open_turn_post(gid, *, expires_min=20, minutes_ago=5, pid="msg-turn-open-pre-1",
                    started_reply=False):
    """A dev-sequencer-shaped TURN post, as _open_turn_goal_ids reads it."""
    tags = ["dev-plane-order", "merge-queue", "vinheim", "turn-open",
            "pr-1438", gid, f"target:{gid}",
            f"requires_action_by:{gid}-holder", f"expires:{_iso(expires_min)}"]
    post = {
        "id": pid,
        "type": "directive",
        "text": f"TURN: Vinheim-Web-App PR 1438 -> dev ({gid}). The turn is open now.",
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": tags,
    }
    return post


def _started_reply(post_id):
    return {
        "id": "msg-turn-started-pre-1",
        "type": "status",
        "text": "TURN STARTED",
        "reply_to": post_id,
        "timestamp": _iso(-3),
        "tags": [],
    }


def _turn_board(monkeypatch, posts):
    """Point _open_turn_goal_ids' board seam at a canned post list."""
    monkeypatch.setattr(gs, "_coord_rows", lambda base=None: list(posts))


def _goal_with_failing_precondition(gid="g-370-90", **overrides):
    """A goal whose verification.preconditions are unmet.

    The precondition is a command_succeeds with an empty command — always
    unevaluable (passed=False, reason="missing command"). This is the same
    shape as the real miss: a precondition the goal itself stored that
    blocks the goal from entering the scored pool.
    """
    g = {
        "id": gid,
        "title": "Goal with a precondition AND an open TURN (synthetic test goal)",
        "status": "pending",
        "priority": "HIGH",
        "participants": ["agent"],
        "verification": {
            "preconditions": [
                {"type": "command_succeeds", "id": "pc-missing-cmd",
                 "command": ""}  # empty command -> always unevaluable -> passed=False
            ]
        },
    }
    g.update(overrides)
    return g


def _candidate_ids(goal, monkeypatch, posts):
    _turn_board(monkeypatch, posts)
    asp = {"id": "asp-test-pc", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    return {r["goal"]["id"] for r in results}


# ── the fix: an open TURN admits a goal with unmet preconditions ─────────────

def test_open_turn_admits_a_goal_with_unmet_precondition(monkeypatch):
    """ OUTCOME 1: the miss shape itself. RED on pre-fix code: the
    precondition gate drops the goal before scoring, so it is absent here."""
    goal = _goal_with_failing_precondition()
    post = _open_turn_post("g-370-90")
    ids = _candidate_ids(goal, monkeypatch, [post])
    assert "g-370-90" in ids, (
        "an open, unstarted TURN must admit its goal through the precondition "
        f"gate; candidates were {ids}")


def test_same_goal_without_an_open_turn_is_still_dropped(monkeypatch):
    """Positive control: no TURN -> the precondition gate fires as before. If
    this ever passes for the wrong reason (the gate gone), the fix above would
    be a regression, not a fix."""
    goal = _goal_with_failing_precondition()
    ids = _candidate_ids(goal, monkeypatch, [])
    assert "g-370-90" not in ids


def test_another_goals_open_turn_does_not_admit_it(monkeypatch):
    """Positive control: a TURN aimed at a DIFFERENT goal leaves this one dropped."""
    goal = _goal_with_failing_precondition()
    other = _open_turn_post("g-999-999", pid="msg-turn-other-pc")
    ids = _candidate_ids(goal, monkeypatch, [other])
    assert "g-370-90" not in ids


def test_an_expired_turn_does_not_admit_it(monkeypatch):
    """Positive control: a lapsed TURN is not open (handoff-watch records it as
    a miss); admitting a lapsed goal would hoist work whose turn is over."""
    goal = _goal_with_failing_precondition()
    post = _open_turn_post("g-370-90", expires_min=-30)  # expired 30 min ago
    ids = _candidate_ids(goal, monkeypatch, [post])
    assert "g-370-90" not in ids


def test_a_started_turn_does_not_admit_it(monkeypatch):
    """Positive control: a TURN with a TURN STARTED reply is taken, not open."""
    goal = _goal_with_failing_precondition()
    post = _open_turn_post("g-370-90")
    ids = _candidate_ids(goal, monkeypatch, [post, _started_reply(post["id"])])
    assert "g-370-90" not in ids


def test_board_fault_admits_nothing_new(monkeypatch):
    """Fail-open: a board fault degrades to the pre-fix state (no turn
    awareness), never to an admission the turn data cannot support."""
    goal = _goal_with_failing_precondition()

    def _boom(base=None):
        raise RuntimeError("board seam down")

    monkeypatch.setattr(gs, "_coord_rows", _boom)
    asp = {"id": "asp-test-pc", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    assert {r["goal"]["id"] for r in results} == set()


# ── composition: admitted -> scored -> lifted above the pool ─────────────────

def test_admitted_goal_is_lifted_by_the_open_turn_floor(monkeypatch):
    """End-to-end shape check: the admitted row, once scored, is held above
    the pool by apply_open_turn_floor (g-370-12303) — the two halves compose.
    This asserts the COMPOSITION, not the scoring internals."""
    goal = _goal_with_failing_precondition()
    post = _open_turn_post("g-370-90")
    _turn_board(monkeypatch, [post])
    # The gate half admits it:
    asp = {"id": "asp-test-pc", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    assert any(r["goal"]["id"] == "g-370-90" for r in results)
    # The floor half lifts its scored row above the pool:
    scored = [
        {"goal_id": "g-370-90", "id": "g-370-90", "score": 8.0,
         "raw": {"agent_executable": 2, "priority": 3}, "routed_to_me": True,
         "breakdown": {}},
        {"goal_id": "g-374-839", "id": "g-374-839", "score": 19.0,
         "raw": {"agent_executable": 2, "priority": 3}, "routed_to_me": True,
         "breakdown": {}},
    ]
    gs.apply_open_turn_floor(scored, AGENT)
    assert scored[0]["open_turn_floor_held"] is True
    assert scored[0]["score"] > scored[1]["score"]