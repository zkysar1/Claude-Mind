"""test_goal_selector_strategic_focus_floor.py --  regression.

Guards the STRATEGIC-FOCUS FLOOR and its inertness banner in goal-selector.

The floor is the implementation half of the standing user directive: the
per-goal `strategic_focus_boost` scalar (+1.5 final) cannot close the measured
deficit from a directive-lane row to the top of the pool (4.41 on cc-07,
2026-08-29, 1329 candidates, against an exploration_noise width of 1.22), and
guard-1895 rule (2) says an intervention sized below the contested band changes
almost nothing WHILE LOOKING LIKE A FIX. So the floor REORDERS one slot instead
of trying to win the lottery -- the remedy guard-1895's own corollary names.

The inertness banner is the other half, and it is the one that would have
prevented this goal's own false premise. `emit_strategic_focus_banner` returns
[] in SILENCE when the directive's lanes contribute no eligible candidate, which
is indistinguishable from "the directive is being honored". Measured the same
day: directive_boost was 0.00 on all 1329 candidates -- not outweighed, but
applied to nothing, because every lane goal was filtered upstream
(routed_to_agent 46, hypothesis_gate 12, deferred 2 of 68).

Module-load pattern mirrors test_goal_selector_allblocked_reread.py: capture and
restore MIND_AGENT around the module-level import.
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import sys
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


LANES = {"asp-368", "asp-369"}


def _pin_lanes(monkeypatch, lanes=LANES, weight=1.0):
    """Pin load_strategic_focus so the tests never read live team-state."""
    monkeypatch.setattr(
        gs, "load_strategic_focus",
        lambda: {"aspirations": set(lanes), "weight": weight})


@pytest.fixture(autouse=True)
def _pinned_roster(monkeypatch):
    """The claimability predicate keys on routes_away_from (), which
    reads the LIVE roster on every call. Pin it, or a box whose team-state lacks
    a name answers these routing assertions differently."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])


def _row(gid, asp, score, *, recurring=False, ia="either", routed=False,
         title=None, priority=None):
    row = {
        "goal_id": gid, "aspiration_id": asp, "score": score,
        "recurring": recurring, "intended_agent": ia, "routed_to_me": routed,
        "title": title if title is not None else f"title for {gid}",
    }
    # `priority` lives in the scoring breakdown, NOT at the top level -- it is
    # absent on 100% of hand-built rows and present on 100% of production ones
    # (1=LOW / 2=MEDIUM / 3=HIGH). Rows built without it carry no `raw` key at
    # all, which is exactly the shape every pre- test asserts against.
    if priority is not None:
        row["raw"] = {"priority": priority}
    return row


# --------------------------------------------------------------------------
# The floor fires
# --------------------------------------------------------------------------

def test_floor_hoists_lane_goal_over_higher_scoring_framework_goal(monkeypatch):
    """The whole point: a lane goal ranked LAST takes the top slot."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-115-2", "asp-115", 10.4),
        _row("g-368-9", "asp-368", 6.27),   # bottom of the pool
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is not None
    assert picked["goal_id"] == "g-368-9"
    assert scored[0]["goal_id"] == "g-368-9"
    assert scored[0].get("strategic_focus_pick") is True
    assert status["picked"] == "g-368-9"
    assert status["claimable"] == 1


def test_floor_never_rewrites_scores(monkeypatch):
    """Like apply_drain_lane, the floor REORDERS and never rescores -- so every
    non-floor pick stays byte-identical to pre-floor behavior."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 6.27),
    ]
    before = {r["goal_id"]: r["score"] for r in scored}
    gs.apply_strategic_focus_floor(scored, "alpha")
    after = {r["goal_id"]: r["score"] for r in scored}
    assert before == after


def test_floor_picks_highest_scoring_lane_row(monkeypatch):
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-369-5", "asp-369", 7.9),
        _row("g-368-9", "asp-368", 6.27),
    ]
    picked, _ = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-369-5"


# --------------------------------------------------------------------------
# The floor correctly declines -- each of these is a distinct no-op path
# --------------------------------------------------------------------------

def test_floor_yields_to_a_live_drain_lane_pick(monkeypatch):
    """guard-2331 direction B: displacing a lane pick re-starves what it just
    rescued, and the drain lane cannot retry for another full K-cycle."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-001-8", "asp-001", 9.0, recurring=True),
        _row("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(
        scored, "alpha", drain_lane_fired=True)
    assert picked is None
    assert status["yielded_to_drain_lane"] is True
    assert scored[0]["goal_id"] == "g-001-8"   # lane pick undisturbed


def test_floor_noop_when_top_eligible_pick_is_already_lane_work(monkeypatch):
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-368-1", "asp-368", 12.0),
        _row("g-115-1", "asp-115", 11.6),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["picked"] is None
    assert scored[0]["goal_id"] == "g-368-1"


def test_already_honored_by_a_nominee_is_reported_as_honored_by_merit(monkeypatch):
    """. The already-honored branch moves nothing, so `picked` stays
    None and a later floor that reads only the pick cannot tell a directive that
    already holds index 0 from no directive at all. The reducer-only floor
    displaced exactly that pick (22.33 under 6.12 on 2026-09-27, per the goal's
    progress_note). The status now says so."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-368-1", "asp-368", 12.0),
        _row("g-115-1", "asp-115", 11.6),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["honored_by_merit"] is True


