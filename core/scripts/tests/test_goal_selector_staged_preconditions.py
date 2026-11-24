"""test_goal_selector_staged_preconditions.py -- .

collect_candidates used to evaluate every goal's structured preconditions inline, one goal at a
time, BEFORE its cheap participants / routing / capability filters. Measured 2026-11-22 on the
worker Bodies, that evaluation (command_succeeds subprocesses) was 66-99% of the selector's wall
time. It is now staged: the cheap filters run first, identical precondition lists (ignoring each
predicate's own `id`) are evaluated once, and distinct lists run on a small thread pool.

What this file pins: the candidate set and its ORDER are what the old inline order produced; a
goal a cheap filter drops never has its preconditions evaluated; identical lists cost one
evaluation; the pool really runs concurrently and SELECTOR_PRECONDITION_WORKERS=1 makes it serial;
the evaluate_all call is unchanged (fail_fast, selector_skip honoured); an exception propagates;
and candidate XOR precondition_unmet still holds against collect_blocked (guard-4622).
"""

from __future__ import annotations

import importlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so the env cannot
# leak into other tests (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import predicate  # noqa: E402


def _goal(gid, *, cmd=None, pid=None, **overrides):
    g = {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
         "skill": None, "category": "test"}
    if cmd is not None:
        g["verification"] = {"preconditions": [
            {"id": pid or f"pc-{gid}", "type": "command_succeeds", "command": cmd, "timeout_seconds": 20}]}
    g.update(overrides)
    return g


def _asps(*goals):
    return [{"id": "asp-test", "title": "Test aspiration", "status": "active",
             "scope": "sprint", "goals": list(goals)}]


class FakeEval:
    """Stands in for predicate.evaluate_all: a command starting `bash pass` passes, anything else
    fails. Records every call (the commands and the kwargs) and the peak concurrency."""

    def __init__(self, delay=0.0, raise_on=None):
        self.calls, self.kwargs = [], []
        self.delay, self.raise_on = delay, raise_on
        self._lock, self._live, self.peak = threading.Lock(), 0, 0

    def __call__(self, predicates, mode="fail_fast", include_skippable=True, **kw):
        with self._lock:
            self._live += 1
            self.peak = max(self.peak, self._live)
            self.calls.append([p.get("command") for p in predicates])
            self.kwargs.append({"mode": mode, "include_skippable": include_skippable})
        try:
            if self.delay:
                time.sleep(self.delay)
            out = []
            for p in predicates:
                if self.raise_on and p.get("command") == self.raise_on:
                    raise RuntimeError("boom from a precondition")
                ok = str(p.get("command", "")).startswith("bash pass")
                out.append(predicate.PredicateResult(passed=ok, type=p.get("type", "command_succeeds"),
                                                     predicate_id=p.get("id")))
                if not ok and mode == "fail_fast":
                    break
            return out
        finally:
            with self._lock:
                self._live -= 1


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    # Routing hint: a named other agent routes away; null/"either"/self pass (the real helper
    # also checks a live roster, which a test box cannot pin).
    monkeypatch.setattr(gs, "routes_away_from",
                        lambda ia, me: ia not in (None, "", "either", "any", me))
    monkeypatch.delenv("SELECTOR_PRECONDITION_WORKERS", raising=False)
    fake = FakeEval()
    monkeypatch.setattr(predicate, "evaluate_all", fake)
    return fake


def _ids(asps):
    return [c["goal"]["id"] for c in gs.collect_candidates(asps, source="world")]


def _mixed():
    return _asps(
        _goal("g-01"),                                                   # no precondition
        _goal("g-02", cmd="bash pass-a.sh"),                             # passes
        _goal("g-03", cmd="bash fail-b.sh"),                             # fails
        _goal("g-04", cmd="bash pass-c.sh", participants=["user"]),      # dropped by participants
        _goal("g-05", cmd="bash pass-d.sh", intended_agent="bravo"),     # routed to another agent
        _goal("g-06", cmd="bash pass-a.sh", pid="pc-other-id"),          # same list as g-02
        _goal("g-07", cmd="bash fail-b.sh", pid="pc-other-id-2"),        # same list as g-03
        _goal("g-08", cmd="bash pass-e.sh", intended_agent="either"),    # "either" passes routing
    )


