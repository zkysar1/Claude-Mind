"""test_goal_selector_owner_approval_floor.py -- .

The strategic-focus floor treats a goal carrying an honored `owner_approval` marker as focus work.

THE PROBLEM, MEASURED ON A DOWNSTREAM DEPLOYMENT (2026-12-10). apply_strategic_focus_floor keeps ONE
lane goal at index 0 whenever the scorer's top eligible pick is not lane work, and lanes come only
from the asp-NNN ids in the owner's strategic_focus text. A goal the owner approved by name that sits
outside those lanes could not be selected while any lane goal was claimable, so the only way to run it
was to append its aspiration to the owner's own directive and take the note out again afterwards.

WHAT THESE TESTS PIN (the goal's three verification outcomes, plus the seams around them):
  * an approved goal the scorer already holds at the top is left there and the status says so; one
    below the top joins the nominees and is ranked with the lane rows by lane_nominee_rank
  * a ref that does not resolve, a quote the record does not hold, a lapsed or future-dated marker
    and a malformed one are each IGNORED with one warning, and the goal competes as it did before
  * with no marker anywhere the floor's output is identical to what it was before this change, on a
    fixed fixture (GOLDEN below was captured from the unmodified function)
  * every existing exclusion still applies (recurring, hypothesis-resolution, parked, claimability,
    the role gate), and the drain-lane and deadline yields still come first
  * the later floors read the yield as a prior hoist, and the banners name the approval ref
The marker's own shape, lapse and writer rules are test_owner_approval.py.

Module-load pattern mirrors test_goal_selector_strategic_focus_floor.py.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import random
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
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

import _owner_approval as oa  # noqa: E402

LANES = {"asp-368", "asp-369"}
REF = "msg-20261210-182123-agent-693"
OTHER_CHANNEL_REF = "msg-20261210-182200-agent-694"
QUOTE = "yes, go ahead and run the update"
WORKER = ("worker", "sid-w", "sid-r")
REDUCER = (None, "sid-r", "sid-r")


def _pin_lanes(monkeypatch, lanes=LANES, weight=1.0):
    monkeypatch.setattr(
        gs, "load_strategic_focus",
        lambda: {"aspirations": set(lanes), "weight": weight})


@pytest.fixture(autouse=True)
def _pinned(monkeypatch, tmp_path):
    """The roster the claimability test reads, and a decisions channel holding the owner's words
    (plus one record of ANOTHER channel under a second id, for the wrong-channel case)."""
    import aspirations
    monkeypatch.setattr(aspirations, "_get_active_agents",
                        lambda: ["alpha", "bravo", "echo", "foxtrot", "zeta"])
    # the yield-to-outcome-proof branch reads the live outcome ledger; this file pins the floor
    monkeypatch.setattr(gs, "outcome_alignment_active", lambda: False)
    board = tmp_path / "board"
    board.mkdir()
    rows = [
        {"id": REF, "channel": "decisions", "author": "agent", "type": "decision",
         "timestamp": "2026-12-10T18:21:23", "text": f'The owner approved the goal: "{QUOTE}"'},
        {"id": OTHER_CHANNEL_REF, "channel": "coordination", "author": "agent", "type": "status",
         "timestamp": "2026-12-10T18:22:00", "text": f'Relayed: "{QUOTE}"'},
    ]
    path = board / "decisions.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    monkeypatch.setattr(gs, "BOARD_DECISIONS_PATH", path)


def _row(gid, asp, score, *, recurring=False, ia="either", routed=False, title=None, priority=None):
    row = {
        "goal_id": gid, "aspiration_id": asp, "score": score,
        "recurring": recurring, "intended_agent": ia, "routed_to_me": routed,
        "title": title if title is not None else f"title for {gid}",
    }
    if priority is not None:
        row["raw"] = {"priority": priority}
    return row


def _marker(*, ref=REF, quote=QUOTE, days_ago=1):
    return {"ref": ref, "quote": quote,
            "approved_at": (datetime.now() - timedelta(days=days_ago)).strftime(oa.TS_FORMAT)}


def _approved(row, **kw):
    row["owner_approval"] = _marker(**kw)
    return row


def _as(monkeypatch, signals):
    seen = []

    def _inputs(agent_dir):
        seen.append(agent_dir)
        return signals

    monkeypatch.setattr(gs, "_reducer_policy_inputs", _inputs)
    return seen


# --------------------------------------------------------------------------
# An approved goal at the top: the floor stands down
# --------------------------------------------------------------------------

def test_an_approved_goal_the_scorer_already_holds_at_the_top_is_left_there(monkeypatch):
    _pin_lanes(monkeypatch)
    scored = [
        _approved(_row("g-036-402", "asp-036", 12.0, priority=3)),
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 6.27, priority=2),
    ]
    before = [r["goal_id"] for r in scored]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None
    assert [r["goal_id"] for r in scored] == before
    assert not any(r.get("strategic_focus_pick") for r in scored)
    assert status["yielded_to_owner_approval"] is True
    assert status["owner_approval_goal"] == "g-036-402"
    assert status["owner_approval_ref"] == REF
    assert status["owner_approved"] == ["g-036-402"]
    assert status["picked"] is None and status["honored_by_merit"] is False


# --------------------------------------------------------------------------
# An approved goal below the top: it is a nominee, ranked with the lane rows
# --------------------------------------------------------------------------

def test_an_approved_goal_below_the_top_is_promoted_over_a_lower_priority_lane_row(monkeypatch):
    """The motivating case: a HIGH approved goal outside the lanes, a MEDIUM lane row, a non-lane top."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 6.27, priority=2),
        _approved(_row("g-036-402", "asp-036", 5.0, priority=3)),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is not None and picked["goal_id"] == "g-036-402"
    assert scored[0]["goal_id"] == "g-036-402"
    assert scored[0].get("strategic_focus_pick") is True
    assert status["picked"] == "g-036-402"
    assert status["picked_by_owner_approval"] is True
    assert status["owner_approval_ref"] == REF
    assert status["claimable"] == 2          # the approved goal and the one lane row
    assert "yielded_to_owner_approval" not in status


