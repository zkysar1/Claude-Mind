"""test_goal_selector_risk_answer_floor.py -- , the goal picker's part (2026-12-15).

Pins apply_risk_answer_floor, the post-scoring pass that puts a goal answering a line of the
program risk list above the pool while that line's state is trouble; _risk_answer_goal_ids,
which reads the list; and the cmd_select wiring around both.

Origin: the owner's direction of 2026-12-15, "change the goal picker so the answer to a line
in trouble is picked first". Measured the same day: risk-lines.py filed three answers HIGH at
22:32Z (g-378-18835, g-378-18836, g-378-18837) and all three were unclaimed 57 minutes later,
because the selector did not know the list and ranked them like any other pending goal.

Contracts pinned:
  * a goal that answers a line in trouble outranks the pool. A control shows the SAME goal is
    not lifted while its line reads inside its limit, so no test here can pass vacuously.
  * the real reader is crossed with no fake between the node file, _risk_lines and the
    selector: a node and its readings on disk under a temp world.
  * an answer is recognised by the rule risk-lines.py itself uses (_risk_lines.is_answer):
    filed for the line (origin_signal), or named as a GOAL in the line's answered_by. An
    ASPIRATION named there holds nothing.
  * the pass: one common shift, boost-only, the agent_executable + claimable + role filters,
    `enabled: false` turns it off, and a world with no list ranks byte-identically.
  * fail-open: a reader that raises costs the floor, never the ranking, and says so on stderr.
  * where it stands: a held deadline row and an open merge TURN still end above a held
    answer; the strategic-focus floor yields to one, with a sparse status key; cmd_select
    hands the held flag to the owned-redetection floor and NOT to the reducer-only floor.

Pattern mirrors test_goal_selector_deadline_floor.py: the hyphen-named module via
import_module, MIND_AGENT captured and restored around the import, and the REAL cmd_select
driven with only the stores, the live-state readers and the score stubbed.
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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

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

import _risk_lines as rl  # noqa: E402

CFG = {"enabled": True, "margin": 0.5}
DEADLINE_CFG = {"enabled": True, "window_days": 1, "margin": 0.5, "priorities": ["HIGH", "MEDIUM"]}

WORKER = ("worker", "sid-w", "sid-r")
REDUCER = (None, "sid-r", "sid-r")

LINE = "rl-pile"
ORIGIN = "detector:risk-line:rl-pile:20261215:1"
OVER, INSIDE = 12, 3          # the line's limit is "at most 10"

PILE = """holds: The pile stays small
protects: every program
reads: {type: metric_threshold, command: "bash world/scripts/pile.sh", max: 10}
limit_because: ten is a day of reviews
then: Land the oldest first. Then rest"""


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch, tmp_path):
    """No live roster, role signals, directives or use_iaus mode, and NO live world: the list is
    read from an empty temp world unless a test builds one there."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: WORKER)
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(), "weight": 1.0})
    monkeypatch.setitem(gs.IAUS_CONFIG, "use_iaus", False)
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setattr(gs, "WORLD_DIR", world)


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _world(values, *, extra="", hours=(2.0, 1.0)):
    """Write the list into the temp world: ONE line (at most 10) and one reading per value,
    taken hours[i] hours ago. Two readings over the limit an hour apart are trouble."""
    root = gs.WORLD_DIR
    node = rl.node_path(root)
    node.parent.mkdir(parents=True, exist_ok=True)
    node.write_text(
        "---\ntopic: x\n---\n# Program risks\n\n## %s: The pile\n\n```yaml\n%s%s\n```\n\n"
        "## Parts of the Program that need no line\n\n```yaml\n{}\n```\n" % (LINE, PILE, extra),
        encoding="utf-8")
    now = _utcnow()
    for ago, value in zip(hours, values):
        at = now - timedelta(hours=ago)
        path = Path(root) / (rl.READINGS_PREFIX + at.strftime("%Y-%m") + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": at.isoformat(), "line": LINE, "kind": "reading",
                                "box": "box-a", "value": value}) + "\n")


def _asps(*goals, asp="asp-115"):
    return [{"id": asp, "status": "active", "goals": [dict(g) for g in goals]}]


