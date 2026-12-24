""" on the LIVE path: the daemon's Unblock filing runs the circuit breaker.

THE DEFECT. core/scripts/aspirations.py holds the unblock-churn circuit breaker
(_count_resolved_unblocks_for and _escalate_standing_blocker, threshold 3), but
only on the CLI path. aspirations-update-goal.sh is daemon-only, and the daemon's
copy of the step, aspirations_write._file_unblock_inline, filed a fresh Unblock
every cycle with no breaker, so a goal whose narrative defer the capability gate
keeps refusing was never escalated to a tracked standing blocker.
core/scripts/tests/test_unblock_circuit_breaker.py pins only the CLI copy.

The CLI count also adds the agent queue on top of an agent queue already loaded
when the source is agent, and never reads the world queue. The daemon copy
counts the queue that is NOT the current source (other_live), so an agent-source
write sees 2 resolved Unblocks as 2, not 4.

Synthetic in-memory items plus temporary queue files only; no live store.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def aw():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


PARENT = "g-115-149"
GATE_RESULT = {"unblock_title": "Unblock: deploy the probe",
               "unblock_description": "Provision the probe first."}


def _resolved(n, start=0):
    return [{"id": f"g-115-9{start + i:02d}", "title": "Unblock: deploy the probe",
             "status": "completed" if i % 2 == 0 else "skipped",
             "origin_signal": f"unblock:{PARENT}",
             "type": "idea", "category": "framework-maintenance"}
            for i in range(n)]


def _items(n_resolved, parent_extra=None):
    parent = {"id": PARENT, "title": "Some original goal", "status": "pending",
              "category": "framework-maintenance", "type": "idea"}
    parent.update(parent_extra or {})
    return [
        {"id": "asp-001", "title": "Meta", "status": "active",
         "goals": [{"id": "g-001-01", "title": "x", "status": "pending",
                    "category": "meta", "type": "recurring"}]},
        {"id": "asp-115", "title": "Framework health", "status": "active",
         "goals": [parent] + _resolved(n_resolved)},
    ]


def _parent(items):
    return [g for g in items[1]["goals"] if g["id"] == PARENT][0]


def _queue_file(tmp_path, name, goals):
    d = tmp_path / name
    d.mkdir()
    p = d / "aspirations.jsonl"
    p.write_text(json.dumps({"id": "asp-900", "title": "Other", "status": "active",
                             "goals": goals}) + "\n", encoding="utf-8")
    return p


def _file(aw, items, *, agent_dir=None, **other):
    # other_live is passed only when a test names it, so the single-queue
    # cases run against the call shape the daemon used before the breaker.
    return aw._file_unblock_inline(
        items, original_goal_id=PARENT, gate_result=GATE_RESULT,
        original_asp=items[1], agent_dir=agent_dir, route=lambda g: None,
        **other)


def test_three_resolved_unblocks_escalate_parent_and_still_file(aw):
    items = _items(3)
    filed, status, _ = _file(aw, items)
    assert filed is not None, status  # guard-487: never suppress the Unblock
    parent = _parent(items)
    assert parent["blocker_ref"]["external_id"] == f"standing-unblock-churn:{PARENT}"
    assert parent["defer_reason"].startswith("Circuit breaker:")
    assert parent.get("defer_reason_set_at")


def test_two_resolved_unblocks_do_not_escalate(aw):
    items = _items(2)
    filed, status, _ = _file(aw, items)
    assert filed is not None, status
    assert "blocker_ref" not in _parent(items)
    assert "defer_reason" not in _parent(items)


def test_existing_blocker_ref_is_kept(aw):
    ref = {"type": "infrastructure", "external_id": "already-tracked"}
    items = _items(5, {"blocker_ref": ref})
    filed, status, _ = _file(aw, items)
    assert filed is not None, status
    assert _parent(items)["blocker_ref"] == ref
    assert "defer_reason" not in _parent(items)


def test_other_queue_resolved_unblocks_count(aw, tmp_path):
    # Current source holds 2, the other queue 1: three in all.
    other = _queue_file(tmp_path, "world", _resolved(1, start=50))
    items = _items(2)
    filed, status, _ = _file(aw, items, other_live=other)
    assert filed is not None, status
    assert _parent(items)["blocker_ref"]["external_id"] == f"standing-unblock-churn:{PARENT}"


def test_agent_source_does_not_count_its_own_queue_twice(aw, tmp_path):
    # Agent-source write: items ARE the agent queue (2 resolved); the other
    # queue is the world one (none). The agent file must not be re-added.
    agent_live = _queue_file(tmp_path, "agent", _resolved(2))
    world_live = _queue_file(tmp_path, "world", [])
    items = _items(2)
    filed, status, _ = _file(aw, items, agent_dir=agent_live.parent, other_live=world_live)
    assert filed is not None, status
    assert "blocker_ref" not in _parent(items)


def test_unreadable_other_queue_fails_open(aw, tmp_path):
    bad = tmp_path / "bad" / "aspirations.jsonl"
    bad.parent.mkdir()
    bad.write_text("{not json\n", encoding="utf-8")
    items = _items(2)
    filed, status, _ = _file(aw, items, other_live=bad)
    assert filed is not None, status
    assert "blocker_ref" not in _parent(items)


def test_other_queue_is_the_one_the_source_is_not(aw, tmp_path):
    from types import SimpleNamespace
    ctx = SimpleNamespace(paths=SimpleNamespace(world=tmp_path / "w", agent=tmp_path / "a"))
    assert aw._other_queue_live(ctx, "world") == tmp_path / "a" / "aspirations.jsonl"
    assert aw._other_queue_live(ctx, "agent") == tmp_path / "w" / "aspirations.jsonl"
    ctx.paths.agent = None
    assert aw._other_queue_live(ctx, "world") is None