def test_the_floor_never_rewrites_scores_for_an_approved_pick(monkeypatch):
    _pin_lanes(monkeypatch)
    scored = [_row("g-115-1", "asp-115", 11.6),
              _approved(_row("g-036-402", "asp-036", 5.0, priority=3))]
    before = {r["goal_id"]: r["score"] for r in scored}
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-036-402", "no lane row is in the pool; the approved goal is the pick"
    assert status["pool_lane_rows"] == 0 and status["picked_by_owner_approval"] is True
    assert {r["goal_id"]: r["score"] for r in scored} == before


def test_a_lane_row_of_higher_priority_still_takes_the_slot(monkeypatch):
    """The marker makes a goal a NOMINEE, not the winner: lane_nominee_rank decides (priority,
    then score), so an approved MEDIUM goal does not outrank a HIGH lane row."""
    _pin_lanes(monkeypatch)
    scored = [
        _row("g-115-1", "asp-115", 11.6),
        _row("g-368-9", "asp-368", 6.27, priority=3),
        _approved(_row("g-036-402", "asp-036", 9.0, priority=2)),
    ]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-368-9"
    assert "picked_by_owner_approval" not in status
    assert status["owner_approved"] == ["g-036-402"]


def test_equal_priority_is_decided_by_score_between_a_lane_row_and_an_approved_goal(monkeypatch):
    _pin_lanes(monkeypatch)
    higher = [_row("g-115-1", "asp-115", 11.6),
              _row("g-368-9", "asp-368", 6.27, priority=3),
              _approved(_row("g-036-402", "asp-036", 7.0, priority=3))]
    assert gs.apply_strategic_focus_floor(higher, "alpha")[0]["goal_id"] == "g-036-402"
    lower = [_row("g-115-1", "asp-115", 11.6),
             _row("g-368-9", "asp-368", 6.27, priority=3),
             _approved(_row("g-036-402", "asp-036", 5.0, priority=3))]
    assert gs.apply_strategic_focus_floor(lower, "alpha")[0]["goal_id"] == "g-368-9"


def test_an_approved_goal_that_is_also_lane_work_reads_as_a_lane_pick(monkeypatch):
    _pin_lanes(monkeypatch)
    scored = [_row("g-115-1", "asp-115", 11.6),
              _approved(_row("g-368-9", "asp-368", 6.27, priority=3))]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-368-9"
    assert "picked_by_owner_approval" not in status