ANSWER = {"id": "g-ans", "origin_signal": ORIGIN}
OTHER = {"id": "g-other", "origin_signal": "detector:risk-line:rl-elsewhere:20261215:1"}
PLAIN = {"id": "g-plain", "origin_signal": "user_directive"}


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


@pytest.fixture
def answers(monkeypatch):
    """Stand in for the reader in the tests of the pass itself: the goals named here answer LINE."""
    def _set(*gids):
        monkeypatch.setattr(gs, "_risk_answer_goal_ids",
                            lambda all_aspirations, now=None: {g: [LINE] for g in gids})
    return _set


# --- config ------------------------------------------------------------------

def test_shipped_config_loads_the_documented_defaults():
    assert gs.load_risk_answer_floor_config() == {"enabled": True, "margin": 0.5}
    assert gs.RISK_ANSWER_FLOOR_CONFIG == {"enabled": True, "margin": 0.5}


def test_shipped_yaml_carries_the_block():
    shipped = yaml.safe_load((REPO / "core" / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    assert shipped["risk_answer_floor"] == {"enabled": True, "margin": 0.5}


def test_loader_falls_back_to_the_defaults_when_the_overlay_fails(monkeypatch):
    import importlib.util as iu

    def _boom(*a, **k):
        raise OSError("overlay unreadable")
    monkeypatch.setattr(iu, "spec_from_file_location", _boom)
    assert gs.load_risk_answer_floor_config() == {"enabled": True, "margin": 0.5}


def test_loader_reads_the_block_through_the_real_overlay(monkeypatch, tmp_path):
    """The shipped values equal the fallback defaults, so neither test above can see a loader
    that reads the wrong block. Give the real overlay an override and read it back."""
    import _paths
    meta = tmp_path / "meta"
    meta.mkdir()
    (meta / "config-overrides.yaml").write_text(
        "overrides:\n"
        "  aspirations.risk_answer_floor.enabled: false\n"
        "  aspirations.risk_answer_floor.margin: {value: 2}\n", encoding="utf-8")
    monkeypatch.setattr(_paths, "META_DIR", meta)
    cfg = gs.load_risk_answer_floor_config()
    assert cfg == {"enabled": False, "margin": 2.0}
    assert isinstance(cfg["margin"], float)


# --- the reader: the node and its readings on disk, nothing faked ------------

def test_the_reader_names_the_answer_of_a_line_in_trouble():
    _world((OVER, OVER))
    assert gs._risk_answer_goal_ids(_asps(ANSWER, OTHER, PLAIN)) == {"g-ans": [LINE]}


def test_the_reader_names_nothing_while_the_line_reads_inside_its_limit():
    """THE CONTROL for the test above: same goals, same node, readings inside the limit."""
    _world((INSIDE, INSIDE))
    assert gs._risk_answer_goal_ids(_asps(ANSWER, OTHER, PLAIN)) == {}


def test_one_reading_over_the_limit_is_not_trouble_yet():
    """A line outside its limit once is "checking": the second reading decides."""
    _world((INSIDE, OVER))
    assert gs._risk_answer_goal_ids(_asps(ANSWER)) == {}


def test_a_goal_named_in_answered_by_is_an_answer_and_an_aspiration_named_there_is_not():
    _world((OVER, OVER), extra="\nanswered_by: [g-named, asp-9]")
    queue = _asps({"id": "g-named"}, PLAIN) + _asps({"id": "g-in-9"}, asp="asp-9")
    assert gs._risk_answer_goal_ids(queue) == {"g-named": [LINE]}


def test_a_world_without_the_list_names_nothing_and_says_nothing(capsys):
    assert gs._risk_answer_goal_ids(_asps(ANSWER)) == {}
    assert capsys.readouterr().err == ""


def test_a_retired_line_names_nothing_whatever_its_readings_say():
    """A retired line is no longer something the Program depends on. Same readings as the
    first test of this section, which names the answer."""
    _world((OVER, OVER), extra="\nstatus: retired\nretired_because: the Program no longer leans on it")
    assert gs._risk_answer_goal_ids(_asps(ANSWER, OTHER, PLAIN)) == {}


def test_the_picker_and_the_filing_job_use_one_rule_for_an_answer():
    ln = {"id": LINE, "answered_by": ["g-named"]}
    assert rl.is_answer(ln, "g-ans", ORIGIN) is True
    assert rl.is_answer(ln, "g-named", None) is True
    assert rl.is_answer(ln, "g-other", OTHER["origin_signal"]) is False
    assert rl.is_answer(ln, "g-plain", "user_directive") is False
    filing = (CORE_SCRIPTS / "risk-lines.py").read_text(encoding="utf-8")
    assert '_rl.is_answer(line, i, g.get("origin_signal"))' in filing
    assert "_rl.is_answer(" in inspect.getsource(gs._risk_answer_goal_ids)


# --- fail-open ----------------------------------------------------------------

@pytest.mark.parametrize("fault", ["unreadable", "older-module"])
def test_a_reader_fault_costs_the_floor_never_the_ranking_and_says_so(monkeypatch, capsys, fault):
    _world((OVER, OVER))
    if fault == "unreadable":
        def _boom(*a, **k):
            raise OSError("the node cannot be read")
        monkeypatch.setattr(rl, "read_world", _boom)
    else:                                   # a box whose _risk_lines.py predates this change
        monkeypatch.delattr(rl, "is_answer")
    rows = [_row("g-p", 20.0), _row("g-ans", 5.0)]
    before = copy.deepcopy(rows)
    assert gs.apply_risk_answer_floor(rows, _asps(ANSWER), CFG, "alpha") is rows
    assert rows == before
    assert "risk-answer scan failed" in capsys.readouterr().err


def test_the_same_rows_are_lifted_when_the_reader_works():
    """THE CONTROL for the fail-open test: the very same call with a working reader lifts."""
    _world((OVER, OVER))
    rows = [_row("g-p", 20.0), _row("g-ans", 5.0)]
    gs.apply_risk_answer_floor(rows, _asps(ANSWER), CFG, "alpha")
    assert rows[1]["score"] == 20.5 and rows[1]["risk_answer_floor_held"] is True


# --- the pass -----------------------------------------------------------------

def test_an_answer_outranks_the_pool_by_the_margin(answers):
    answers("g-ans")
    pool, ans = _row("g-p", 19.0), _row("g-ans", 8.0)
    gs.apply_risk_answer_floor([pool, ans], [], CFG, "alpha")
    assert ans["score"] == 19.5 and pool["score"] == 19.0
    assert ans["risk_answer_floor_held"] is True and ans["risk_answer_lines"] == [LINE]
    assert ans["breakdown"]["risk_answer_floor"] == 11.5
    assert ans["raw"]["risk_answer_floor_pre_score"] == 8.0
    assert "risk_answer_floor_held" not in pool and "risk_answer_lines" not in pool


def test_with_no_answer_named_the_rows_are_byte_identical(answers):
    answers()
    rows = [_row("g-p", 19.0), _row("g-ans", 8.0)]
    before = copy.deepcopy(rows)
    gs.apply_risk_answer_floor(rows, [], CFG, "alpha")
    assert rows == before


def test_held_rows_keep_their_gap_and_no_score_falls(answers):
    answers("g-a", "g-b")
    pool, low, high = _row("g-p", 19.0), _row("g-a", 8.0), _row("g-b", 9.0)
    gs.apply_risk_answer_floor([pool, low, high], [], CFG, "alpha")
    assert (low["score"], high["score"], pool["score"]) == (19.5, 20.5, 19.0)
    assert low["breakdown"]["risk_answer_floor"] == high["breakdown"]["risk_answer_floor"] == 11.5


def test_a_held_row_already_clear_of_the_pool_is_marked_but_not_rescored(answers):
    answers("g-ans")
    pool, ans = _row("g-p", 19.0), _row("g-ans", 30.0)
    gs.apply_risk_answer_floor([pool, ans], [], CFG, "alpha")
    assert ans["score"] == 30.0 and ans["risk_answer_floor_held"] is True
    assert "risk_answer_floor" not in ans["breakdown"]


@pytest.mark.parametrize("kwargs", [
    {"agent_executable": 0},
    {"ia": "bravo"},
    {"executable_by_role": "reducer"},
], ids=["not-executable", "routed-away", "reducer-only-for-worker"])
def test_ineligible_rows_are_never_held(answers, kwargs):
    answers("g-x")
    rows = [_row("g-p", 20.0), _row("g-x", 5.0, **kwargs)]
    before = copy.deepcopy(rows)
    gs.apply_risk_answer_floor(rows, [], CFG, "alpha")
    assert rows == before


def test_the_eligible_twin_of_those_rows_is_held(answers):
    """THE CONTROL for the three cases above: the same row without the disqualifier."""
    answers("g-x")
    rows = [_row("g-p", 20.0), _row("g-x", 5.0)]
    gs.apply_risk_answer_floor(rows, [], CFG, "alpha")
    assert rows[1]["score"] == 20.5


def test_a_reducer_keeps_a_reducer_only_answer(answers, monkeypatch):
    answers("g-x")
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: REDUCER)
    held = _row("g-x", 5.0, executable_by_role="reducer")
    gs.apply_risk_answer_floor([_row("g-p", 20.0), held], [], CFG, "alpha")
    assert held["score"] == 20.5


def test_margin_and_enabled_are_honoured(monkeypatch):
    def run(cfg):
        monkeypatch.setattr(gs, "_risk_answer_goal_ids", lambda a, now=None: {"g-x": [LINE]})
        rows = [_row("g-p", 20.0), _row("g-x", 5.0)]
        gs.apply_risk_answer_floor(rows, [], cfg, "alpha")
        return rows[1]

    assert run(dict(CFG, margin=2.0))["score"] == 22.0
    assert run(CFG)["score"] == 20.5

    def _never(a, now=None):
        raise AssertionError("a pass that is switched off must not read the list")
    monkeypatch.setattr(gs, "_risk_answer_goal_ids", _never)
    rows = [_row("g-p", 20.0), _row("g-x", 5.0)]
    before = copy.deepcopy(rows)
    gs.apply_risk_answer_floor(rows, [], dict(CFG, enabled=False), "alpha")
    assert rows == before


def test_the_pass_never_raises_on_a_sparse_row(answers):
    answers("g-x", "g-y")
    rows = [{"goal_id": "g-x", "score": 1.0}, {"goal_id": "g-y", "score": 2.0, "raw": None}]
    assert gs.apply_risk_answer_floor(rows, [], CFG, "alpha") is rows


def test_when_every_candidate_is_an_answer_they_are_marked_and_none_is_rescored(answers):
    """No pool to clear: nothing to lift over, and the held flag still tells the hoists."""
    answers("g-a", "g-b")
    a, b = _row("g-a", 8.0), _row("g-b", 9.0)
    rows = [a, b]
    assert gs.apply_risk_answer_floor(rows, [], CFG, "alpha") is rows
    assert (a["score"], b["score"]) == (8.0, 9.0)
    assert a["risk_answer_floor_held"] is True and b["risk_answer_floor_held"] is True
    assert "risk_answer_floor" not in a["breakdown"] and "risk_answer_floor" not in b["breakdown"]


# --- where it stands among the floors ----------------------------------------

def test_a_goal_due_tomorrow_and_an_open_turn_still_end_above_a_held_answer(answers, monkeypatch):
    """The three pre-sort floors in cmd_select's order: answers first, then deadlines, then
    open merge turns. Each later floor measures the pool the earlier one left."""
    answers("g-ans")
    monkeypatch.setattr(gs, "_open_turn_goal_ids", lambda now=None: {"g-turn"})
    pool, ans = _row("g-p", 19.0), _row("g-ans", 8.0)
    due, turn = _row("g-due", 5.0, days=1), _row("g-turn", 2.0)
    scored = [pool, ans, due, turn]
    gs.apply_risk_answer_floor(scored, [], CFG, "alpha")
    gs.apply_deadline_floor(scored, DEADLINE_CFG, "alpha")
    gs.apply_open_turn_floor(scored, "alpha")
    scored.sort(key=gs.candidate_sort_key)
    assert [s["goal_id"] for s in scored] == ["g-turn", "g-due", "g-ans", "g-p"]


def test_strategic_focus_floor_yields_to_a_held_answer(monkeypatch):
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": {"asp-368"}, "weight": 1.0})
    held = _row("g-ans", 30.0)
    held["risk_answer_floor_held"] = True
    lane = _row("g-368-9", 6.27, asp="asp-368")
    scored = [held, lane]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha", risk_answer_held=True)
    assert picked is None
    assert status["yielded_to_risk_answer_floor"] is True
    assert scored[0]["goal_id"] == "g-ans"
    # POSITIVE CONTROL: the very same pool without the hand-off hoists lane work over it,
    # and the status carries no trace of the new key (it is sparse).
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha", risk_answer_held=False)
    assert picked is not None and picked["goal_id"] == "g-368-9"
    assert "yielded_to_risk_answer_floor" not in status
    assert scored[0]["goal_id"] == "g-368-9"


def test_cmd_select_runs_the_floor_first_of_the_floors_and_before_the_sort():
    src = inspect.getsource(gs.cmd_select)
    i_cap = src.index("reapply_substantive_demotion_cap(scored, RECURRING_CONFIG)")
    i_risk = src.index("apply_risk_answer_floor(scored, all_aspirations, RISK_ANSWER_FLOOR_CONFIG,")
    i_deadline = src.index("apply_deadline_floor(scored")
    i_turn = src.index("apply_open_turn_floor(scored")
    i_sort = src.index("scored.sort(key=candidate_sort_key)")
    assert i_cap < i_risk < i_deadline < i_turn < i_sort
    # fail-open: a floor bug must never suppress the ranked output
    assert "except Exception" in src[i_risk:i_deadline]


def test_cmd_select_hands_the_held_answer_to_two_hoists_and_not_to_the_reducer_floor():
    src = inspect.getsource(gs.cmd_select)
    held_read = 'any(s.get("risk_answer_floor_held") for s in scored)'
    # read ONCE, after the drain lane (which may take index 0) and before the first policy hoist
    assert src.index("apply_drain_lane(") < src.index(held_read) < src.index("apply_strategic_focus_floor(")
    assert src.count(held_read) == 1
    assert "risk_answer_held=_ra_held" in src
    owned = re.search(r"apply_owned_redetection_floor\((.*?)_od_banner", src, re.S).group(1)
    reducer = re.search(r"apply_reducer_only_floor\((.*?)emit_reducer_only_floor_banner", src, re.S).group(1)
    assert "_ra_held" in owned
    assert "_ra_held" not in reducer


# --- end to end: the REAL cmd_select over a list on disk ----------------------

LANES = {"asp-368"}

# (goal_id, aspiration_id, score, priority). g-ans is the answer risk-lines.py filed.
QUEUE = [("g-top", "asp-115", 10.0, "MEDIUM"),
         ("g-lane", "asp-368", 6.0, "MEDIUM"),
         ("g-ans", "asp-115", 4.0, "HIGH")]


def _select(monkeypatch, tmp_path, capsys, specs, *, deadlines=None, notes=None):
    """Drive the REAL cmd_select as a worker Body. Only what sits OUTSIDE the code under test
    is stubbed: the stores read_jsonl returns, the exploration params, the live-state readers
    and the SCORE. The list is read from the temp world by the real reader.
    Returns (emitted rows, stderr text, agent dir)."""
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(LANES), "weight": 1.0})
    by_asp = {}
    for gid, asp, _score, prio in specs:
        g = {"id": gid, "title": f"goal {gid}", "status": "pending",
             "participants": ["agent"], "category": "test", "priority": prio}
        if gid == "g-ans":
            g["origin_signal"] = ORIGIN
        if deadlines and gid in deadlines:
            g["resolves_by"] = deadlines[gid]
        if notes and gid in notes:
            g["progress_note"] = notes[gid]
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


