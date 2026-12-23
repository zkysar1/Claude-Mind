"""test_goal_selector_deadline_floor.py —  (2026-11-23).

Pins apply_deadline_floor, the post-scoring pass that puts a goal whose OWN deadline is
within a day above the whole selector pool, and the hand-off that makes the post-sort
policy hoists yield to it.

Origin (g-115-11004 description): a HIGH goal due the next day ranked 10th (13.04) behind a
+6.0-boosted goal with no deadline (14.59) and needed a --deviation to claim; a second instance
(g-115-11004 progress note), a MEDIUM resolver goal at the end of its window, sat at 445 of 2,901
behind completion_pressure. deadline_urgency tops out at raw 3 while directive_boost is an
UNCLAMPED SUM, so no weight on one term closes it.

Contracts pinned:
  * OUTCOME 1: through the real score_goal, a HIGH goal due tomorrow with no directive outranks
    a no-deadline goal carrying the maximum observed directive_boost (+7.5). A positive control
    shows the directive goal WINS without the pass, so the test cannot pass vacuously.
  * OUTCOME 2: goals outside the window (2d, 3d, 10d, none, past, inherited aspiration
    deadline) are byte-identical after the pass: not one score, key or position moves.
  * OUTCOME 3: directive_boost really has no ceiling (it sums), and no framework file still
    asserts the unenforced "4.5 raw ceiling".
  * the emitter (guard-1362): score_goal itself emits the sparse key, from the goal's OWN
    deadline only, never an inherited or a past one (guard-5038).
  * the pass: pool-relative lift by ONE common shift (gaps between held rows preserved),
    boost-only, margin / window / priorities / enabled honoured, and the claimable + role
    filters the hoists use (a routed-away or reducer-bound row is never held).
  * the hand-off: apply_strategic_focus_floor yields to a held row (with a positive control),
    and cmd_select runs the pass after the last score pass and before the sort and hands the
    held row to all three policy hoists.

Pattern mirrors test_goal_selector_starvation_boost.py and the strategic-focus floor tests:
the hyphen-named module via import_module, MIND_AGENT captured/restored around the import,
pure in-memory rows, no subprocess, no daemon, no live team-state.
"""
from __future__ import annotations

import argparse
import copy
import importlib
import inspect
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = SCRIPT_DIR.parents[2]
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


CFG = {"enabled": True, "window_days": 1, "margin": 0.5, "priorities": ["HIGH", "MEDIUM"]}

