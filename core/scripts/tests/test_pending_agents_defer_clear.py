"""Stale-defer clearance on background-agent deregistration ().

DEFECT. A goal handed to a background agent is deferred with narrative text
naming the tracker — the measured shape is
    "precondition_unmet: a background agent (pending-agents, goal X) is building ..."
(ZDS g-016-400 / g-025-581 / g-025-524, 2026-09-30; ZDS digest Finding 65).
When the agent returns, ``pending-agents.py`` ``deregister`` removed the
tracker row and never touched the goal. The selector's candidate filter
(defer_reason younger than defer_reason_timeout_hours=120, and a PAST
deferred_until does not release) then keeps the FINISHED work out of the
candidate list for up to 5 days.

THE FIX PINS, per the goal's verification outcomes:

1. A goal deferred with a defer naming pending-agents plus a deferred_until
   comes back with defer_reason, defer_reason_set_at and deferred_until
   CLEARED and its claim INTACT after its agent is deregistered.
2. Negative control: a defer NOT naming a background agent is left untouched
   by the same deregistration (another blocker may still hold the goal).
3. deregister-team applies the same clear to every row it removes.

Plus a fail-safe regression: a daemon failure during the clear must not
crash the deregistration or leave the tracker row behind — the row removal
is what the stop hook and Phase -0.5a depend on.

TEST MECHANICS. The module under test talks to the daemon ONLY through
``_rt.aspirations_read`` / ``_rt.aspirations_update_goal`` (urllib, no
spawns), so the tests monkeypatch those two functions with an in-memory
fake that applies writes to a goal record — the read-back the assertions
make is the same read-back the goal record itself shows. ``PENDING_PATH``
is monkeypatched to tmp, matching the sibling
test_turn_end_gate_body_filter.py harness.
"""
import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(mod_name, filename):
    spec = importlib.util.spec_from_file_location(mod_name, str(SCRIPTS / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pagents = _load("pagents_defer_clear", "pending-agents.py")

GOAL_A = "g-999-001"
GOAL_B = "g-999-002"
AGENT_DEFER = ("precondition_unmet: a background agent (pending-agents, "
               "goal {goal}) is building the fixture")
OTHER_DEFER = "credentials-required: aws s3 read on the store"


def _make_goal(goal_id, defer_reason,
               claimed_by="alpha", claimed_by_sid="sid-owner",
               status="in-progress"):
    return {
        "id": goal_id,
        "status": status,
        "defer_reason": defer_reason,
        "defer_reason_set_at": "2026-10-19T01:00:00",
        # PAST: the measured bug is that a past deferred_until does not
        # release the goal, so the fixture must carry one to clear.
        "deferred_until": "2026-10-19T02:00:00",
        "claimed_by": claimed_by,
        "claimed_by_sid": claimed_by_sid,
        "claimed_at": "2026-10-19T01:00:00",
        "started": "2026-10-19T01:00:00",
    }


class FakeDaemon:
    """In-memory stand-in for the two _rt functions the helper uses.

    ``aspirations_read`` serves the goal queue per source (world carries the
    goals, agent is empty — mirrors the measured layout). ``update_goal``
    records the call and applies the write to the goal record, so the
    read-back assertions read the goal the way the next selector run would.
    """

    def __init__(self, goals_by_source=None):
        self.goals_by_source = goals_by_source or {}
        self.writes = []  # (goal_id, field, value, source)

    def aspirations_read(self, source="world", active=False, **kwargs):
        goals = self.goals_by_source.get(source, [])
        return json.dumps({"aspirations": [{"id": "asp-999", "goals": goals}]})

    def aspirations_update_goal(self, goal_id, field, value, source="world"):
        self.writes.append((goal_id, field, value, source))
        for goals in self.goals_by_source.values():
            for g in goals:
                if g.get("id") == goal_id:
                    g[field] = value
        return {"ok": True}


@pytest.fixture
def agents_path(tmp_path, monkeypatch):
    p = tmp_path / "session" / "pending-agents.yaml"
    monkeypatch.setattr(pagents, "PENDING_PATH", p)
    return p


def _install(monkeypatch, fake):
    monkeypatch.setattr(pagents._rt, "aspirations_read", fake.aspirations_read)
    monkeypatch.setattr(pagents._rt, "aspirations_update_goal",
                        fake.aspirations_update_goal)
    return fake


def _agent_args(agent_id, goal_id, team="t", body_sid="sid-owner"):
    return argparse.Namespace(id=agent_id, team=team, goal=goal_id,
                              purpose="p", timeout=10, body_sid=body_sid)


def _deregister(agent_id):
    pagents.cmd_deregister(argparse.Namespace(id=agent_id))


# -------------------------- outcome 1: clear + claim intact

def test_deregister_clears_stale_agent_defer_and_preserves_claim(
        agents_path, monkeypatch, capsys):
    """The defect itself, fixed: the returned agent's defer goes, the claim stays."""
    goal = _make_goal(GOAL_A, AGENT_DEFER.format(goal=GOAL_A))
    fake = _install(monkeypatch, FakeDaemon({"world": [goal]}))

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    _deregister("agent-1")
    capsys.readouterr()

    # Tracker row is gone (pre-existing behaviour preserved).
    assert pagents.read_data()["agents"] == []

    # Exactly the three defer fields, in write order, each cleared to None,
    # each addressed to the source the goal lives in.
    assert [(w[0], w[1], w[2], w[3]) for w in fake.writes] == [
        (GOAL_A, "defer_reason", None, "world"),
        (GOAL_A, "defer_reason_set_at", None, "world"),
        (GOAL_A, "deferred_until", None, "world"),
    ], "the clear must touch ONLY the three defer fields, no more no less"

    # Read the goal back: defer gone, claim intact.
    assert goal["defer_reason"] is None
    assert goal["defer_reason_set_at"] is None
    assert goal["deferred_until"] is None
    assert goal["claimed_by"] == "alpha"
    assert goal["claimed_by_sid"] == "sid-owner"
    assert goal["status"] == "in-progress"


# -------------------------- outcome 2: negative control

def test_deregister_leaves_unrelated_defer_untouched(agents_path, monkeypatch, capsys):
    """A defer not naming a background agent means another blocker holds: keep it."""
    goal = _make_goal(GOAL_A, OTHER_DEFER)
    fake = _install(monkeypatch, FakeDaemon({"world": [goal]}))

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    _deregister("agent-1")
    capsys.readouterr()

    # The deregistration itself still happened...
    assert pagents.read_data()["agents"] == []
    # ...but NOTHING was written to the goal.
    assert fake.writes == [], (
        "a defer that does not name a background agent was modified — clearing "
        "it would destroy a still-live blocker's protection"
    )
    assert goal["defer_reason"] == OTHER_DEFER
    assert goal["defer_reason_set_at"] == "2026-10-19T01:00:00"
    assert goal["deferred_until"] == "2026-10-19T02:00:00"


def test_deregister_leaves_terminal_goal_untouched(agents_path, monkeypatch, capsys):
    """Even a matching defer on a terminal goal is a stale leftover: leave it."""
    goal = _make_goal(GOAL_A, AGENT_DEFER.format(goal=GOAL_A), status="completed")
    fake = _install(monkeypatch, FakeDaemon({"world": [goal]}))

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    _deregister("agent-1")
    capsys.readouterr()

    assert fake.writes == [], (
        "a terminal goal's defer was rewritten — terminal records are the "
        "archive's territory, not the tracker's"
    )


# -------------------------- outcome 3: deregister-team

def test_deregister_team_clears_every_removed_row(agents_path, monkeypatch, capsys):
    """Each removed row names a goal; every one of them gets the clear."""
    goal_a = _make_goal(GOAL_A, AGENT_DEFER.format(goal=GOAL_A))
    goal_b = _make_goal(GOAL_B, AGENT_DEFER.format(goal=GOAL_B))
    fake = _install(monkeypatch,
                    FakeDaemon({"world": [goal_a, goal_b]}))

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    pagents.cmd_register(_agent_args("agent-2", GOAL_B))
    pagents.cmd_deregister_team(argparse.Namespace(team="t"))
    capsys.readouterr()

    assert pagents.read_data()["agents"] == []

    by_goal = {}
    for goal_id, field, value, _source in fake.writes:
        by_goal.setdefault(goal_id, []).append((field, value))
    assert by_goal == {
        GOAL_A: [("defer_reason", None), ("defer_reason_set_at", None),
                 ("deferred_until", None)],
        GOAL_B: [("defer_reason", None), ("defer_reason_set_at", None),
                 ("deferred_until", None)],
    }, "every removed row's goal must be cleared, in order"
    for g in (goal_a, goal_b):
        assert g["defer_reason"] is None
        assert g["defer_reason_set_at"] is None
        assert g["deferred_until"] is None


# -------------------------- fail-safe: daemon failure

def test_deregister_survives_daemon_read_failure(agents_path, monkeypatch, capsys):
    """A daemon read failure must not crash the deregistration or lose the row removal."""
    from _rt import RtError

    def _read_fails(source="world", active=False, **kwargs):
        raise RtError("daemon unreachable for GET /v1/aspirations/read",
                      status=None, body="connection refused")

    def _write_fails(*a, **kw):
        raise AssertionError("no write may be attempted after a failed read")

    monkeypatch.setattr(pagents._rt, "aspirations_read", _read_fails)
    monkeypatch.setattr(pagents._rt, "aspirations_update_goal", _write_fails)

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    _deregister("agent-1")  # must not raise
    err = capsys.readouterr().err
    assert pagents.read_data()["agents"] == [], (
        "the tracker row was lost when the clear failed — the stop hook and "
        "Phase -0.5a depend on the row removal landing"
    )
    assert "goal read FAILED" in err, (
        "a failed daemon read must be logged loudly — a silent skip here is "
        "the zero-signal shape that hides a daemon-down box"
    )


def test_deregister_clear_failure_keeps_row_removed(agents_path, monkeypatch, capsys):
    """A mid-clear write failure leaves the later defer fields set but never re-adds the row."""
    from _rt import RtError

    goal = _make_goal(GOAL_A, AGENT_DEFER.format(goal=GOAL_A))
    fake = FakeDaemon({"world": [goal]})
    real_write = fake.aspirations_update_goal
    calls = {"n": 0}

    def _flaky_write(goal_id, field, value, source="world"):
        calls["n"] += 1
        if calls["n"] == 2:  # defer_reason lands, defer_reason_set_at fails
            raise RtError("daemon HTTP 500 for POST /v1/aspirations/update-goal",
                          status=500, body="internal")
        return real_write(goal_id, field, value, source)

    _install(monkeypatch, fake)
    monkeypatch.setattr(pagents._rt, "aspirations_update_goal", _flaky_write)

    pagents.cmd_register(_agent_args("agent-1", GOAL_A))
    _deregister("agent-1")  # must not raise
    err = capsys.readouterr().err

    assert pagents.read_data()["agents"] == []
    # The first field landed; the FAILED second call raised before it reached
    # the store, so it is not in the recorded writes — but it WAS attempted
    # (the counter proves the helper did not skip it), and the clear stopped
    # there: the third field was never even attempted. All-or-stop, never a
    # silent partial that looks complete.
    assert calls["n"] == 2
    assert [w[1] for w in fake.writes] == ["defer_reason"]
    assert goal["defer_reason"] is None
    assert goal["defer_reason_set_at"] == "2026-10-19T01:00:00"
    assert goal["deferred_until"] == "2026-10-19T02:00:00"
    assert "clear FAILED on defer_reason_set_at" in err
