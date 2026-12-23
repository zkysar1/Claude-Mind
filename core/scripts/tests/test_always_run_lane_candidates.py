"""The seam behind `always-run-lane.py --candidates-only` (): the list goal-selector
writes is the list the lane reads.

test_always_run_lane.py hands the lane a hand-built record. Here the REAL cmd_select puts the
same goals through its own gates and leaves its own record, so a key renamed on one side, a
list cut to the top 5 or a record that does not name its session fails here (guard-1220).
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_goal_selector_deadline_floor import (  # noqa: E402,F401  (the harness is shared)
    _hermetic, _select, gs)

_spec = importlib.util.spec_from_file_location(
    "always_run_lane_seam", TESTS.parent / "always-run-lane.py")
arl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arl)


def _at(hours):
    return (datetime.now() + timedelta(hours=hours)).strftime(arl.TS_FMT)


LANE = {"recurring": True, "interval_hours": 36, "dispatch_lane": arl.LANE}
HOLDS = {
    "a deferred_until": lambda: {"deferred_until": _at(240)},
    "a stored precondition": lambda: {"verification": {"preconditions": [
        {"type": "after_time", "anchor": _at(240), "delay_seconds": 0}]}},
}
# Six plain goals outrank the lane goals, so neither can be read off the record's top_5.
SPECS = [(f"g-plain-{i}", "asp-1", 20.0 - i, "MEDIUM") for i in range(6)] + [
    ("g-next", "asp-1", 2.0, "MEDIUM"), ("g-held", "asp-1", 1.0, "MEDIUM")]


def _read_by_the_lane(monkeypatch, capsys, agent_dir, *flags, sid="sid-a"):
    """The lane's main over the records the selector just read and the file it just wrote."""
    goals = [dict(g, source="world") for a in gs.read_jsonl(gs.WORLD_ASP_PATH) for g in a["goals"]]
    monkeypatch.setattr(arl, "_query", lambda value, field="dispatch_lane": [
        g for g in goals if g.get(field) == value])
    monkeypatch.setattr(arl, "_state_path", lambda agent: agent_dir / "session" / arl.STATE_FILE)
    monkeypatch.setenv("MIND_SID", sid)
    assert arl.main(["--agent", "alpha", *flags]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def selected(monkeypatch, tmp_path, capsys):
    """One real selector run of session sid-a, the more overdue lane goal held -> its agent dir."""
    def _run(hold="a deferred_until"):
        monkeypatch.setattr(gs, "BODY_SID", "sid-a")
        emitted, _, agent_dir = _select(monkeypatch, tmp_path, capsys, SPECS, {}, extra={
            "g-held": dict(LANE, lastAchievedAt=_at(-90), **HOLDS[hold]()),
            "g-next": dict(LANE, lastAchievedAt=_at(-45))})
        ids = [r["goal_id"] for r in emitted]
        assert "g-held" not in ids and ids.index("g-next") >= 5, ids
        return agent_dir
    return _run


@pytest.mark.parametrize("hold", sorted(HOLDS))
def test_the_goal_the_selector_holds_leaves_the_pin_to_the_next(selected, monkeypatch, capsys,
                                                                hold):
    agent_dir = selected(hold)
    assert _read_by_the_lane(monkeypatch, capsys, agent_dir)["pin"] == "g-held"
    out = _read_by_the_lane(monkeypatch, capsys, agent_dir, "--candidates-only")
    assert out["pin"] == "g-next" and out["held"] == ["g-held"], out


def test_another_sessions_selector_run_is_not_this_sessions_list(selected, monkeypatch, capsys):
    out = _read_by_the_lane(monkeypatch, capsys, selected(), "--candidates-only", sid="sid-b")
    assert out["pin"] == "g-held" and "not from this session" in out["candidates_error"], out


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="no tzset on this platform")
def test_the_record_is_aged_on_the_clock_its_writer_used(selected, monkeypatch, capsys):
    """goal-selector stamps `ts` with the local clock. Aged against UTC, every record would look
    hours old, or from the future, on a box whose local time is not UTC."""
    monkeypatch.setenv("TZ", "Etc/GMT+8")
    time.tzset()
    try:
        out = _read_by_the_lane(monkeypatch, capsys, selected(), "--candidates-only")
        assert out["pin"] == "g-next", out
    finally:
        monkeypatch.undo()
        time.tzset()
