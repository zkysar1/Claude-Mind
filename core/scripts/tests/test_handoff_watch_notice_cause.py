"""test_handoff_watch_notice_cause.py —  (2026-12-22).

Pins the cause classification of handoff-watch.py's tick() notices branch.
The defect this goal fixes:

  * A HIDDEN GOAL notice (kind='hidden') whose "what hides it" clause names
    the capability reason ("it requires a capability this runner does not
    provide") was filed under cause 'hidden' instead of the dedicated
    'capability' cause. The CAUSES dict has a 'capability' entry with correct
    fix guidance (requires_capability vs runner_capabilities, routing to a
    box that provides it), but the tick's notices branch hardcoded
    cause='hidden' regardless of what the notice text said.

  * Result: the fix goal's guidance pointed at wait/defer/blocker remedies
    ("meet or replace the wait, clear the defer, or close the blocking goal")
    that cannot clear a capability gap. The 'capability' cause and its
    guidance existed but were unreachable from the notice path.

  * Measured on 2026-12-22: g-382-331 (requires_capability
    ["studio-session"]) was hidden by a capability gap, the sequencer posted
    a HIDDEN GOAL notice naming the capability reason, and handoff-watch.py
    filed the miss under cause 'hidden' (fix goal g-370-12539, this goal).

Contracts pinned:
  * A HIDDEN GOAL notice whose text contains the capability reason string is
    filed under cause 'capability', not 'hidden'.
  * A HIDDEN GOAL notice whose text does NOT contain the capability reason
    is filed under cause 'hidden' (unchanged behaviour).

Pattern mirrors test_handoff_watch_cause.py: pure in-memory rows and a stub
Framework, no subprocess, no daemon, no live board.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent.parent.parent   # tests -> core -> repo root
HANDOFF = REPO / ".mind-data" / "world" / "scripts" / "handoff-watch.py"

if not HANDOFF.is_file():
    pytest.skip(f"{HANDOFF.name} is absent from this checkout", allow_module_level=True)

spec = importlib.util.spec_from_file_location("handoff_watch_under_test", str(HANDOFF))
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)


def _stamp(minutes=0):
    return (datetime(2026, 12, 22, 15, 0, 0) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


class StubFramework:
    """Minimal Framework stub for testing the notices branch.

    Provides all methods tick() and its callees (read_waits, missed, notices,
    cause_of, carry, fix_goal) need. No subprocess, no daemon, no live board.
    """

    def __init__(self, posts=None, goals=None, rows=None):
        self._posts = posts or []
        self._goals = goals or {}
        self._rows = rows or []
        self._appended = []

    def goals(self):
        return self._goals

    def posts(self, since):
        return self._posts

    def rows(self, since, until):
        return self._rows

    def append(self, now, kw):
        self._appended.append(kw)

    def note(self, gid, tag, text):
        pass

    def file(self, goal):
        return "g-999-9999"

    def open_turns(self, posts, now):
        return []

    def future_date(self, g, now):
        return None

    def hold(self, g, now):
        return None

    def by_hand(self, w):
        return False

    def evaluate(self, waits_list):
        """Return [(wait, [result]) for each group; each result has passed=True so the wait is met."""
        class Result:
            passed = True
            evaluable = False
            launch_failed = False
        return [(w, [Result()]) for w in waits_list]

    def any_box(self, waits):
        return waits

    def unwatched(self, g, waits):
        return True

    def capability_gap(self, g):
        return []


def _hidden_notice_post(pr=512, goal="g-382-331", reason="it requires a capability this runner does not provide"):
    """Build a HIDDEN GOAL notice post with the given reason."""
    text = (
        f"HIDDEN GOAL: Acme-Widget-Integration PR {pr} ({goal}): the DEV sequencer job gives this READY no TURN. "
        f"Its goal is hidden from every worker, and the TURN's wake would not end what hides it: {reason}.\n"
        "What clears it: end what hides the goal (meet or replace the wait, clear the defer, or close the blocking goal), "
        "or post a fresh READY that names a goal a worker can hold.\n"
        "DEV sequencer job, 2026-12-22 15:49 UTC."
    )
    return {
        "id": f"msg-20261222-154911-alpha-1256-{pr}",
        "timestamp": _stamp(0),
        "text": text,
        "tags": ["handoff-notice", "hidden-goal", f"pr-{pr}"],
        "reply_to": None,
    }


def _state_file(tmp_path):
    """Create a state file that is NOT first-run (so tick processes notices).
    An empty state with empty lists means: no misses/notices/turns seen yet,
    but the run is not 'first' (first = not state.exists())."""
    state_path = tmp_path / "handoff-watch.json"
    state_path.write_text(json.dumps({
        "unmet": {},
        "woken": {},
        "misses": [],
        "notices": [],
        "turns": [],
    }))
    return state_path


def test_capability_hidden_notice_files_under_capability(tmp_path, monkeypatch):
    """'s shape: a HIDDEN GOAL notice whose text names the capability reason
    must be filed under cause 'capability', not 'hidden'."""
    notice = _hidden_notice_post(
        reason="it requires a capability this runner does not provide"
    )
    fw = StubFramework(posts=[notice], goals={"g-382-331": {"id": "g-382-331", "status": "pending", "title": "t"}})
    state = _state_file(tmp_path)

    now = datetime(2026, 12, 22, 16, 0, 0)
    # Run tick with apply=True so it processes notices and files fixes
    rc = hw.tick(fw, state, now, apply=True)

    # Check the appended rows for the missed classification
    missed_rows = [r for r in fw._appended if r.get("what") == "missed"]
    assert len(missed_rows) == 1, f"Expected 1 missed row, got {len(missed_rows)}"
    assert missed_rows[0]["cause"] == "capability", (
        f"Capability-hidden notice misclassified as {missed_rows[0]['cause']!r}, expected 'capability'"
    )


def test_hidden_notice_without_capability_reason_files_under_hidden(tmp_path):
    """A HIDDEN GOAL notice whose text does NOT name the capability reason
    keeps the old behaviour: cause 'hidden'."""
    notice = _hidden_notice_post(
        reason="an open goal blocks it"
    )
    fw = StubFramework(posts=[notice], goals={"g-382-331": {"id": "g-382-331", "status": "pending", "title": "t"}})
    state = _state_file(tmp_path)

    now = datetime(2026, 12, 22, 16, 0, 0)
    rc = hw.tick(fw, state, now, apply=True)

    missed_rows = [r for r in fw._appended if r.get("what") == "missed"]
    assert len(missed_rows) == 1
    assert missed_rows[0]["cause"] == "hidden", (
        f"Non-capability hidden notice misclassified as {missed_rows[0]['cause']!r}, expected 'hidden'"
    )


def test_causes_table_has_capability():
    """The CAUSES dict must have a 'capability' entry (the fix depends on it)."""
    assert "capability" in hw.CAUSES
    was, where = hw.CAUSES["capability"]
    assert was and where
    assert "requires_capability" in where or "runner_capabilities" in where