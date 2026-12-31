""" item 4: intake exempts decomposition:<goal> only for the parts of a split goal.

That is a parent that reads decomposed, or one that is being split: /decompose files the parts
first and marks their parent last, and decompose-stamp.py writes parent_goal on every part. Any
other decomposition: filing routes like a residual: one: the label earns no exemption, so the
rest of the §3 table decides, and that parks a goal nothing says is needed now.

Hermetic: a tmp world dir with a one-aspiration queue, no daemon.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR.parent))

from _goal_source import INHERITED, inherit_owner_ask, owner_asked  # noqa: E402
from gates import intake_route as ir  # noqa: E402

EXEMPT = frozenset({"decomposition", "unblock"})
ON = {"enabled": True, "candidate_origins": frozenset({"idea"}), "exempt_origins": EXEMPT}


def _route(parent_status, **goal):
    g = {"title": "t", "origin_signal": "decomposition:g-1-1", **goal}
    return ir.route_intake(g, config=ON, user_context=False,
                           parent_status=parent_status)


def test_a_decomposed_parent_keeps_the_exemption():
    assert _route("decomposed") == "pending"


@pytest.mark.parametrize("status", ["in-progress", "pending", "completed", "skipped",
                                    ir.UNREADABLE_PARENT])
def test_any_other_parent_status_takes_the_exemption_away(status):
    assert _route(status) == "candidate"


@pytest.mark.parametrize("status", ["blocked", "in-progress", "pending"])
def test_a_stamped_part_of_a_goal_being_split_is_committed(status):
    assert _route(status, parent_goal="g-1-1") == "pending"
    assert ir.SPLITTING == {"blocked", "in-progress", "pending"}


@pytest.mark.parametrize("status", ["candidate", "completed", "skipped", ir.UNREADABLE_PARENT])
def test_a_stamped_part_of_a_goal_nobody_is_working_on_is_parked(status):
    assert _route(status, parent_goal="g-1-1") == "candidate"


def test_a_stamp_that_names_another_goal_than_the_label_earns_nothing():
    assert _route("in-progress", parent_goal="g-1-2") == "candidate"


def test_an_unread_parent_keeps_the_exemption():
    # parent_status None = not read: the direct callers of route_intake are unchanged
    assert _route(None) == "pending"


def test_a_high_priority_filing_stays_pending_without_the_exemption():
    assert _route("in-progress", priority="HIGH") == "pending"


def test_other_exempt_heads_ignore_the_parent_status():
    g = {"title": "t", "origin_signal": "unblock:g-1-1"}
    assert ir.route_intake(g, config=ON, user_context=False,
                           parent_status="in-progress") == "pending"


def _world(tmp_path, status):
    (tmp_path / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-1", "status": "active",
        "goals": [{"id": "g-1-1", "status": status}]}) + "\n")
    return {**ON, "world_dir": str(tmp_path)}


@pytest.mark.parametrize("status,verdict", [("decomposed", "pending"),
                                            ("in-progress", "candidate")])
def test_apply_reads_the_parent_from_the_world_queue(tmp_path, status, verdict):
    goal = {"title": "t", "origin_signal": "decomposition:g-1-1"}
    got = ir.apply(goal, config=_world(tmp_path, status), source="world", agent_name="alpha")
    assert got == verdict
    assert goal.get("status") == ("candidate" if verdict == "candidate" else None)


def _stamped(parent):
    """What /decompose files: the real stamp over two written sub-goals."""
    path = SCRIPT_DIR.parent / "decompose-stamp.py"
    spec = importlib.util.spec_from_file_location("decompose_stamp_for_the_door", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.stamp([{"title": "first", "priority": "MEDIUM"},
                      {"title": "second", "priority": "MEDIUM"}], parent, 1, True, [])


def test_the_parts_the_skill_stamps_are_committed_while_their_parent_is_in_progress(tmp_path):
    cfg = _world(tmp_path, "in-progress")
    parts = _stamped("g-1-1")
    assert [p["id"] for p in parts] == ["g-1-1-a", "g-1-1-b"]
    for part in parts:
        assert ir.apply(part, config=cfg, source="world", agent_name="alpha") == "pending"
        assert part["status"] == "pending"


def test_a_part_of_a_part_that_was_never_filed_reads_the_goal_it_was_cut_from(tmp_path):
    cfg = _world(tmp_path, "in-progress")
    for part in _stamped("g-1-1-a"):
        assert ir.apply(part, config=cfg, source="world", agent_name="alpha") == "pending"
    cfg = _world(tmp_path, "candidate")
    for part in _stamped("g-1-1-a"):
        assert ir.apply(part, config=cfg, source="world", agent_name="alpha") == "candidate"


def test_a_filed_part_answers_for_its_own_parts_before_the_goal_above_it(tmp_path):
    cfg = _world(tmp_path, "in-progress")
    (tmp_path / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-1", "status": "active",
        "goals": [{"id": "g-1-1", "status": "in-progress"},
                  {"id": "g-1-1-a", "status": "skipped"}]}) + "\n")
    assert ir.parent_goal("g-1-1-a", cfg, None)["status"] == "skipped"
    assert ir.parent_goal("g-1-1-b", cfg, None)["status"] == "in-progress"


def test_apply_with_a_parent_in_no_queue_takes_the_exemption_away(tmp_path):
    cfg = _world(tmp_path, "decomposed")
    goal = {"title": "t", "origin_signal": "decomposition:g-9-9"}
    assert ir.apply(goal, config=cfg, source="world", agent_name="alpha") == "candidate"


def test_apply_reads_nothing_for_a_head_that_is_not_a_decomposition(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("parent_goal must not run for this head")
    monkeypatch.setattr(ir, "parent_goal", boom)
    goal = {"title": "t", "origin_signal": "unblock:g-1-1"}
    assert ir.apply(goal, config=_world(tmp_path, "pending"), source="world",
                    agent_name="alpha") == "pending"


def test_apply_with_the_flag_off_reads_nothing(monkeypatch):
    monkeypatch.setattr(ir, "parent_goal",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("read")))
    goal = {"title": "t", "origin_signal": "decomposition:g-1-1"}
    assert ir.apply(goal, config=ir.OFF, source="world", agent_name="alpha") == "pending"


def test_an_unreadable_queue_file_reads_as_an_unreadable_parent(tmp_path):
    cfg = {**ON, "world_dir": str(tmp_path)}   # no aspirations.jsonl at all
    assert ir.parent_goal("g-1-1", cfg, None) == {}
    part = {"title": "t", "origin_signal": "decomposition:g-1-1", "parent_goal": "g-1-1"}
    assert ir.apply(part, config=cfg, source="world", agent_name="alpha") == "candidate"
    assert "owner_ask_provenance" not in part


# --- what the owner asked for stays marked, however often its rest is handed on ----

OWNER = {"origin_signal": "user_directive",
         "owner_ask_provenance": {"kind": "interactive", "quotes_owner": True}}


def _store(tmp_path, *goals):
    (tmp_path / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-1", "status": "active", "goals": list(goals)}) + "\n")
    return {**ON, "world_dir": str(tmp_path)}


def _filed(cfg, origin, gid="g-1-9", **over):
    goal = {"id": gid, "title": "t", "priority": "MEDIUM", "origin_signal": origin, **over}
    return ir.apply(goal, config=cfg, source="world", agent_name="alpha"), goal


@pytest.mark.parametrize("origin", ["residual:g-1-1", "residual:g-1-1 the soak run", "successor:g-1-1",
                                    "decomposition:g-1-1"])
def test_a_piece_of_the_owners_goal_is_marked_and_committed(tmp_path, origin):
    cfg = _store(tmp_path, {"id": "g-1-1", "status": "completed", **OWNER})
    routed, goal = _filed(cfg, origin)
    assert goal["owner_ask_provenance"]["kind"] == INHERITED
    assert "g-1-1" in goal["owner_ask_provenance"]["reason"]
    assert owner_asked(goal)
    assert routed == "pending" and goal.get("status") != "candidate"


def test_the_mark_goes_on_from_leftover_to_leftover(tmp_path):
    goals = [{"id": "g-1-1", "status": "completed", **OWNER}]
    for gid, parent in (("g-1-2", "g-1-1"), ("g-1-3", "g-1-2"), ("g-1-4", "g-1-3")):
        routed, goal = _filed(_store(tmp_path, *goals), f"residual:{parent}", gid=gid)
        assert (routed, goal["owner_ask_provenance"]["kind"]) == ("pending", INHERITED), gid
        goals.append({**goal, "status": "completed"})


@pytest.mark.parametrize("parent", [
    {"origin_signal": "investigate:x"},
    {"origin_signal": "user_directive", "owner_ask_provenance": {"kind": "none"}},
    {"origin_signal": "pending_question:which", "owner_ask_provenance": {"kind": "question"}},
])
def test_a_leftover_of_the_fleets_own_goal_parks_and_carries_no_mark(tmp_path, parent):
    cfg = _store(tmp_path, {"id": "g-1-1", "status": "completed", **parent})
    for head in ir.LEFTOVER_HEADS:
        routed, goal = _filed(cfg, f"{head}:g-1-1")
        assert routed == "candidate" and "owner_ask_provenance" not in goal, head


@pytest.mark.parametrize("origin", ["residual:g-9-9", "residual:the soak run", "residual:", "successor:asp-1"])
def test_a_leftover_whose_parent_cannot_be_read_parks_and_carries_no_mark(tmp_path, origin):
    cfg = _store(tmp_path, {"id": "g-1-1", "status": "completed", **OWNER})
    routed, goal = _filed(cfg, origin)
    assert routed == "candidate" and "owner_ask_provenance" not in goal


@pytest.mark.parametrize("pointer_first", [True, False])
def test_a_moved_goal_answers_from_the_copy_that_is_not_superseded(tmp_path, pointer_first):
    """A re-homed goal leaves a `superseded` pointer under its id, first in the file in all 58 pairs
    of 2026-12-27. The mark its live copy was given later is not on the pointer."""
    copies = [{"id": "g-1-1", "status": "superseded", "origin_signal": "maintain:x"},
              {"id": "g-1-1", "status": "in-progress", "origin_signal": "maintain:x",
               "owner_ask_provenance": {"kind": INHERITED}}]
    cfg = _store(tmp_path, *(copies if pointer_first else copies[::-1]))
    assert ir.parent_goal("g-1-1", cfg, None)["status"] == "in-progress"
    routed, goal = _filed(cfg, "residual:g-1-1")
    assert (routed, goal["owner_ask_provenance"]["kind"]) == ("pending", INHERITED)
    # A part of the moved goal keeps the label /decompose gave it.
    copies = [{k: v for k, v in c.items() if k != "owner_ask_provenance"} for c in copies]
    cfg = _store(tmp_path, *(copies if pointer_first else copies[::-1]))
    assert _filed(cfg, "decomposition:g-1-1", parent_goal="g-1-1")[0] == "pending"


def test_a_label_nothing_backs_parks_whatever_the_goal_was_cut_from():
    goal = {"title": "t", "priority": "HIGH", "origin_signal": "user_directive",
            "owner_ask_provenance": {"kind": "none"}}
    assert ir.route_intake(goal, config=ON, user_context=False) == "candidate"
    goal["owner_ask_provenance"] = {"kind": INHERITED}   # control: the mark commits a MEDIUM one
    assert ir.route_intake({**goal, "priority": "MEDIUM"}, config=ON, user_context=False) == "pending"


def test_a_goal_the_owner_asked_for_keeps_its_own_stamp():
    goal = {"id": "g-1-9", **OWNER}
    inherit_owner_ask(goal, {"id": "g-1-1", **OWNER}, "a part or a leftover of")
    assert goal["owner_ask_provenance"] == OWNER["owner_ask_provenance"]