def test_an_approved_goal_is_a_nominee_even_when_the_directive_names_no_lane(monkeypatch):
    _pin_lanes(monkeypatch, lanes=set())
    scored = [_row("g-115-1", "asp-115", 11.6),
              _approved(_row("g-036-402", "asp-036", 5.0, priority=3))]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-036-402" and status["lanes"] == []
    # and without the marker the same pool is the inert case it always was
    plain = [_row("g-115-1", "asp-115", 11.6), _row("g-036-402", "asp-036", 5.0, priority=3)]
    picked, status = gs.apply_strategic_focus_floor(plain, "alpha")
    assert picked is None and "owner_approved" not in status


# --------------------------------------------------------------------------
# The existing exclusions and the earlier yields still apply
# --------------------------------------------------------------------------

@pytest.mark.parametrize("kw", [
    {"recurring": True},
    {"title": "Resolve hypothesis: does the cache help"},
    {"title": "PARKED (LOW): hold this one"},
    {"ia": "bravo"},
], ids=["recurring", "hypothesis-resolution", "parked", "routed-to-a-peer"])
def test_an_approved_goal_the_directive_excludes_is_not_nominated(monkeypatch, kw):
    _pin_lanes(monkeypatch)
    scored = [_row("g-115-1", "asp-115", 11.6),
              _approved(_row("g-036-402", "asp-036", 5.0, priority=3, **kw))]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None and scored[0]["goal_id"] == "g-115-1"
    assert status["claimable"] == 0
    assert status["owner_approved"] == ["g-036-402"]     # the marker held; the exclusion decided


def test_an_approved_goal_the_directive_excludes_does_not_stop_the_floor_from_hoisting(monkeypatch):
    """The marker never wins over an exclusion: a recurring approved goal at the top is not a
    nominee, so it does not make the floor stand down, and the lane row is promoted as before."""
    _pin_lanes(monkeypatch)
    scored = [_approved(_row("g-036-402", "asp-036", 12.0, recurring=True, priority=3)),
              _row("g-368-9", "asp-368", 6.27, priority=2)]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-368-9"
    assert "yielded_to_owner_approval" not in status


def test_a_lane_goal_already_at_the_top_is_honored_and_the_approved_goal_is_not_hoisted_over_it(
        monkeypatch):
    """The floor moves a slot only when the scorer's top eligible pick is not focus work; with a
    lane goal there already, the approved goal keeps the place its score gave it."""
    _pin_lanes(monkeypatch)
    scored = [_row("g-368-9", "asp-368", 12.0, priority=2),
              _approved(_row("g-036-402", "asp-036", 5.0, priority=3))]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked is None and status["honored_by_merit"] is True
    assert [r["goal_id"] for r in scored] == ["g-368-9", "g-036-402"]
    assert status["owner_approved"] == ["g-036-402"]


def test_the_role_gate_keeps_a_reducer_only_approved_goal_from_a_worker(monkeypatch):
    _pin_lanes(monkeypatch)

    def scored():
        r = _approved(_row("g-036-402", "asp-036", 5.0, priority=3))
        r["executable_by_role"] = "reducer"
        return [_row("g-115-1", "asp-115", 11.6), r]

    _as(monkeypatch, WORKER)
    picked, status = gs.apply_strategic_focus_floor(scored(), "alpha")
    assert picked is None and status["role_excluded_reducer_only"] == 1
    _as(monkeypatch, REDUCER)
    picked, status = gs.apply_strategic_focus_floor(scored(), "alpha")
    assert picked is not None and picked["goal_id"] == "g-036-402"


def test_the_drain_lane_and_the_deadline_floor_still_come_before_an_approval(monkeypatch):
    _pin_lanes(monkeypatch)

    def scored():
        return [_row("g-115-1", "asp-115", 11.6),
                _approved(_row("g-036-402", "asp-036", 5.0, priority=3))]

    picked, status = gs.apply_strategic_focus_floor(scored(), "alpha", drain_lane_fired=True)
    assert picked is None and status["yielded_to_drain_lane"] is True
    picked, status = gs.apply_strategic_focus_floor(scored(), "alpha", deadline_held=True)
    assert picked is None and status["yielded_to_deadline_floor"] is True
    assert "yielded_to_owner_approval" not in status