def test_select_puts_the_answer_at_the_sanctioned_top_over_a_live_directive_lane(
        monkeypatch, tmp_path, capsys):
    """THE SELECTOR RUN, through the real reader, pass, sort and hoists: the answer to a line
    in trouble outranks a better-scoring goal AND the standing directive's lane goal, and the
    verdict sidecar (what the claim chokepoint reads) names it as the top."""
    _world((OVER, OVER))
    emitted, err, agent_dir = _select(monkeypatch, tmp_path, capsys, QUEUE)
    assert [g["goal_id"] for g in emitted] == ["g-ans", "g-top", "g-lane"]
    assert emitted[0]["score"] == 10.5                      # pool top 10.0 plus the margin
    assert emitted[0]["breakdown"]["risk_answer_floor"] == 6.5
    assert emitted[0]["risk_answer_lines"] == [LINE]
    assert "STRATEGIC-FOCUS FLOOR" not in err               # the lane floor yielded
    assert "risk-answer" not in err                         # and nothing failed open
    verdict = json.loads((agent_dir / "session" / "scorer-verdict.json")
                         .read_text(encoding="utf-8"))
    assert verdict["top_goal_id"] == "g-ans"


def test_select_ranks_the_same_queue_as_before_while_the_line_reads_inside_its_limit(
        monkeypatch, tmp_path, capsys):
    """POSITIVE CONTROL for the test above: the same queue and the same list, with readings
    inside the limit, gets the lane goal hoisted by the standing directive's floor. So the
    line's state is the cause of the result above, and nothing else moved."""
    _world((INSIDE, INSIDE))
    emitted, err, _ = _select(monkeypatch, tmp_path, capsys, QUEUE)
    assert [g["goal_id"] for g in emitted] == ["g-lane", "g-top", "g-ans"]
    assert "STRATEGIC-FOCUS FLOOR" in err
    assert not any("risk_answer_floor" in g["breakdown"] for g in emitted)
    assert not any("risk_answer_floor_held" in g or "risk_answer_lines" in g for g in emitted)


