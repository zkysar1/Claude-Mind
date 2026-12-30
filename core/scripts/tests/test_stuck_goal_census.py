"""test_stuck_goal_census.py — the stuck-goal census (core/scripts/stuck-goal-census.py).

The census gives every open goal ONE cause, so each cause is tested on the record shape
that defines it, beside a control that differs in the one field the cause reads. The
alarms are what the scheduled post acts on, so each alarm has a control that must stay
quiet. The run refuses an empty read: a zero-row table would read as a clean queue.
"""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("stuck_goal_census",
                                               CORE_SCRIPTS / "stuck-goal-census.py")
SGC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SGC)

NOW = datetime(2026, 12, 16, 12, 0, 0)


def _wall_now() -> datetime:
    """The clock main() reads. A test that goes through main() builds its rows against this,
    never against NOW: a fixed date ages past STARVE_H and turns MOVING into STARVED (guard-4364)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _at(hours_ago: float, now: datetime = NOW) -> str:
    return (now - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _rel(kind, box="box-a", hours_ago=100.0, reason="", now=NOW):
    return {"box": box, "agent": "agent-a", "kind": kind, "role": "worker",
            "reason": reason, "at": _at(hours_ago, now)}


def _goal(gid="g-1", status="pending", priority="HIGH", age_h=10.0, rel=(), pre=(), now=NOW, **kw):
    g = {"id": gid, "goal_id": gid, "asp_id": "asp-1", "status": status, "priority": priority,
         "title": f"title of {gid}", "created_at": _at(age_h, now), "release_negatives": list(rel)}
    if pre:
        g["verification"] = {"preconditions": list(pre)}
    g.update(kw)
    return g


PIN = {"id": "pc-host", "type": "host_is", "host": "box-a", "box_local": True}
WAIT = {"id": "pc-w", "type": "command_succeeds", "command": "probe --after 2026-12-20"}


def _cause(goal, asp=None):
    return SGC.classify(goal, NOW, asp)[0]


def test_a_goal_under_a_paused_aspiration_is_paused_whatever_else_holds():
    g = _goal(rel=[_rel("not-due")] * 4)
    assert _cause(g, {"asp-1": "PAUSED"}) == "PAUSED"
    assert _cause(g, {"asp-1": "ACTIVE"}) == "LOOPING", "control: active aspiration"


def test_a_pin_handed_back_by_its_own_box_as_role_is_orphaned():
    assert _cause(_goal(pre=[PIN], rel=[_rel("role", box="box-a")])) == "ORPHANED"
    assert _cause(_goal(pre=[PIN], rel=[_rel("locus", box="box-a")])) == "ORPHANED"


def test_a_role_release_from_another_box_or_a_later_progress_is_not_orphaned():
    assert _cause(_goal(pre=[PIN], rel=[_rel("role", box="box-b")])) != "ORPHANED"
    later = [_rel("role", box="box-a", hours_ago=50), _rel("progress", box="box-a", hours_ago=5)]
    assert _cause(_goal(pre=[PIN], rel=later)) != "ORPHANED"


def test_three_hand_backs_with_no_progress_loop():
    assert _cause(_goal(rel=[_rel("not-due"), _rel("other"), _rel("not-due")])) == "LOOPING"


def test_two_recent_hand_backs_loop():
    assert _cause(_goal(rel=[_rel("other", hours_ago=30), _rel("other", hours_ago=2)])) == "LOOPING"


def test_progress_hand_backs_never_count_toward_a_loop():
    """The owner's rule: a release with the progress written down is neutral."""
    assert _cause(_goal(rel=[_rel("progress", hours_ago=h) for h in (90, 60, 30, 5, 1)])) == "MOVING"


def test_a_last_hand_back_naming_another_actor_waits():
    assert _cause(_goal(rel=[_rel("other", reason="needs the reducer's consume pass")])) == "WAITING"
    assert _cause(_goal(rel=[_rel("not-due")])) == "WAITING"