WORKER = ("worker", "sid-w", "sid-r")
REDUCER = (None, "sid-r", "sid-r")


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """No live roster, role signals, team-state, directives or IAUS mode."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: WORKER)
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(), "weight": 1.0})
    monkeypatch.setitem(gs.IAUS_CONFIG, "use_iaus", False)


def _iso(days_from_today):
    return (date.today() + timedelta(days=days_from_today)).isoformat()


@pytest.fixture
def score(monkeypatch):
    """A REAL score_goal row. epsilon 0 removes exploration noise, so scores are exact."""
    def _s(goal, asp=None, directives=()):
        monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", list(directives))
        aspiration = dict(asp or {})
        aspiration.setdefault("id", "asp-x")
        goal = dict(goal)
        goal.setdefault("title", goal["id"])
        cand = {"goal": goal, "aspiration": aspiration, "source": "world"}
        return gs.score_goal(cand, {}, [], [], epsilon=0.0, noise_scale=0.0)
    return _s


def _row(gid, score, *, priority=3, days=None, recurring=False, agent_executable=2,
         ia=None, routed=False, executable_by_role=None, asp="asp-x"):
    """A synthetic scored row of the shape score_goal emits."""
    row = {
        "goal_id": gid, "aspiration_id": asp, "title": gid, "score": score,
        "recurring": recurring, "intended_agent": ia, "routed_to_me": routed,
        "executable_by_role": executable_by_role, "breakdown": {},
        "raw": {"priority": priority, "agent_executable": agent_executable},
    }
    if days is not None:
        row["deadline_floor_days"] = days
    return row


# --- config ------------------------------------------------------------------

def test_shipped_config_loads_the_documented_defaults():
    assert gs.load_deadline_floor_config() == {
        "enabled": True, "window_days": 1, "margin": 0.5, "priorities": ["HIGH", "MEDIUM"]}
    assert gs.DEADLINE_FLOOR_CONFIG == gs.load_deadline_floor_config()


def test_shipped_yaml_carries_the_block():
    """The loader falls back to its defaults when the YAML key is missing, so the
    loader test above cannot see a deleted block. Read the file."""
    import yaml
    text = (REPO / "core/config/aspirations.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(text)["deadline_floor"] == gs._DEADLINE_FLOOR_DEFAULTS


def test_fallback_defaults_are_pinned_apart_from_the_yaml():
    assert gs._DEADLINE_FLOOR_DEFAULTS == {
        "enabled": True, "window_days": 1, "margin": 0.5, "priorities": ["HIGH", "MEDIUM"]}


def test_loader_falls_back_to_the_defaults_when_the_overlay_fails(monkeypatch):
    import importlib.util as iu

    def _boom(*a, **k):
        raise OSError("overlay unreadable")

    monkeypatch.setattr(iu, "spec_from_file_location", _boom)
    cfg = gs.load_deadline_floor_config()
    assert cfg == gs._DEADLINE_FLOOR_DEFAULTS
    cfg["priorities"].append("LOW")        # a caller cannot corrupt the fallback
    assert gs._DEADLINE_FLOOR_DEFAULTS["priorities"] == ["HIGH", "MEDIUM"]


# --- emitter (guard-1362) ----------------------------------------------------

@pytest.mark.parametrize("field,days", [("resolves_by", 1), ("resolves_by", 0), ("deadline", 1)])
def test_score_goal_emits_the_days_for_an_own_deadline(score, field, days):
    row = score({"id": "g-a", "priority": "HIGH", field: _iso(days)})
    assert row["deadline_floor_days"] == days
    assert row["raw"]["deadline_urgency"] == 3          # the existing term is untouched
    assert "intended_agent" in row and "routed_to_me" in row   # routing fields survive


def test_score_goal_emits_nothing_for_an_inherited_aspiration_deadline(score):
    """ gives a whole lane a gentle pull; flooring it would lift the lane."""
    row = score({"id": "g-a", "priority": "HIGH"}, {"id": "asp-x", "deadline": _iso(1)})
    assert row["raw"]["deadline_urgency"] == 3
    assert "deadline_floor_days" not in row


@pytest.mark.parametrize("days", [2, 3, 10, 40])
def test_score_goal_emits_nothing_beyond_the_window(score, days):
    row = score({"id": "g-a", "priority": "HIGH", "resolves_by": _iso(days)})
    assert "deadline_floor_days" not in row


def test_a_past_deadline_keeps_its_raw_three_but_is_never_held(score):
    """guard-5038: a stale copy of a superseded resolves_by must not pin its goal."""
    row = score({"id": "g-a", "priority": "HIGH", "resolves_by": _iso(-11)})
    assert row["raw"]["deadline_urgency"] == 3
    assert "deadline_floor_days" not in row


def test_a_timestamp_deadline_is_read_by_its_date(score):
    row = score({"id": "g-a", "priority": "HIGH", "resolves_by": _iso(0) + "T23:59:00"})
    assert row["deadline_floor_days"] == 0


def test_disabled_floor_emits_no_key(score, monkeypatch):
    monkeypatch.setattr(gs, "DEADLINE_FLOOR_CONFIG", dict(CFG, enabled=False))
    assert "deadline_floor_days" not in score({"id": "g-a", "resolves_by": _iso(1)})


# --- OUTCOME 1 ---------------------------------------------------------------

def test_a_high_goal_due_tomorrow_outranks_the_maximum_observed_directive_boost(score):
    weight = 7.5 / gs.WEIGHTS["directive_boost"]
    directives = [{"target_goals": ["g-dir"], "target_categories": [], "weight": weight}]
    due = score({"id": "g-due", "priority": "HIGH", "resolves_by": _iso(1)},
                directives=directives)
    boosted = score({"id": "g-dir", "priority": "HIGH"}, directives=directives)
    assert due["raw"]["agent_executable"] == 2 and boosted["raw"]["agent_executable"] == 2
    assert boosted["breakdown"]["directive_boost"] == 7.5   # the observed maximum, as scored
    assert due["breakdown"]["directive_boost"] == 0
    # POSITIVE CONTROL: without the pass the directive goal wins. This is the defect.
    assert boosted["score"] > due["score"]
    scored = [boosted, due]
    gs.apply_deadline_floor(scored, CFG, "alpha")
    scored.sort(key=gs.candidate_sort_key)
    assert [r["goal_id"] for r in scored] == ["g-due", "g-dir"]
    assert scored[0]["score"] >= scored[1]["score"] + CFG["margin"]
    assert scored[0]["deadline_floor_held"] is True


def test_a_medium_resolver_goal_at_the_end_of_its_window_beats_a_deep_pool(score):
    """The second measured instance: a MEDIUM goal due today behind many higher rows."""
    pool = [score({"id": f"g-p{i}", "priority": "HIGH"},
                  directives=[{"target_goals": [f"g-p{i}"], "target_categories": [],
                               "weight": 2.0}]) for i in range(5)]
    due = score({"id": "g-res", "priority": "MEDIUM", "resolves_by": _iso(0)})
    assert due["score"] < min(r["score"] for r in pool)      # positive control
    scored = pool + [due]
    gs.apply_deadline_floor(scored, CFG, "alpha")
    scored.sort(key=gs.candidate_sort_key)
    assert scored[0]["goal_id"] == "g-res"


# --- OUTCOME 2 ---------------------------------------------------------------

def test_goals_outside_the_window_are_byte_identical_after_the_pass(score):
    directives = [{"target_goals": ["g-dir"], "target_categories": [], "weight": 2.5}]
    rows = [
        score({"id": "g-d2", "priority": "HIGH", "resolves_by": _iso(2)}),
        score({"id": "g-d3", "priority": "HIGH", "resolves_by": _iso(3)}),
        score({"id": "g-d10", "priority": "HIGH", "deadline": _iso(10)}),
        score({"id": "g-none", "priority": "HIGH"}),
        score({"id": "g-dir", "priority": "HIGH"}, directives=directives),
        score({"id": "g-past", "priority": "HIGH", "resolves_by": _iso(-4)}),
        score({"id": "g-inh", "priority": "HIGH"}, {"id": "asp-x", "deadline": _iso(1)}),
    ]
    before = copy.deepcopy(rows)
    out = gs.apply_deadline_floor(rows, CFG, "alpha")
    assert out is rows
    assert rows == before                       # no score, key or position moved
    assert not any("deadline_floor_held" in r for r in rows)
    ranked = lambda rs: [r["goal_id"] for r in sorted(rs, key=gs.candidate_sort_key)]
    assert ranked(rows) == ranked(before)


# --- the pass ----------------------------------------------------------------

def test_held_rows_clear_the_pool_by_the_margin_and_keep_their_gaps():
    pool = [_row("g-p1", 20.0), _row("g-p2", 18.0)]
    h1 = _row("g-h1", 9.0, days=1)
    h2 = _row("g-h2", 6.5, days=0, priority=2)
    scored = pool + [h1, h2]
    gs.apply_deadline_floor(scored, CFG, "alpha")
    assert h2["score"] == 20.5                              # lowest held row: pool top + margin
    assert round(h1["score"] - h2["score"], 2) == 2.5       # the gap between them is unchanged
    assert h1["breakdown"]["deadline_floor"] == h2["breakdown"]["deadline_floor"] == 14.0
    assert (h1["raw"]["deadline_floor_pre_score"], h2["raw"]["deadline_floor_pre_score"]) == (9.0, 6.5)
    assert h1["deadline_floor_held"] is True and h2["deadline_floor_held"] is True
    assert (pool[0]["score"], pool[1]["score"]) == (20.0, 18.0)
    assert "deadline_floor_held" not in pool[0]


def test_a_held_row_already_clear_of_the_pool_is_marked_but_not_rescored():
    pool = [_row("g-p", 10.0)]
    held = _row("g-h", 11.0, days=1)
    gs.apply_deadline_floor(pool + [held], CFG, "alpha")
    assert held["score"] == 11.0
    assert "deadline_floor" not in held["breakdown"] and "deadline_floor_pre_score" not in held["raw"]
    assert held["deadline_floor_held"] is True


def test_the_pass_is_boost_only():
    rows = [_row("g-a", 14.0), _row("g-b", 3.0, days=1), _row("g-c", 9.0, days=0),
            _row("g-d", 2.0), _row("g-e", 12.0, days=1, priority=1)]
    before = {r["goal_id"]: r["score"] for r in rows}
    gs.apply_deadline_floor(rows, CFG, "alpha")
    assert all(r["score"] >= before[r["goal_id"]] for r in rows)


def test_held_rows_clear_even_a_routed_away_pool_row():
    """pool_top spans every row NOT held, claimable or not: the guarantee is that the
    held row beats whatever the sanctioned top could otherwise have been."""
    away = _row("g-away", 25.0, ia="bravo")
    held = _row("g-h", 4.0, days=1)
    gs.apply_deadline_floor([away, _row("g-p", 10.0), held], CFG, "alpha")
    assert held["score"] == 25.5


def test_only_held_rows_in_the_pool_are_marked_and_left_alone():
    held = _row("g-h", 4.0, days=1)
    gs.apply_deadline_floor([held], CFG, "alpha")
    assert held["score"] == 4.0 and held["deadline_floor_held"] is True


@pytest.mark.parametrize("kwargs", [
    {"recurring": True},                 # cadence urgency and the demotion cap own recurring rows
    {"priority": 1},                     # LOW is not in the shipped scope
    {"agent_executable": 0},             # a goal this agent cannot do is not floored
    {"ia": "bravo"},                     # routed away: the claim would be refused each walk
    {"executable_by_role": "reducer"},   # a worker is never handed reducer-only work
], ids=["recurring", "low", "not-executable", "routed-away", "reducer-only-for-worker"])
def test_ineligible_rows_are_never_held(kwargs):
    rows = [_row("g-p", 20.0), _row("g-x", 5.0, days=1, **kwargs)]
    before = copy.deepcopy(rows)
    gs.apply_deadline_floor(rows, CFG, "alpha")
    assert rows == before


def test_a_reducer_keeps_a_reducer_only_deadline_row(monkeypatch):
    """The no-regression half of the role gate: reducer-only work IS the reducer's."""
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: REDUCER)
    held = _row("g-x", 5.0, days=1, executable_by_role="reducer")
    gs.apply_deadline_floor([_row("g-p", 20.0), held], CFG, "alpha")
    assert held["score"] == 20.5


