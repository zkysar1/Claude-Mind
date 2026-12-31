"""test_goal_selector_member_directive_rank.py - .

A member directive filed by inbound_drain.py must outrank overdue recurring upkeep on a woken
world. Measured on run 3 of g-374-2838: the directive, filed MEDIUM, ranked fourth (7.38)
behind three overdue recurring goals (8.91, 8.31, 7.9). The drain now files it HIGH
(test_inbound_drain_engine pins that); this file pins the ranking through the real score_goal,
with the MEDIUM filing as the positive control, so the test is red on the old priority.
"""
from __future__ import annotations

import importlib
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents", lambda: ["alpha", "bravo", "zeta"])
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: ("worker", "sid-w", "sid-r"))
    monkeypatch.setattr(gs, "load_strategic_focus", lambda: {"aspirations": set(), "weight": 1.0})
    monkeypatch.setitem(gs.IAUS_CONFIG, "use_iaus", False)
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])


def _row(goal):
    goal = dict(goal)
    goal.setdefault("title", goal["id"])
    cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
    return gs.score_goal(cand, {}, [], [], epsilon=0.0, noise_scale=0.0)


def _overdue(gid, days):
    last = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"id": gid, "priority": "MEDIUM", "recurring": True, "interval_hours": 24,
            "lastAchievedAt": last, "status": "pending"}


def _directive(priority, pull):
    g = {"id": "g-dir", "priority": priority, "origin_signal": "user_directive",
         "title": "Assigned directive: ship it", "status": "pending"}
    if pull:
        g["pull_signal"] = {"set_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                            "by": "mind-inbound-drain", "reason": "member directive"}
    return g


def _ranked(directive):
    rows = [_row(_overdue("g-up-%d" % i, 20 + 5 * i)) for i in range(3)] + [_row(directive)]
    rows = gs.apply_pull_boost(rows, gs.PULL_CONFIG)
    rows.sort(key=lambda r: -r["score"])
    return [r["goal_id"] for r in rows]


def test_the_drain_filing_outranks_every_overdue_upkeep_goal():
    """What inbound_drain files: HIGH, with its pull signal."""
    assert _ranked(_directive("HIGH", True))[0] == "g-dir"


def test_positive_control_priority_alone_loses_to_overdue_upkeep():
    """The defect: HIGH without the pull signal scored 5.65 against 7.85."""
    assert _ranked(_directive("HIGH", False))[0] != "g-dir"


def test_positive_control_the_old_medium_filing_loses_too():
    assert _ranked(_directive("MEDIUM", False))[0] != "g-dir"
