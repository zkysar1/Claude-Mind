#!/usr/bin/env python3
"""Test for gates.defer_names_goal ().

Reproduces the g-391-05 / g-391-11 shape: a precondition_unmet defer that names
another goal id as a dependency, but writes the wait as prose instead of a
blocked_by edge. The cycle checker cannot see the loop.

Mutation-proven: the test asserts the advisory message names the goal ids and
points to blocked_by. Removing the gate (or breaking the prefix check) would
cause the test to fail.
"""
import sys
from pathlib import Path

# Add core/scripts to path so we can import the gate module.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates.defer_names_goal import evaluate, MESSAGE_PREFIX


def test_precondition_unmet_naming_goal_warns():
    """A precondition_unmet defer that names another goal id fires the advisory."""
    goal_id = "g-391-05"
    defer_text = "precondition_unmet: asp-391 legs L1-L3 (g-391-11) not terminal"
    result = evaluate(goal_id, defer_text)
    assert result["warn"] is True, "advisory should warn on precondition_unmet naming a goal"
    assert "g-391-11" in result["named"], "named list should include g-391-11"
    assert MESSAGE_PREFIX in result["message"], "message should carry the advisory prefix"
    assert "blocked_by" in result["message"], "message should point to blocked_by"
    assert goal_id in result["message"], "message should name the deferring goal"


def test_precondition_unmet_without_goal_id_silent():
    """A precondition_unmet defer that names no goal id is silent."""
    goal_id = "g-378-17406"
    defer_text = "precondition_unmet: waiting for external approval"
    result = evaluate(goal_id, defer_text)
    assert result["warn"] is False, "no goal id named — advisory should be silent"
    assert result["message"] is None, "no message when silent"


def test_non_precondition_prefix_silent():
    """A defer that does not start with precondition_unmet: is silent."""
    goal_id = "g-115-12345"
    defer_text = "waiting_on: some other condition"
    result = evaluate(goal_id, defer_text)
    assert result["warn"] is False, "non-precondition_unmet prefix — advisory should be silent"


def test_self_reference_excluded():
    """A defer that names its OWN goal id is silent (not a dependency)."""
    goal_id = "g-378-17406"
    defer_text = "precondition_unmet: waiting for g-378-17406 to complete"
    result = evaluate(goal_id, defer_text)
    # The role-aware extractor should exclude self-references.
    assert result["warn"] is False, "self-reference should be excluded"


def test_multiple_goal_ids_all_named():
    """A defer naming multiple goal ids lists all of them."""
    goal_id = "g-391-05"
    defer_text = "precondition_unmet: legs L1-L3 (g-391-06, g-391-07, g-391-08) not terminal"
    result = evaluate(goal_id, defer_text)
    assert result["warn"] is True
    assert "g-391-06" in result["named"]
    assert "g-391-07" in result["named"]
    assert "g-391-08" in result["named"]
    assert len(result["named"]) >= 3, "all named goals should be listed"


# --- CYCLE detection () -----------------------------------------
# The  /  shape: A defers with prose naming B; B's
# blocked_by already holds A. The two writes form a wait loop the cycle
# checker cannot see (it reads blocked_by edges, not defer text).


def test_cycle_named_goal_blocked_by_already_holds_deferrer():
    """B's blocked_by holds A; defer on A naming B fires the CYCLE message."""
    from gates.defer_names_goal import CYCLE_MARKER
    goal_id = "g-391-352"
    named = "g-391-337"
    goal_index = {
        goal_id: {"id": goal_id, "status": "in-progress"},
        named: {"id": named, "status": "blocked", "blocked_by": [goal_id]},
    }
    defer_text = f"precondition_unmet: waiting for {named} to complete"
    result = evaluate(goal_id, defer_text, goal_index)
    assert result["warn"] is True
    assert result["cycle"] is True, "cross-field cycle must be flagged"
    assert named in result["cycle_with"]
    assert CYCLE_MARKER in result["message"], "message must carry the CYCLE marker"
    assert goal_id in result["message"] and named in result["message"], \
        "message must name both sides of the cycle"


