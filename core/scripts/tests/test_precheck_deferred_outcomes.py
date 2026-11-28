#!/usr/bin/env python3
"""test_precheck_deferred_outcomes.py — precheck-eval.py cmd_deferred_outcomes contract ().

Pins the per-iteration surface that lists every LIVE goal holding more than 3 deferred_outcomes entries
together with its count, so a carrier that owes more than its close can answer is visible before Phase 1
SELECT. Report-only: it never mutates and never gates.

Seven properties carry the design, and each has a dedicated pin because each was a deliberate choice a
later reader could plausibly "fix":

  1. THE LINE IS "MORE THAN 3" (test_a_goal_with_four_entries_is_listed_and_one_with_three_is_not): the
     positive and negative control sit in ONE store, so the only difference is the entry count.
  2. EVERY CARRIER, NOT A SAMPLE (test_every_carrier_is_listed_...): the point is to NAME the carrier.
  3. LIVE IS THE CLOSING SIDE'S DEFINITION (test_only_a_goal_that_can_run_is_listed): imported, not restated.
  4. SILENCE CARRIES ITS DENOMINATOR, AND A BLIND LANE IS NEVER "none" (guard-963, guard-4093, guard-3714).
  5. IT READS THE QUEUES, NOT THE COMPACT (test_the_compact_is_not_the_source): the compact carries none of
     this field, so a compact-backed lane would read "none" forever (guard-2467).
  6. NO FLAGS, EVER (test_carriers_raise_no_flag): the guard-4794 refusal the deadline lane also makes.
  7. THE CALL SITE EXISTS (test_registered_in_both_registries, the run-all tests): cmd_run_all iterates
     SUBCMDS, so a DISPATCH-only entry would have a CLI name and never fire in the precheck (g-115-5890).
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

spec = importlib.util.spec_from_file_location("precheck_eval", SCRIPT_DIR / "precheck-eval.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)

from gates import residual_work  # noqa: E402

CONFIG = {}


class _Args:
    apply = False


def _entries(n, *, answered=False):
    rows = [{"from_goal": f"g-377-{i + 1:02d}", "outcome_index": 1, "text": f"outcome {i + 1}",
             "deferred_at": "2026-11-24T10:00:00", "deferred_by": "alpha"} for i in range(n)]
    if answered:
        for row in rows:
            row["disposition"] = "met"
    return rows


def _goal(gid, n=None, *, status="pending", field=None):
    goal = {"id": gid, "status": status, "title": f"goal {gid}"}
    if n is not None:
        goal["deferred_outcomes"] = _entries(n)
    if field is not None:
        goal["deferred_outcomes"] = field
    return goal


def _asp(asp_id, goals):
    return {"id": asp_id, "status": "active", "title": asp_id, "goals": goals}


def _put(path, aspirations, *, extra_lines=()):
    lines = [json.dumps(a) for a in aspirations] + list(extra_lines)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


@pytest.fixture
def queues(tmp_path, monkeypatch):
    """A tmp world queue and a tmp agent queue, wired in where the lane resolves them."""
    world, agent = tmp_path / "world", tmp_path / "agent"
    world.mkdir()
    agent.mkdir()
    monkeypatch.setattr(pe, "WORLD_DIR", world)
    monkeypatch.setattr(pe, "AGENT_DIR", agent)
    return world / "aspirations.jsonl", agent / "aspirations.jsonl"


def _run(compact=None):
    return pe.cmd_deferred_outcomes(_Args(), CONFIG, compact)


# ---- property 1: the line is "more than 3" ----------------------------------------------------------

def test_a_goal_with_four_entries_is_listed_and_one_with_three_is_not(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 4), _goal("g-9-02", 3)])])
    res = _run()
    assert [(c["goal_id"], c["entry_count"]) for c in res["carriers"]] == [("g-9-01", 4)]
    assert "g-9-01=4" in res["summary"] and "g-9-02" not in res["summary"]


@pytest.mark.parametrize("n", [0, 1, 2, 3])
def test_at_or_under_the_line_is_not_listed(queues, n):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", n)])])
    assert _run()["carriers"] == []


@pytest.mark.parametrize("n", [4, 5, 9])
def test_over_the_line_is_listed_with_its_own_count(queues, n):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", n)])])
    assert [c["entry_count"] for c in _run()["carriers"]] == [n]


def test_the_line_is_the_goals_own():
    assert pe._DEFERRED_OUTCOMES_OVERLOAD_ABOVE == 3


def test_answered_entries_still_count_toward_the_line(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", field=_entries(4, answered=True))])])
    assert [c["entry_count"] for c in _run()["carriers"]] == [4]


# ---- property 2: every carrier, not a sample ---------------------------------------------------------

def test_every_carrier_is_listed_from_both_queues_largest_first_and_none_is_sampled(queues):
    world, agent = queues
    _put(world, [_asp("asp-9", [_goal(f"g-9-{i:02d}", 4) for i in range(1, 11)] + [_goal("g-9-90", 7)])])
    _put(agent, [_asp("asp-A", [_goal("g-A-02", 5), _goal("g-A-01", 5)])])
    res = _run()
    ids = [c["goal_id"] for c in res["carriers"]]
    assert len(ids) == 13, "every carrier is listed, past any example cap"
    assert ids[:4] == ["g-9-90", "g-A-01", "g-A-02", "g-9-01"], "largest first, ties by goal id"
    assert {c["source"] for c in res["carriers"]} == {"world", "agent"}
    for gid in ids:
        assert gid in res["summary"] and gid in res["top_line"]


def test_malformed_rows_do_not_crash_the_scan(queues):
    world, _agent = queues
    asp = _asp("asp-9", [_goal("g-9-01", 4), "not a goal", 7, {"status": "pending", "deferred_outcomes": _entries(5)}])
    _put(world, [asp, {"id": "asp-no-goals", "status": "active"}])
    res = _run()
    assert sorted(c["entry_count"] for c in res["carriers"]) == [4, 5]
    assert res["coverage"]["parse_skipped"] == 0


# ---- property 3: live is the closing side's definition -----------------------------------------------

@pytest.mark.parametrize("status", sorted(residual_work.ACTIVE_STATUSES))
def test_only_a_goal_that_can_run_is_listed(queues, status):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 5, status=status)])])
    assert [c["goal_id"] for c in _run()["carriers"]] == ["g-9-01"]


@pytest.mark.parametrize("status", ["completed", "skipped", "expired", "superseded", "decomposed", "blocked"])
def test_a_goal_that_cannot_run_is_not_listed(queues, status):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 5, status=status)])])
    assert _run()["carriers"] == []


def test_the_live_set_is_imported_not_restated():
    assert pe.ACTIVE_STATUSES is residual_work.ACTIVE_STATUSES


# ---- property 4: silence carries its denominator; a blind lane is never "none" -----------------------

def test_a_clean_read_names_what_it_scanned(queues):
    world, agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01"), _goal("g-9-02", 2)])])
    _put(agent, [_asp("asp-A", [_goal("g-A-01")])])
    res = _run()
    assert res["top_line"] is None
    assert res["summary"] == "deferred-outcomes: none over 3 | scanned 3 goal(s) in 2 queue(s), 1 hold any entries"
    assert res["coverage"]["queues_read"] == ["world", "agent"]


def test_a_field_that_is_not_a_list_is_not_counted_and_is_reported(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", field="see note"), _goal("g-9-02", field={"a": 1}),
                                _goal("g-9-03", field=7), _goal("g-9-04", 4)])])
    res = _run()
    assert [c["goal_id"] for c in res["carriers"]] == ["g-9-04"]
    assert res["coverage"]["non_list"] == 3


def test_an_unparseable_line_is_counted_and_the_read_says_it_is_partial(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 4)])], extra_lines=["{not json", "[1, 2]"])
    res = _run()
    assert res["coverage"]["parse_skipped"] == 2
    assert [c["goal_id"] for c in res["carriers"]] == ["g-9-01"], "the lines it could read are still scanned"
    assert "PARTIAL READ" in res["summary"] and "PARTIAL READ" in res["top_line"]


def test_a_partial_read_with_no_carrier_is_not_a_clean_zero(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 2)])], extra_lines=["{not json"])
    res = _run()
    assert res["carriers"] == []
    assert "PARTIAL READ" in res["summary"]
    assert res["top_line"] == (
        "deferred-outcome carriers: none found (PARTIAL READ: 1 unparseable line(s) skipped, each hiding its whole aspiration)")


def test_no_queue_at_all_reads_unreachable_not_none(tmp_path, monkeypatch):
    monkeypatch.setattr(pe, "WORLD_DIR", tmp_path / "no-world")
    monkeypatch.setattr(pe, "AGENT_DIR", tmp_path / "no-agent")
    res = _run()
    assert res["summary"].startswith("deferred-outcomes: UNREACHABLE")
    assert "none over" not in res["summary"]
    assert res["top_line"] == "deferred-outcome carriers: UNREACHABLE"
    assert res["coverage"]["queues_absent"] == ["world", "agent"]


def test_an_agent_without_a_private_queue_is_not_a_partial_read(tmp_path, monkeypatch):
    world = tmp_path / "world"
    world.mkdir()
    _put(world / "aspirations.jsonl", [_asp("asp-9", [_goal("g-9-01", 2)])])
    monkeypatch.setattr(pe, "WORLD_DIR", world)
    monkeypatch.setattr(pe, "AGENT_DIR", tmp_path / "no-agent")
    res = _run()
    assert "PARTIAL READ" not in res["summary"] and res["top_line"] is None
    assert res["coverage"]["queues_read"] == ["world"] and res["coverage"]["queues_absent"] == ["agent"]


def test_an_unreadable_queue_is_reported_and_the_other_is_still_read(queues):
    world, agent = queues
    world.mkdir()  # a directory where the file should be: exists() is true and open() raises an OSError
    _put(agent, [_asp("asp-A", [_goal("g-A-01", 4)])])
    res = _run()
    assert [c["goal_id"] for c in res["carriers"]] == ["g-A-01"]
    assert len(res["coverage"]["queues_unreadable"]) == 1 and res["coverage"]["queues_unreadable"][0].startswith("world")
    assert "PARTIAL READ: unreadable: world" in res["summary"]


def test_every_queue_unreadable_reads_unreachable(queues):
    world, agent = queues
    world.mkdir()
    agent.mkdir()
    res = _run()
    assert res["summary"].startswith("deferred-outcomes: UNREACHABLE") and "unreadable: world" in res["summary"]


# ---- property 5: it reads the queues, not the compact ------------------------------------------------

def test_the_compact_is_not_the_source(queues):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 4)])])
    compact = {"aspirations": [_asp("asp-x", [_goal("g-x-01", 9)])]}
    res = _run(compact)
    assert [c["goal_id"] for c in res["carriers"]] == ["g-9-01"], "the queue carrier is listed, the compact one is not"


# ---- property 6: no flags, ever ----------------------------------------------------------------------

def test_carriers_raise_no_flag(queues):
    """A flag would re-present identically every iteration for as long as the carrier lives (guard-4794).
    If a later change adds one it must delete this test deliberately, not discover it as a surprise."""
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 9)])])
    assert _run()["flags"] == []


# ---- property 7: the call site exists ----------------------------------------------------------------

def test_registered_in_both_registries():
    assert "deferred-outcomes" in dict(pe.SUBCMDS), (
        "cmd_run_all iterates SUBCMDS: a missing entry means a CLI name that never fires in the precheck (g-115-5890)")
    assert pe.DISPATCH.get("deferred-outcomes") is pe.cmd_deferred_outcomes


def test_run_all_top_line_lists_every_carrier_with_its_count(queues, monkeypatch):
    world, agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 4), _goal("g-9-02", 3), _goal("g-9-03", 6)])])
    _put(agent, [_asp("asp-A", [_goal("g-A-01", 5)])])
    monkeypatch.setattr(pe, "SUBCMDS", [("deferred-outcomes", pe.cmd_deferred_outcomes)])
    res = pe.cmd_run_all(_Args(), CONFIG, {"aspirations": []})
    assert res["summary"] == "run-all: clean | deferred-outcome carriers: g-9-03=6, g-A-01=5, g-9-01=4"
    assert res["flags"] == []


def test_run_all_top_line_is_silent_when_nothing_is_over_the_line(queues, monkeypatch):
    world, _agent = queues
    _put(world, [_asp("asp-9", [_goal("g-9-01", 3)])])
    monkeypatch.setattr(pe, "SUBCMDS", [("deferred-outcomes", pe.cmd_deferred_outcomes)])
    assert pe.cmd_run_all(_Args(), CONFIG, {"aspirations": []})["summary"] == "run-all: clean"


def test_run_all_top_line_says_so_when_the_lane_could_not_look(tmp_path, monkeypatch):
    monkeypatch.setattr(pe, "WORLD_DIR", tmp_path / "no-world")
    monkeypatch.setattr(pe, "AGENT_DIR", tmp_path / "no-agent")
    monkeypatch.setattr(pe, "SUBCMDS", [("deferred-outcomes", pe.cmd_deferred_outcomes)])
    res = pe.cmd_run_all(_Args(), CONFIG, {"aspirations": []})
    assert res["summary"] == "run-all: clean | deferred-outcome carriers: UNREACHABLE"
