"""test_recurring_starvation_deferred_parked.py —  regression pins.

Suppression reason 4 (g-001-183): a recurring goal whose `deferred_until` is still in the
future is skipped by `goal-selector.collect_candidates` (the shared predicate is
`_deferred_until.has_future_deferred_until`), so it is parked, not starved. Before
this branch the detector reported it starved and filed a HIGH Unblock against it.

The originating incident: g-001-10 ('Generate hypotheses from recent work') was
parked to 2026-12-11 by the owner-approved backlog triage (a `deferred_until`, with
`defer_reason` null), was 153.3h past its last achievement, and the sweep filed
g-001-183 saying it had "stopped firing". The Unblock's own routing probe checked
`defer_reason` and found nothing, because the parking lives in `deferred_until`.

The two pins pull in OPPOSITE directions, which is why the discriminator is the
DATE and not the presence of the field:
  * a future `deferred_until`        — MUST stay silent and be counted.
  * a `deferred_until` that PASSED   — MUST fire (the selector offers it again). A
    regression that suppresses on the mere presence of the field passes the first
    pin and fails this one, hiding a genuinely overdue goal forever.

Pattern follows test_recurring_starvation_cadence_parked.py: importlib-load the
hyphenated module and monkeypatch `_read_active` so the sweep never touches live
queues or the daemon.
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
    "recurring_starvation_check",
    str(SCRIPT_DIR / "recurring-starvation-check.py"),
)
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)


def _at(hours: float) -> str:
    """Naive ISO time `hours` from now (negative = in the past)."""
    return (datetime.now() + timedelta(hours=hours)).replace(
        microsecond=0).isoformat()


def _incident(**over) -> dict:
    """ as measured 2026-11-09: 153.3h stale against a 4.0h interval."""
    g = {
        "id": "g-001-10",
        "title": "Recurring: generate hypotheses from recent work",
        "recurring": True,
        "status": "pending",
        "priority": "LOW",
        "interval_hours": 4.0,
        "lastAchievedAt": _at(-153.3),
        "defer_reason": None,
    }
    g.update(over)
    return g


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """No live queues, no daemon, no agent source."""
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(rsc, "_read_active", lambda source: [])


def _install(monkeypatch, *goals):
    monkeypatch.setattr(
        rsc, "_read_active",
        lambda source: [{"id": "asp-001", "goals": list(goals)}]
        if source == "world" else [])


def test_silent_on_future_deferred_until(monkeypatch):
    """The originating incident: parked a month ahead, 38x its declared cadence."""
    _install(monkeypatch, _incident(deferred_until=_at(24 * 30)))
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == []
    assert stats["deferred_parked"] == 1
    # The other parking reasons must NOT be what suppressed it.
    assert stats["shelved"] == 0
    assert stats["cadence_parked"] == 0


def test_fires_once_deferred_until_has_passed(monkeypatch):
    """A date in the past gates nothing: the selector offers the goal again."""
    _install(monkeypatch, _incident(deferred_until=_at(-2)))
    starved, stats = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-001-10"]
    assert stats["deferred_parked"] == 0


@pytest.mark.parametrize("value", [None, "", "not-a-date"])
def test_fires_when_deferred_until_is_absent_or_unusable(monkeypatch, value):
    """No structural gate (absent, empty or unparseable) means no parking."""
    _install(monkeypatch, _incident(deferred_until=value))
    starved, stats = rsc.scan(3.0, breaks={})
    assert [r["goal_id"] for r in starved] == ["g-001-10"]
    assert stats["deferred_parked"] == 0
