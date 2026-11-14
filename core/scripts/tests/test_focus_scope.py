"""Lane scope in the strategic_focus directive: asp-NNN[tag:x] (owner chat 2026-11-13).

A scoped lane counts as focus only for its goals carrying a listed tag. The scope is
parsed once (_focus_scope) and read by every consumer: the selector's boost, floor and
banner, the directive-mix surface, the focus-lane relief in intake pressure, and the goal
flow report. These tests pin the parser and that each consumer covers the SAME goals.
"""

from __future__ import annotations

import datetime as dt
import importlib
import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _focus_scope as fs  # noqa: E402
import directive_mix_check as dmc  # noqa: E402
import intake_pressure as ip  # noqa: E402

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

_spec = importlib.util.spec_from_file_location("goal_flow_report_fs", SCRIPTS / "goal-flow-report.py")
gfr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gfr)

PROSE = ("BOOSTED: asp-374[tag:one-body] goes first, then asp-335. "
         "History: asp-374 was boosted whole until today.")


@pytest.fixture(autouse=True)
def _reset_selector_caches():
    gs._STRATEGIC_FOCUS = None
    gs._TEAM_STATE_CACHE = None
    yield
    gs._STRATEGIC_FOCUS = None
    gs._TEAM_STATE_CACHE = None


@pytest.fixture
def focus(monkeypatch):
    def _set(primary):
        state = {"strategic_focus": {"primary": primary}}
        monkeypatch.setattr(gs, "_load_team_state_cached", lambda: state)
        gs._STRATEGIC_FOCUS = None
        return state
    return _set


# ---------------------------------------------------------------- the parser


def test_a_bare_lane_is_whole_and_a_scoped_lane_is_narrowed():
    lanes, scope = fs.parse(PROSE)
    assert lanes == {"asp-374", "asp-335"}
    assert scope == {"asp-374": {"one-body"}}


def test_a_bare_mention_elsewhere_does_not_widen_a_scoped_lane():
    """The history sentence names asp-374 bare; the scope still holds."""
    lanes, scope = fs.parse(PROSE)
    assert not fs.covers("asp-374", ["other"], lanes, scope)
    assert fs.covers("asp-374", ["one-body"], lanes, scope)


def test_several_tags_and_several_scoped_mentions_union():
    lanes, scope = fs.parse("asp-1[tag:a,b] and asp-1[tag:c]; asp-2[tag:d]")
    assert scope == {"asp-1": {"a", "b", "c"}, "asp-2": {"d"}}
    assert fs.covers("asp-1", ["c"], lanes, scope)
    assert not fs.covers("asp-2", ["a"], lanes, scope)


@pytest.mark.parametrize("tags", [None, [], "one-body", ("x", "one-body")])
def test_covers_reads_any_tag_shape(tags):
    lanes, scope = fs.parse("asp-9[tag:one-body]")
    want = tags not in (None, [])
    assert fs.covers("asp-9", tags, lanes, scope) is want


def test_an_unnamed_lane_or_an_empty_id_is_never_covered():
    lanes, scope = fs.parse(PROSE)
    assert not fs.covers("asp-115", ["one-body"], lanes, scope)
    assert not fs.covers("", ["one-body"], lanes, scope)
    assert not fs.covers(None, None, lanes, scope)
    assert fs.covers("asp-335", None, lanes, scope)          # an unscoped lane stays whole


@pytest.mark.parametrize("text", ["asp-374[tag:]", "asp-374[tag:One-Body]", "asp-374 [tag:x]",
                                  "asp-374[tags:x]"])
def test_a_malformed_scope_is_not_a_scope_and_the_lane_stays_whole(text):
    """Under-matching is the safe direction: a typo leaves the pre-scope behavior."""
    lanes, scope = fs.parse(text)
    assert lanes == {"asp-374"} and scope == {}


# ------------------------------------------------------------- the selector


def test_the_boost_reaches_only_the_scoped_lanes_tagged_goals(focus):
    focus(PROSE)
    sf = gs.load_strategic_focus()
    assert sf["scope"] == {"asp-374": {"one-body"}}
    w = sf["weight"]
    assert gs.strategic_focus_boost("asp-374", 0.5, ["one-body", "x"]) == w
    assert gs.strategic_focus_boost("asp-374", 0.5, ["x"]) == 0.0
    assert gs.strategic_focus_boost("asp-374", 0.5) == 0.0
    assert gs.strategic_focus_boost("asp-335", 0.5) == w


def _row(gid, asp, score, tags=None):
    return {"goal_id": gid, "aspiration_id": asp, "score": score, "recurring": False,
            "intended_agent": "either", "routed_to_me": False, "title": f"t {gid}",
            "tags": list(tags or [])}


@pytest.fixture(autouse=True)
def _pinned_roster(monkeypatch):
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])


def test_the_floor_hoists_only_a_covered_row_of_a_scoped_lane(focus):
    focus("asp-374[tag:one-body]")
    scored = [_row("g-115-1", "asp-115", 11.0), _row("g-374-1", "asp-374", 9.0),
              _row("g-374-2", "asp-374", 6.0, ["one-body"])]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-374-2" and status["pool_lane_rows"] == 1
    assert scored[0]["goal_id"] == "g-374-2"


