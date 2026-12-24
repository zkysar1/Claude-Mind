"""test_recurrence_field_writers.py - both goal writers refuse a value in interval_hours or
recurring that no later write of the goal would accept (2026-12-24).

``_validate_goal`` / ``validate_goal`` hold the two rules (a positive number or null; a
boolean) when a goal is filed and at every status write. The field writes themselves had no
check: "24h" or "yes" was stored, and from then on every status write of that goal was
refused until somebody repaired the value. In ``interval_hours`` it also ended the selection
of every agent (test_goal_selector_malformed_goal.py pins the reader).

BOTH DOORS. The writers are twins (guard-742): aspirations.py cmd_update_goal (the CLI) and
the daemon's update_goal, which every aspirations-update-goal.sh call reaches. Every case
runs on both.

HERMETIC, with the helpers of test_reopen_stamp_writers.py (tmp world, daemon in process, CLI
with the tmp paths pinned and STORAGE_BACKEND=local, guard-955).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_recurrence_field_writers.py -v
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR), str(SCRIPT_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _daemon_fixture import DaemonFixture  # noqa: E402
from test_reopen_stamp_writers import (  # noqa: E402
    AGENT, DOORS, _cli_update, _daemon_update, _goal, _make_world, _read_goal)


def _recurring_goal():
    return _goal(status="pending", completed_at=None, recurring=True, interval_hours=24)


def _writes(door, world, pairs):
    """Write each (field, value) through one door; return (stored?, the door's answer) for each."""
    if door == "cli":
        out = []
        for field, value in pairs:
            proc = _cli_update(world, field, value if isinstance(value, str) else json.dumps(value))
            out.append((proc.returncode == 0, proc.stdout + proc.stderr))
        return out
    with DaemonFixture(world, agent=AGENT) as df:
        answers = [_daemon_update(df.port, field, value) for field, value in pairs]
    return [(status == 200, body) for status, body in answers]


@pytest.mark.parametrize("door", DOORS)
def test_a_value_that_locks_the_goal_is_refused_and_nothing_is_written(door):
    wrong = [("interval_hours", v) for v in ("24h", "", 0, -1, [24])] + [
        ("recurring", v) for v in ("yes", None, 1)]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _recurring_goal())
        before = _read_goal(world)
        for (field, value), (stored, answer) in zip(wrong, _writes(door, world, wrong)):
            assert not stored, (field, value, answer[-400:])
            rule = "a positive number" if field == "interval_hours" else "a boolean"
            assert f"{field} must be {rule}" in answer, answer[-400:]
        assert _read_goal(world) == before


@pytest.mark.parametrize("door", DOORS)
def test_the_values_that_writers_store_still_pass(door):
    """A clear (null) is one of them (), and so is the status write after it."""
    good = [("interval_hours", 0.2), ("interval_hours", 168), ("interval_hours", None),
            ("recurring", False), ("recurring", True), ("status", "in-progress")]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _recurring_goal())
        for (field, value), (stored, answer) in zip(good, _writes(door, world, good)):
            assert stored, (field, value, answer[-800:])
        goal = _read_goal(world)
        assert (goal["status"], goal["recurring"]) == ("in-progress", True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
