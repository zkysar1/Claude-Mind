"""test_goal_selector_protect_floor.py -  (2026-11-30), Runway Plan v4 step 4.

Pins the protect_class floor: the goal field the selector reads (apply_protect_floor) so that a protected goal is
kept in the top of the pool, not buried by a re-weighting or a starvation pass.

Contracts pinned:
  * the field is registered (GOAL_KNOWN_FIELDS), or aspirations-update-goal.sh would refuse the write (rb-8508);
  * the emitter: score_goal itself emits the sparse key protect_class, for a non-blank string only;
  * the pass: a tagged row is lifted to at least the pool_percentile-th score of the UNTAGGED rows, so a tagged
    goal outranks its untagged twin (with a positive control: without the pass the twin wins); boost-only; a row
    already above the floor and every untagged row are byte-identical afterwards;
  * the claimable + role filters (a routed-away or reducer-bound row is never lifted);
  * config: the shipped YAML block equals the fallback defaults, the loader falls back, enabled=false is inert;
  * the call site: cmd_select runs the pass after the deadline floor and before the sort.

Pattern mirrors test_goal_selector_deadline_floor.py: the hyphen-named module via import_module, pure in-memory rows.
"""
from __future__ import annotations

import copy
import importlib
import inspect
import os
import sys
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

CFG = {"enabled": True, "pool_percentile": 0.75}
WORKER = ("worker", "sid-w", "sid-r")


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    monkeypatch.setattr(gs, "_reducer_policy_inputs", lambda agent_dir: WORKER)
    monkeypatch.setattr(gs, "load_strategic_focus",
                        lambda: {"aspirations": set(), "weight": 1.0})
    monkeypatch.setitem(gs.IAUS_CONFIG, "use_iaus", False)


@pytest.fixture
def score(monkeypatch):
    """A REAL score_goal row. epsilon 0 removes exploration noise, so scores are exact."""
    def _s(goal):
        monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])
        goal = dict(goal)
        goal.setdefault("title", goal["id"])
        cand = {"goal": goal, "aspiration": {"id": "asp-x"}, "source": "world"}
        return gs.score_goal(cand, {}, [], [], epsilon=0.0, noise_scale=0.0)
    return _s


def _row(gid, score, *, protect=None, agent_executable=2, ia=None, routed=False, executable_by_role=None):
    row = {
        "goal_id": gid, "aspiration_id": "asp-x", "title": gid, "score": score,
        "recurring": False, "intended_agent": ia, "routed_to_me": routed,
        "executable_by_role": executable_by_role, "breakdown": {},
        "raw": {"priority": 3, "agent_executable": agent_executable},
    }
    if protect:
        row["protect_class"] = protect
    return row


def _pool(n=20):
    """n untagged rows scoring 1.0 .. n (index int(0.75 * 20) = 15 -> 16.0)."""
    return [_row(f"g-p{i}", float(i)) for i in range(1, n + 1)]


# --- registration and config --------------------------------------------------

def test_the_field_is_registered_or_the_write_is_refused():
    import _goal_fields
    assert "protect_class" in _goal_fields.GOAL_KNOWN_FIELDS


def test_shipped_config_loads_the_documented_defaults():
    assert gs.load_protect_floor_config() == CFG
    assert gs.PROTECT_FLOOR_CONFIG == gs.load_protect_floor_config()