def test_a_routed_to_me_row_is_held_even_when_intended_for_a_peer():
    held = _row("g-x", 5.0, days=1, ia="bravo", routed=True)
    gs.apply_deadline_floor([_row("g-p", 20.0), held], CFG, "alpha")
    assert held["score"] == 20.5


def test_config_margin_window_priorities_and_enabled_are_honoured():
    def run(cfg, **row):
        rows = [_row("g-p", 20.0), _row("g-x", 5.0, **row)]
        gs.apply_deadline_floor(rows, cfg, "alpha")
        return rows[1]

    assert run(dict(CFG, margin=2.0), days=1)["score"] == 22.0
    assert run(dict(CFG, window_days=0), days=1)["score"] == 5.0       # tomorrow is outside 0
    assert run(dict(CFG, window_days=0), days=0)["score"] == 20.5
    assert run(dict(CFG, window_days=3), days=3)["score"] == 20.5
    assert run(dict(CFG, priorities=["HIGH"]), days=1, priority=2)["score"] == 5.0
    assert run(dict(CFG, enabled=False), days=1)["score"] == 5.0
    assert run(CFG, days=-1)["score"] == 5.0                           # past is never held
    assert run(CFG, days=None)["score"] == 5.0                         # no own deadline


def test_the_pass_never_raises_on_a_sparse_row():
    rows = [{"goal_id": "g-x", "score": 1.0}, {"goal_id": "g-y", "score": 2.0, "raw": None}]
    assert gs.apply_deadline_floor(rows, CFG, "alpha") is rows


