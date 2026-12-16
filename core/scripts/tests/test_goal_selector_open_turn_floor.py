"""test_goal_selector_open_turn_floor.py —  (2026-12-13).

Pins apply_open_turn_floor, the post-scoring pass that puts a goal whose merge TURN is
open and unstarted above the whole selector pool, and the cmd_select wiring that runs it
after the other floors and before the sort.

Origin (g-370-12303 description): a merge turn that nobody started because its goal was
open to every worker and the selector had no turn awareness. Measured 2026-12-13:
g-370-09 / Vinheim-Web-App PR 1445, TURNs opened 01:57Z and 03:18Z both ended unclaimed;
handoff-watch logged the cause as 'open', prescribed here: 'how the goal selector ranks a
goal whose turn is open'. The seat's TURN post is admitted as a directive and contributes
directive_boost (+3.0 at this box's weight) — a ranking NUDGE with no deadline semantics —
so a recurring goal with a high achievedCount, saturation-capped by
apply_substantive_demotion, ranked below the claim walk's window and lapsed.

Contracts pinned:
  * OUTCOME 1: a goal with an open, unstarted TURN outranks the whole pool. A positive
    control shows an un-turned goal does NOT get the lift, so the test cannot pass
    vacuously.
  * the pass: pool-relative lift by ONE common shift (gaps between held rows preserved),
    boost-only, agent_executable + claimable + role filters (a routed-away or reducer-bound
    row is never held), and inert (byte-identical) for a goal with no open TURN.
  * _open_turn_goal_ids: an expired TURN is not open; a TURN with a TURN STARTED reply is
    not open; a non-goal target (target:pr-<n>, target:echo) names no goal; a board fault
    degrades to the empty set, never a raised error.
  * the wiring: cmd_select calls apply_open_turn_floor after the deadline/protect floors
    and before the sort.

Pattern mirrors test_goal_selector_deadline_floor.py: the hyphen-named module via
import_module, MIND_AGENT captured/restored around the import, pure in-memory rows, no
subprocess, no daemon, no live board.
"""
from __future__ import annotations

import importlib
import os
import sys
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

AGENT = "alpha"


def _iso(minutes):
    """An ISO stamp `minutes` from now (negative = in the past)."""
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _row(gid, score, *, agent_executable=2, recurring=False, routed_to_me=True,
         intended_agent=None, reducer_bound=False):
    """A minimal scored row as score_goal emits it, for the pure in-memory floor."""
    return {
        "goal_id": gid,
        "id": gid,
        "score": score,
        "raw": {
            "agent_executable": agent_executable,
            "priority": 3,
        },
        "routed_to_me": routed_to_me,
        "intended_agent": intended_agent,
        "reducer_bound": reducer_bound,
        "recurring": recurring,
        "breakdown": {},
    }


@pytest.fixture
def turn_board(monkeypatch):
    """Point _open_turn_goal_ids' board seam at a canned post list.

    Returns a setter that replaces the posts the next _open_turn_goal_ids call sees.
    """
    state = {"posts": []}

    def set_posts(posts):
        state["posts"] = posts
        monkeypatch.setattr(gs, "_coord_rows", lambda base=None: list(posts))

    set_posts([])
    return set_posts


def _open_turn_post(gid, expires_min=20, minutes_ago=5, pid="msg-turn-1"):
    return {
        "id": pid,
        "type": "directive",
        "text": f"TURN: Vinheim-Web-App PR 1445 -> dev ({gid}). The turn is open now.",
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": ["dev-plane-order", "merge-queue", "vinheim", "turn-open",
                 f"pr-1445", gid, f"target:{gid}",
                 f"requires_action_by:{gid}-holder", f"expires:{_iso(expires_min)}"],
    }


# ── OUTCOME 1: an open-turn goal outranks the pool ──────────────────────────

def test_an_open_turn_goal_is_lifted_above_the_pool(turn_board):
    turn_board([_open_turn_post("g-370-09")])
    # A saturated recurring turn-goal (the measured shape: high achievedCount capped low)
    # versus a strong non-turn pool top.
    turn_goal = _row("g-370-09", 8.0, recurring=True)
    pool_top = _row("g-374-839", 19.0)
    pool_other = _row("g-115-817", 12.0)
    scored = [pool_top, pool_other, turn_goal]
    gs.apply_open_turn_floor(scored, AGENT)
    # The turn goal is now above every pool row.
    assert turn_goal["score"] > pool_top["score"], scored
    assert turn_goal["open_turn_floor_held"] is True
    assert turn_goal["breakdown"]["open_turn_floor"] > 0
    assert turn_goal["raw"]["open_turn_floor_pre_score"] == 8.0
    # Pool rows are untouched (boost-only).
    assert pool_top["score"] == 19.0 and "open_turn_floor" not in pool_top["breakdown"]


