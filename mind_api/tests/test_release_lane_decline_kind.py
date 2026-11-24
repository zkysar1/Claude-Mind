""": a lane decline recorded as kind role hid the row from every worker walk for 24 h.
The daemon now retypes role -> locus (hidden per box only) when the releasing agent's standing
lane rule excludes the goal, and leaves every other kind and every error path untouched."""
from types import SimpleNamespace

from mind_api.src.endpoints import aspirations_write as aw

CTX = SimpleNamespace(paths=SimpleNamespace(world="/w", meta="/m"))
GOAL = {"id": "g-1", "title": "x"}


def _eval(monkeypatch, verdict=None, exc=None):
    seen = {}

    def fake(agent, goal, **kw):
        seen.update(agent=agent, **kw)
        if exc:
            raise exc
        return verdict
    monkeypatch.setattr(aw, "_lane_pin_eval", fake)
    return seen


def test_role_becomes_locus_when_the_lane_rule_excludes_the_goal(monkeypatch):
    seen = _eval(monkeypatch, {"would_block": True})
    assert aw._lane_decline_kind("role", "foxtrot", GOAL, CTX) == "locus"
    assert seen["agent"] == "foxtrot" and seen["telemetry"] is False


def test_role_stays_role_when_the_lane_rule_admits_the_goal(monkeypatch):
    _eval(monkeypatch, {"would_block": False})
    assert aw._lane_decline_kind("role", "foxtrot", GOAL, CTX) == "role"


def test_other_kinds_are_never_asked_or_changed(monkeypatch):
    seen = _eval(monkeypatch, {"would_block": True})
    for k in ("locus", "capability", "not-due", "progress", "other", None):
        assert aw._lane_decline_kind(k, "foxtrot", GOAL, CTX) == k
    assert seen == {}


def test_a_gate_error_keeps_the_kind(monkeypatch):
    _eval(monkeypatch, exc=RuntimeError("boom"))
    assert aw._lane_decline_kind("role", "foxtrot", GOAL, CTX) == "role"