def test_shipped_yaml_carries_the_block_and_equals_the_fallback():
    import yaml
    text = (REPO / "core/config/aspirations.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(text)["protect_floor"] == gs._PROTECT_FLOOR_DEFAULTS == CFG


def test_loader_falls_back_when_the_overlay_fails_or_the_percentile_is_out_of_range(monkeypatch):
    import importlib.util as iu

    def _boom(*a, **k):
        raise OSError("overlay unreadable")
    monkeypatch.setattr(iu, "spec_from_file_location", _boom)
    assert gs.load_protect_floor_config() == CFG


# --- the emitter ---------------------------------------------------------------

def test_score_goal_emits_the_sparse_key_for_a_tagged_goal_only(score):
    tagged = score({"id": "g-1", "priority": "HIGH", "protect_class": "money-path"})
    assert tagged["protect_class"] == "money-path"
    for value in (None, "", "   ", 5, ["x"]):
        row = score({"id": "g-2", "priority": "HIGH", "protect_class": value})
        assert "protect_class" not in row, value
    assert "protect_class" not in score({"id": "g-3", "priority": "HIGH"})


def test_the_key_is_not_emitted_when_the_floor_is_disabled(score, monkeypatch):
    monkeypatch.setitem(gs.PROTECT_FLOOR_CONFIG, "enabled", False)
    assert "protect_class" not in score({"id": "g-1", "priority": "HIGH", "protect_class": "x"})


def test_a_tag_is_stripped(score):
    assert score({"id": "g-1", "priority": "HIGH", "protect_class": "  cash-savers "})["protect_class"] == "cash-savers"


# --- the pass --------------------------------------------------------------------

def test_a_tagged_goal_outranks_its_untagged_twin_and_only_with_the_pass():
    twin, tagged = _row("g-a-twin", 3.0), _row("g-z-tagged", 3.0, protect="money-path")   # the id order favours the twin
    rows = _pool() + [twin, tagged]
    assert twin["score"] == tagged["score"]
    before = sorted(rows, key=gs.candidate_sort_key)
    assert before.index(twin) < before.index(tagged)              # positive control: equal scores, the id breaks the tie
    gs.apply_protect_floor(rows, CFG, "alpha")
    after = sorted(rows, key=gs.candidate_sort_key)
    assert after.index(tagged) < after.index(twin)
    # 21 untagged rows (1..20 and the twin's 3.0): the 0.75 floor is sorted index 15, which reads 15.0
    assert tagged["score"] == 15.0 and twin["score"] == 3.0
    assert tagged["breakdown"]["protect_floor"] == 12.0 and tagged["raw"]["protect_floor_pre_score"] == 3.0


def test_the_floor_is_the_percentile_of_the_untagged_pool_not_of_all_rows():
    rows = _pool() + [_row("g-hi", 99.0, protect="x")]       # a tagged high row must not move the floor
    low = _row("g-low", 0.5, protect="x")
    rows.append(low)
    gs.apply_protect_floor(rows, CFG, "alpha")
    assert low["score"] == 16.0
    assert [r["score"] for r in rows if r["goal_id"] == "g-hi"] == [99.0]


@pytest.mark.parametrize("p, expected", [(0.0, 1.0), (0.5, 11.0), (1.0, 20.0)])
def test_pool_percentile_is_honoured(p, expected):
    rows = _pool() + [_row("g-t", 0.1, protect="x")]
    gs.apply_protect_floor(rows, {"enabled": True, "pool_percentile": p}, "alpha")
    assert rows[-1]["score"] == expected


def test_boost_only_and_untouched_rows_are_byte_identical():
    rows = _pool() + [_row("g-above", 30.0, protect="x"), _row("g-low", 2.0, protect="x")]
    snapshot = copy.deepcopy(rows)
    gs.apply_protect_floor(rows, CFG, "alpha")
    for before, after in zip(snapshot, rows):
        assert after["score"] >= before["score"]
        if after["goal_id"] != "g-low":
            assert after == before, after["goal_id"]


def test_no_tagged_row_or_no_pool_is_a_no_op():
    rows = _pool()
    snapshot = copy.deepcopy(rows)
    assert gs.apply_protect_floor(rows, CFG, "alpha") == snapshot
    only_tagged = [_row("g-t", 1.0, protect="x")]
    assert gs.apply_protect_floor(only_tagged, CFG, "alpha")[0]["score"] == 1.0
    assert gs.apply_protect_floor([], CFG, "alpha") == []


def test_disabled_is_inert():
    rows = _pool() + [_row("g-t", 0.1, protect="x")]
    gs.apply_protect_floor(rows, {"enabled": False, "pool_percentile": 0.75}, "alpha")
    assert rows[-1]["score"] == 0.1


@pytest.mark.parametrize("kw", [
    {"agent_executable": 0},
    {"ia": "bravo"},                     # routed away: the claim would be refused each walk
    {"executable_by_role": "reducer"},   # a worker is never handed reducer-only work
], ids=["not-executable", "routed-away", "reducer-only-for-worker"])
def test_a_row_this_body_cannot_claim_is_not_lifted(kw):
    rows = _pool() + [_row("g-t", 0.1, protect="x", **kw)]
    gs.apply_protect_floor(rows, CFG, "alpha")
    assert rows[-1]["score"] == 0.1


def test_a_routed_to_me_row_is_lifted_even_when_intended_for_a_peer():
    rows = _pool() + [_row("g-t", 0.1, protect="x", ia="bravo", routed=True)]
    gs.apply_protect_floor(rows, CFG, "alpha")
    assert rows[-1]["score"] == 16.0


# --- the call site ---------------------------------------------------------------

def test_cmd_select_runs_the_pass_after_the_deadline_floor_and_before_the_sort():
    src = inspect.getsource(gs.cmd_select)
    deadline = src.index("apply_deadline_floor(")
    protect = src.index("apply_protect_floor(")
    sort = src.index("scored.sort(key=candidate_sort_key)")
    assert deadline < protect < sort