# --- the hand-off to the post-sort hoists -------------------------------------

def test_strategic_focus_floor_yields_to_a_held_deadline_row(monkeypatch):
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": {"asp-368"}, "weight": 1.0})
    held = _row("g-due", 30.0, days=1)
    held["deadline_floor_held"] = True
    lane = _row("g-368-9", 6.27, asp="asp-368")
    scored = [held, lane]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha", deadline_held=True)
    assert picked is None
    assert status["yielded_to_deadline_floor"] is True
    assert scored[0]["goal_id"] == "g-due"
    # POSITIVE CONTROL: the very same pool without the hand-off hoists lane work over it.
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha", deadline_held=False)
    assert picked is not None and picked["goal_id"] == "g-368-9"
    assert status["yielded_to_deadline_floor"] is False
    assert scored[0]["goal_id"] == "g-368-9"


def test_cmd_select_runs_the_floor_after_the_last_score_pass_and_before_the_sort():
    src = inspect.getsource(gs.cmd_select)
    i_cap = src.index("reapply_substantive_demotion_cap(scored, RECURRING_CONFIG)")
    i_floor = src.index("apply_deadline_floor(scored, DEADLINE_FLOOR_CONFIG, AGENT_NAME, AGENT_DIR)")
    i_sort = src.index("scored.sort(key=candidate_sort_key)")
    assert i_cap < i_floor < i_sort
    # fail-open: a floor bug must never suppress the ranked output
    assert "except Exception" in src[i_floor:i_sort]