def test_control_non_cycle_named_goal_stays_advisory():
    """Named goal does NOT wait on the deferrer: original advisory, no cycle."""
    from gates.defer_names_goal import MESSAGE_PREFIX
    goal_id = "g-391-05"
    named = "g-391-11"
    goal_index = {
        goal_id: {"id": goal_id, "status": "in-progress"},
        named: {"id": named, "status": "pending", "blocked_by": ["g-115-9999"]},
    }
    defer_text = f"precondition_unmet: legs L1-L3 ({named}) not terminal"
    result = evaluate(goal_id, defer_text, goal_index)
    assert result["warn"] is True
    assert result["cycle"] is False, "no cycle — the named goal waits on someone else"
    assert result["cycle_with"] == []
    assert MESSAGE_PREFIX in result["message"], "control must keep the prose advisory"
    assert named in result["named"]


def test_cycle_transitive_through_blocked_by_chain():
    """A names B; B blocked_by C; C blocked_by A — transitive closure cycle."""
    from gates.defer_names_goal import CYCLE_MARKER
    goal_id = "g-1-1"
    goal_index = {
        goal_id: {"id": goal_id, "status": "in-progress"},
        "g-1-2": {"id": "g-1-2", "status": "blocked", "blocked_by": ["g-1-3"]},
        "g-1-3": {"id": "g-1-3", "status": "blocked", "blocked_by": [goal_id]},
    }
    defer_text = "precondition_unmet: waiting for g-1-2"
    result = evaluate(goal_id, defer_text, goal_index)
    assert result["cycle"] is True, "transitive closure must still see the loop"
    assert "g-1-2" in result["cycle_with"]
    assert CYCLE_MARKER in result["message"]


def test_cycle_terminal_goal_breaks_the_chain():
    """B completed with a stale blocked_by [A]: history, not a live cycle."""
    from gates.defer_names_goal import MESSAGE_PREFIX
    goal_id = "g-1-1"
    goal_index = {
        goal_id: {"id": goal_id, "status": "in-progress"},
        "g-1-2": {"id": "g-1-2", "status": "completed", "blocked_by": [goal_id]},
    }
    defer_text = "precondition_unmet: waiting for g-1-2"
    result = evaluate(goal_id, defer_text, goal_index)
    assert result["cycle"] is False, "terminal goals cannot be waiting — no cycle"
    assert result["warn"] is True, "still a prose-wait advisory"
    assert MESSAGE_PREFIX in result["message"]


def test_cycle_absent_named_goal_degrades_to_advisory():
    """Named goal not in the index: absence is ignorance, not a cycle."""
    goal_id = "g-1-1"
    goal_index = {goal_id: {"id": goal_id, "status": "in-progress"}}
    defer_text = "precondition_unmet: waiting for g-999-9999"
    result = evaluate(goal_id, defer_text, goal_index)
    assert result["cycle"] is False, "unknown goal cannot be proven cyclic"
    assert result["warn"] is True, "prose advisory still applies"


def test_no_goal_index_degrades_to_original_advisory():
    """Backward compat: evaluate(goal_id, text) with no index = original behavior."""
    goal_id = "g-391-05"
    defer_text = "precondition_unmet: legs L1-L3 (g-391-11) not terminal"
    result = evaluate(goal_id, defer_text)
    assert result["warn"] is True
    assert result.get("cycle") is False
    assert "g-391-11" in result["named"]


def test_goal_index_for_reads_live_stores(tmp_path):
    """goal_index_for builds {id: goal} from world + agent queues, skipping archives."""
    import json
    from gates.defer_names_goal import goal_index_for
    world = tmp_path / "world"
    agents = tmp_path / "agents"
    world.mkdir()
    agents.mkdir()
    (agents / "alpha").mkdir()
    (world / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-1", "goals": [
            {"id": "g-1-1", "status": "in-progress"},
            {"id": "g-1-2", "status": "blocked", "blocked_by": ["g-1-1"]},
        ]}) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text(
        json.dumps({"id": "asp-1", "goals": [
            {"id": "g-1-archived", "status": "completed"},
        ]}) + "\n", encoding="utf-8")
    (agents / "alpha" / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-2", "goals": [
            {"id": "g-2-1", "status": "pending"},
        ]}) + "\n", encoding="utf-8")
    index = goal_index_for(world, agents)
    assert index.get("g-1-1") is not None
    assert index.get("g-1-2") is not None
    assert index.get("g-2-1") is not None, "agent queue must be swept"
    assert "g-1-archived" not in index, "archive must not be read"


if __name__ == "__main__":
    test_precondition_unmet_naming_goal_warns()
    test_precondition_unmet_without_goal_id_silent()
    test_non_precondition_prefix_silent()
    test_self_reference_excluded()
    test_multiple_goal_ids_all_named()
    print("All tests passed.")