# --------------------------------------------------------------------------
# A marker that does not hold is ignored with ONE warning, never an exclusion
# --------------------------------------------------------------------------

def _ignored_pool(marker):
    row = _row("g-036-402", "asp-036", 5.0, priority=3)
    row["owner_approval"] = marker
    return [_row("g-115-1", "asp-115", 11.6), _row("g-368-9", "asp-368", 6.27, priority=2), row]


@pytest.mark.parametrize("marker, why", [
    (_marker(ref="msg-20261210-999999-agent-1"), "not on this box"),
    (_marker(quote="a sentence the record does not hold"), "does not contain the quote"),
    (_marker(ref=OTHER_CHANNEL_REF), "channel"),
    (_marker(days_ago=15), "lapsed"),
    (_marker(days_ago=-3), "future"),
    ("approved by the owner", "is an object"),
    ({"ref": REF, "quote": QUOTE}, "approved_at"),
], ids=["unknown-ref", "quote-missing", "wrong-channel", "lapsed", "future", "malformed", "no-time"])
def test_a_marker_that_does_not_hold_is_ignored_with_one_warning(monkeypatch, capsys, marker, why):
    _pin_lanes(monkeypatch)
    scored = _ignored_pool(marker)
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha")
    assert picked["goal_id"] == "g-368-9", "the goal must compete as it did before: lane row wins"
    assert "owner_approved" not in status and "picked_by_owner_approval" not in status
    assert why in status["owner_approval_ignored"]["g-036-402"]
    err = capsys.readouterr().err
    assert err.count("the owner_approval on g-036-402 is ignored") == 1
    assert why in err


def test_an_unreadable_decisions_channel_ignores_the_marker_and_never_raises(monkeypatch, tmp_path):
    _pin_lanes(monkeypatch)
    monkeypatch.setattr(gs, "BOARD_DECISIONS_PATH", tmp_path / "nowhere" / "decisions.jsonl")
    picked, status = gs.apply_strategic_focus_floor(_ignored_pool(_marker()), "alpha")
    assert picked["goal_id"] == "g-368-9"
    assert "not on this box" in status["owner_approval_ignored"]["g-036-402"]


# --------------------------------------------------------------------------
# No marker anywhere: the floor returns what it returned before this change
# --------------------------------------------------------------------------

GOLDEN = json.loads(r'''[
 {
  "flags": {
   "g-369-5": true
  },
  "name": "lane-hoist",
  "order": [
   "g-369-5",
   "g-115-1",
   "g-115-2",
   "g-036-402",
   "g-368-9"
  ],
  "picked": "g-369-5",
  "status": {
   "claimable": 2,
   "honored_by_merit": false,
   "lanes": [
    "asp-368",
    "asp-369"
   ],
   "picked": "g-369-5",
   "pool_lane_rows": 2,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": false,
   "yielded_to_drain_lane": false,
   "yielded_to_outcome_proof": false
  }
 },
 {
  "flags": {},
  "name": "no-lanes",
  "order": [
   "g-115-1",
   "g-115-2",
   "g-036-402",
   "g-368-9",
   "g-369-5"
  ],
  "picked": null,
  "status": {
   "claimable": 0,
   "honored_by_merit": false,
   "lanes": [],
   "picked": null,
   "pool_lane_rows": 0,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": false,
   "yielded_to_drain_lane": false,
   "yielded_to_outcome_proof": false
  }
 },
 {
  "flags": {},
  "name": "drain-yield",
  "order": [
   "g-115-1",
   "g-115-2",
   "g-036-402",
   "g-368-9",
   "g-369-5"
  ],
  "picked": null,
  "status": {
   "claimable": 2,
   "honored_by_merit": false,
   "lanes": [
    "asp-368",
    "asp-369"
   ],
   "picked": null,
   "pool_lane_rows": 2,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": false,
   "yielded_to_drain_lane": true,
   "yielded_to_outcome_proof": false
  }
 },
 {
  "flags": {},
  "name": "deadline-yield",
  "order": [
   "g-115-1",
   "g-115-2",
   "g-036-402",
   "g-368-9",
   "g-369-5"
  ],
  "picked": null,
  "status": {
   "claimable": 2,
   "honored_by_merit": false,
   "lanes": [
    "asp-368",
    "asp-369"
   ],
   "picked": null,
   "pool_lane_rows": 2,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": true,
   "yielded_to_drain_lane": false,
   "yielded_to_outcome_proof": false
  }
 },
 {
  "flags": {},
  "name": "honored-by-merit",
  "order": [
   "g-369-5",
   "g-115-1",
   "g-115-2",
   "g-036-402",
   "g-368-9"
  ],
  "picked": null,
  "status": {
   "claimable": 2,
   "honored_by_merit": true,
   "lanes": [
    "asp-368",
    "asp-369"
   ],
   "picked": null,
   "pool_lane_rows": 2,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": false,
   "yielded_to_drain_lane": false,
   "yielded_to_outcome_proof": false
  }
 },
 {
  "flags": {},
  "name": "empty-pool",
  "order": [],
  "picked": null,
  "status": {
   "claimable": 0,
   "honored_by_merit": false,
   "lanes": [],
   "picked": null,
   "pool_lane_rows": 0,
   "role_excluded_reducer_only": 0,
   "role_excluded_role_released": 0,
   "scoped_out": {},
   "yielded_to_deadline_floor": false,
   "yielded_to_drain_lane": false,
   "yielded_to_outcome_proof": false
  }
 }
]''')


