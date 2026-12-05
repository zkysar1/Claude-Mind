"""test_goal_selector_agent_dependent_precondition.py -- .

One goal record, one precondition, a different verdict per EVALUATING agent. A `box_local`
`command_succeeds` precondition whose command reads MIND_AGENT (the selector's own environment names the
agent it runs for, and predicate.py runs the command in that environment) keeps the goal out of that
agent's candidates and lists it as precondition_unmet in that agent's blocked view, while every other
agent is offered it. That is how a recusal ("the agent that launched every ungraded run does not grade
it") is expressed with no new goal field, no selector code and no daemon change: the filter in
collect_candidates and its mirror in collect_blocked evaluate every structured precondition through
predicate.py. What this file pins is that path, per agent, and the symmetry invariant on it (guard-4622):
for each agent the goal is a candidate XOR precondition_unmet-blocked, never both and never neither.

It also pins the hazard the gate command must design around: a precondition whose command cannot run
(here, a missing script) fails for EVERY agent, so a gate has to fail OPEN, not closed.

Pattern: direct module import and synthetic aspirations, as in test_goal_selector_host_pin.py.
"""

from __future__ import annotations

import importlib
import os
import shlex
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so the env cannot
# leak into other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import predicate  # noqa: E402

RECUSED = "alpha"
OTHERS = ["bravo", "echo", "zeta"]


def _goal(gid, **overrides):
    g = {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
         "skill": None, "category": "test"}
    g.update(overrides)
    return g


def _asps(*goals):
    return [{"id": "asp-test", "title": "Test aspiration", "status": "active",
             "scope": "sprint", "goals": list(goals)}]


def _gated(command):
    return _goal("g-gate-01", verification={"preconditions": [
        {"id": "pc-recusal", "type": "command_succeeds", "command": command,
         "box_local": True, "timeout_seconds": 20}]})


@pytest.fixture
def gate(tmp_path, monkeypatch):
    """A gate command that exits 1 for the recused agent and 0 for every other."""
    script = tmp_path / "recusal-gate.sh"
    script.write_text(f'#!/usr/bin/env bash\n[ "${{MIND_AGENT:-}}" = "{RECUSED}" ] && exit 1\nexit 0\n')
    # as_posix, never str: bash eats the backslashes of a Windows path, so the command and the allowlist
    # prefix both take the forward-slash form (guard-581, rb-9699)
    posix = script.as_posix()
    assert shlex.quote(posix) == posix, "the tmp path must be shell-safe for the allowlist prefix"
    monkeypatch.setattr(predicate, "ALLOWED_COMMAND_PREFIXES",
                        predicate.ALLOWED_COMMAND_PREFIXES + (f"bash {tmp_path.as_posix()}/",))
    return f"bash {posix}"


def _as(monkeypatch, agent):
    monkeypatch.setenv("MIND_AGENT", agent)


def _cand_ids(asps):
    return {c["goal"]["id"] for c in gs.collect_candidates(asps, source="world")}


def _blocked(asps):
    return {e["goal_id"]: e for e in gs.collect_blocked(asps)}


def test_the_recused_agent_is_not_offered_the_goal_and_sees_why(monkeypatch, gate):
    _as(monkeypatch, RECUSED)
    asps = _asps(_gated(gate))
    assert "g-gate-01" not in _cand_ids(asps)
    e = _blocked(asps).get("g-gate-01")
    assert e is not None, "dropped from candidates AND absent from blocked: invisible (guard-1698)"
    assert e["block_reason"] == "precondition_unmet"
    assert e["precondition_unmet"] == ["pc-recusal"], "the blocked list must name the gate"
    assert "precondition_unevaluable" not in e, "a recusal is a measurement, not a malformed precondition"


@pytest.mark.parametrize("agent", OTHERS)
def test_every_other_agent_is_offered_the_same_goal(monkeypatch, gate, agent):
    _as(monkeypatch, agent)
    asps = _asps(_gated(gate))
    assert "g-gate-01" in _cand_ids(asps)
    assert "g-gate-01" not in _blocked(asps)


@pytest.mark.parametrize("agent", [RECUSED, *OTHERS])
def test_candidate_xor_blocked_for_every_agent(monkeypatch, gate, agent):
    _as(monkeypatch, agent)
    asps = _asps(_gated(gate))
    in_c, in_b = "g-gate-01" in _cand_ids(asps), "g-gate-01" in _blocked(asps)
    assert in_c is (agent != RECUSED) and in_b is (agent == RECUSED)


def test_the_recusal_is_per_goal_it_does_not_hide_the_recused_agents_other_work(monkeypatch, gate):
    _as(monkeypatch, RECUSED)
    asps = _asps(_gated(gate), _goal("g-free-01"))
    assert _cand_ids(asps) == {"g-free-01"}
    assert set(_blocked(asps)) == {"g-gate-01"}


def test_a_gate_that_cannot_run_hides_the_goal_from_every_agent(monkeypatch, tmp_path):
    """Why a gate must fail OPEN: a missing script is rc 127, which the evaluator reads as a failed check."""
    missing = tmp_path / "no-such-gate.sh"
    monkeypatch.setattr(predicate, "ALLOWED_COMMAND_PREFIXES",
                        predicate.ALLOWED_COMMAND_PREFIXES + (f"bash {tmp_path.as_posix()}/",))
    asps = _asps(_gated(f"bash {missing.as_posix()}"))
    for agent in [RECUSED, *OTHERS]:
        _as(monkeypatch, agent)
        assert "g-gate-01" not in _cand_ids(asps), f"{agent} was offered a goal whose gate could not run"
        assert _blocked(asps)["g-gate-01"]["block_reason"] == "precondition_unmet"
