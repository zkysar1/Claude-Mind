"""A recurring goal retired on purpose carries ``retired_at`` and is not re-opened.

The shape-recurring recovery (status=completed, recurring=false, interval_hours and
lastAchievedAt set) cannot tell a deliberate retirement from the rb-295 corruption when a
goal merge resurrects the cleared keys. A non-empty ``retired_at`` is the marker both
mirrored predicates honour; a goal with no marker, or an empty one, is still recovered.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
for _p in (str(SCRIPT_DIR), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import aspirations as _cli  # noqa: E402
from mind_api.src.endpoints.aspirations_write import (  # noqa: E402
    _find_shape_recurring_corrupted as _daemon_find,
)

PREDICATES = [
    pytest.param(_cli.find_shape_recurring_corrupted, id="aspirations.py"),
    pytest.param(_daemon_find, id="aspirations_write.py"),
]


def _goal(goal_id: str, **over) -> dict:
    goal = {
        "id": goal_id,
        "status": "completed",
        "recurring": False,
        "interval_hours": 6,
        "lastAchievedAt": "2026-09-28T09:01:00",
    }
    goal.update(over)
    return goal


@pytest.mark.parametrize("find", PREDICATES)
def test_unmarked_corruption_shape_is_still_recovered(find):
    asp = {"goals": [_goal("g-1")]}
    assert [g["id"] for g in find(asp)] == ["g-1"]


@pytest.mark.parametrize("find", PREDICATES)
def test_retired_marker_is_not_recovered(find):
    asp = {"goals": [_goal("g-1", retired_at="2026-09-28T09:01:00")]}
    assert find(asp) == []


@pytest.mark.parametrize("find", PREDICATES)
def test_empty_marker_does_not_protect(find):
    asp = {"goals": [_goal("g-1", retired_at=""), _goal("g-2", retired_at=None)]}
    assert [g["id"] for g in find(asp)] == ["g-1", "g-2"]


@pytest.mark.parametrize("find", PREDICATES)
def test_marker_only_changes_the_marked_goal(find):
    asp = {"goals": [_goal("g-1", retired_at="2026-09-28T09:01:00"), _goal("g-2")]}
    assert [g["id"] for g in find(asp)] == ["g-2"]
