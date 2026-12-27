#!/usr/bin/env python3
"""A goal a Body released not-due ranks behind every other row ().

THE DEFECT (measured over the claim gate's firings in the 48 h to 2026-12-24T23:40Z). Every
worker's select walk drops a row carrying `not_due_release_at`, but the ranking kept it where
its score put it, often first. Each walk's claim of the next row then counted as an override
over a goal nobody may take: 507 of 1822 overrides had a top with a not-due release in the
12 h before.

THE FIX. cmd_select sets those rows aside before the drain lane and the policy hoists, and
puts them back behind the ranking before the scorer verdict is written.

HOW THESE RUN: the real cmd_select through the hermetic harness of the deadline-floor tests
(stores, exploration and live-state readers stubbed; only the score is pinned). No store is
read and nothing outside tmp_path is written.
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import test_goal_selector_deadline_floor as dl  # noqa: E402

QUEUE = [("g-top", "asp-115", 10.0, "HIGH"),
         ("g-next", "asp-115", 6.0, "MEDIUM"),
         ("g-low", "asp-115", 4.0, "MEDIUM")]


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """The deadline-floor harness's own fences: no live roster, role signals, directives or utility scorer."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    monkeypatch.setattr(dl.gs, "_reducer_policy_inputs", lambda agent_dir: dl.WORKER)
    monkeypatch.setattr(dl.gs, "load_strategic_focus",
                        lambda: {"aspirations": set(), "weight": 1.0})
    monkeypatch.setitem(dl.gs.IAUS_CONFIG, "use_iaus", False)


def _released_not_due(hours_ago=1.0):
    at = datetime.datetime.now() - datetime.timedelta(hours=hours_ago)
    return {"release_negatives": [{"box": "box-a", "agent": "alpha", "kind": "not-due",
                                   "reason": "r", "at": at.strftime("%Y-%m-%dT%H:%M:%S")}]}


def _ids(rows):
    return [r["goal_id"] for r in rows]


def _verdict_top(agent_dir):
    path = agent_dir / "session" / "scorer-verdict.json"
    return json.loads(path.read_text(encoding="utf-8"))["top_goal_id"]


def test_a_held_top_ranks_last_and_the_verdict_names_the_next_row(monkeypatch, tmp_path, capsys):
    extra = {"g-top": dict(_released_not_due(), progress_note="p")}
    emitted, _, agent_dir = dl._select(monkeypatch, tmp_path, capsys, QUEUE, {}, extra=extra)
    assert _ids(emitted) == ["g-next", "g-low", "g-top"]
    assert emitted[-1]["not_due_release_at"]
    assert emitted[-1]["score"] == 10.0          # reordered, not rescored
    assert "progress_note" not in emitted[-1]    # the in-process field never reaches stdout
    assert _verdict_top(agent_dir) == "g-next"


def test_control_without_the_release_the_same_queue_keeps_its_order(monkeypatch, tmp_path, capsys):
    """POSITIVE CONTROL: the release is what moves the row above, not the harness."""
    emitted, _, agent_dir = dl._select(monkeypatch, tmp_path, capsys, QUEUE, {})
    assert _ids(emitted) == ["g-top", "g-next", "g-low"]
    assert _verdict_top(agent_dir) == "g-top"


def test_a_release_older_than_the_hold_keeps_the_top(monkeypatch, tmp_path, capsys):
    emitted, _, agent_dir = dl._select(monkeypatch, tmp_path, capsys, QUEUE, {},
                                       extra={"g-top": _released_not_due(hours_ago=13)})
    assert _ids(emitted) == ["g-top", "g-next", "g-low"]
    assert _verdict_top(agent_dir) == "g-top"


def test_a_held_deadline_row_is_neither_hoisted_nor_yielded_to(monkeypatch, tmp_path, capsys):
    """The deadline floor lifts g-due, the walk could not take it, so the directive lane's
    floor runs as if it were not there, where it yields to the same row when it is takeable."""
    dl._pin_lane(monkeypatch)
    emitted, err, agent_dir = dl._select(monkeypatch, tmp_path, capsys, dl.QUEUE,
                                         {"g-due": dl._iso(1)},
                                         extra={"g-due": _released_not_due()})
    assert _ids(emitted) == ["g-lane", "g-top", "g-due"]
    assert "STRATEGIC-FOCUS FLOOR" in err
    assert _verdict_top(agent_dir) == "g-lane"


def test_with_every_row_held_nothing_is_taken_out(monkeypatch, tmp_path, capsys):
    extra = {gid: _released_not_due() for gid, *_ in QUEUE}
    emitted, _, agent_dir = dl._select(monkeypatch, tmp_path, capsys, QUEUE, {}, extra=extra)
    assert _ids(emitted) == ["g-top", "g-next", "g-low"]
    assert _verdict_top(agent_dir) == "g-top"