def test_honored_by_merit_needs_a_nominee_not_lane_membership(monkeypatch):
    """A recurring sweep sitting in a lane's aspiration passes the 'top row is
    lane work' test but is excluded from nomination (clause ii), so it must not
    stand in for a directive that nothing is honoring."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-368-7", "asp-368", 12.0, recurring=True),
        _row("g-368-9", "asp-368", 9.0),
        _row("g-115-1", "asp-115", 8.0),
    ]
    _, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert status["claimable"] == 1          # the nominee exists, below the sweep
    assert status["honored_by_merit"] is False


def test_honored_by_merit_is_false_on_every_path_that_is_not_an_honor(monkeypatch):
    """The key is always present and defaults False: a hoist (the pick carries
    the signal then), a drain-lane yield, an empty pool and a missing directive."""
    _pin_lanes(monkeypatch)
    hoisted = [_row("g-115-1", "asp-115", 11.6), _row("g-368-9", "asp-368", 6.27)]
    picked, status = gs.apply_strategic_focus_floor(hoisted, "alpha")
    assert picked is not None and status["honored_by_merit"] is False

    yielded = [_row("g-001-8", "asp-001", 9.0, recurring=True),
               _row("g-368-9", "asp-368", 6.27)]
    _, status = gs.apply_strategic_focus_floor(
        yielded, "alpha", drain_lane_fired=True)
    assert status["honored_by_merit"] is False

    _, status = gs.apply_strategic_focus_floor([], "alpha")
    assert status["honored_by_merit"] is False

    _pin_lanes(monkeypatch, lanes=set())
    _, status = gs.apply_strategic_focus_floor(
        [_row("g-368-1", "asp-368", 12.0)], "alpha")
    assert status["honored_by_merit"] is False


def test_floor_does_not_nominate_a_recurring_lane_goal(monkeypatch):
    """Clause (ii), : swapping a routine sweep for a routine sweep
    cannot honor a directive whose premise is that product work outranks
    sweeps."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-369-14", "asp-369", 8.0, recurring=True),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["claimable"] == 0
    assert status["pool_lane_rows"] == 1   # seen, but not a nominee


def test_floor_does_not_nominate_work_routed_to_another_agent(monkeypatch):
    """The load-bearing pool constraint. Measured 2026-08-29: 46 of 68
    executable lane goals were routed to other agents, and a domain guardrail forbids
    running that host-bound GUI-tool work off-host. A floor reading the QUEUE rather
    than the post-filter pool would promote exactly those."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-7", "asp-368", 9.0, ia="foxtrot"),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["claimable"] == 0


def test_floor_nominates_a_goal_routed_to_me(monkeypatch):
    """Positive control for the predicate above: same shape, routed TO this
    agent, must fire. Without this, the routing test passes for a floor that
    never nominates anything at all."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-7", "asp-368", 9.0, ia="alpha"),
    ]
    picked, _ = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is not None and picked["goal_id"] == "g-368-7"