def test_cmd_select_hands_the_held_row_to_every_policy_hoist():
    src = inspect.getsource(gs.cmd_select)
    held_read = 'bool(scored) and bool(scored[0].get("deadline_floor_held"))'
    # read ONCE, after the drain lane (which may take index 0) and before the first policy hoist
    assert src.index("apply_drain_lane(") < src.index(held_read) < src.index("apply_strategic_focus_floor(")
    assert src.count(held_read) == 1
    assert "deadline_held=_dl_held" in src
    owned = re.search(r"apply_owned_redetection_floor\((.*?)_od_banner", src, re.S).group(1)
    reducer = re.search(r"apply_reducer_only_floor\((.*?)emit_reducer_only_floor_banner", src, re.S).group(1)
    assert "_dl_held" in owned and "_dl_held" in reducer


# --- end to end: the REAL cmd_select -----------------------------------------

LANES = {"asp-368"}

# (goal_id, aspiration_id, score, priority). g-due is the goal with the deadline.
QUEUE = [("g-top", "asp-115", 10.0, "MEDIUM"),
         ("g-lane", "asp-368", 6.0, "MEDIUM"),
         ("g-due", "asp-115", 4.0, "HIGH")]


def _pin_lane(monkeypatch):
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(LANES), "weight": 1.0})


def _select(monkeypatch, tmp_path, capsys, specs, deadlines, extra=None):
    """Drive the REAL cmd_select as a worker Body. Only what sits OUTSIDE the code under
    test is stubbed: the stores read_jsonl returns, the exploration params, the live-state
    readers and the SCORE. The real score_goal still emits every row, so
    deadline_floor_days comes from the real emitter and only the order is pinned.
    `extra` maps a goal id to more fields of its record.
    Returns (emitted rows, stderr text, agent dir)."""
    by_asp = {}
    for gid, asp, _score, prio in specs:
        g = {"id": gid, "title": f"goal {gid}", "status": "pending",
             "participants": ["agent"], "category": "test", "priority": prio}
        g.update((extra or {}).get(gid, {}))
        if gid in deadlines:
            g["resolves_by"] = deadlines[gid]
        by_asp.setdefault(asp, []).append(g)
    scores = {gid: score for gid, _asp, score, _prio in specs}
    real_score = gs.score_goal      # captured before the patch below

    def _rj(path):
        if path == gs.WORLD_ASP_PATH:
            return [{"id": a, "status": "active", "goals": gl} for a, gl in by_asp.items()]
        return []

    def _score(c, wm, resolved, sc, **kw):
        row = real_score(c, wm, resolved, sc, **kw)
        row["score"] = scores[c["goal"]["id"]]
        return row

    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    (agent_dir / "local-paths.conf").write_text("placeholder\n")   # the sidecar writers no-op without it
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
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
    gs.cmd_select(argparse.Namespace())
    out = capsys.readouterr()
    return json.loads(out.out), out.err, agent_dir