def test_a_wait_word_inside_another_word_is_no_wait():
    """"turn" in "returned", "gate" in "aggregate" and "review" in "preview" name no actor or clock (finding of
    2026-12-16, the census's wait pattern matches inside words)."""
    for reason in ("tests returned errors, will retry", "the aggregate was off by one", "the preview broke"):
        assert _cause(_goal(rel=[_rel("other", reason=reason)])) == "MOVING", reason
    assert _cause(_goal(rel=[_rel("other", reason="waits for the merge turn")])) == "WAITING", "control"


def test_a_pin_and_its_box_are_compared_without_case():
    """The host predicate ignores case, so the box `studio` is the box a `Studio` pin names (same finding)."""
    pin = dict(PIN, host="Studio")
    assert _cause(_goal(pre=[pin], rel=[_rel("role", box="studio")])) == "ORPHANED"
    assert _cause(_goal(pre=[pin], rel=[_rel("role", box="box-b")])) != "ORPHANED", "control: another box"


def test_status_and_defer_causes():
    assert _cause(_goal(status="candidate")) == "PARKED"
    assert _cause(_goal(status="blocked")) == "BLOCKED"
    assert _cause(_goal(defer_reason="human_blocked: a signature")) == "BLOCKED"


def test_an_old_untouched_pending_goal_starves_unless_a_stored_wait_holds_it():
    assert _cause(_goal(age_h=100)) == "STARVED"
    assert _cause(_goal(age_h=100, pre=[WAIT])) == "WAITING"
    assert _cause(_goal(age_h=100, pre=[PIN])) == "STARVED", "a pin is a place, not a wait"
    assert _cause(_goal(age_h=10)) == "MOVING"


@pytest.mark.parametrize("fields, cause", [
    ({"blocked_by": ["g-2"]}, "BLOCKED"),
    ({"blocked_by": "g-2"}, "BLOCKED"),                       # the field can be a bare string
    ({"blocked_by": ["g-done"]}, "STARVED"),                  # the goal it names is not open any more
    ({"blocked_by": ["g-2"], "source": "agent"}, "BLOCKED"),  # an agent goal behind a world goal
    ({"blocked_by": ["g-3"]}, "STARVED"),                     # g-3 is open in the agent queue only
    ({"blocked_by": ["g-3"], "source": "agent"}, "BLOCKED"),
    ({"blocked_by": []}, "STARVED"),
    ({"deferred_until": _at(-1)}, "BLOCKED"),
    ({"deferred_until": _at(1)}, "STARVED"),
])
def test_a_goal_that_waits_its_turn_is_not_starved(fields, cause):
    open_ids = {("world", "g-2"), ("agent", "g-3")}
    assert SGC.classify(_goal(age_h=100, **fields), NOW, None, open_ids)[0] == cause


def test_a_goal_behind_one_in_progress_waits_and_the_one_in_progress_is_not_counted():
    rows, busy = [_goal("g-1", age_h=100, blocked_by=["g-2"])], [_goal("g-2", status="in-progress")]
    rep = SGC.census(rows, NOW, busy=busy)
    assert (rep["goals"], rep["table"]["BLOCKED"]["HIGH"], rep["alarms"]) == (1, 1, [])
    assert [a["kind"] for a in SGC.census(rows, NOW)["alarms"]] == ["STARVED"], "control: nobody holds g-2"