def test_a_scoped_lane_with_no_covered_row_hoists_nothing(focus):
    focus("asp-374[tag:one-body]")
    scored = [_row("g-115-1", "asp-115", 11.0), _row("g-374-1", "asp-374", 9.0)]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None and status["pool_lane_rows"] == 0
    assert [s["goal_id"] for s in scored] == ["g-115-1", "g-374-1"]


def test_an_untagged_row_of_a_scoped_lane_does_not_count_as_honoring_it(focus):
    """The scorer's own top pick sits in the lane but outside its scope: the floor still
    hoists the covered row instead of reading the top pick as the directive honored."""
    focus("asp-374[tag:one-body]")
    scored = [_row("g-374-1", "asp-374", 11.0), _row("g-374-2", "asp-374", 6.0, ["one-body"])]
    picked, _status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-374-2"


# ------------------------------------------------ one scope for every consumer


def test_the_mix_surface_reads_the_selectors_scope(focus):
    state = focus(PROSE)
    lanes, scope, _text = dmc.focus_directive(state)
    sf = gs.load_strategic_focus()
    assert set(lanes) == sf["aspirations"] and scope == sf["scope"]


def test_the_mix_surface_counts_only_covered_closes_and_eligibility():
    now = dt.datetime(2026, 11, 13, 14, 0, 0)
    done = "2026-11-13T10:00:00"
    goals = [
        {"id": "g-374-1", "asp_id": "asp-374", "status": "completed", "completed_date": done,
         "tags": ["one-body"]},
        {"id": "g-374-2", "asp_id": "asp-374", "status": "completed", "completed_date": done},
        {"id": "g-374-3", "asp_id": "asp-374", "status": "pending", "tags": ["one-body"]},
        {"id": "g-374-4", "asp_id": "asp-374", "status": "pending"},
        {"id": "g-335-1", "asp_id": "asp-335", "status": "completed", "completed_date": done},
    ]
    out = dmc.build({"strategic_focus": {"primary": PROSE}}, goals, 24, now)
    assert out["closes_total"] == 3
    assert out["closes_on_directive"] == 2            #  and , not 
    assert out["focus_eligible"] == 1                 #  only


def test_relief_measures_a_scoped_lane_on_its_covered_goals_and_relieves_only_them():
    now = dt.datetime(2026, 11, 13, 14, 0, 0)
    cfg = ip.parse_config({"pressure": {
        "enabled": True, "enter_depth_days": 14, "exit_depth_days": 10, "recompute_hours": 6,
        "stale_after_hours": 24, "park_origins": [], "promote_cap_under_pressure": 0,
        "focus_lane_relief": {"enabled": True, "lane_floor": 3}}}, {"age_days": 3})
    assert cfg["focus_lane_relief"]["enabled"], "the fixture must turn relief on"
    goals = [{"id": f"g-374-{i}", "status": "pending"} for i in range(5)]
    goals.append({"id": "g-374-9", "status": "pending", "tags": ["one-body"]})
    live = [{"id": "asp-374", "status": "active", "goals": goals}]
    kw = dict(now=now, cfg=cfg, ready=lambda g, done, t: g.get("status") == "pending",
              active=lambda asps: asps, terminal_dt=lambda g: None)
    whole = ip.focus_verdicts(["asp-374"], live, **kw)["asp-374"]
    assert (whole["relieved"], whole["executable"]) == (False, 6)
    v = ip.focus_verdicts(["asp-374"], live, scope={"asp-374": {"one-body"}}, **kw)["asp-374"]
    assert (v["relieved"], v["executable"], v["scope_tags"]) == (True, 1, ["one-body"])
    asp = live[0]
    assert ip.relieves(v, asp, {"id": "c1", "priority": "MEDIUM", "tags": ["one-body"]})
    assert not ip.relieves(v, asp, {"id": "c2", "priority": "MEDIUM", "tags": ["other"]})
    assert not ip.relieves(v, asp, {"id": "c3", "priority": "MEDIUM"})


def test_the_flow_report_counts_only_a_scoped_lanes_covered_goals():
    now = dt.datetime(2026, 11, 13, 14, 0, 0)
    made = "2026-11-13T12:00:00"
    cfg = {"enabled": True, "exempt": set(), "tier": set(), "eviction_age": dt.timedelta(days=3)}

    def g(gid, **kw):
        return {"id": gid, "status": "pending", "created_at": made, "origin_signal": "idea:x",
                "priority": "MEDIUM", **kw}

    live = [{"id": "asp-1", "status": "active", "goals": [g("g-1-1")]},
            {"id": "asp-374", "status": "active",
             "goals": [g("g-374-1", tags=["one-body"]), g("g-374-2")]}]
    rep = gfr.build(now, [("24h", dt.timedelta(hours=24))], live, [], [], cfg, ["asp-374"],
                    lambda goal: None, lambda asps: [a for a in asps if a["status"] == "active"],
                    {}, {"asp-374": {"one-body"}})
    w = rep["windows"]["24h"]["current"]
    assert w["world"]["added"]["total"] == 3 and w["focus_lanes"]["added"]["total"] == 1
    assert rep["now"]["focus_lanes"]["committed_open"] == 1
    assert rep["focus_scope"] == {"asp-374": ["one-body"]}
