""": a goal released not-due with a machine-checkable gate is offered on the first walk after its probe passes.

THE DEFECT. worker-release.py stored the gate as a predicate AND wrote defer_reason "precondition_unmet: <gate>".
The selector's defer arm never reads verification.preconditions, so once the probe passed the goal stayed out of
every walk until the reducer's sweep cleared the defer: the sweep's age floor plus the gap between sweep runs
(a gap of 17 min at the median and 49 min at p90 over 249 runs from 2026-12-17 to 2026-12-21), or the 120 h
fail-open when no sweep runs. A release also holds the goal 12 h by itself
(reducer_selection_policy.latest_not_due_release_at), and only a deferred_until at or after the release's own
stamp, or a stored wait anchored after it, ends that hold.

WHAT THIS FILE PINS, with the real selector filters and the real hold reader, over a goal record that a stand-in
store builds by applying each write of the plan the way the writers leave it:
  1. a probe that fails at release: the predicate is stored alone, the goal is out of the walk while the probe
     fails and offered on the first walk after it passes (OUTCOME 1);
  2. the pair, forced with --window long: still out of the walk after the probe passes, until the defer is
     cleared. That is the delay the new shape removes;
  3. a probe that already passes at release, or one the selector drops (selector_skip): the pair is kept, so the
     goal is not re-offered at once (the g-115-5177 re-check, OUTCOME 2). Forcing the predicate alone on an open
     probe does re-offer it, which is why the shape waits for the writer's holds_now;
  4. the deferred_until value: read when its step runs, it ends the 12 h hold. Read at plan time, before the
     release stamped its own time, it is older than the stamp and leaves the hold in force.
No daemon: the writes go to the stand-in store.
Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_worker_release_wake.py -m "not daemon_integration"
"""
from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; capture-restore so the env cannot leak into other tests.
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import predicate  # noqa: E402
import reducer_selection_policy as R  # noqa: E402

_spec = importlib.util.spec_from_file_location("wrel_wake", CORE_SCRIPTS / "worker-release.py")
wrel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wrel)

GID = "g-9-01"
GATE = "peer verdict posted"


class Clock:
    """The wall clock of the stored stamps. It starts two hours back so no stamp reads as a future time."""

    def __init__(self):
        self.now = datetime.now().replace(microsecond=0) - timedelta(hours=2)

    def tick(self, seconds):
        self.now += timedelta(seconds=seconds)

    def iso(self):
        return self.now.isoformat(timespec="seconds")


class Probe:
    """The world the gate reads: the stored command passes once it is opened."""

    def __init__(self):
        self.open = False


def wait(**extra):
    return dict({"id": "pc-probe", "type": "command_succeeds", "command": "bash probe-open.sh",
                 "timeout_seconds": 20, "description": "the peer verdict is posted"}, **extra)


class Store:
    """Applies each write of a worker-release plan to one goal record the way the writers leave it."""

    def __init__(self, goal, clock):
        self.goal, self.clock = goal, clock

    def __call__(self, script, args, stdin=None):
        g = self.goal
        if script == "aspirations-release.sh":
            self.clock.tick(2)  # the round trip takes a moment, and the release stamps its own time
            g["status"] = "pending"
            g["release_negatives"].append({"kind": args[args.index("--reason-kind") + 1], "at": self.clock.iso()})
        elif script == "aspirations-update-goal.sh":
            g[args[-2]] = args[-1]
            if args[-2] == "defer_reason":
                g["defer_reason_set_at"] = self.clock.iso()
        elif script == "goal-precondition-set.sh":
            entry = json.loads(stdin)
            results = predicate.evaluate_all([entry], mode="fail_fast", include_skippable=True)
            holds = not all(r.passed for r in results) and not entry.get("selector_skip")
            if "--dry-run" in args:
                out = {"ok": True, "holds_now": holds, "written": False}
                return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")
            g["verification"]["preconditions"].append(entry)
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")


@pytest.fixture
def world(monkeypatch):
    clock, probe = Clock(), Probe()

    def fake_eval(predicates, mode="fail_fast", include_skippable=True, **kw):
        out = []
        for p in predicates:
            if p.get("selector_skip") and not include_skippable:
                continue  # what the real evaluator does for the selector
            if p.get("type") == "after_time":
                # after_time evaluates against the test clock, not the probe
                from datetime import timezone
                anchor_str = p.get("anchor", "")
                delay = p.get("delay_seconds", 0)
                try:
                    anchor = datetime.fromisoformat(anchor_str)
                    if anchor.tzinfo is None:
                        anchor = anchor.replace(tzinfo=timezone.utc)
                    now_dt = clock.now.replace(tzinfo=timezone.utc)
                    passed = now_dt >= anchor + __import__("datetime").timedelta(seconds=delay)
                except (ValueError, TypeError):
                    passed = False
                out.append(predicate.PredicateResult(passed=passed, type="after_time",
                                                     predicate_id=p.get("id")))
                if not passed and mode == "fail_fast":
                    break
            else:
                out.append(predicate.PredicateResult(passed=probe.open, type=p.get("type", "command_succeeds"),
                                                     predicate_id=p.get("id")))
                if not probe.open and mode == "fail_fast":
                    break
        return out

    monkeypatch.setattr(predicate, "evaluate_all", fake_eval)
    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    monkeypatch.setattr(gs, "routes_away_from", lambda ia, me: ia not in (None, "", "either", "any", me))
    monkeypatch.setattr(wrel, "_now", clock.iso)
    goal = {"id": GID, "title": "Goal under test", "status": "in-progress", "priority": "MEDIUM", "skill": None,
            "category": "test", "release_negatives": [],
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []}}
    store = Store(goal, clock)
    monkeypatch.setattr(wrel, "_run", store)
    monkeypatch.setattr(wrel, "_record", lambda *_a: goal)
    return SimpleNamespace(goal=goal, clock=clock, probe=probe, store=store)