def test_no_open_turn_goal_is_not_lifted(turn_board):
    """Positive control: with no open TURN, nothing moves — the test cannot pass vacuously."""
    turn_board([])
    turn_goal = _row("g-370-09", 8.0, recurring=True)
    pool_top = _row("g-374-839", 19.0)
    scored = [pool_top, turn_goal]
    gs.apply_open_turn_floor(scored, AGENT)
    assert turn_goal["score"] == 8.0
    assert "open_turn_floor_held" not in turn_goal
    assert pool_top["score"] == 19.0


def test_a_started_turn_is_not_lifted(turn_board):
    """A TURN with a TURN STARTED reply is taken, not open: no lift."""
    started = {
        "id": "msg-turn-started",
        "type": "turn-started",
        "text": "TURN STARTED: landing Vinheim-Web-App PR 1445 (g-370-09)",
        "reply_to": "msg-turn-1",
        "timestamp": _iso(-2),
        "tags": ["dev-plane-order", "turn-open", "pr-1445", "g-370-09", "target:g-370-09"],
    }
    turn_board([_open_turn_post("g-370-09"), started])
    assert "g-370-09" not in gs._open_turn_goal_ids()
    turn_goal = _row("g-370-09", 8.0, recurring=True)
    pool_top = _row("g-374-839", 19.0)
    scored = [pool_top, turn_goal]
    gs.apply_open_turn_floor(scored, AGENT)
    assert turn_goal["score"] == 8.0
    assert "open_turn_floor_held" not in turn_goal


def test_an_expired_turn_is_not_open(turn_board):
    """A TURN past its start-by has lapsed: it is not open, so no lift."""
    turn_board([_open_turn_post("g-370-09", expires_min=-5)])
    assert "g-370-09" not in gs._open_turn_goal_ids()


def test_a_non_goal_target_names_no_goal(turn_board):
    """target:pr-<n> / target:echo are not goal ids: no goal is named, no lift."""
    post = _open_turn_post("g-370-09")
    post["tags"] = ["dev-plane-order", "turn-open", "pr-1445", "target:pr-1445",
                    f"expires:{_iso(20)}"]
    turn_board([post])
    assert gs._open_turn_goal_ids() == set()


# ── the role / claimable filters ────────────────────────────────────────────

def test_a_routed_away_row_is_not_held(turn_board):
    turn_board([_open_turn_post("g-370-09")])
    turn_goal = _row("g-370-09", 8.0, routed_to_me=False, intended_agent="bravo")
    pool_top = _row("g-374-839", 19.0)
    scored = [pool_top, turn_goal]
    gs.apply_open_turn_floor(scored, AGENT)
    assert turn_goal["score"] == 8.0
    assert "open_turn_floor_held" not in turn_goal


def test_a_non_executable_row_is_not_held(turn_board):
    turn_board([_open_turn_post("g-370-09")])
    turn_goal = _row("g-370-09", 8.0, agent_executable=0)
    pool_top = _row("g-374-839", 19.0)
    scored = [pool_top, turn_goal]
    gs.apply_open_turn_floor(scored, AGENT)
    assert turn_goal["score"] == 8.0


def test_two_open_turn_rows_keep_their_gap(turn_board):
    """Pool-relative lift by ONE common shift preserves the order between held rows."""
    turn_board([_open_turn_post("g-370-09", pid="msg-a"),
                _open_turn_post("g-374-839", pid="msg-b")])
    low = _row("g-370-09", 8.0)
    high = _row("g-374-839", 10.0)
    pool_top = _row("g-115-817", 19.0)
    scored = [pool_top, low, high]
    gs.apply_open_turn_floor(scored, AGENT)
    # Both lifted by the same amount, so their relative order is unchanged.
    assert high["score"] > low["score"] > pool_top["score"], scored
    assert low["breakdown"]["open_turn_floor"] == high["breakdown"]["open_turn_floor"]


# ── fail-open ───────────────────────────────────────────────────────────────

def test_a_board_fault_degrades_to_no_turn_floor(monkeypatch):
    def boom(base=None):
        raise IOError("board unreadable")
    monkeypatch.setattr(gs, "_coord_rows", boom)
    turn_goal = _row("g-370-09", 8.0, recurring=True)
    pool_top = _row("g-374-839", 19.0)
    scored = [pool_top, turn_goal]
    # Must not raise; must leave everything untouched.
    gs.apply_open_turn_floor(scored, AGENT)
    assert turn_goal["score"] == 8.0 and "open_turn_floor_held" not in turn_goal
    assert pool_top["score"] == 19.0


# ── the cmd_select wiring ───────────────────────────────────────────────────

def test_cmd_select_runs_the_turn_floor_before_the_sort():
    import inspect
    src = inspect.getsource(gs.cmd_select)
    i_turn = src.find("apply_open_turn_floor(scored")
    i_sort = src.find("scored.sort(key=candidate_sort_key)")
    i_deadline = src.find("apply_deadline_floor(scored")
    i_protect = src.find("apply_protect_floor(scored")
    assert i_turn != -1, "cmd_select does not call apply_open_turn_floor"
    assert i_deadline < i_protect < i_turn < i_sort, (
        f"floor order wrong: deadline={i_deadline} protect={i_protect} "
        f"turn={i_turn} sort={i_sort}")