def test_select_in_a_world_with_no_list_ranks_the_queue_as_before(monkeypatch, tmp_path, capsys):
    emitted, err, _ = _select(monkeypatch, tmp_path, capsys, QUEUE)
    assert [g["goal_id"] for g in emitted] == ["g-lane", "g-top", "g-ans"]
    assert not any("risk_answer_floor_held" in g for g in emitted)
    assert "risk-answer" not in err


def test_select_keeps_a_goal_due_tomorrow_above_the_answer(monkeypatch, tmp_path, capsys):
    _world((OVER, OVER))
    queue = QUEUE + [("g-due", "asp-115", 3.0, "HIGH")]
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    emitted, err, agent_dir = _select(monkeypatch, tmp_path, capsys, queue,
                                      deadlines={"g-due": tomorrow})
    assert [g["goal_id"] for g in emitted] == ["g-due", "g-ans", "g-top", "g-lane"]
    assert "STRATEGIC-FOCUS FLOOR" not in err
    verdict = json.loads((agent_dir / "session" / "scorer-verdict.json")
                         .read_text(encoding="utf-8"))
    assert verdict["top_goal_id"] == "g-due"


# No lane goal in this queue, so the standing directive's floor has nothing to hoist and the
# owned-redetection floor is the only policy hoist that can write index 0.
REDETECTED = [("g-top", "asp-115", 10.0, "MEDIUM"),
              ("g-owned", "asp-115", 6.0, "MEDIUM"),
              ("g-ans", "asp-115", 4.0, "HIGH")]