def test_candidate_set_and_order_match_the_old_inline_order(env):
    assert _ids(_mixed()) == ["g-01", "g-02", "g-06", "g-08"]


def test_a_goal_the_cheap_filters_drop_never_runs_its_preconditions(env):
    _ids(_mixed())
    ran = {c for call in env.calls for c in call}
    assert "bash pass-c.sh" not in ran, "participants-excluded goal paid for its precondition"
    assert "bash pass-d.sh" not in ran, "goal routed to another agent paid for its precondition"
    assert "bash pass-e.sh" in ran, "an 'either' goal must still be evaluated"


def test_identical_lists_are_evaluated_once_and_the_verdict_reaches_every_goal(env):
    _ids(_mixed())
    flat = [tuple(call) for call in env.calls]
    assert flat.count(("bash pass-a.sh",)) == 1
    assert flat.count(("bash fail-b.sh",)) == 1
    assert len(flat) == 3, f"expected 3 distinct evaluations (a, b, e), got {flat}"


def test_the_evaluate_all_call_is_unchanged(env):
    _ids(_mixed())
    assert env.kwargs and all(k == {"mode": "fail_fast", "include_skippable": False} for k in env.kwargs)


def test_selector_skip_is_still_honoured_end_to_end(monkeypatch):
    """Real predicate.evaluate_all: a selector_skip precondition is dropped before evaluation."""
    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    g = _goal("g-skip", verification={"preconditions": [
        {"id": "pc-skip", "type": "command_succeeds", "command": "bash no-such-script.sh",
         "selector_skip": True, "timeout_seconds": 5}]})
    assert _ids(_asps(g)) == ["g-skip"]


def test_the_pool_runs_concurrently_and_one_worker_is_serial(monkeypatch, env):
    asps = _asps(*[_goal(f"g-p{i}", cmd=f"bash pass-{i}.sh") for i in range(6)])
    slow = FakeEval(delay=0.2)
    monkeypatch.setattr(predicate, "evaluate_all", slow)
    assert _ids(asps) == [f"g-p{i}" for i in range(6)], "order must survive the pool"
    assert slow.peak >= 2, f"default pool never overlapped two evaluations (peak {slow.peak})"

    serial = FakeEval(delay=0.05)
    monkeypatch.setattr(predicate, "evaluate_all", serial)
    monkeypatch.setenv("SELECTOR_PRECONDITION_WORKERS", "1")
    assert _ids(asps) == [f"g-p{i}" for i in range(6)]
    assert serial.peak == 1


@pytest.mark.parametrize("raw,want", [(None, 4), ("1", 1), ("0", 1), ("-3", 1), ("99", 16),
                                      ("6", 6), ("abc", 4), ("", 4)])
def test_worker_count_parsing(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv("SELECTOR_PRECONDITION_WORKERS", raising=False)
    else:
        monkeypatch.setenv("SELECTOR_PRECONDITION_WORKERS", raw)
    assert gs._precondition_workers() == want


def test_an_exception_in_a_precondition_still_propagates(monkeypatch, env):
    monkeypatch.setattr(predicate, "evaluate_all", FakeEval(raise_on="bash fail-b.sh"))
    with pytest.raises(RuntimeError, match="boom"):
        _ids(_mixed())


def test_no_preconditions_means_no_evaluation(env):
    assert _ids(_asps(_goal("g-a"), _goal("g-b"))) == ["g-a", "g-b"]
    assert env.calls == []


def test_candidate_xor_precondition_unmet_against_collect_blocked(env):
    asps = _mixed()
    cands = set(_ids(asps))
    blocked = {e["goal_id"]: e for e in gs.collect_blocked(asps)}
    for gid in ("g-02", "g-03", "g-06", "g-07", "g-08"):
        unmet = blocked.get(gid, {}).get("block_reason") == "precondition_unmet"
        assert (gid in cands) != unmet, f"{gid}: candidate={gid in cands} precondition_unmet={unmet}"
