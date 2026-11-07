"""_reconcile_resurrected keeps the LAST live home of a recurring monitor (, F-A).

The reconcile built its goal-id -> live-homes map once, before its loop, then overwrote goals inside
the loop. Two stale archived aspirations that both show work since their rows and both hold the same
recurring goal id each counted the other as that goal's other home, so BOTH copies became their terminal
archive twin and the monitor ended with no live copy. The sole-monitor guarantee held for one stale
holder, not for N.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "core" / "scripts"))

from mind_api.src.endpoints import aspirations_write as W  # noqa: E402

TERMINAL = {"completed", "skipped", "superseded", "expired", "retired", "decomposed"}


def _asp(aid, goals, **extra):
    d = {"id": aid, "status": "active", "goals": goals}
    d.update(extra)
    return d


def _monitor(live):
    base = {"id": "g-mon-1", "recurring": bool(live), "interval_hours": 24}
    return {**base, "status": "pending"} if live else {**base, "status": "superseded",
                                                       "rehomed_to": "asp-elsewhere"}


def _holder(aid):
    """A live stale copy with work since its archive row (a claimed goal) holding the monitor."""
    return _asp(aid, [_monitor(True),
                      {"id": f"g-{aid}-held", "status": "in-progress", "claimed_by": "alpha"}],
                last_selected="2026-11-06T10:00:00")


def _archive_row(aid):
    return _asp(aid, [_monitor(False)], status="completed", completed_at="2026-11-01",
                last_selected="2026-11-01T00:00:00")


def _live_copies(items):
    return [a["id"] for a in items for g in a["goals"]
            if g.get("id") == "g-mon-1" and g.get("status") not in TERMINAL]


def test_two_stale_holders_of_one_recurring_goal_leave_one_live_copy():
    items = [_holder("asp-x"), _holder("asp-y")]
    archive = [_archive_row("asp-x"), _archive_row("asp-y")]
    warnings = []
    W._reconcile_resurrected(items, archive, warnings)
    assert len(_live_copies(items)) == 1, (_live_copies(items), warnings)


def test_control_a_single_stale_holder_keeps_its_monitor():
    items = [_holder("asp-x")]
    W._reconcile_resurrected(items, [_archive_row("asp-x")], [])
    assert _live_copies(items) == ["asp-x"]