def _golden_run(monkeypatch, name, lanes, rows, **kw):
    _pin_lanes(monkeypatch, lanes=lanes)
    scored = [dict(r) for r in rows]
    picked, status = gs.apply_strategic_focus_floor(scored, "alpha", **kw)
    return json.loads(json.dumps({
        "name": name, "picked": (picked or {}).get("goal_id"),
        "order": [s["goal_id"] for s in scored],
        "flags": {s["goal_id"]: s.get("strategic_focus_pick")
                  for s in scored if s.get("strategic_focus_pick")},
        "status": status}, sort_keys=True))


def test_with_no_marker_anywhere_the_floor_is_identical_to_the_pre_change_floor(monkeypatch):
    fixture = [_row("g-115-1", "asp-115", 11.6),
               _row("g-115-2", "asp-115", 10.4, recurring=True),
               _row("g-036-402", "asp-036", 9.0, priority=3),
               _row("g-368-9", "asp-368", 6.27, priority=2),
               _row("g-369-5", "asp-369", 7.9, priority=3)]
    lanes = {"asp-368", "asp-369"}
    got = [
        _golden_run(monkeypatch, "lane-hoist", lanes, fixture),
        _golden_run(monkeypatch, "no-lanes", set(), fixture),
        _golden_run(monkeypatch, "drain-yield", lanes, fixture, drain_lane_fired=True),
        _golden_run(monkeypatch, "deadline-yield", lanes, fixture, deadline_held=True),
        _golden_run(monkeypatch, "honored-by-merit", lanes,
                    [_row("g-369-5", "asp-369", 12.0, priority=3)] + fixture[:4]),
        _golden_run(monkeypatch, "empty-pool", {"asp-368"}, []),
    ]
    assert got == GOLDEN
    assert all("owner_approved" not in g["status"] and "owner_approval_ignored" not in g["status"]
               for g in got)


