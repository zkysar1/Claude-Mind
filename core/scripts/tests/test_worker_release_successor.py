"""worker-release --successor: a goal whose remainder moved to a successor waits for it.

The release stores a goal_completed_after precondition on the successor BEFORE the release, so the
original is not claimable beside the goal that carries its remainder (two seats once worked the
same files, g-378-19898). Refused: a malformed or identical id, and a successor already finished.
No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("wrel_succ", SCRIPTS / "worker-release.py")
wrel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wrel)


def ns(**kw):
    base = dict(goal="g-1-01", source="world", reason="remainder moved", kind="progress", gate=None,
                window=None, predicate_file=None, capability=None, intended_agent=None, successor=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_no_successor_changes_nothing():
    assert [s[0] for s in wrel.plan(ns())] == ["release"]


def test_successor_gate_is_stored_before_the_release(monkeypatch):
    monkeypatch.setattr(wrel, "_goal_status", lambda g, s: "pending")
    steps = wrel.plan(ns(successor="g-2-02"), now="2026-12-25T11:00:00")
    assert [s[0] for s in steps] == ["successor", "release"]
    assert steps[0][1] == "goal-precondition-set.sh"
    entry = json.loads(steps[0][3])
    assert entry["type"] == "goal_completed_after" and entry["goal_id"] == "g-2-02"
    assert entry["after_ref"] == "iso:2026-12-25T11:00:00" and entry["id"] == "pc-g101-successor"


def test_successor_rides_with_a_not_due_release(monkeypatch):
    monkeypatch.setattr(wrel, "_goal_status", lambda g, s: "in-progress")
    steps = wrel.plan(ns(kind="not-due", gate="deploy lands", successor="g-2-02"))
    labels = [s[0] for s in steps]
    assert labels[0] == "successor" and labels.index("release") < labels.index("defer_reason")


@pytest.mark.parametrize("succ", ["not-a-goal", "g-1-01", "g-2-x"])
def test_bad_successor_is_refused(succ, monkeypatch):
    monkeypatch.setattr(wrel, "_goal_status", lambda g, s: "pending")
    with pytest.raises(ValueError):
        wrel.plan(ns(successor=succ))


def test_a_finished_successor_is_refused(monkeypatch):
    monkeypatch.setattr(wrel, "_goal_status", lambda g, s: "completed")
    with pytest.raises(ValueError, match="already finished"):
        wrel.plan(ns(successor="g-2-02"))


def test_an_unreadable_successor_does_not_block(monkeypatch):
    monkeypatch.setattr(wrel, "_goal_status", lambda g, s: None)
    assert wrel.plan(ns(successor="g-2-02"))[0][0] == "successor"