def test_floor_nominates_an_out_of_vocabulary_row(monkeypatch):
    """THE DISCRIMINATING CASE (). An intended_agent outside the live
    vocabulary (the cycle-detector's "any", a retired agent) routes nowhere:
    the claim path accepts it with no lane ceremony (g-115-3482), so the floor
    may spend its slot on it. The old `(None, "", "either", agent)` tuple
    excluded it. RED before the fix; the routed-to-foxtrot test above is its
    control (same shape, in-vocabulary, still excluded)."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-8", "asp-368", 9.0, ia="any"),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert status["claimable"] == 1, status
    assert picked is not None and picked["goal_id"] == "g-368-8"


def test_floor_noop_without_a_directive(monkeypatch):
    _pin_lanes(monkeypatch, lanes=set())
    scored = [_row("g-115-1", "asp-115", 11.6), _row("g-368-9", "asp-368", 6.0)]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["lanes"] == []
    assert scored[0]["goal_id"] == "g-115-1"


def test_floor_fails_open_on_unreadable_directive(monkeypatch):
    """Never raise, never block selection -- the ranked output every agent
    depends on must survive a broken directive."""
    def _boom():
        raise RuntimeError("team-state unreadable")
    monkeypatch.setattr(gs, "load_strategic_focus", _boom)
    scored = [_row("g-115-1", "asp-115", 11.6)]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["picked"] is None


def test_floor_noop_on_empty_pool(monkeypatch):
    _pin_lanes(monkeypatch)
    picked, status = gs.apply_strategic_focus_floor([], "alpha")
    assert picked is None
    assert status["pool_lane_rows"] == 0


# --------------------------------------------------------------------------
# The inertness banner -- the half that was missing
# --------------------------------------------------------------------------

def test_inert_banner_fires_when_no_lane_goal_reached_the_pool():
    """The measured live state on cc-07, 2026-08-29: directive names four lanes,
    zero of their goals are in the pool, so directive_boost is 0.00 everywhere
    and the floor cannot fire -- however either is tuned."""
    status = {"lanes": ["asp-368", "asp-369"], "pool_lane_rows": 0,
              "claimable": 0, "picked": None}
    buf = io.StringIO()
    with redirect_stderr(buf):
        warns = gs.emit_strategic_focus_inert_banner(status)
    out = buf.getvalue()
    assert len(warns) == 1
    assert "STRATEGIC-FOCUS INERT" in out
    assert "asp-368" in out and "asp-369" in out
    # It must NOT let a reader conclude the lanes are drained -- that conflation
    # is the defect (six prior diagnoses read DRAINED as OUTRANKED).
    assert "NOT evidence the lanes are drained" in out
    # And it must name the pure-read diagnostic rather than inviting a re-run of
    # `select`, which mutates drain-lane state (guard-2331).
    assert "goal-selector.sh blocked" in out


def test_inert_banner_silent_when_lane_rows_are_present():
    """Positive control (guard-4166): a fix whose effect is that something STOPS
    appearing needs a case shown NOT flipping, or the assertion above passes for
    a banner that never fires at all."""
    status = {"lanes": ["asp-368"], "pool_lane_rows": 3,
              "claimable": 1, "picked": "g-368-9"}
    buf = io.StringIO()
    with redirect_stderr(buf):
        warns = gs.emit_strategic_focus_inert_banner(status)
    assert warns == []
    assert buf.getvalue() == ""


def test_inert_banner_silent_without_a_directive():
    buf = io.StringIO()
    with redirect_stderr(buf):
        warns = gs.emit_strategic_focus_inert_banner(
            {"lanes": [], "pool_lane_rows": 0})
    assert warns == []
    assert buf.getvalue() == ""


def _pin_scoped_lane(monkeypatch):
    """The live shape of 2026-11-27: one lane written asp-374[tag:one-body]."""
    monkeypatch.setattr(gs, "load_strategic_focus", lambda: {
        "aspirations": {"asp-374"}, "weight": 1.0, "scope": {"asp-374": {"one-body"}}})


def test_inert_banner_names_a_scoped_lane_whose_pool_rows_lack_the_tag(monkeypatch):
    """A reader saw 98 asp-374 rows in the pool beside a banner saying none reached
    it, and took the banner for a filter. The rows were there; the lane is scoped
    to a tag none of them carried. The banner must say that, with the count."""
    _pin_scoped_lane(monkeypatch)
    scored = [_row("g-115-1", "asp-115", 9.0),
              _row("g-374-1", "asp-374", 5.0), _row("g-374-2", "asp-374", 4.0)]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None and status["pool_lane_rows"] == 0
    assert status["scoped_out"] == {"asp-374": {"rows": 2, "tags": ["one-body"]}}
    buf = io.StringIO()
    with redirect_stderr(buf):
        warns = gs.emit_strategic_focus_inert_banner(status)
    assert len(warns) == 1
    assert ("SCOPED LANE: the directive covers asp-374 only for goals tagged one-body, "
            "and 2 asp-374 row(s) ARE in the ranked pool without one") in buf.getvalue()


def test_a_tagged_row_of_a_scoped_lane_is_a_lane_row_and_nothing_is_scoped_out(monkeypatch):
    """Positive control: a tagged row is covered, so the banner stays silent and the
    untagged sibling is the only row counted out."""
    _pin_scoped_lane(monkeypatch)
    tagged = _row("g-374-1", "asp-374", 5.0)
    tagged["tags"] = ["one-body"]
    scored = [tagged, _row("g-374-2", "asp-374", 4.0)]
    _picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert status["pool_lane_rows"] == 1
    assert status["scoped_out"] == {"asp-374": {"rows": 1, "tags": ["one-body"]}}
    buf = io.StringIO()
    with redirect_stderr(buf):
        assert gs.emit_strategic_focus_inert_banner(status) == []
    assert buf.getvalue() == ""


def test_a_whole_lane_directive_counts_nothing_scoped_out(monkeypatch):
    _pin_lanes(monkeypatch)
    _picked, status = gs.apply_strategic_focus_floor([_row("g-115-1", "asp-115", 9.0)], "alpha")
    assert status["pool_lane_rows"] == 0 and status["scoped_out"] == {}
    buf = io.StringIO()
    with redirect_stderr(buf):
        gs.emit_strategic_focus_inert_banner(status)
    assert "STRATEGIC-FOCUS INERT" in buf.getvalue() and "SCOPED LANE" not in buf.getvalue()


def test_floor_banner_states_the_pick_is_sanctioned():
    """The claim chokepoint accepts a floor pick without a deviation code only
    because write_scorer_verdict records scored[0] AFTER the hoist. The banner
    must say so, or an agent files a needless deviation -- or worse, reads the
    hoist as a scoring anomaly (guard-2331's own prescription for lane picks)."""
    buf = io.StringIO()
    picked = _row("g-368-9", "asp-368", 6.27)
    with redirect_stderr(buf):
        gs.emit_strategic_focus_floor_banner(picked, {"claimable": 2})
    out = buf.getvalue()
    assert "STRATEGIC-FOCUS FLOOR" in out
    assert "g-368-9" in out
    assert "without a deviation code" in out
    assert "Scores are UNCHANGED" in out


def test_floor_banner_silent_when_nothing_was_picked():
    buf = io.StringIO()
    with redirect_stderr(buf):
        gs.emit_strategic_focus_floor_banner(None, {"claimable": 0})
    assert buf.getvalue() == ""


# ------------------------------------- shared exclusion source ()
#
# The floor and the banner both pick ONE lane row to put in front of the agent,
# and both now source the exclusion list from gs.lane_nominee_exclusion. Fixing
# only the banner would have been the guard-2128 shape -- a pattern converted at
# SOME call sites reads as complete. The floor is the site that matters more:
# the banner ADVISES, whereas a hoist here reaches index 0 and then
# write_scorer_verdict makes the claim chokepoint accept it WITHOUT a deviation
# code, so an excluded goal promoted here meets no friction at all.


def test_floor_does_not_nominate_a_hypothesis_resolution_lane_goal(monkeypatch):
    """Clause (i). Non-recurring, so the pre-fix `not recurring` filter that
    already lived here could not see it."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-369-14", "asp-369", 8.0,
             title="Resolve hypothesis: does recency-decay flip argmax"),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["claimable"] == 0
    assert status["pool_lane_rows"] == 1   # seen, but not a nominee
    assert scored[0]["goal_id"] == "g-115-1", "no hoist happened"


def test_floor_does_not_nominate_an_owner_parked_lane_goal(monkeypatch):
    """The severe case. A hoist here puts an owner-held goal at index 0 and the
    claim chokepoint then accepts it with no deviation code at all -- the agent
    crosses a dated first-person owner instruction with zero friction and a
    banner telling it the pick is sanctioned."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 8.0, title="PARKED (LOW): keep US for now"),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["claimable"] == 0
    assert scored[0]["goal_id"] == "g-115-1"
    assert "strategic_focus_pick" not in scored[1]


def test_floor_still_hoists_a_clean_lane_goal_ranked_below_an_excluded_one(
        monkeypatch):
    """Anti-vacuity (guard-1220), and the ordering half: `nominees[0]` takes the
    best row AFTER filtering, so an excluded row ranked above a clean one must
    not suppress the hoist -- it must be skipped over."""
    _pin_lanes(monkeypatch)
    clean = _row("g-369-20", "asp-369", 7.0, title="Ship the pricing page")
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 8.0, title="PARKED (LOW): held"),
        _row("g-369-14", "asp-369", 7.5, recurring=True),
        clean,
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is clean
    assert status["claimable"] == 1
    assert status["pool_lane_rows"] == 3
    assert scored[0] is clean
    assert clean["strategic_focus_pick"] is True