def offered(w):
    """True when a walk would hand the goal out: the selector lists it and no not-due hold is in force."""
    asps = [{"id": "asp-test", "title": "Test aspiration", "status": "active", "scope": "sprint",
             "goals": [copy.deepcopy(w.goal)]}]
    listed = [c["goal"]["id"] for c in gs.collect_candidates(asps, source="world", defer_reason_timeout_hours=120)]
    return GID in listed and R.goal_not_due_release_at(w.goal, w.clock.now) is None


def release(w, tmp_path, capsys, *extra, entry=None):
    f = tmp_path / "pc.json"
    f.write_text(json.dumps(entry or wait()))
    rc = wrel.main(["--goal", GID, "--source", "world", "--reason", "gate shut", "--kind", "not-due",
                    "--gate", GATE, "--predicate-file", str(f), *extra])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    return [s["step"] for s in out["steps"]], out


def plan_args():
    return SimpleNamespace(goal=GID, source="world", reason="gate shut", kind="not-due", gate=GATE, window=None,
                           predicate_file="p", capability=None, intended_agent=None)


PRED = json.dumps(wait())


def test_a_failing_probe_is_stored_alone_and_wakes_on_the_first_walk_after_it_passes(world, tmp_path, capsys):
    steps, out = release(world, tmp_path, capsys)
    assert steps == ["predicate", "release", "deferred_until"] and out["holds_now"] is True
    assert not world.goal.get("defer_reason")
    assert not offered(world), "a failing probe must keep the goal out of every walk"
    world.clock.tick(600)
    assert not offered(world), "still shut ten minutes on"
    world.probe.open = True  # the peer verdict lands
    assert offered(world), "the first walk after the probe passes must offer the goal"


def test_the_pair_stays_out_of_the_walk_after_the_probe_passes_until_its_defer_is_cleared(world, tmp_path, capsys):
    steps, _ = release(world, tmp_path, capsys, "--window", "long")
    assert steps == ["predicate", "release", "defer_reason"]
    assert world.goal["defer_reason"] == "precondition_unmet: " + GATE
    world.clock.tick(600)
    world.probe.open = True
    assert not offered(world), "the defer arm does not read the stored predicate"
    # what the reducer's sweep does once its floor has passed: clear the defer, and end the 12 h hold with the clear's time
    world.goal["defer_reason"] = None
    world.goal["deferred_until"] = world.clock.iso()
    assert offered(world)


def test_a_probe_that_already_passes_keeps_the_pair_so_the_goal_is_not_re_offered(world, tmp_path, capsys):
    world.probe.open = True
    steps, out = release(world, tmp_path, capsys)
    assert steps == ["predicate", "release", "defer_reason"] and out["holds_now"] is False
    assert not offered(world), "a released goal must not come straight back (g-115-5177)"


def test_the_predicate_alone_would_re_offer_a_goal_whose_probe_already_passes(world, tmp_path, capsys):
    world.probe.open = True
    steps, _ = release(world, tmp_path, capsys, "--window", "short")
    assert steps == ["predicate", "release", "deferred_until"]
    assert offered(world), "control: this is the bounce the holds_now check exists to prevent"


def test_a_selector_skip_probe_keeps_the_pair(world, tmp_path, capsys):
    steps, out = release(world, tmp_path, capsys, entry=wait(selector_skip=True))
    assert steps == ["predicate", "release", "defer_reason"] and out["holds_now"] is False
    assert not offered(world), "the selector drops a selector_skip wait, so only the defer holds the goal"


def test_deferred_until_read_when_its_step_runs_ends_the_not_due_hold(world):
    steps = wrel.plan(plan_args(), PRED, holds=True)
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest
    assert world.goal["deferred_until"] >= world.goal["release_negatives"][-1]["at"]
    world.clock.tick(600)
    world.probe.open = True
    assert offered(world)


def test_deferred_until_read_at_plan_time_leaves_the_not_due_hold_in_force(world):
    plan_time = world.clock.iso()
    steps = wrel.plan(plan_args(), PRED, now=plan_time, holds=True)
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest
    assert world.goal["deferred_until"] < world.goal["release_negatives"][-1]["at"], "control: older than the stamp"
    world.clock.tick(600)
    world.probe.open = True
    assert not offered(world), "a deferred_until older than the release stamp does not end the hold"


