"""test_goal_selector_critical_blocker_surface_graph.py --  regression.

The critical_blocker_surface criterion used to read the STATIC
world/team-state.yaml critical_blockers[] snapshot, written only by
team-state-session-end.py at session end -- a path a perpetual loop seldom
reaches -- so the term read 0 on every live row even when high-downstream roots
existed. g-306-828 moved the census to SELECT TIME: apply_critical_blocker_surface
counts the live, non-terminal dependents of each scored goal from the dependency
graph (the same edges apply_fan_in_boost reads) and writes the term through the
SAME compute_critical_blocker_surface decision rule.

This test is the LIVE POSITIVE CONTROL the goal asks for: a fixture graph with a
3-dependent root that IS in the scored pool must produce a nonzero term, and a
row with no dependents must stay at 0.0. It exercises the wiring (census ->
apply -> term), not just the pure rule.

Pattern mirrors test_goal_selector_weights_contract.py: import the module and
call the functions directly. No subprocess, no file I/O.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

CFG = {"enabled": True, "min_downstream": 3, "downstream_cap": 10}


def _asp(goals):
    return {"id": "asp-t", "status": "active", "goals": goals}


def _goal(gid, blocked_by=None, status="pending", verification=None, depends_on=None):
    g = {"id": gid, "title": f"goal {gid}", "status": status, "priority": "MEDIUM"}
    if blocked_by:
        g["blocked_by"] = blocked_by
    if verification is not None:
        g["verification"] = verification
    if depends_on is not None:
        g["depends_on"] = depends_on
    return g


def _row(gid, source="world"):
    return {"goal_id": gid, "source": source, "score": 10.0, "raw": {}, "breakdown": {}}


def test_census_counts_live_dependents_of_a_scored_root():
    """Positive control: a root in the scored pool with 3 live dependents is
    counted by the graph census (g-306-828)."""
    world = [_asp([
        _goal("g-root", status="pending"),
        _goal("g-d1", blocked_by=["g-root"]),
        _goal("g-d2", blocked_by=["g-root"]),
        _goal("g-d3", blocked_by=["g-root"]),
    ])]
    scored = [_row("g-root"), _row("g-other")]
    census = gs.critical_blocker_graph_census(world, [], scored)
    assert census.get("g-root") == 3, f"expected g-root=3, got {census}"
    assert "g-other" not in census, "a goal nothing depends on must not appear"


def test_census_ignores_terminal_dependents():
    """Decay is structural: a COMPLETED dependent is not counted."""
    world = [_asp([
        _goal("g-root"),
        _goal("g-d1", blocked_by=["g-root"], status="completed"),
        _goal("g-d2", blocked_by=["g-root"]),
    ])]
    scored = [_row("g-root")]
    census = gs.critical_blocker_graph_census(world, [], scored)
    assert census.get("g-root") == 1, f"completed dependent must not count, got {census}"


def test_census_reads_goal_completed_after_edges():
    """The second edge field: a goal_completed_after precondition names the
    blocker with a STRING goal_id and is counted (g-115-11884 shape)."""
    world = [_asp([
        _goal("g-root"),
        _goal("g-d1", verification={"preconditions": [
            {"type": "goal_completed_after", "goal_id": "g-root", "after_ref": "x"}]}),
        _goal("g-d2", verification={"preconditions": [
            {"type": "goal_completed_after", "goal_id": "g-root", "after_ref": "y"}]}),
        _goal("g-d3", verification={"preconditions": [
            {"type": "goal_completed_after", "goal_id": "g-root", "after_ref": "z"}]}),
    ])]
    scored = [_row("g-root")]
    census = gs.critical_blocker_graph_census(world, [], scored)
    assert census.get("g-root") == 3, f"gca edges must count, got {census}"


def test_census_never_reads_depends_on():
    """guard-4554: depends_on values are DICTS; a dependent sequenced only by
    depends_on is NOT a census edge (it would raise on a set union if read)."""
    world = [_asp([
        _goal("g-root"),
        _goal("g-d1", depends_on=[{"goal_id": "g-root", "expects": "x"}]),
        _goal("g-d2", depends_on=[{"goal_id": "g-root", "expects": "y"}]),
        _goal("g-d3", depends_on=[{"goal_id": "g-root", "expects": "z"}]),
    ])]
    scored = [_row("g-root")]
    census = gs.critical_blocker_graph_census(world, [], scored)
    assert "g-root" not in census, f"depends_on must never be read, got {census}"


def test_apply_writes_nonzero_term_on_a_3_dependent_root():
    """THE live positive control for outcome 1: a selectable root with 3
    downstream goals gets a nonzero critical_blocker_surface through the wiring
    (census -> apply -> term), not just the pure rule."""
    world = [_asp([
        _goal("g-root", status="pending"),
        _goal("g-d1", blocked_by=["g-root"]),
        _goal("g-d2", blocked_by=["g-root"]),
        _goal("g-d3", blocked_by=["g-root"]),
    ])]
    scored = [_row("g-root")]
    gs.apply_critical_blocker_surface(scored, world, [], CFG)
    term = scored[0]["raw"]["critical_blocker_surface"]
    assert term == 0.3, f"3 dependents / cap 10 must score 0.3, got {term}"
    assert scored[0]["raw"]["critical_blocker_dependents"] == 3


def test_apply_stays_zero_on_a_row_with_no_dependents():
    """No-regression: a goal nothing depends on keeps the term at 0.0 and is
    recorded as such (auditable, not a silent zero)."""
    world = [_asp([_goal("g-lonely")])]
    scored = [_row("g-lonely")]
    gs.apply_critical_blocker_surface(scored, world, [], CFG)
    assert scored[0]["raw"]["critical_blocker_surface"] == 0.0
    assert scored[0]["raw"]["critical_blocker_dependents"] == 0


def test_apply_below_floor_stays_zero():
    """min_downstream floor: 2 dependents (< 3) score 0.0, exactly as the pure
    rule and the old snapshot read did."""
    world = [_asp([
        _goal("g-root"),
        _goal("g-d1", blocked_by=["g-root"]),
        _goal("g-d2", blocked_by=["g-root"]),
    ])]
    scored = [_row("g-root")]
    gs.apply_critical_blocker_surface(scored, world, [], CFG)
    assert scored[0]["raw"]["critical_blocker_surface"] == 0.0
    assert scored[0]["raw"]["critical_blocker_dependents"] == 2


def test_apply_disabled_writes_zero_for_every_row():
    """Config gate: disabled -> every row 0.0, term still present (known
    criterion), census not consulted."""
    world = [_asp([
        _goal("g-root"),
        _goal("g-d1", blocked_by=["g-root"]),
        _goal("g-d2", blocked_by=["g-root"]),
        _goal("g-d3", blocked_by=["g-root"]),
    ])]
    scored = [_row("g-root"), _row("g-other")]
    gs.apply_critical_blocker_surface(scored, world, [], {"enabled": False})
    for s in scored:
        assert s["raw"]["critical_blocker_surface"] == 0.0
        assert "critical_blocker_dependents" not in s["raw"] or \
            s["raw"]["critical_blocker_dependents"] == 0


def test_apply_cap_clamps_at_one():
    """downstream_cap: 15 dependents / cap 10 clamps to 1.0 (same rule as the
    pure compute, proven through the wiring)."""
    dependents = [_goal(f"g-d{i}", blocked_by=["g-root"]) for i in range(15)]
    world = [_asp([_goal("g-root")] + dependents)]
    scored = [_row("g-root")]
    gs.apply_critical_blocker_surface(scored, world, [], CFG)
    assert scored[0]["raw"]["critical_blocker_surface"] == 1.0
    assert scored[0]["raw"]["critical_blocker_dependents"] == 15


def test_census_fail_open_on_malformed_input():
    """Fail-open contract: malformed queues / scored never raise."""
    assert gs.critical_blocker_graph_census(None, None, None) == {}
    assert gs.critical_blocker_graph_census([], [], []) == {}
    assert gs.critical_blocker_graph_census([{"status": "active", "goals": ["bad"]}],
                                            [], [_row("g-x")]) == {}


def test_score_goal_still_emits_the_placeholder_key():
    """The weighted-sum/breakdown reads never KeyError: score_goal keeps the
    0.0 placeholder (the pass overwrites it afterwards)."""
    goal = {"id": "g-x", "title": "t", "status": "pending", "priority": "MEDIUM",
            "participants": ["agent"]}
    cand = {"goal": goal, "aspiration": {"id": "asp-t"}, "source": "world"}
    raw = gs.score_goal(cand, {}, [], [])["raw"]
    assert raw["critical_blocker_surface"] == 0.0


if __name__ == "__main__":
    test_census_counts_live_dependents_of_a_scored_root()
    test_census_ignores_terminal_dependents()
    test_census_reads_goal_completed_after_edges()
    test_census_never_reads_depends_on()
    test_apply_writes_nonzero_term_on_a_3_dependent_root()
    test_apply_stays_zero_on_a_row_with_no_dependents()
    test_apply_below_floor_stays_zero()
    test_apply_disabled_writes_zero_for_every_row()
    test_apply_cap_clamps_at_one()
    test_census_fail_open_on_malformed_input()
    test_score_goal_still_emits_the_placeholder_key()
    print("All g-306-828 critical_blocker_surface graph cases verified.")