"""test_goal_selector_starvation_boost.py —  (2026-08-10).

Pins apply_starvation_boost, the anti-starvation post-scoring pass wired into
goal-selector.py cmd_select. The 21-term score_goal formula has an age-based
anti-starvation term for RECURRING goals (recurring_urgency / overdue_ratio) but
NONE for one-shot goals: a one-shot goal's score is fixed at filing time, so a
lone HIGH goal in a sprawling low-completion aspiration (canonical: an
alert-sweep Unblock in asp-115) never rises and can sit unclaimed indefinitely.
Motivating incident: g-115-5426, an env-server LLM-service alert unclaimed 29h
against an active 5-agent fleet.

Contracts pinned:
  * NO-REGRESSION BY CONSTRUCTION: a goal younger than min_age_hours gets ZERO
    boost and no breakdown key (normal selection byte-identical).
  * enabled=false -> apply_starvation_boost is a byte-identical no-op.
  * an aged HIGH one-shot goal gets a positive, ramping, clamped lift; recurring
    goals are skipped (recurring_urgency covers them); non-HIGH priorities get
    the configured multiplier (0.0 by default).
  * boost-only: no candidate's score is ever lowered.
  * fail-open: missing/unparseable created_at -> no boost.
  * EMITTER (guard-1362): score_goal itself emits created_at into the candidate
    dict — the pass reads it from there, so the emitter is tested, not only the
    consumer.
  * the shipped aspirations.yaml starvation_boost block loads (default ON).

Pattern mirrors test_goal_selector_cell_return.py: spec_from_file_location load
of the hyphen-named module, capture/restore MIND_AGENT around import (score_goal
derives AGENT_DIR at import), pure in-memory dicts, no subprocess, no daemon.
"""
from __future__ import annotations

import copy
import importlib.util
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")