# --------------------------------------------------------------------------
# Priority outranks score among nominees ()
# --------------------------------------------------------------------------

def test_floor_prefers_higher_priority_lane_row_over_higher_scoring_low_one(
        monkeypatch):
    """THE MEASURED DEFECT, with the real numbers.  (LOW, 14.08) was
    hoisted to rank 0 on four separate passes across two boxes, over MEDIUM lane
    rows at 13.57 -- because the nominee pick read a SCORE-sorted list and
    priority is only one of ~20 scoring terms. Each pass cost a
    claim/read/release cycle to decline a goal that had been deliberately
    downgraded and released in one step so it would NOT re-arm."""
    _pin_lanes(monkeypatch)
    low = _row("g-358-86", "asp-368", 14.08, priority=1)
    medium = _row("g-373-87", "asp-369", 13.57, priority=2)
    scored = [_row("g-115-1", "asp-115", 18.13), low, medium]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is medium, "the LOW row out-scores the MEDIUM one and must still lose"
    assert scored[0] is medium
    assert status["picked"] == "g-373-87"
    assert "strategic_focus_pick" not in low


def test_floor_breaks_a_priority_tie_by_score(monkeypatch):
    """Ordering is (priority, score) -- within one priority the best-scored row
    still wins, which is the whole pre-existing behavior."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-369-5", "asp-369", 7.9, priority=2),
        _row("g-368-9", "asp-368", 6.27, priority=2),
    ]
    picked, _ = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-369-5"


def test_floor_treats_an_absent_priority_as_medium(monkeypatch):
    """`raw` is absent on hand-built rows and present on 100% of production
    ones, so an unknown priority must sort as the MEDIUM default -- a row with
    no `raw` must neither outrank a real HIGH nor lose to a real LOW."""
    _pin_lanes(monkeypatch)
    bare = _row("g-369-5", "asp-369", 7.9)              # no `raw` key at all
    low = _row("g-368-9", "asp-368", 9.9, priority=1)   # out-scores `bare`
    picked, _ = gs.apply_strategic_focus_floor([_row("g-115-1", "asp-115", 11.6),
                                                low, bare], "alpha")
    assert picked is bare, "absent priority must beat an explicit LOW"

    _pin_lanes(monkeypatch)
    bare2 = _row("g-369-5", "asp-369", 9.9)             # out-scores the HIGH
    high = _row("g-368-9", "asp-368", 7.0, priority=3)
    picked2, _ = gs.apply_strategic_focus_floor([_row("g-115-1", "asp-115", 11.6),
                                                 bare2, high], "alpha")
    assert picked2 is high, "absent priority must lose to an explicit HIGH"


def test_lane_nominee_rank_is_total_and_fail_open():
    """The shared key both nominee sites use. Malformed rows must not raise --
    a floor bug must never suppress the ranked output every agent depends on."""
    assert gs.lane_nominee_rank({"raw": {"priority": 3}, "score": 1.0}) > \
           gs.lane_nominee_rank({"raw": {"priority": 2}, "score": 99.0})
    assert gs.lane_nominee_rank({"score": 5.0}) == (2.0, 5.0)
    assert gs.lane_nominee_rank({"raw": None, "score": None}) == (2.0, 0.0)
    assert gs.lane_nominee_rank({"raw": {"priority": "nope"}, "score": "x"}) == (2.0, 0.0)
    assert gs.lane_nominee_rank({}) == (2.0, 0.0)


# --------------------------------------------------------------------------
# Role gate ()
# --------------------------------------------------------------------------
#
# THE DEFECT. The floor's nominee list filtered on the directive's exclusion
# classes and on claimability and nothing else, so a lane goal only the reducer
# can do reached index 0 for a WORKER under a banner reading "claim it without a
# deviation code". Per the goal's own record,  (reducer-bound,
# executable_by_role never stamped) was role-released by four worker Bodies in
# under two hours while the floor kept promoting it;  was released a
# fourth time 2 h 39 min after it was stamped.
#
# The role signals go through gs._reducer_policy_inputs, the seam
# test_reducer_selection_policy.py stubs, so no env var or running-session-id
# file is touched. `_as` returns the list of agent dirs each call handed the
# seam: a call site that forgets `agent_dir=` hands it None and a reducer then
# reads as UNKNOWN, which would silently re-open this defect for the reducer.

WORKER = ("worker", "sid-w", "sid-r")
REDUCER = (None, "sid-r", "sid-r")
OBSERVER = (None, "sid-o", "sid-r")    # reader/assistant session: has neither signal
UNBOUND = (None, "", "")               # ad-hoc CLI run


def _as(monkeypatch, signals):
    seen = []

    def _inputs(agent_dir):
        seen.append(agent_dir)
        return signals

    monkeypatch.setattr(gs, "_reducer_policy_inputs", _inputs)
    return seen


def _reducer_only(gid, asp, score, **kw):
    r = _row(gid, asp, score, **kw)
    r["executable_by_role"] = "reducer"
    return r


def _role_released(gid, asp, score, **kw):
    r = _row(gid, asp, score, **kw)
    r["role_release_at"] = "2026-11-02T03:59:04"
    return r


def test_worker_is_never_handed_a_reducer_only_lane_row(monkeypatch):
    """The defect, pinned. A worker Body must not have a reducer-only lane row
    promoted as the directive pick."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _reducer_only("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None, "a worker was handed reducer-only work by the floor"
    assert scored[0]["goal_id"] == "g-115-1", "index 0 must be untouched for a worker"
    assert "strategic_focus_pick" not in scored[1]
    assert status["claimable"] == 0
    assert status["role_excluded_reducer_only"] == 1


