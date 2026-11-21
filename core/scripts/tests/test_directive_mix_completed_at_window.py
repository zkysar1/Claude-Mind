"""test_directive_mix_completed_at_window.py -- .

A non-recurring close was windowed by the DATE-ONLY completed_date field, which
parses to midnight, so any window starting after midnight dropped every close of
that day (measured 2026-10-30: 127 closes in a 24 h reading at 23:36, 46 an hour
later). mix() now prefers the full completed_at timestamp and falls back to the
date only where it is absent.

Pure in-memory fixtures; no I/O, no daemon.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import directive_mix_check as dmc  # noqa: E402


def _goal(gid, asp, **fields):
    g = {"id": gid, "asp_id": asp, "status": "completed", "recurring": False}
    g.update(fields)
    return g


def test_close_at_2146_yesterday_is_inside_24h_window_read_at_0036():
    now = datetime(2026, 10, 30, 0, 36, 0)
    goals = [_goal("g-1-1", "asp-1", completed_date="2026-10-29",
                   completed_at="2026-10-29T21:46:00")]
    per, total, no_stamp = dmc.mix(goals, 24, now)
    assert total == 1 and per == {"asp-1": 1} and no_stamp == 0


def test_readings_an_hour_either_side_of_midnight_differ_by_the_hour_only():
    goals = [_goal("g-1-%d" % i, "asp-1", completed_date="2026-10-29",
                   completed_at="2026-10-29T%02d:10:00" % h)
             for i, h in enumerate((9, 14, 21, 22))]
    before = dmc.mix(goals, 24, datetime(2026, 10, 29, 23, 36, 0))[1]
    after = dmc.mix(goals, 24, datetime(2026, 10, 30, 0, 36, 0))[1]
    assert before == 4 and after == 4  # nothing completed in that hour, none lost


def test_date_only_record_still_falls_back_to_the_date():
    now = datetime(2026, 10, 30, 0, 36, 0)
    goals = [_goal("g-1-1", "asp-1", completed_date="2026-10-30")]
    assert dmc.mix(goals, 24, now)[1] == 1


def test_record_with_neither_stamp_is_counted_not_dropped():
    now = datetime(2026, 10, 30, 0, 36, 0)
    per, total, no_stamp = dmc.mix([_goal("g-1-1", "asp-1")], 24, now)
    assert total == 0 and no_stamp == 1