def _load(alias, filename):
    path = CORE_SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(alias, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gs = _load("goal_selector_starv", "goal-selector.py")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


# --- config + fixtures ------------------------------------------------------

CFG = {
    "enabled": True,
    "min_age_hours": 12.0,
    "full_boost_age_hours": 36.0,
    "max_boost": 4.0,
    "priority_multipliers": {"HIGH": 1.0, "MEDIUM": 0.0, "LOW": 0.0},
}


def _ts(hours_ago):
    """A naive-local ISO timestamp `hours_ago` hours in the past (TZ=UTC fleet-wide)."""
    return (datetime.now() - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _entry(*, score=5.0, priority=3, recurring=False, created_at=None):
    """A synthetic scored-entry dict of the shape score_goal emits."""
    return {
        "goal_id": "g-x-1",
        "aspiration_id": "asp-x",
        "score": score,
        "recurring": recurring,
        "breakdown": {},
        "raw": {"priority": priority},
        "created_at": created_at,
    }


# --- emitter (guard-1362) ---------------------------------------------------

def test_score_goal_emits_created_at():
    """guard-1362: the emitter (score_goal), not only the consumer, carries the field."""
    gs._ACTIVE_DIRECTIVES = []
    goal = {"id": "g-x-1", "title": "t", "priority": "HIGH",
            "created_at": "2026-08-08T00:00:00"}
    cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
    result = gs.score_goal(cand, {}, [], [])
    assert result["created_at"] == "2026-08-08T00:00:00"
    # routing fields guard-1362 protects must still be present
    assert "intended_agent" in result
    assert "routed_to_me" in result


def test_score_goal_created_at_falls_back_to_created():
    gs._ACTIVE_DIRECTIVES = []
    goal = {"id": "g-x-2", "title": "t", "priority": "HIGH",
            "created": "2026-08-01T00:00:00"}  # legacy field name
    cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
    result = gs.score_goal(cand, {}, [], [])
    assert result["created_at"] == "2026-08-01T00:00:00"


# --- the pass ---------------------------------------------------------------

def test_aged_high_goal_boosted():
    scored = [_entry(score=5.0, priority=3, created_at=_ts(30))]
    gs.apply_starvation_boost(scored, CFG)
    e = scored[0]
    assert e["breakdown"]["starvation_boost"] > 0
    assert e["score"] > 5.0
    assert e["raw"]["starvation_age_hours"] >= 29.9


def test_young_goal_no_boost():
    """No-regression: a goal younger than min_age_hours is byte-identical."""
    before = _entry(score=5.0, priority=3, created_at=_ts(6))
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


def test_at_min_age_exactly_no_boost():
    """At exactly min_age the ramp is 0 -> boost 0 -> no key (guard the boundary)."""
    scored = [_entry(score=5.0, priority=3, created_at=_ts(12))]
    gs.apply_starvation_boost(scored, CFG)
    # age is min_age + tiny execution delta; ramp ~0 -> boost rounds to 0 -> skipped
    assert scored[0]["breakdown"].get("starvation_boost", 0) < 0.05


def test_recurring_skipped():
    scored = [_entry(score=5.0, priority=3, recurring=True, created_at=_ts(30))]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


def test_medium_priority_no_boost_by_default():
    scored = [_entry(score=5.0, priority=2, created_at=_ts(30))]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


def test_medium_priority_boosts_when_configured():
    cfg = copy.deepcopy(CFG)
    cfg["priority_multipliers"]["MEDIUM"] = 0.5
    scored = [_entry(score=5.0, priority=2, created_at=_ts(48))]
    gs.apply_starvation_boost(scored, cfg)
    # full ramp * 0.5 * max_boost(4.0) = 2.0
    assert abs(scored[0]["breakdown"]["starvation_boost"] - 2.0) < 0.05


def test_disabled_is_noop():
    cfg = copy.deepcopy(CFG)
    cfg["enabled"] = False
    before = _entry(score=5.0, priority=3, created_at=_ts(30))
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, cfg)
    assert scored[0] == before  # byte-identical


def test_ramp_midpoint_and_clamp():
    # midpoint (24h; span 12->36) -> ramp 0.5 -> boost ~2.0
    s24 = [_entry(score=5.0, priority=3, created_at=_ts(24))]
    gs.apply_starvation_boost(s24, CFG)
    assert abs(s24[0]["breakdown"]["starvation_boost"] - 2.0) < 0.05
    # at full_age (36h) -> ramp 1.0 -> boost == max_boost
    s36 = [_entry(score=5.0, priority=3, created_at=_ts(36))]
    gs.apply_starvation_boost(s36, CFG)
    assert s36[0]["breakdown"]["starvation_boost"] == 4.0
    # beyond full_age (72h) -> clamped at max_boost
    s72 = [_entry(score=5.0, priority=3, created_at=_ts(72))]
    gs.apply_starvation_boost(s72, CFG)
    assert s72[0]["breakdown"]["starvation_boost"] == 4.0
    # monotonic non-decreasing with age
    assert (s72[0]["breakdown"]["starvation_boost"]
            >= s24[0]["breakdown"]["starvation_boost"])


def test_missing_created_at_failopen():
    scored = [_entry(score=5.0, priority=3, created_at=None)]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


def test_unparseable_created_at_failopen():
    scored = [_entry(score=5.0, priority=3, created_at="not-a-timestamp")]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


def test_boost_never_lowers_score():
    scored = [_entry(score=5.0, priority=3, created_at=_ts(t)) for t in (6, 24, 48, 200)]
    originals = [e["score"] for e in scored]
    gs.apply_starvation_boost(scored, CFG)
    for e, orig in zip(scored, originals):
        assert e["score"] >= orig


def test_boost_bounded_by_max():
    scored = [_entry(score=5.0, priority=3, created_at=_ts(10000))]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["breakdown"]["starvation_boost"] <= CFG["max_boost"]


def test_missing_raw_priority_failsafe():
    """A scored entry with no raw priority must not raise; it simply gets no boost."""
    e = _entry(score=5.0, priority=3, created_at=_ts(30))
    del e["raw"]["priority"]
    scored = [e]
    gs.apply_starvation_boost(scored, CFG)
    assert scored[0]["score"] == 5.0
    assert "starvation_boost" not in scored[0]["breakdown"]


# --- shipped config ---------------------------------------------------------

def test_shipped_config_loads_default_on():
    cfg = gs.STARVATION_CONFIG
    assert cfg["enabled"] is True
    assert cfg["min_age_hours"] == 12.0
    assert cfg["full_boost_age_hours"] == 36.0
    assert cfg["max_boost"] == 4.0
    assert cfg["priority_multipliers"]["HIGH"] == 1.0
    assert cfg["priority_multipliers"]["MEDIUM"] == 0.0


def test_max_boost_below_directive_ceiling():
    """max_boost must stay below the 4.5 one 3.0-raw directive adds at the seed
    weight (a reference point, not a ceiling) so a single fresh user directive
    still outranks a maximally-starved goal (design invariant)."""
    assert gs.STARVATION_CONFIG["max_boost"] < 4.5


# --- recurring rows past the urgency clamp () --------------------
#
# recurring_urgency is clamped at urgency_max, so past the clamp it no longer orders the rows
# that are most overdue, while the HIGH one-shot Unblock filed for such a row takes the lift
# above and outranks its own subject. The pass lifts a recurring row that is at or past the
# clamp AND at or past the overdue exemption bar, on the one-shot ramp keyed on hours past the
# clamp. The controls are the contract: a row below the clamp, a row that is not overdue, a row
# below the exemption bar and a young one-shot all keep byte-identical entries.

RCFG = gs.RECURRING_CONFIG
CFG_R = dict(CFG, recurring_enabled=True)
# The overdue_ratio at which recurring_urgency reaches urgency_max (2.175 at the shipped defaults).
CAP_RATIO = 2 ** ((RCFG["urgency_max"] - RCFG["urgency_base"]) / RCFG["urgency_log_scale"]) - 1.0


def _rec_entry(*, goal_id="g-x-rec", score=9.19, ratio, interval, priority=1):
    """A synthetic RECURRING scored entry of the shape score_goal emits."""
    e = _entry(score=score, priority=priority, recurring=True)
    e["goal_id"] = goal_id
    e["recurring_overdue_ratio"] = ratio
    e["recurring_interval_hours"] = interval
    return e


def test_the_clamp_ratio_is_where_score_goal_stops_ordering_a_recurring_row():
    """The lift starts where the PRODUCER clamps: pin the derived ratio to score_goal's own
    recurring_urgency (guard-1362: test the emitter, not only the consumer)."""
    gs._ACTIVE_DIRECTIVES = []
    interval = 24.0

    def urgency_at(ratio):
        goal = {"id": "g-x-r", "title": "t", "priority": "LOW", "recurring": True,
                "interval_hours": interval,
                "lastAchievedAt": _ts(interval * (1.0 + ratio))}
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [])["raw"]["recurring_urgency"]

    assert abs(CAP_RATIO - 2.175) < 0.001
    assert urgency_at(CAP_RATIO - 0.05) < RCFG["urgency_max"]
    assert urgency_at(CAP_RATIO + 0.05) == RCFG["urgency_max"]