def test_reducer_body_still_gets_the_reducer_only_lane_pick(monkeypatch):
    """The no-regression half, and the reason the gate is role-keyed and not an
    unconditional exclusion: reducer-only work is the reducer's to do, and the
    directive's slot is how it reaches it."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, REDUCER)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _reducer_only("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is not None and picked["goal_id"] == "g-368-9"
    assert scored[0]["goal_id"] == "g-368-9"
    assert status["role_excluded_reducer_only"] == 0


@pytest.mark.parametrize("signals", [OBSERVER, UNBOUND], ids=["observer", "unbound"])
def test_a_body_that_is_not_a_confirmed_reducer_excludes(monkeypatch, signals):
    """UNKNOWN excludes, as in the drain lane. The asymmetry is the argument: an
    excluded row still competes on score, while an included one costs a claim
    that must be released and re-selected."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, signals)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _reducer_only("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert status["role_excluded_reducer_only"] == 1


def test_gate_is_narrow_a_clean_lane_row_still_hoists_for_a_worker(monkeypatch):
    """Excludes ONLY reducer-bound rows. Without this, 'workers get no floor'
    would pass every test above while silently deleting the directive for the
    role that runs most of the goals."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    clean = _row("g-369-5", "asp-369", 5.0)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _reducer_only("g-368-9", "asp-368", 9.0),     # out-scores the clean row
        clean,
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is clean, "the reducer-only row must be skipped, not win"
    assert scored[0] is clean
    assert status["claimable"] == 1
    assert status["role_excluded_reducer_only"] == 1


def test_counters_count_rows_kept_out_not_rows_merely_present(monkeypatch):
    """A reducer-bound row another filter already rejects (a recurring sweep, a
    row routed to another agent) is not kept out BY the role gate, so counting it
    would report an exclusion that never happened (guard-1760)."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _reducer_only("g-368-7", "asp-368", 9.0, recurring=True),
        _reducer_only("g-368-8", "asp-368", 8.0, ia="foxtrot"),
        _reducer_only("g-368-9", "asp-368", 7.0),
    ]
    _, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert status["role_excluded_reducer_only"] == 1, status


