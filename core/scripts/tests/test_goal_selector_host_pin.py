"""test_goal_selector_host_pin.py -- .

A goal carrying a `host_is` precondition is offered to Bodies on the pinned box
and to no other. The selector needs no host-specific code for this: the filter in
collect_candidates and its mirror in collect_blocked evaluate every structured
precondition through predicate.py, so registering the type is what honours it.
What this file pins is the SYMMETRY invariant on that path (guard-4622): on every
box the goal is a candidate XOR precondition_unmet-blocked, never both and never
neither, and an unpinned goal in the same aspiration is unaffected.

Pattern: direct module import and synthetic aspirations, as in
test_goal_selector_intended_agent_inverse.py.
"""

from __future__ import annotations

import importlib
import os
import socket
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

import _session_telemetry  # noqa: E402

PINNED_BOX = "zc-05"
PIN = {"id": f"pc-host-{PINNED_BOX}", "type": "host_is", "host": PINNED_BOX,
       "box_local": True}


def _goal(gid, **overrides):
    g = {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
         "skill": None, "category": "test"}
    g.update(overrides)
    return g


def _asps(*goals):
    return [{"id": "asp-test", "title": "Test aspiration", "status": "active",
             "scope": "sprint", "goals": list(goals)}]


def _on_box(monkeypatch, name):
    """Both identities a pin may match (predicate._eval_host_is), so a pin naming
    a real box cannot pass here just because the test runs on that box."""
    monkeypatch.setattr(_session_telemetry, "_machine_id", lambda: name)
    monkeypatch.setattr(socket, "gethostname", lambda: name)


def _cand_ids(asps):
    return {c["goal"]["id"] for c in gs.collect_candidates(asps, source="world")}


def _blocked(asps):
    return {e["goal_id"]: e for e in gs.collect_blocked(asps)}


def test_the_pinned_box_is_offered_the_goal(monkeypatch):
    _on_box(monkeypatch, PINNED_BOX)
    asps = _asps(_goal("g-pin-01", verification={"preconditions": [dict(PIN)]}))
    assert "g-pin-01" in _cand_ids(asps)
    assert "g-pin-01" not in _blocked(asps)


def test_another_box_is_not_offered_the_goal_and_sees_why(monkeypatch):
    _on_box(monkeypatch, "cc-15")
    asps = _asps(_goal("g-pin-01", verification={"preconditions": [dict(PIN)]}))
    assert "g-pin-01" not in _cand_ids(asps)
    e = _blocked(asps).get("g-pin-01")
    assert e is not None, "dropped from candidates AND absent from blocked: invisible (guard-1698)"
    assert e["block_reason"] == "precondition_unmet"
    assert e["precondition_unmet"] == [f"pc-host-{PINNED_BOX}"], "the blocked list must name the pin"
    assert "precondition_unevaluable" not in e, "a host mismatch is a measurement, not a malformed pin"
    assert isinstance(e.get("blocker_ref"), dict), "quiescence C2 needs a dict ref (B7 churn)"


@pytest.mark.parametrize("here,on_pinned_box", [
    (PINNED_BOX, True), (PINNED_BOX.upper(), True), ("cc-15", False), ("unknown", False)])
def test_candidate_xor_blocked_on_every_box(monkeypatch, here, on_pinned_box):
    _on_box(monkeypatch, here)
    asps = _asps(_goal("g-pin-01", verification={"preconditions": [dict(PIN)]}))
    in_c, in_b = "g-pin-01" in _cand_ids(asps), "g-pin-01" in _blocked(asps)
    assert in_c is on_pinned_box and in_b is (not on_pinned_box)


def test_an_unpinned_goal_beside_a_pinned_one_is_offered_on_every_box(monkeypatch):
    """The pin is per goal. It must not hide its neighbours on a box it excludes."""
    _on_box(monkeypatch, "cc-15")
    asps = _asps(_goal("g-pin-01", verification={"preconditions": [dict(PIN)]}),
                 _goal("g-free-01"),
                 _goal("g-free-02", verification={"preconditions": []}))
    ids = _cand_ids(asps)
    assert ids == {"g-free-01", "g-free-02"}, ids
    assert set(_blocked(asps)) == {"g-pin-01"}


def test_a_pin_naming_no_box_is_permanently_blocked_and_flagged(monkeypatch):
    """A malformed pin must never read as 'this is the box': it stays out of every
    box's candidates, and the blocked list marks it unevaluable (fix the predicate)."""
    _on_box(monkeypatch, PINNED_BOX)
    asps = _asps(_goal("g-bad-01", verification={"preconditions": [
        {"id": "pc-host-bad", "type": "host_is"}]}))
    assert "g-bad-01" not in _cand_ids(asps)
    e = _blocked(asps)["g-bad-01"]
    assert e["precondition_unevaluable"] == ["pc-host-bad"]
