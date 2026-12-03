""" item 4: intake exempts decomposition:<goal> only while <goal> reads decomposed.

Any other decomposition: filing routes like a residual: one: the label earns no exemption,
so the rest of the §3 table decides. A park origin under intake pressure then parks it as
a candidate, which is where the difference shows (neither list holds the head today, so
these tests put it in park_origins to make the verdict observable).

Hermetic: a tmp world dir with a one-aspiration queue, no daemon.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent))

from gates import intake_route as ir  # noqa: E402

EXEMPT = frozenset({"decomposition", "unblock"})
PRESSURED = {"enabled": True, "candidate_origins": frozenset({"idea"}),
             "exempt_origins": EXEMPT, "park_origins": frozenset({"decomposition"}),
             "pressured": True}


def _route(parent_status, **goal):
    g = {"title": "t", "origin_signal": "decomposition:g-1-1", **goal}
    return ir.route_intake(g, config=PRESSURED, user_context=False,
                           parent_status=parent_status)


def test_a_decomposed_parent_keeps_the_exemption():
    assert _route("decomposed") == "pending"


@pytest.mark.parametrize("status", ["in-progress", "pending", "completed", "skipped",
                                    ir.UNREADABLE_PARENT])
def test_any_other_parent_status_takes_the_exemption_away(status):
    assert _route(status) == "candidate"


def test_an_unread_parent_keeps_the_exemption():
    # parent_status None = not read: the direct callers of route_intake are unchanged
    assert _route(None) == "pending"


def test_a_high_priority_filing_stays_pending_without_the_exemption():
    assert _route("in-progress", priority="HIGH") == "pending"


def test_other_exempt_heads_ignore_the_parent_status():
    g = {"title": "t", "origin_signal": "unblock:g-1-1"}
    assert ir.route_intake(g, config=PRESSURED, user_context=False,
                           parent_status="in-progress") == "pending"


def _world(tmp_path, status):
    (tmp_path / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-1", "status": "active",
        "goals": [{"id": "g-1-1", "status": status}]}) + "\n")
    return {**PRESSURED, "world_dir": str(tmp_path)}


@pytest.mark.parametrize("status,verdict", [("decomposed", "pending"),
                                            ("in-progress", "candidate")])
def test_apply_reads_the_parent_from_the_world_queue(tmp_path, status, verdict):
    goal = {"title": "t", "origin_signal": "decomposition:g-1-1"}
    got = ir.apply(goal, config=_world(tmp_path, status), source="world", agent_name="alpha")
    assert got == verdict
    assert goal.get("status") == ("candidate" if verdict == "candidate" else None)


def test_apply_with_a_parent_in_no_queue_takes_the_exemption_away(tmp_path):
    cfg = _world(tmp_path, "decomposed")
    goal = {"title": "t", "origin_signal": "decomposition:g-9-9"}
    assert ir.apply(goal, config=cfg, source="world", agent_name="alpha") == "candidate"


def test_apply_reads_nothing_for_a_head_that_is_not_a_decomposition(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("parent_goal_status must not run for this head")
    monkeypatch.setattr(ir, "parent_goal_status", boom)
    goal = {"title": "t", "origin_signal": "unblock:g-1-1"}
    assert ir.apply(goal, config=_world(tmp_path, "pending"), source="world",
                    agent_name="alpha") == "pending"


def test_apply_with_the_flag_off_reads_nothing(monkeypatch):
    monkeypatch.setattr(ir, "parent_goal_status",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("read")))
    goal = {"title": "t", "origin_signal": "decomposition:g-1-1"}
    assert ir.apply(goal, config=ir.OFF, source="world", agent_name="alpha") == "pending"


def test_an_unreadable_queue_file_reads_as_an_unreadable_parent(tmp_path):
    cfg = {**PRESSURED, "world_dir": str(tmp_path)}   # no aspirations.jsonl at all
    assert ir.parent_goal_status("g-1-1", cfg, None) == ir.UNREADABLE_PARENT