def test_worker_is_never_handed_a_row_a_peer_role_released(monkeypatch):
    """The UNSTAMPED half.  carried no executable_by_role, so the field
    gate could not see it; the typed role release on its record is the only
    evidence a Body declined it."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _role_released("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert scored[0]["goal_id"] == "g-115-1"
    assert status["role_excluded_role_released"] == 1
    assert status["role_excluded_reducer_only"] == 0


def test_reducer_keeps_a_row_a_worker_role_released(monkeypatch):
    """A worker's 'this is not worker work' is the reducer's cue to take the
    goal, not a reason to hide it from the Body that can."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, REDUCER)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _role_released("g-368-9", "asp-368", 6.27),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is not None and picked["goal_id"] == "g-368-9"
    assert status["role_excluded_role_released"] == 0


def test_a_row_that_is_both_counts_once_under_reducer_only(monkeypatch):
    """The two counters PARTITION what was kept out, as the drain lane's do."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    both = _reducer_only("g-368-9", "asp-368", 6.27)
    both["role_release_at"] = "2026-11-02T03:59:04"
    _, status = gs.apply_strategic_focus_floor(
        [_row("g-115-1", "asp-115", 11.6), both], "alpha")
    assert status["role_excluded_reducer_only"] == 1
    assert status["role_excluded_role_released"] == 0


def _emitted(gid, asp, monkeypatch, **extra):
    """A row from the REAL score_goal rather than a hand-built one (guard-5921: a
    hand-built row proves the predicate and never the wiring). epsilon=0 turns the
    exploration noise off so the row is deterministic."""
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    goal = {"id": gid, "title": f"title for {gid}", "priority": "MEDIUM"}
    goal.update(extra)
    cand = {"goal": goal, "aspiration": {"id": asp}, "source": "world"}
    return gs.score_goal(cand, {}, [], [], epsilon=0.0)


def test_real_score_goal_rows_feed_the_role_gate(monkeypatch):
    """The key the floor reads is the key score_goal writes, and a release record
    shaped like the daemon's (box / agent / kind / reason / at) produces it. The
    control is the same goal without the record: the floor DOES promote it, so the
    exclusion above is the record's doing and not a floor that nominates nothing."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    recent = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    record = [{"box": "zc-11", "agent": "alpha", "kind": "role",
               "reason": "reducer work", "at": recent}]
    declined = _emitted("g-368-9", "asp-368", monkeypatch, release_negatives=record)
    control = _emitted("g-368-9", "asp-368", monkeypatch)
    assert declined["role_release_at"] == recent
    assert "role_release_at" not in control, "the key must be sparse"

    picked, status = gs.apply_strategic_focus_floor(
        [_row("g-115-1", "asp-115", 99.0), declined], "alpha")
    assert picked is None
    assert status["role_excluded_role_released"] == 1

    picked, _ = gs.apply_strategic_focus_floor(
        [_row("g-115-1", "asp-115", 99.0), control], "alpha")
    assert picked is control


def test_floor_banner_says_what_the_role_gate_kept_out():
    """A reader who expected another lane goal must be able to see it was
    withheld from THIS Body, not overlooked."""
    buf = io.StringIO()
    picked = _row("g-369-5", "asp-369", 5.0)
    status = {"claimable": 1, "role_excluded_reducer_only": 2,
              "role_excluded_role_released": 1}
    with redirect_stderr(buf):
        gs.emit_strategic_focus_floor_banner(picked, status)
    out = buf.getvalue()
    assert "3 other lane row(s) were kept out" in out
    assert "declared reducer-only: 2" in out
    assert "role grounds in the last 24 h: 1" in out
    assert "without a deviation code" in out, "the sanctioned-pick sentence must remain"


def test_floor_banner_is_silent_about_the_gate_when_it_kept_nothing_out():
    buf = io.StringIO()
    with redirect_stderr(buf):
        gs.emit_strategic_focus_floor_banner(
            _row("g-369-5", "asp-369", 5.0),
            {"claimable": 1, "role_excluded_reducer_only": 0,
             "role_excluded_role_released": 0})
    assert "kept out" not in buf.getvalue()


# ---- the advisory banner names the goal the floor would hoist ---------------