def test_select_puts_a_goal_due_tomorrow_at_the_sanctioned_top_over_a_live_directive_lane(
        monkeypatch, tmp_path, capsys):
    """THE SELECTOR RUN, through the real emitter, pass, sort and hoists: a goal due
    tomorrow outranks a better-scoring goal AND the standing directive's lane goal, and
    the verdict sidecar (what the claim chokepoint reads) names it as the top."""
    _pin_lane(monkeypatch)
    emitted, err, agent_dir = _select(monkeypatch, tmp_path, capsys, QUEUE,
                                      {"g-due": _iso(1)})
    assert [g["goal_id"] for g in emitted] == ["g-due", "g-top", "g-lane"]
    assert emitted[0]["score"] == 10.5                      # pool top 10.0 plus the margin
    assert emitted[0]["breakdown"]["deadline_floor"] == 6.5
    assert emitted[0]["deadline_floor_days"] == 1
    assert "STRATEGIC-FOCUS FLOOR" not in err               # the lane floor yielded
    verdict = json.loads((agent_dir / "session" / "scorer-verdict.json")
                         .read_text(encoding="utf-8"))
    assert verdict["top_goal_id"] == "g-due"


def test_select_without_a_deadline_still_hoists_lane_work(monkeypatch, tmp_path, capsys):
    """POSITIVE CONTROL for the test above: the very same queue with no deadline gets the
    lane goal hoisted by the standing directive's floor, so the yield is the cause of the
    result above and not a harness in which that floor can never fire."""
    _pin_lane(monkeypatch)
    emitted, err, _ = _select(monkeypatch, tmp_path, capsys, QUEUE, {})
    assert [g["goal_id"] for g in emitted] == ["g-lane", "g-top", "g-due"]
    assert "STRATEGIC-FOCUS FLOOR" in err


def test_select_ranks_a_goal_due_in_two_days_exactly_as_before(monkeypatch, tmp_path, capsys):
    """OUTCOME 2 at the selector level: outside the window nothing moves."""
    _pin_lane(monkeypatch)
    emitted, err, _ = _select(monkeypatch, tmp_path, capsys, QUEUE, {"g-due": _iso(2)})
    assert [g["goal_id"] for g in emitted] == ["g-lane", "g-top", "g-due"]
    assert not any("deadline_floor" in g["breakdown"] for g in emitted)
    assert not any("deadline_floor_days" in g for g in emitted)


# --- OUTCOME 3 ---------------------------------------------------------------

def test_directive_boost_has_no_ceiling(monkeypatch):
    """What the corrected comments say: directive_boost_score SUMS, it never clamps."""
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES",
                        [{"target_goals": ["g-x"], "target_categories": [], "weight": 3.0}] * 3)
    assert gs.directive_boost_score("g-x", "any-category") == 9.0     # more than 4.5


CLAIM = re.compile(r"4\.5\s+raw\s+(ceiling|max)", re.IGNORECASE)


@pytest.mark.parametrize("rel", [
    "core/scripts/goal-selector.py",
    "core/config/aspirations.yaml",
    "core/config/conventions/goal-schemas.md",
])
def test_no_framework_file_asserts_the_unenforced_directive_ceiling(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert not CLAIM.search(text), f"{rel} still asserts a '4.5 raw ceiling' the code does not enforce"