def test_a_pool_with_no_marker_reads_no_decisions_channel(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the decisions channel was read for a pool with no marker")

    monkeypatch.setattr(gs, "_decisions_record", boom)
    assert gs._owner_approved_rows([_row("g-1-1", "asp-1", 1.0)]) == ([], {})


# --------------------------------------------------------------------------
# The seams: record reader, row passthrough, later floors, banners, config
# --------------------------------------------------------------------------

def test_the_decisions_reader_finds_a_record_by_id_and_skips_what_does_not_parse(tmp_path):
    p = tmp_path / "decisions.jsonl"
    p.write_text("\n".join([
        '{"id": "' + REF + '", "text": ',          # names the id, does not parse
        json.dumps({"id": "msg-1-a-1", "channel": "decisions", "text": "first"}),
        json.dumps({"id": "msg-2-a-2", "channel": "decisions", "reply_to": REF, "text": "reply"}),
        json.dumps({"id": REF, "channel": "decisions", "text": "the one"}),
    ]) + "\n", encoding="utf-8")
    assert gs._decisions_record(REF, base=p)["text"] == "the one"
    assert gs._decisions_record("msg-3-a-3", base=p) is None
    assert gs._decisions_record(REF, base=tmp_path / "missing.jsonl") is None


@pytest.fixture
def _weights_present(monkeypatch):
    # score_goal treats an absent weight as opted out (rb-215); a downstream meta may lack these
    # two, and the row under test is not about them: keep a live weight, else the documented one
    for name, documented in (("per_goal_saturation", 0.8), ("directive_boost", 1.5)):
        monkeypatch.setitem(gs.WEIGHTS, name, gs.WEIGHTS.get(name, documented))
    monkeypatch.setattr(gs, "_ACTIVE_DIRECTIVES", [])


def _goal_row(**extra):
    goal = {"id": "g-036-402", "goal_id": "g-036-402", "title": "t", "priority": "HIGH",
            "status": "pending", "category": "framework"}
    goal.update(extra)
    random.seed(1)
    cand = {"goal": goal, "aspiration": {"id": "asp-036", "priority": "HIGH", "status": "active",
                                         "progress": {}}, "source": "world"}
    return gs.score_goal(cand, {}, [], [])


def test_a_scored_row_carries_the_marker_only_when_the_goal_has_one(_weights_present):
    marker = _marker()
    assert _goal_row(owner_approval=marker)["owner_approval"] == marker
    assert "owner_approval" not in _goal_row()
    assert "owner_approval" not in _goal_row(owner_approval=None)


def test_both_later_floors_read_the_yield_as_a_prior_hoist():
    """apply_owned_redetection_floor and apply_reducer_only_floor yield to any prior hoist and read
    it off the focus floor's status; a yield they did not read would let either move an approved
    goal off the top. Pinned on the call sites themselves, whatever the formatting."""
    tree = ast.parse((CORE_SCRIPTS / "goal-selector.py").read_text(encoding="utf-8"))
    sites = {}
    for node in ast.walk(tree):
        name = getattr(node.func, "id", None) if isinstance(node, ast.Call) else None
        if name in ("apply_owned_redetection_floor", "apply_reducer_only_floor"):
            for kw in node.keywords:
                if kw.arg == "prior_hoist_fired":
                    sites.setdefault(name, []).append(ast.unparse(kw.value))
    assert sorted(sites) == ["apply_owned_redetection_floor", "apply_reducer_only_floor"]
    for name, exprs in sites.items():
        assert len(exprs) == 1, f"{name} has {len(exprs)} call sites with prior_hoist_fired"
        assert "yielded_to_owner_approval" in exprs[0], name


def test_the_floor_banner_names_the_approval_ref_for_a_pick_and_for_a_yield(capsys):
    gs.emit_strategic_focus_floor_banner(
        {"goal_id": "g-036-402", "aspiration_id": "asp-036"},
        {"claimable": 2, "picked_by_owner_approval": True, "owner_approval_ref": REF})
    err = capsys.readouterr().err
    assert REF in err and "g-036-402" in err and "owner approved" in err
    assert "claim it without a deviation code" in err and "directive lane" not in err

    gs.emit_strategic_focus_floor_banner(
        None, {"yielded_to_owner_approval": True, "owner_approval_goal": "g-036-402",
               "owner_approval_ref": REF})
    err = capsys.readouterr().err
    assert "stood down" in err and REF in err and "g-036-402" in err

    gs.emit_strategic_focus_floor_banner(None, {})
    assert capsys.readouterr().err == ""

    gs.emit_strategic_focus_floor_banner({"goal_id": "g-368-9", "aspiration_id": "asp-368"},
                                         {"claimable": 1})
    assert "non-recurring work in directive lane asp-368" in capsys.readouterr().err


def test_the_inert_banner_does_not_claim_the_floor_cannot_fire_when_an_approval_can(capsys):
    base = {"lanes": ["asp-368"], "pool_lane_rows": 0}
    plain = gs.emit_strategic_focus_inert_banner(dict(base))
    assert plain and "owner-approved" not in plain[0]
    approved = gs.emit_strategic_focus_inert_banner(dict(base, owner_approved=["g-036-402"]))
    assert approved and "owner-approved goal" in approved[0] and "g-036-402" in approved[0]
    capsys.readouterr()


def test_the_config_block_and_the_code_default_agree_on_the_ttl():
    import yaml
    cfg = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    assert cfg["owner_approval"]["ttl_days"] == oa.DEFAULT_TTL_DAYS