def _two_agents_re_detected():
    day = date.today().isoformat()
    return {"g-owned": "[recheck:alpha %s] census re-fired: no delta\n"
                       "[recheck:bravo %s] census re-fired: no delta" % (day, day)}


def test_select_keeps_the_answer_above_a_goal_two_agents_re_detected(monkeypatch, tmp_path, capsys):
    """The owned-redetection floor writes index 0 after the sort. cmd_select tells it a held
    answer is at the top (prior_hoist_fired), so it yields."""
    _world((OVER, OVER))
    emitted, err, agent_dir = _select(monkeypatch, tmp_path, capsys, REDETECTED,
                                      notes=_two_agents_re_detected())
    assert [g["goal_id"] for g in emitted] == ["g-ans", "g-top", "g-owned"]
    verdict = json.loads((agent_dir / "session" / "scorer-verdict.json")
                         .read_text(encoding="utf-8"))
    assert verdict["top_goal_id"] == "g-ans"


def test_select_hoists_the_re_detected_goal_while_the_line_reads_inside_its_limit(
        monkeypatch, tmp_path, capsys):
    """POSITIVE CONTROL for the test above: the same queue with readings inside the limit gets
    the re-detected goal hoisted. So that floor is live in this harness, and the order above
    is the yield and not a floor that never fires here."""
    _world((INSIDE, INSIDE))
    emitted, err, _ = _select(monkeypatch, tmp_path, capsys, REDETECTED,
                              notes=_two_agents_re_detected())
    assert [g["goal_id"] for g in emitted] == ["g-owned", "g-top", "g-ans"]


