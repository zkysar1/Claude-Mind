"""test_recurring_starvation_parked_log.py — suppression reason 5, the park log.

A recurring goal parked by a failing box-local gate or by an absent cadence
signal keeps its SHARED lastAchievedAt clock: recurring-precondition-sweep.py
marks a box-local failure ineligible and never shelves it, and nothing advances
the clock while a cadence signal is absent. Before the park log, the moment such
a goal's work appeared it read as starved for every hour it had none
(rb-102227: an Unblock filed 30 minutes after a cadence signal turned on). The
fix logs each such park the sweep observes and measures a not-parked goal's age
from the newest park seen on this box.

Each pin has its control beside it (guard-2319):
  * a failing box-local gate parks the goal, counts box_local_parked (never
    shelved) and is logged; the same gate WITHOUT the marker still shelves and
    logs nothing (the shared shelve advances the clock).
  * a goal whose gate now passes, parked 1 h ago, stays silent (recently_parked);
    the same goal with no park logged is reported starved.
  * a park older than the threshold reports the goal with anchor_field parked_at
    and the age since the park, never since lastAchievedAt.
  * a park older than the goal's own anchor is ignored.
  * a cadence-signal park is logged, and rb-102227's shape (signal True half an
    hour after a logged park) stays silent.
  * scan() given no store neither reads nor writes one: the pre-log behaviour.
  * an unreadable log reads as empty and never raises.

Hermetic: _read_active is monkeypatched (no live queue, no daemon), cadence
signals are monkeypatched, and every log lives under tmp_path.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location(
    "recurring_starvation_check_parked_log",
    str(SCRIPT_DIR / "recurring-starvation-check.py"),
)
rsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsc)

_PRESENT = str(Path(__file__).resolve())
_ABSENT = str(Path(__file__).resolve().parent / "definitely-not-here-parked-log.sentinel")
KEY = "world:g-999-05"


def _ago(hours: float) -> str:
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _gate(path: str, box_local=True) -> dict:
    g = {"type": "file_check", "path": path, "condition": "exists", "id": "pc-work"}
    if box_local is not None:
        g["box_local"] = box_local
    return g


def _goal(**over) -> dict:
    # No created_at/achievedCount and breaks={} below: the basis stays the declared
    # 6 h, so the threshold is 18 h and a 100 h old anchor is far past it.
    g = {"id": "g-999-05", "title": "Recurring: drain a per-agent queue",
         "recurring": True, "status": "pending", "interval_hours": 6,
         "lastAchievedAt": _ago(100)}
    g.update(over)
    return g


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.setattr(rsc, "_read_active", lambda source: [])


def _install(monkeypatch, *goals):
    monkeypatch.setattr(
        rsc, "_read_active",
        lambda source: [{"id": "asp-999", "goals": list(goals)}] if source == "world" else [])


def _log(tmp_path: Path, entries=None) -> Path:
    path = tmp_path / rsc.PARKED_STORE_NAME
    if entries is not None:
        path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def _logged(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_failing_box_local_gate_parks_and_is_logged(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_ABSENT)))
    log = _log(tmp_path)
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=log)
    assert starved == []
    assert stats["box_local_parked"] == 1
    assert stats["shelved"] == 0
    assert KEY in _logged(log)


def test_same_failing_gate_without_the_marker_still_shelves(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_ABSENT, box_local=None)))
    log = _log(tmp_path)
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=log)
    assert starved == []
    assert stats["shelved"] == 1
    assert stats["box_local_parked"] == 0
    assert not log.exists()


def test_box_local_gate_in_preconditions_parks_too(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(verification={"preconditions": [_gate(_ABSENT)]}))
    log = _log(tmp_path)
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=log)
    assert starved == [] and stats["box_local_parked"] == 1
    assert KEY in _logged(log)


def test_recent_park_keeps_a_now_eligible_goal_silent(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT)))
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=_log(tmp_path, {KEY: _ago(1)}))
    assert starved == []
    assert stats["recently_parked"] == 1


def test_without_a_logged_park_the_same_goal_is_starved(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT)))
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=_log(tmp_path, {}))
    assert [r["goal_id"] for r in starved] == ["g-999-05"]
    assert starved[0]["anchor_field"] == "lastAchievedAt"
    assert stats["recently_parked"] == 0


def test_old_park_reports_the_age_since_the_park(monkeypatch, tmp_path):
    park = _ago(30)
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT)))
    starved, _ = rsc.scan(3.0, breaks={}, parked_store=_log(tmp_path, {KEY: park}))
    assert len(starved) == 1
    row = starved[0]
    assert row["anchor_field"] == "parked_at"
    assert row["anchor"] == park
    assert 29.0 <= row["age_hours"] <= 31.0


def test_park_older_than_the_anchor_is_ignored(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT), lastAchievedAt=_ago(50)))
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=_log(tmp_path, {KEY: _ago(60)}))
    assert [r["anchor_field"] for r in starved] == ["lastAchievedAt"]
    assert stats["recently_parked"] == 0


def test_cadence_signal_park_is_logged(monkeypatch, tmp_path):
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda signal, goal: False)
    _install(monkeypatch, _goal(cadence_signal="queue_nonempty"))
    log = _log(tmp_path)
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=log)
    assert starved == [] and stats["cadence_parked"] == 1
    assert KEY in _logged(log)


def test_signal_turning_on_after_a_logged_park_is_not_starved(monkeypatch, tmp_path):
    """rb-102227's shape: the signal reads True at sweep time, 30 min after it turned on."""
    monkeypatch.setattr(rsc, "evaluate_cadence_signal", lambda signal, goal: True)
    _install(monkeypatch, _goal(cadence_signal="queue_nonempty"))
    starved, stats = rsc.scan(3.0, breaks={}, parked_store=_log(tmp_path, {KEY: _ago(0.5)}))
    assert starved == [] and stats["recently_parked"] == 1


def test_no_store_neither_reads_nor_writes(monkeypatch, tmp_path):
    _install(monkeypatch, _goal(fire_when=_gate(_ABSENT)))
    starved, stats = rsc.scan(3.0, breaks={})
    assert starved == [] and stats["box_local_parked"] == 1
    assert list(tmp_path.iterdir()) == []
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT)))
    starved, _ = rsc.scan(3.0, breaks={})
    assert [r["anchor_field"] for r in starved] == ["lastAchievedAt"]


def test_unreadable_log_reads_as_empty(monkeypatch, tmp_path):
    log = tmp_path / rsc.PARKED_STORE_NAME
    log.write_text("{not json", encoding="utf-8")
    _install(monkeypatch, _goal(fire_when=_gate(_PRESENT)))
    starved, _ = rsc.scan(3.0, breaks={}, parked_store=log)
    assert [r["anchor_field"] for r in starved] == ["lastAchievedAt"]