def test_the_deferred_until_step_is_what_ends_the_hold(world):
    steps = wrel.plan(plan_args(), PRED, holds=True)[:2]  # predicate and release, no deferred_until
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest
    world.clock.tick(600)
    world.probe.open = True
    assert not offered(world), "the 12 h not-due hold stays in force until deferred_until is written"
    world.goal["deferred_until"] = world.clock.iso()
    assert offered(world)


# ---- : a not-due release that names a net and carries no predicate ----
# The old code stored only defer_reason "precondition_unmet: <gate> (not machine-checkable)".
# No sweep pattern matches that text, no structured precondition exists, so the goal stayed
# hidden past its net until the 120 h fail-open. The fix stores an after_time precondition
# anchored at the net date: the selector withholds while it fails and offers on the first
# walk after it passes.


def net_plan_args(gate):
    return SimpleNamespace(goal=GID, source="world", reason="gate shut", kind="not-due", gate=gate, window=None,
                           predicate_file=None, capability=None, intended_agent=None)


def test_a_passed_net_ends_the_wait_and_offers_the_goal(world, monkeypatch):
    """A not-due release with gate 'net <date>' and no predicate: the after_time precondition
    is stored, and once the net date has passed the goal is offered on the first walk (OUTCOME 1).

    The net must be a FUTURE date at plan time (the guard that refuses past dates), but by the
    time the selector reads the stored predicate, the clock has advanced past the anchor and the
    predicate passes. We plan with a net 25 h out (guarantees a different calendar day), execute,
    then tick the clock past it."""
    future_net = (world.clock.now + timedelta(hours=25)).strftime("%Y-%m-%d")
    gate = f"net {future_net}, then re-check"
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda *a, **k: False)
    monkeypatch.setattr(wrel, "_wait_check_refusal", lambda *a, **k: None)
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *a, **k: None)
    steps = wrel.plan(net_plan_args(gate), predicate_text=None, now=world.clock.iso())
    sl = [s[0] for s in steps]
    assert sl == ["predicate", "release"], f"got {sl}"
    entry = json.loads(steps[0][3])
    assert entry["type"] == "after_time"
    assert entry["delay_seconds"] == 0
    assert entry["anchor"] == future_net + "T00:00:00"
    # Execute against the store
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest
    assert not world.goal.get("defer_reason"), "no defer_reason in the net shape"
    assert len(world.goal["verification"]["preconditions"]) == 1
    # Future net → predicate fails → goal NOT offered yet
    assert not offered(world), "a future net must hold the goal before it passes"
    # Advance past the net (25h + 1min ensures we are on the next calendar day)
    world.clock.tick(25 * 3600 + 60)
    assert offered(world), "a passed net must offer the goal on the first walk"


def test_a_future_net_holds_the_goal(world, monkeypatch):
    """A not-due release with gate 'net <future date>' and no predicate: the after_time precondition
    is stored, the goal is held while the net is in the future, and offered when it passes (OUTCOME 2)."""
    future_net = (world.clock.now + timedelta(hours=24)).strftime("%Y-%m-%d")
    gate = f"net {future_net}, then re-check"
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda *a, **k: False)
    monkeypatch.setattr(wrel, "_wait_check_refusal", lambda *a, **k: None)
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *a, **k: None)
    steps = wrel.plan(net_plan_args(gate), predicate_text=None, now=world.clock.iso())
    sl = [s[0] for s in steps]
    assert sl == ["predicate", "release"], f"got {sl}"
    entry = json.loads(steps[0][3])
    assert entry["type"] == "after_time"
    assert entry["anchor"] == future_net + "T00:00:00"
    # Execute against the store
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest
    assert not world.goal.get("defer_reason"), "no defer_reason in the net shape"
    # Future net → predicate fails → goal NOT offered
    assert not offered(world), "a future net must hold the goal"
    # Advance past the net
    world.clock.tick(86400 + 60)  # 24h + 1min
    assert offered(world), "after the net passes, the goal must be offered"


def test_a_time_on_the_same_day_offers_the_goal_at_that_time(world, monkeypatch):
    """'net 19:30Z' was not read at all and the goal stood behind its words far past it (six goals on
    2026-12-26); 'net 2026-12-27T21:00' lost its time and g-378-20031 was offered 21 h early (g-353-13854)."""
    monkeypatch.setattr(wrel, "_goal_has_open_turn", lambda *a, **k: False)
    monkeypatch.setattr(wrel, "_wait_check_refusal", lambda *a, **k: None)
    monkeypatch.setattr(wrel, "_hold_expiry", lambda *a, **k: None)
    then = (world.clock.now + timedelta(hours=1)).replace(second=0)
    steps = wrel.plan(net_plan_args(f"the nightly run ends, net {then:%H:%M}Z"), now=world.clock.iso())
    assert [s[0] for s in steps] == ["predicate", "release"]
    done, rest = wrel.execute(steps, run=world.store)
    assert not rest and not world.goal.get("defer_reason")
    world.clock.tick(45 * 60)
    assert not offered(world), "a quarter of an hour before the time"
    world.clock.tick(17 * 60)
    assert offered(world), "a minute or two after it"