def test_a_row_that_is_no_record_costs_the_floor_nothing(monkeypatch, capsys):
    """Review fix, 2026-12-16: a null entry in one aspiration's goals raised inside the reader, and the
    fail-open handler then turned the floor off for every other answer, on every select."""
    import _risk_lines as rl
    monkeypatch.setattr(rl, "read_world", lambda world, now: ({"lines": [{"id": "rl-x"}]}, [], None))
    monkeypatch.setattr(rl, "active", lambda lines: list(lines))
    monkeypatch.setattr(rl, "state_of", lambda ln, rows, now: {"state": sorted(rl.TROUBLE)[0]})
    monkeypatch.setattr(rl, "is_answer", lambda ln, gid, origin: gid == "g-x")
    asps = [{"id": "asp-1", "goals": [None, "junk", {"id": "g-x"}, {"id": "g-y"}]}]
    assert gs._risk_answer_goal_ids(asps) == {"g-x": ["rl-x"]}
    assert capsys.readouterr().err == ""


# --- Part A: the held check reads only the top row () ----------------

# Queue with: a lane goal (asp-368), the answer (g-ans), and a turn goal (g-turn).
# The turn goal gets lifted by apply_open_turn_floor, the answer by the risk-answer floor.
# After the sort: turn > answer > lane. But _ra_held reads scored[0] (the turn goal),
# so it's False, and the strategic-focus floor hoists the lane goal over the answer.