def test_the_live_read_asks_for_goals_in_progress_and_leaves_them_out_of_the_table(monkeypatch, capsys):
    t = _wall_now()
    held = {"pending": [_goal("g-1", age_h=100, blocked_by=["g-2"], now=t)],
            "in-progress": [_goal("g-2", status="in-progress", now=t)]}

    def call(args, input_text=None, timeout=600):
        return 0, json.dumps(held.get(args[2], [])) if "--goal-status" in args else "", ""
    monkeypatch.setattr(SGC, "_call", call)
    assert SGC.main(["--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["read"]["in-progress"]["rows"] == 1 and rep["goals"] == 1
    assert rep["table"]["BLOCKED"]["HIGH"] == 1 and rep["alarms"] == []


def _kinds(goal, cause):
    return [k for k, _ in SGC.alarms(goal, cause, NOW)]


def test_the_not_due_flag_fires_only_without_a_machine_wait():
    bare = _goal(rel=[_rel("not-due"), _rel("not-due")])
    assert "NOT-DUE-UNCHECKED" in _kinds(bare, "LOOPING")
    nmc = _goal(rel=[_rel("not-due")] * 2,
                pre=[{"id": "pc-n", "type": "not_machine_checkable"}])
    assert "NOT-DUE-UNCHECKED" in _kinds(nmc, "LOOPING"), "not_machine_checkable settles nothing"
    assert "NOT-DUE-UNCHECKED" not in _kinds(_goal(rel=[_rel("not-due")] * 2, pre=[WAIT]), "LOOPING")
    assert "NOT-DUE-UNCHECKED" not in _kinds(_goal(rel=[_rel("not-due")]), "WAITING"), "once is allowed"


def test_high_starved_and_parked_alarms_with_their_controls():
    assert "STARVED" in _kinds(_goal(age_h=100), "STARVED")
    assert "STARVED" not in _kinds(_goal(age_h=100, priority="MEDIUM"), "STARVED")
    assert "PARKED" in _kinds(_goal(status="candidate", age_h=13), "PARKED")
    assert "PARKED" not in _kinds(_goal(status="candidate", age_h=11), "PARKED")
    assert "ORPHANED" in _kinds(_goal(pre=[PIN], rel=[_rel("role")]), "ORPHANED")


HOLD = "production is on hold,\nits owner ends it"


@pytest.mark.parametrize("marks, age_h, named", [
    ({"no_limit": HOLD, "stored_at": _at(169)}, 900, True), ({"no_limit": HOLD, "stored_at": _at(167)}, 900, False),
    ({"no_limit": HOLD}, 169, True), ({"no_limit": HOLD}, 167, False),
    ({"no_limit": HOLD, "stored_at": _at(900), "confirmed_at": _at(169)}, 900, True),
    ({"no_limit": HOLD, "stored_at": _at(900), "confirmed_at": _at(167)}, 900, False),
    ({"no_limit": HOLD, "confirmed_at": _at(167)}, 900, False),
    ({"stored_at": _at(900)}, 900, False), ({"no_limit": " ", "stored_at": _at(900)}, 900, False),
    ({"no_limit": True, "stored_at": _at(900)}, 900, False),
], ids=["stored-a-week-ago", "stored-this-week", "filed-a-week-ago", "filed-this-week", "confirmed-a-week-ago",
        "confirmed-this-week", "filed-and-confirmed", "it-has-an-end", "no-reason", "no-words"])
def test_a_wait_held_without_an_end_is_named_once_a_week(marks, age_h, named):
    """: a guard may stay shut past any time limit, so somebody has to ask whether its reason still holds."""
    goal = _goal(priority="MEDIUM", age_h=age_h, pre=[dict(WAIT, **marks)])
    said = [line for kind, line in SGC.alarms(goal, "WAITING", NOW) if kind == "HELD"]
    assert len(said) == named
    if named:
        assert said[0].startswith("g-1 MEDIUM: wait pc-w has no end and nobody confirmed it since 2026-12-09 ("), said
        assert "(production is on hold, its owner ends it): title of g-1" in said[0]


def test_summary_parser_reads_the_last_bracket_before_the_counts():
    text = ("asp-1: Ship [beta] work [ACTIVE] (3 pending, 1 done of 4 + 0 recurring)\n"
            "asp-2: Exit plan [PAUSED] (5 pending, 0 done of 5 + 0 recurring)\n"
            "noise line\n")
    assert SGC.parse_summary(text) == {"asp-1": "ACTIVE", "asp-2": "PAUSED"}


def test_recurring_goals_and_duplicate_ids_are_skipped():
    rep = SGC.census([_goal("g-1"), _goal("g-1"), _goal("g-2", recurring=True)], NOW)
    assert rep["goals"] == 1


def test_a_world_goal_and_an_agent_goal_with_one_id_are_two_goals():
    """World and agent ids repeat: an agent goal is not a duplicate of the world goal."""
    rows = [_goal("g-1", source="world"), _goal("g-1", source="agent"),
            _goal("g-1", source="agent")]
    rep = SGC.census(rows, NOW)
    assert rep["goals"] == 2, "one goal per queue; the repeat inside a queue is still skipped"
    assert sorted(r["source"] for r in rep["by_cause"]["MOVING"]) == ["agent", "world"]


def test_each_goal_reads_its_own_queues_aspiration_status():
    """An agent aspiration that shares a world aspiration's id must not decide the world goal."""
    rows = [_goal("g-w", source="world"), _goal("g-a", source="agent")]
    paused_agent = {"world": {"asp-1": "ACTIVE"}, "agent": {"asp-1": "PAUSED"}}
    rep = SGC.census(rows, NOW, paused_agent)
    assert [r["id"] for r in rep["by_cause"]["PAUSED"]] == ["g-a"]
    assert [r["id"] for r in rep["by_cause"]["MOVING"]] == ["g-w"]
    paused_world = {"world": {"asp-1": "PAUSED"}, "agent": {"asp-1": "ACTIVE"}}
    rep = SGC.census(rows, NOW, paused_world)
    assert [r["id"] for r in rep["by_cause"]["PAUSED"]] == ["g-w"], "control: the other way round"
    assert [r["id"] for r in rep["by_cause"]["MOVING"]] == ["g-a"]


def test_an_agent_goal_is_named_with_its_queue_in_alarms():
    g = _goal("g-orph", source="agent", pre=[PIN], rel=[_rel("role", box="box-a")])
    assert SGC.alarms(g, "ORPHANED", NOW)[0][1].startswith("g-orph@agent ")
    w = _goal("g-orph", source="world", pre=[PIN], rel=[_rel("role", box="box-a")])
    assert SGC.alarms(w, "ORPHANED", NOW)[0][1].startswith("g-orph "), "control: a world goal"


def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return str(p)


def test_main_refuses_an_empty_read(tmp_path, capsys):
    f = _write(tmp_path, "pending.json", [])
    assert SGC.main(["--from", f]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_main_prints_the_table_and_alarms_from_files(tmp_path, capsys):
    t = _wall_now()
    rows = [_goal("g-orph", pre=[PIN], rel=[_rel("role", box="box-a", now=t)], now=t),
            _goal("g-paused", rel=[_rel("not-due", now=t)] * 3, asp_id="asp-2", now=t),
            _goal("g-new", age_h=1, now=t)]
    f = _write(tmp_path, "pending.json", rows)
    s = _write(tmp_path, "summary.txt", "asp-1: A [ACTIVE] (1 pending)\nasp-2: B [PAUSED] (1 pending)\n")
    assert SGC.main(["--from", f, "--asp-summary", s]) == 0
    out = capsys.readouterr().out
    assert "ALARM ORPHANED g-orph" in out
    assert "g-paused" not in [ln.split()[2] for ln in out.splitlines() if ln.startswith("ALARM")]
    row = {ln.split()[0]: ln.split()[1:] for ln in out.splitlines() if ln.split()[:1] in (
        ["PAUSED"], ["ORPHANED"], ["MOVING"])}
    assert row["PAUSED"][0] == "1" and row["ORPHANED"][0] == "1" and row["MOVING"][0] == "1"
    assert SGC.main(["--from", f, "--asp-summary", s, "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["table"]["ORPHANED"]["HIGH"] == 1 and rep["read"]["pending.json"]["rows"] == 3


def test_main_reads_each_queues_summary_from_its_own_file(tmp_path, capsys):
    t = _wall_now()
    rows = [_goal("g-1", source="world", age_h=1, now=t), _goal("g-1", source="agent", age_h=1, now=t)]
    f = _write(tmp_path, "pending.json", rows)
    w = _write(tmp_path, "world.txt", "asp-1: World work [ACTIVE] (1 pending)\n")
    ag = _write(tmp_path, "agent.txt", "asp-1: Agent work [PAUSED] (1 pending)\n")
    assert SGC.main(["--from", f, "--asp-summary", w, "--asp-summary", f"agent={ag}",
                     "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["goals"] == 2
    assert [(r["id"], r["source"]) for r in rep["by_cause"]["PAUSED"]] == [("g-1", "agent")]
    assert [(r["id"], r["source"]) for r in rep["by_cause"]["MOVING"]] == [("g-1", "world")]