def _sweep_over_lane(*lane_rows):
    return [_row("g-001-1", "asp-001", 11.29, recurring=True), *lane_rows]


def test_advisory_banner_does_not_name_a_reducer_only_row_to_a_worker(
        monkeypatch, capsys):
    """The banner prescribes `--deviation meta-tiebreaker` for the goal it names,
    so naming a reducer-only row would steer a worker into the very claim the
    floor no longer offers."""
    _pin_lanes(monkeypatch)
    _as(monkeypatch, WORKER)
    scored = _sweep_over_lane(_reducer_only("g-368-9", "asp-368", 10.0))
    assert gs.emit_strategic_focus_banner(scored, "alpha") == []
    assert capsys.readouterr().err == ""


def test_advisory_banner_still_names_a_reducer_only_row_to_the_reducer(
        monkeypatch, capsys):
    _pin_lanes(monkeypatch)
    _as(monkeypatch, REDUCER)
    scored = _sweep_over_lane(_reducer_only("g-368-9", "asp-368", 10.0))
    warns = gs.emit_strategic_focus_banner(scored, "alpha")
    assert len(warns) == 1 and "g-368-9" in warns[0]


def test_advisory_banner_and_floor_name_the_same_goal_for_a_worker(
        monkeypatch, capsys):
    """The pair's shared contract (): the goal the banner tells the
    agent to prefer is the goal the floor would actually hoist. Gating only one of
    them would make them disagree."""
    _pin_lanes(monkeypatch)
    seen = _as(monkeypatch, WORKER)
    scored = _sweep_over_lane(
        _reducer_only("g-368-9", "asp-368", 10.5),     # out-scores the clean row
        _row("g-369-5", "asp-369", 10.0))
    warns = gs.emit_strategic_focus_banner(scored, "alpha", agent_dir="AGENT-DIR")
    assert len(warns) == 1
    assert "g-369-5" in warns[0] and "g-368-9" not in warns[0]
    picked, _ = gs.apply_strategic_focus_floor(
        scored, "alpha", agent_dir="AGENT-DIR")
    assert picked["goal_id"] == "g-369-5"
    assert seen == ["AGENT-DIR", "AGENT-DIR"], "both gates must receive the agent dir"


# ---- the real cmd_select call sites -----------------------------------------

def _select_as(monkeypatch, tmp_path, capsys, signals, specs, *, released=(),
               real_emission=False):
    """Drive the REAL cmd_select as a Body with `signals`.

    specs: (goal_id, aspiration_id, score, executable_by_role). Only what sits
    outside the code under test is stubbed: the stores read_jsonl returns, the
    scorer (rows are built here with the passthrough keys the hoists read), and
    the live-state readers. The policy diary stub is not tidiness: a reducer's
    floor appends to the LIVE agent's append-only diary.
    `released`: goal ids that carry the record a Body's `--reason-kind role`
    release leaves (a recent `kind: role` entry in release_negatives).
    `real_emission`: run the REAL score_goal and overwrite only its score, so the
    keys the hoists read (executable_by_role, the derived role_release_at) come
    from the code that emits them in production, and only the order is pinned.
    Returns (emitted rows, stderr text, agent dirs the role seam was handed,
    the tmp agent dir).
    """
    recent = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    by_asp = {}
    for gid, asp, _score, role in specs:
        g = {"id": gid, "title": f"goal {gid}", "status": "pending",
             "participants": ["agent"], "category": "test", "priority": "MEDIUM"}
        if role:
            g["executable_by_role"] = role
        if gid in released:
            g["release_negatives"] = [{"box": "box-a", "agent": "alpha",
                                       "kind": "role", "reason": "reducer work",
                                       "at": recent}]
        by_asp.setdefault(asp, []).append(g)
    scores = {gid: score for gid, _asp, score, _role in specs}
    real_score = gs.score_goal      # captured before the patch below

    def _rj(path):
        if path == gs.WORLD_ASP_PATH:
            return [{"id": a, "status": "active", "goals": gl}
                    for a, gl in by_asp.items()]
        return []

    def _score(c, wm, resolved, sc, **kw):
        g = c["goal"]
        if real_emission:
            row = real_score(c, wm, resolved, sc, **kw)
            row["score"] = scores[g["id"]]
            return row
        return {
            "goal_id": g["id"], "aspiration_id": c["aspiration"]["id"],
            "source": c.get("source", "world"), "title": g.get("title", ""),
            "score": scores[g["id"]], "intended_agent": "either",
            "executable_by_role": g.get("executable_by_role"),
            "recurring": False, "recurring_overdue_ratio": 0.0,
            "recurring_interval_hours": 24.0, "raw": {}, "breakdown": {},
        }

    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    # The sidecar writers no-op without a local-paths.conf in AGENT_DIR.
    (agent_dir / "local-paths.conf").write_text("placeholder\n")
    seen = _as(monkeypatch, signals)
    monkeypatch.setattr(gs, "AGENT_DIR", agent_dir)
    monkeypatch.setattr(gs, "read_jsonl", _rj)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})
    monkeypatch.setattr(gs, "load_recent_class_completions", lambda window_size=20: [])
    monkeypatch.setattr(gs, "load_exploration_params", lambda: (0.0, 0.0))
    monkeypatch.setattr(gs, "score_goal", _score)
    monkeypatch.setattr(gs, "_record_strategy_application", lambda *a, **k: None)
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: {"git-push"})
    monkeypatch.setattr(gs, "_load_team_state_cached", lambda: {})
    monkeypatch.setattr(gs, "_append_policy_diary", lambda entry, agent_dir: None)
    monkeypatch.setattr(gs, "emit_directive_honor_banner", lambda *a, **k: [])
    if real_emission:
        monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    gs.cmd_select(argparse.Namespace())
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err, seen, agent_dir