LANES_PART_A = {"asp-368"}

QUEUE_PART_A = [("g-lane", "asp-368", 6.0, "MEDIUM"),
                ("g-ans", "asp-115", 4.0, "HIGH"),
                ("g-turn", "asp-115", 2.0, "MEDIUM")]


def _select_part_a(monkeypatch, tmp_path, capsys, specs, *, open_turn_ids=None):
    """Drive the REAL cmd_select with an open turn (Part A harness)."""
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(LANES_PART_A), "weight": 1.0})
    by_asp = {}
    for gid, asp, _score, prio in specs:
        g = {"id": gid, "title": f"goal {gid}", "status": "pending",
             "participants": ["agent"], "category": "test", "priority": prio}
        if gid == "g-ans":
            g["origin_signal"] = ORIGIN
        by_asp.setdefault(asp, []).append(g)
    scores = {gid: score for gid, _asp, score, _prio in specs}
    real_score = gs.score_goal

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
    (agent_dir / "local-paths.conf").write_text("placeholder\n")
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
    if open_turn_ids:
        monkeypatch.setattr(gs, "_open_turn_goal_ids", lambda now=None: open_turn_ids)
    gs.cmd_select(argparse.Namespace())
    out = capsys.readouterr()
    return json.loads(out.out), out.err, agent_dir


def test_open_turn_does_not_mask_a_held_answer_from_the_strategic_focus_floor(
        monkeypatch, tmp_path, capsys):
    """Part A (): an open merge TURN lifts its goal above the pool. The risk-answer
    floor lifts the answer above the pool too. After the sort the turn goal is at index 0 and
    the answer is at index 1. The written rule (risk-lines.md L78) says only a deadline or
    open turn stands above an answer. The strategic-focus floor should yield to the held
    answer even though the answer is not at index 0.

    If _ra_held reads only scored[0], it sees the turn goal, _ra_held is False, and the
    strategic-focus floor hoists lane work over the answer -- a defect.
    """
    _world((OVER, OVER))
    emitted, err, agent_dir = _select_part_a(
        monkeypatch, tmp_path, capsys, QUEUE_PART_A,
        open_turn_ids={"g-turn"})

    gids = [g["goal_id"] for g in emitted]
    # The turn goal should be first (open turn floor lifts it)
    assert gids[0] == "g-turn", f"turn should be top, got {gids}"
    # The answer should be second (risk-answer floor lifted it above the lane)
    # The lane should be third (strategic-focus floor should NOT hoist it over the answer)
    assert gids.index("g-ans") < gids.index("g-lane"), \
        f"answer should be above lane, got {gids}"
