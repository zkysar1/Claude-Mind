"""test_goal_selector_blocked_staged_preconditions.py -- .

collect_blocked's branch 6 evaluated every reaching goal's structured preconditions inline, one
goal at a time. Measured 2026-11-28 on a fleet box, `goal-selector.sh blocked` took 69.5 s and
181.5 s, of which 63.0 s and 175.2 s were 116-117 serial evaluate_all calls. It now runs two
passes: the first only records the lists branch 6 would evaluate, they run on the staged pass's
thread pool, and the second pass reads their results.

What this file pins: the blocked view (order, reasons, details, failed ids) is the one the serial
pass produced; each goal reports ITS OWN failed predicate ids, even when another goal carries the
same command under another id; a goal an earlier branch blocks never has its preconditions run;
each list is evaluated once; the pool really runs concurrently and SELECTOR_PRECONDITION_WORKERS=1
keeps one serial pass; the evaluate_all call is unchanged; an exception still propagates; and a
view that skips branch 6 (--only-reason dependency) evaluates nothing.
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


def _goal(gid, *, cmds=None, pid=None, **overrides):
    g = {"id": gid, "title": f"Goal {gid}", "status": "pending", "priority": "MEDIUM",
         "skill": None, "category": "test"}
    if cmds:
        g["verification"] = {"preconditions": [
            {"id": (pid or f"pc-{gid}") + ("" if i == 0 else f"-{i}"), "type": "command_succeeds",
             "command": c, "timeout_seconds": 20} for i, c in enumerate(cmds)]}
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
            self.calls.append(tuple(p.get("command") for p in predicates))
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
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: set())
    monkeypatch.setattr(gs, "_lane_pin_check", lambda: None)
    monkeypatch.delenv("SELECTOR_PRECONDITION_WORKERS", raising=False)
    fake = FakeEval()
    monkeypatch.setattr(predicate, "evaluate_all", fake)
    return fake


def _mixed():
    return _asps(
        _goal("g-01"),                                                    # no precondition
        _goal("g-02", cmds=["bash pass-a.sh"]),                           # passes: not blocked
        _goal("g-03", cmds=["bash fail-b.sh"]),                           # fails
        _goal("g-04", cmds=["bash fail-z.sh"], deferred_until="2099-01-01T00:00:00"),  # deferred first
        _goal("g-05", cmds=["bash pass-d.sh"], intended_agent="bravo"),   # passes, then routed away
        _goal("g-06", cmds=["bash fail-b.sh"], pid="pc-other-id"),        # g-03's command, its own id
        _goal("g-07", cmds=["bash pass-a.sh", "bash fail-c.sh"]),         # second predicate fails
        _goal("g-08", cmds=["bash fail-y.sh"], status="candidate"),       # candidate tier first
        _goal("g-09", cmds=["bash fail-e.sh"], intended_agent="bravo"),   # fails before routing
    )


def _view(blocked):
    """The parts of the view that do not depend on the wall clock (synth refs carry now())."""
    out = []
    for e in blocked:
        ref = e.get("blocker_ref")
        ref = {k: v for k, v in ref.items() if k not in ("created_at", "expires_at")} if isinstance(ref, dict) else ref
        out.append((e["goal_id"], e.get("block_reason"), e.get("block_detail"),
                    tuple(e.get("precondition_unmet") or ()), ref))
    return out


def test_the_view_is_the_one_the_serial_pass_produced(monkeypatch, env):
    parallel = _view(gs.collect_blocked(_mixed()))
    monkeypatch.setenv("SELECTOR_PRECONDITION_WORKERS", "1")
    serial = _view(gs.collect_blocked(_mixed()))
    assert parallel == serial
    assert [v[0] for v in parallel] == ["g-03", "g-04", "g-05", "g-06", "g-07", "g-08", "g-09"]
    assert [v[1] for v in parallel] == ["precondition_unmet", "deferred", "routed_to_agent",
                                        "precondition_unmet", "precondition_unmet", "candidate_tier",
                                        "precondition_unmet"]


def test_each_goal_reports_its_own_failed_ids(env):
    by_id = {e["goal_id"]: e for e in gs.collect_blocked(_mixed())}
    assert by_id["g-03"]["precondition_unmet"] == ["pc-g-03"]
    assert by_id["g-06"]["precondition_unmet"] == ["pc-other-id"]
    assert by_id["g-07"]["precondition_unmet"] == ["pc-g-07-1"]


def test_a_goal_an_earlier_branch_blocks_never_runs_its_preconditions(env):
    gs.collect_blocked(_mixed())
    ran = {c for call in env.calls for c in call}
    assert "bash fail-z.sh" not in ran, "a deferred goal paid for its precondition"
    assert "bash fail-y.sh" not in ran, "a candidate-tier goal paid for its precondition"
    assert "bash fail-e.sh" in ran, "a goal that reaches branch 6 must still be evaluated"


def test_each_list_is_evaluated_once(env):
    gs.collect_blocked(_mixed())
    assert sorted(env.calls) == sorted([("bash pass-a.sh",), ("bash fail-b.sh",), ("bash pass-d.sh",),
                                        ("bash fail-b.sh",), ("bash pass-a.sh", "bash fail-c.sh"),
                                        ("bash fail-e.sh",)]), env.calls


def test_the_pool_runs_concurrently_and_one_worker_is_one_serial_pass(monkeypatch, env):
    asps = _asps(*[_goal(f"g-p{i}", cmds=[f"bash fail-{i}.sh"]) for i in range(6)])
    slow = FakeEval(delay=0.2)
    monkeypatch.setattr(predicate, "evaluate_all", slow)
    assert [e["goal_id"] for e in gs.collect_blocked(asps)] == [f"g-p{i}" for i in range(6)]
    assert slow.peak >= 2, f"default pool never overlapped two evaluations (peak {slow.peak})"
    assert len(slow.calls) == 6

    serial = FakeEval(delay=0.05)
    monkeypatch.setattr(predicate, "evaluate_all", serial)
    monkeypatch.setenv("SELECTOR_PRECONDITION_WORKERS", "1")
    assert [e["goal_id"] for e in gs.collect_blocked(asps)] == [f"g-p{i}" for i in range(6)]
    assert serial.peak == 1 and len(serial.calls) == 6


def test_the_evaluate_all_call_is_unchanged(env):
    gs.collect_blocked(_mixed())
    assert env.kwargs and all(k == {"mode": "fail_fast", "include_skippable": False} for k in env.kwargs)


def test_an_exception_in_a_precondition_still_propagates(monkeypatch, env):
    monkeypatch.setattr(predicate, "evaluate_all", FakeEval(raise_on="bash fail-b.sh"))
    with pytest.raises(RuntimeError, match="boom"):
        gs.collect_blocked(_mixed())


def test_a_view_that_skips_branch_6_evaluates_nothing(env):
    blocked = gs.collect_blocked(_mixed(), only_reasons={"dependency"})
    assert env.calls == []
    assert {e["block_reason"] for e in blocked} <= {"deferred", "candidate_tier"}


def test_no_first_pass_when_it_cannot_help(monkeypatch, env):
    """One worker, or a view that skips branch 6, keeps the single pass (the first pass would only cost)."""
    seen = []
    real = gs._eval_precondition_lists
    monkeypatch.setattr(gs, "_eval_precondition_lists", lambda lists: seen.append(len(lists)) or real(lists))
    gs.collect_blocked(_mixed(), only_reasons={"dependency"})
    monkeypatch.setenv("SELECTOR_PRECONDITION_WORKERS", "1")
    gs.collect_blocked(_mixed())
    assert seen == []
    monkeypatch.delenv("SELECTOR_PRECONDITION_WORKERS")
    gs.collect_blocked(_mixed())
    assert seen == [6], "the default view must take the first pass (positive control)"