def test_exempt_recurring_row_past_the_clamp_takes_the_full_lift():
    # 12h cadence at overdue_ratio 6.0: 45.9h past the clamp, beyond full_boost_age_hours (36h)
    scored = [_rec_entry(score=9.19, ratio=6.0, interval=12.0, priority=1)]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    e = scored[0]
    assert e["breakdown"]["starvation_boost"] == CFG["max_boost"]
    assert e["score"] == round(9.19 + CFG["max_boost"], 2)
    assert e["raw"]["starvation_hours_past_clamp"] == round((6.0 - CAP_RATIO) * 12.0, 2)
    assert "starvation_age_hours" not in e["raw"]


def test_recurring_lift_ramps_with_hours_past_the_clamp():
    # A 6h cadence is monitor-class (exempt from ratio 1.0), so only the ramp varies here.
    def lift(past_h):
        e = _rec_entry(score=9.0, ratio=CAP_RATIO + past_h / 6.0, interval=6.0)
        gs.apply_starvation_boost([e], CFG_R, RCFG)
        return e["breakdown"].get("starvation_boost", 0.0)

    assert lift(6.0) == 0.0                   # inside min_age_hours of the clamp: zero, no key
    assert lift(12.0) == 0.0                  # at min_age_hours the ramp is 0
    assert abs(lift(24.0) - 2.0) < 0.01       # midpoint of 12 -> 36
    assert lift(36.0) == CFG["max_boost"]
    assert lift(500.0) == CFG["max_boost"]    # clamped at max_boost
    assert lift(500.0) >= lift(24.0) >= lift(12.0)


def test_a_zero_span_ramp_still_waits_min_age_hours_past_the_clamp():
    """full_boost_age_hours == min_age_hours makes the ramp a step. Below the clamp, and inside
    min_age_hours past it, a row must still read zero (the same edge the one-shot branch has)."""
    cfg = dict(CFG_R, full_boost_age_hours=CFG["min_age_hours"])
    below = _rec_entry(ratio=CAP_RATIO - 0.5, interval=6.0)   # monitor-class, below the clamp
    early = _rec_entry(ratio=CAP_RATIO + 1.0, interval=6.0)   # 6h past the clamp, inside min_age
    past = _rec_entry(ratio=CAP_RATIO + 4.0, interval=6.0)    # 24h past the clamp
    gs.apply_starvation_boost([below, early, past], cfg, RCFG)
    assert "starvation_boost" not in below["breakdown"]
    assert "starvation_boost" not in early["breakdown"]
    assert past["breakdown"]["starvation_boost"] == CFG["max_boost"]


def test_a_row_below_the_clamp_is_byte_identical():
    # monitor-class (exempt) but below the clamp: recurring_urgency still orders it
    before = _rec_entry(ratio=CAP_RATIO - 0.01, interval=6.0)
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    assert scored[0] == before


