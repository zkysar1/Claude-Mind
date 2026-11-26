"""A shelve stamp is not an achievement on the starvation sweep ().

recurring-precondition-sweep stamps lastAchievedAt AND last_shelved_at (equal) when it
shelves a recurring goal. The sweep read the stamp as a plain achievement, so a goal
whose gate later passed but which still never fired was reported as "measured from its
last achieved at stamp". The row must name the clock it used, and the sweep must count
the shelve-anchored goals so the quiet is visible.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
_spec = importlib.util.spec_from_file_location(
    "recurring_starvation_check_shelve", str(SCRIPT_DIR / "recurring-starvation-check.py"))
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _run(monkeypatch, goal):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(rsc, "_read_active",
                        lambda source: [{"id": "asp-999", "goals": [goal]}] if source == "world" else [])
    return rsc.scan(3.0, breaks={})


def _goal(**over):
    g = {"id": "g-999-01", "title": "Recurring: synthetic sweep", "recurring": True,
         "status": "pending", "interval_hours": 6}
    g.update(over)
    return g


def test_a_shelve_stamp_is_named_as_the_clock_not_an_achievement(monkeypatch):
    stamp = _ago(20)
    starved, stats = _run(monkeypatch, _goal(lastAchievedAt=stamp, last_shelved_at=stamp))
    assert [r["goal_id"] for r in starved] == ["g-999-01"]
    assert starved[0]["anchor_field"] == "last_shelved_at"
    assert stats["shelve_anchored"] == 1


def test_a_genuine_close_after_an_older_shelve_stays_an_achievement(monkeypatch):
    starved, stats = _run(monkeypatch, _goal(lastAchievedAt=_ago(20), last_shelved_at=_ago(70)))
    assert starved[0]["anchor_field"] == "lastAchievedAt"
    assert stats["shelve_anchored"] == 0


def test_a_goal_never_shelved_is_untouched(monkeypatch):
    starved, stats = _run(monkeypatch, _goal(lastAchievedAt=_ago(20)))
    assert starved[0]["anchor_field"] == "lastAchievedAt"
    assert stats["shelve_anchored"] == 0