def test_select_as_a_worker_does_not_promote_a_reducer_only_lane_goal(
        monkeypatch, tmp_path, capsys):
    """THE SELECTOR RUN on a worker Body, through the real call sites: nothing in
    the emitted head or on stderr promotes the reducer-only lane goal, and the
    verdict sidecar (what the claim chokepoint reads) keeps the scorer's top."""
    _pin_lanes(monkeypatch)
    emitted, err, seen, agent_dir = _select_as(
        monkeypatch, tmp_path, capsys, WORKER,
        [("g-115-1", "asp-115", 9.0, None),
         ("g-368-9", "asp-368", 4.0, "reducer")])
    assert [g["goal_id"] for g in emitted] == ["g-115-1", "g-368-9"]
    assert "STRATEGIC-FOCUS FLOOR" not in err
    assert "strategic_focus_pick" not in emitted[1]
    assert seen and all(d == agent_dir for d in seen), (
        f"a call site did not hand the Body's agent dir to the role seam: {seen}")
    verdict = json.loads((agent_dir / "session" / "scorer-verdict.json")
                         .read_text(encoding="utf-8"))
    assert verdict["top_goal_id"] == "g-115-1"


def test_select_as_the_reducer_still_promotes_the_reducer_only_lane_goal(
        monkeypatch, tmp_path, capsys):
    """Positive control for the test above, and the no-regression half: the same
    queue as the reducer hoists the goal, so the worker run's silence is the
    gate's doing and not a harness in which the floor can never fire."""
    _pin_lanes(monkeypatch)
    emitted, err, _, _ = _select_as(
        monkeypatch, tmp_path, capsys, REDUCER,
        [("g-115-1", "asp-115", 9.0, None),
         ("g-368-9", "asp-368", 4.0, "reducer")])
    assert [g["goal_id"] for g in emitted] == ["g-368-9", "g-115-1"]
    assert emitted[0]["strategic_focus_pick"] is True
    assert err.count("STRATEGIC-FOCUS FLOOR") == 1


def test_select_as_a_worker_promotes_the_clean_lane_goal_and_says_what_it_skipped(
        monkeypatch, tmp_path, capsys):
    _pin_lanes(monkeypatch)
    emitted, err, _, _ = _select_as(
        monkeypatch, tmp_path, capsys, WORKER,
        [("g-115-1", "asp-115", 9.0, None),
         ("g-368-9", "asp-368", 4.0, "reducer"),
         ("g-369-5", "asp-369", 3.0, None)])
    assert emitted[0]["goal_id"] == "g-369-5"
    assert emitted[0]["strategic_focus_pick"] is True
    assert "1 other lane row(s) were kept out" in err


@pytest.mark.parametrize("signals,released,promoted", [
    (WORKER, {"g-368-9"}, False),
    (WORKER, set(), True),
    (REDUCER, {"g-368-9"}, True),
], ids=["worker-after-a-role-release", "worker-no-release-control",
        "reducer-after-a-role-release"])
def test_select_after_a_recorded_role_release_through_the_real_scorer(
        monkeypatch, tmp_path, capsys, signals, released, promoted):
    """Outcome 2 of , as a selector run: the lane goal carries NO
    executable_by_role, only the record a `--reason-kind role` release leaves.
    That record goes through the REAL score_goal (which derives the row key the
    gate reads) and the REAL cmd_select. On a worker Body the next select after
    the release promotes nothing; the no-record control shows the floor DOES fire
    for a worker in this harness, and the reducer case shows a reducer keeps the
    goal."""
    _pin_lanes(monkeypatch)
    emitted, err, _, _ = _select_as(
        monkeypatch, tmp_path, capsys, signals,
        [("g-115-1", "asp-115", 9.0, None), ("g-368-9", "asp-368", 4.0, None)],
        released=released, real_emission=True)
    if promoted:
        assert [g["goal_id"] for g in emitted] == ["g-368-9", "g-115-1"]
        assert emitted[0]["strategic_focus_pick"] is True
        assert err.count("STRATEGIC-FOCUS FLOOR") == 1
    else:
        assert [g["goal_id"] for g in emitted] == ["g-115-1", "g-368-9"]
        assert "STRATEGIC-FOCUS FLOOR" not in err
        assert "strategic_focus_pick" not in emitted[1]