def test_a_recurring_row_that_is_not_overdue_is_byte_identical():
    before = _rec_entry(score=7.5, ratio=0.0, interval=24.0)
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    assert scored[0] == before


def test_a_row_below_the_exemption_bar_stays_bound_by_fw1():
    # 24h cadence at ratio 3.5: past the clamp, below the 5.0 bar apply_substantive_demotion still binds
    before = _rec_entry(score=9.0, ratio=3.5, interval=24.0)
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    assert scored[0] == before


def test_the_lift_uses_the_exemption_predicate_fw1_uses():
    bar = RCFG["substantive_demotion_overdue_exempt_ratio"]
    below = _rec_entry(ratio=bar - 0.01, interval=24.0)
    at = _rec_entry(ratio=bar, interval=24.0)
    gs.apply_starvation_boost([below, at], CFG_R, RCFG)
    assert "starvation_boost" not in below["breakdown"]
    assert at["breakdown"]["starvation_boost"] == CFG["max_boost"]


def test_a_young_one_shot_stays_identical_beside_a_lifted_recurring_row():
    young = _entry(score=5.0, priority=3, created_at=_ts(6))
    rec = _rec_entry(ratio=6.0, interval=12.0)
    before = copy.deepcopy(young)
    scored = [young, rec]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    assert scored[0] == before
    assert scored[1]["breakdown"]["starvation_boost"] == CFG["max_boost"]


def test_the_recurring_lift_is_bounded_and_boost_only():
    scored = [_rec_entry(score=9.0, ratio=r, interval=12.0) for r in (5.0, 20.0, 97.85, 1e6)]
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    for e in scored:
        assert 9.0 <= e["score"] <= 9.0 + CFG["max_boost"]
        assert e["breakdown"]["starvation_boost"] <= CFG["max_boost"] < 4.5


def test_recurring_enabled_false_restores_the_one_shot_only_pass():
    cfg = dict(CFG, recurring_enabled=False)
    one_shot = _entry(score=5.0, priority=3, created_at=_ts(30))
    switched_off = [copy.deepcopy(one_shot), _rec_entry(ratio=6.0, interval=12.0)]
    legacy = [copy.deepcopy(one_shot), _rec_entry(ratio=6.0, interval=12.0)]
    gs.apply_starvation_boost(switched_off, cfg, RCFG)
    gs.apply_starvation_boost(legacy, CFG)
    assert switched_off == legacy
    assert "starvation_boost" not in switched_off[1]["breakdown"]


def test_without_a_recurring_config_a_recurring_row_is_skipped():
    before = _rec_entry(ratio=6.0, interval=12.0)
    scored = [copy.deepcopy(before)]
    gs.apply_starvation_boost(scored, CFG_R)
    assert scored[0] == before


def test_a_recurring_row_with_no_readable_interval_or_ratio_is_skipped():
    no_interval = _rec_entry(ratio=6.0, interval=0.0)
    bare = _entry(score=9.0, recurring=True)  # none of the recurring fields
    before = [copy.deepcopy(no_interval), copy.deepcopy(bare)]
    scored = copy.deepcopy(before)
    gs.apply_starvation_boost(scored, CFG_R, RCFG)
    assert scored == before


def test_the_lift_puts_a_starved_subject_ahead_of_its_own_unblock():
    """The headline. A HIGH Unblock aged past the full ramp led its LOW recurring subject by
    3.05 on a measured read (12.24 against 9.19); the recurring lift reverses that order."""
    unblock = _entry(score=8.24, priority=3, created_at=_ts(44.9))
    unblock["goal_id"] = "g-x-unblock"
    subject = _rec_entry(goal_id="g-x-subject", score=9.19, ratio=6.14, interval=12.0, priority=1)

    def order(*args):
        scored = copy.deepcopy([unblock, subject])
        gs.apply_starvation_boost(scored, *args)
        return [e["goal_id"] for e in sorted(scored, key=lambda e: -e["score"])]

    assert order(CFG) == ["g-x-unblock", "g-x-subject"]            # the one-shot lift alone
    assert order(CFG_R, RCFG) == ["g-x-subject", "g-x-unblock"]    # with the recurring lift


def test_shipped_config_enables_the_recurring_lift():
    assert gs.STARVATION_CONFIG["recurring_enabled"] is True


def test_cmd_select_passes_the_recurring_config():
    """A pure-function test cannot see the call site: without the third argument the lift never
    fires in a real select and every test above stays green."""
    import ast
    tree = ast.parse((CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "apply_starvation_boost"]
    assert len(calls) == 1
    assert [getattr(a, "id", None) for a in calls[0].args] == [
        "scored", "STARVATION_CONFIG", "RECURRING_CONFIG"]

