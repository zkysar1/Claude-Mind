"""test_standing_goal_recall.py: a home's standing subject goal comes back at once when no other subject goal is
open, and the limits that keep it from circling on nothing (g-374-17726)."""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import body_manners  # noqa: E402
from _recurring_due import not_due_yet  # noqa: E402

_spec = importlib.util.spec_from_file_location("standing_goal_recall", SCRIPT_DIR / "standing-goal-recall.py")
sgr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sgr)

NOW = datetime(2026, 12, 23, 12, 0, 0)


def _at(minutes):
    return (NOW + timedelta(minutes=minutes)).isoformat()


def _ago(minutes):
    """A time before the real clock, for main(), which reads it."""
    return (datetime.now().replace(microsecond=0) - timedelta(minutes=minutes)).isoformat()


def _standing(last=-1, **over):
    g = {"id": "g-101-02", "title": "Keep learning", "recurring": True, "status": "pending", "priority": "HIGH",
         "interval_hours": 0.2, "participants": ["agent"], "lastAchievedAt": _at(last)}
    g.update(over)
    return g


def _asp(*goals, tags=("birth", "resident")):
    return {"id": "asp-101", "title": "t", "status": "active", "tags": list(tags), "goals": list(goals)}


# The mark was set by an earlier close, and the standing goal has closed since then.
BEFORE = {"note": 100.0, "closed": _at(-30), "earned": False, "returns": []}


@pytest.fixture
def home(monkeypatch):
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)


def _decide(asp, state=BEFORE, note=200.0, now=NOW):
    return sgr.decide([asp], state, note, now, "alpha")


def test_nothing_else_open_brings_the_standing_goal_back(home):
    goal_id, _reason, new = _decide(_asp(_standing()))
    assert goal_id == "g-101-02" and new["earned"] is True


@pytest.mark.parametrize("other", [
    {"status": "pending"},
    {"status": "in-progress"},
    {"status": "pending", "blocked_by": ["g-101-01"]},      # its blocker is done
    {"status": "pending", "blocked_by": ["g-900-01"]},      # a blocker this queue does not know
])
def test_an_open_subject_goal_keeps_the_clock(home, other):
    done = {"id": "g-101-01", "title": "first", "status": "completed", "completed_at": _at(-40)}
    goal_id, reason, _new = _decide(_asp(done, _standing(), {"id": "g-101-11", "title": "a question", **other}))
    assert goal_id is None and "g-101-11 is open" in reason


@pytest.mark.parametrize("other", [
    {"status": "pending", "participants": ["user"]},
    {"status": "pending", "defer_reason": "human_blocked: x"},
    {"status": "pending", "deferred_until": _at(60)},
    {"status": "blocked"},
    {"status": "pending", "blocked_by": ["g-101-12"]},      # its blocker is itself deferred
    {"status": "pending", "origin_signal": "detector:env-missing-x"},
    {"status": "pending", "origin_signal": "investigate:streak-break:g-101-02"},
    {"status": "pending", "work_class": "hygiene"},
    {"status": "pending", "recurring": True},
])
def test_upkeep_and_goals_nobody_can_run_do_not_hold_it_back(home, other):
    waiting = {"id": "g-101-12", "title": "w", "status": "pending", "defer_reason": "x"}
    goal_id, _reason, _new = _decide(_asp(_standing(), waiting, {"id": "g-101-11", "title": "o", **other}))
    assert goal_id == "g-101-02"


def test_a_goal_whose_aspiration_is_already_archived_still_counts_as_the_last_close(home):
    """The loop archives a finished aspiration before the last step of the close."""
    def archived(minutes):
        return [{"id": "asp-102", "status": "completed", "goals": [
            {"id": "g-102-01", "title": "q", "status": "completed", "completed_at": _at(minutes)}]}]

    before = {**BEFORE, "closed": _at(-1), "earned": True}
    # it closed last and left no note: the note of the goal before it does not pay
    goal_id, reason, new = sgr.decide([_asp(_standing())], before, 100.0, NOW, "alpha", finished=archived(0))
    assert goal_id is None and "no new knowledge note" in reason and new["closed"] == _at(0)
    # it left one: it pays, although the standing goal's own close did not
    goal_id, _r, _n = sgr.decide([_asp(_standing())], {**before, "earned": False}, 200.0, NOW, "alpha",
                                 finished=archived(0))
    assert goal_id == "g-101-02"
    # an aspiration archived in a later turn is no second close: an upkeep note does not pay
    _id, _r, live = sgr.decide([_asp(_standing()), {**archived(0)[0], "status": "active"}], before, 100.0, NOW, "alpha")
    goal_id, _r, _n = sgr.decide([_asp(_standing())], live, 300.0, NOW, "alpha", finished=archived(0))
    assert goal_id is None


# --- the limits --------------------------------------------------------------------------------------------------


def test_a_close_without_a_new_note_does_not_come_back_early(home):
    goal_id, reason, new = _decide(_asp(_standing()), note=BEFORE["note"])
    assert goal_id is None and "no new knowledge note" in reason and new["earned"] is False


def test_a_note_that_upkeep_writes_later_does_not_pay(home):
    asp = _asp(_standing())
    _id, _reason, after_subject = _decide(asp, note=100.0)
    goal_id, reason, after_upkeep = _decide(asp, after_subject, note=300.0)
    assert goal_id is None and "no new knowledge note" in reason
    # and the next subject close is measured from that later mark
    goal_id, _reason, _new = _decide(_asp(_standing(last=0)), after_upkeep, note=300.0)
    assert goal_id is None


def test_the_first_look_only_sets_the_mark(home):
    goal_id, _reason, new = _decide(_asp(_standing()), state={})
    assert goal_id is None and new["note"] == 200.0 and new["earned"] is False


def test_the_fifth_return_within_an_hour_is_refused(home):
    four = [_at(m) for m in (-50, -40, -20, -5)]
    goal_id, reason, new = _decide(_asp(_standing()), {**BEFORE, "returns": four})
    assert goal_id is None and "4 early returns" in reason
    assert new["earned"] is True, "refused, not spent"
    goal_id, _reason, new = _decide(_asp(_standing(last=10)), new, note=300.0, now=NOW + timedelta(minutes=11))
    assert goal_id == "g-101-02" and len(new["returns"]) == 3, "the oldest left the hour"


def test_a_goal_already_on_offer_is_left_alone(home):
    signal = {"set_at": datetime.now().isoformat(), "by": "x", "reason": "y"}
    for goal in (_standing(last=-13), _standing(status="in-progress"), _standing(lastAchievedAt=None)):
        assert _decide(_asp(goal))[0] is None
    assert not_due_yet(_standing(pull_signal=signal), now=datetime.now()) is None


@pytest.mark.parametrize("held", [
    {"defer_reason": "human_blocked: x"},
    {"deferred_until": _at(60)},
    {"blocked_by": ["g-101-12"]},                           # still pending
    {"participants": ["user"]},
])
def test_a_standing_goal_the_loop_cannot_take_is_not_called_back(home, held):
    waiting = {"id": "g-101-12", "title": "w", "status": "pending", "defer_reason": "x"}
    goal_id, reason, new = _decide(_asp(_standing(**held), waiting))
    assert goal_id is None and "is held" in reason and new["returns"] == [], "no return is spent"
    assert _decide(_asp(_standing(), waiting))[0] == "g-101-02", "the same queue without the hold"


@pytest.mark.parametrize("over, spent", [
    ({}, True),
    ({"set_at": _at(-1)}, False),                           # the close that stamped, tried again
    ({"status": "in-progress"}, False),                     # its round is in hand
    ({"reason": "carrier ref abc, 2 framework file(s)"}, False),   # another producer's signal
    ({"set_at": None}, False),                              # no readable time is not an old one
    ({"set_at": "an hour ago"}, False),
])
def test_only_our_own_offer_that_outlived_its_round_is_spent(over, spent):
    over = dict(over)
    status = over.pop("status", "pending")
    ours = {"set_at": _at(-6), "by": "x", "reason": sgr.REASON + "no other subject goal is open", **over}
    assert sgr.is_spent(_standing(status=status, pull_signal=ours), NOW) is spent


@pytest.mark.parametrize("hold", ["unknown blocker", "bare string", "another agent", "stored wait", "fire_when"])
def test_a_standing_goal_the_selector_refuses_is_not_called_back(home, monkeypatch, tmp_path, hold):
    """Three holds the status does not show (): a blocker id this queue does not know, a goal meant for
    another agent, and a stored wait that is not met."""
    monkeypatch.setattr("aspirations._get_active_agents", lambda: ["alpha", "bravo"])
    (tmp_path / "there").write_text("x", encoding="utf-8")

    def wait(name):
        return {"type": "file_check", "path": str(tmp_path / name), "condition": "exists"}

    held, free = {
        "unknown blocker": ({"blocked_by": ["g-900-01"]}, {"blocked_by": ["g-101-01"]}),
        "bare string": ({"blocked_by": "g-900-01"}, {"blocked_by": "g-101-01"}),
        "another agent": ({"intended_agent": "bravo"}, {"intended_agent": "alpha"}),
        "stored wait": ({"verification": {"preconditions": [wait("gone")]}},
                        {"verification": {"preconditions": [wait("there")]}}),
        "fire_when": ({"fire_when": wait("gone")}, {"fire_when": wait("there")}),
    }[hold]
    done = {"id": "g-101-01", "title": "first", "status": "decomposed"}
    goal_id, reason, new = _decide(_asp(done, _standing(**held)))
    assert goal_id is None and "is held" in reason and new["returns"] == [], "no return is spent"
    assert _decide(_asp(done, _standing(**free)))[0] == "g-101-02", "the same queue without the hold"


# --- main(), with the signal script stubbed ----------------------------------------------------------------------


def _spent():
    return {"set_at": _ago(6), "by": "x", "reason": sgr.REASON + "no other subject goal is open"}


def _main(monkeypatch, tmp_path, capsys, clear="CLEARED", stamp="SET", runs=1, **standing):
    """main() `runs` times over a home's queue: (signal calls, printed lines). A finished subject goal stands before
    the standing one, so the first goal of the queue is not it."""
    world, agent = tmp_path / "world", tmp_path / "alpha"
    world.mkdir()
    (agent / "session").mkdir(parents=True)
    first = {"id": "g-101-01", "title": "first", "status": "completed", "completed_at": _ago(40)}
    asp = _asp(first, _standing(lastAchievedAt=_ago(1), **standing))
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (agent / "session" / sgr.STATE_NAME).write_text(json.dumps({**BEFORE, "closed": _ago(30)}), encoding="utf-8")
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: agent)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(sgr, "newest_note", lambda w: BEFORE["note"] + 100)
    calls = []

    def stub(goal_id, verb, *_):
        calls.append((goal_id, verb))
        return clear if verb == "--clear" else stamp

    monkeypatch.setattr(sgr, "signal", stub)
    for _ in range(runs):
        assert sgr.main() == 0
    return calls, capsys.readouterr().out


@pytest.mark.parametrize("clear, calls, said", [
    ("CLEARED g-101-02", [("g-101-02", "--clear"), ("g-101-02", "--reason")], "is no longer offered early"),
    ("ERROR no daemon", [("g-101-02", "--clear")], "is still offered early"),
])
def test_a_spent_offer_is_gone_only_when_the_clear_lands(home, monkeypatch, tmp_path, capsys, clear, calls, said):
    """And it is gone from the queue in hand too, so the close that takes it back can already make the next one."""
    got, out = _main(monkeypatch, tmp_path, capsys, clear=clear, pull_signal=_spent())
    assert got == calls and said in out


def test_a_stamp_that_does_not_land_is_not_reported_as_an_offer(home, monkeypatch, tmp_path, capsys):
    got, out = _main(monkeypatch, tmp_path, capsys, stamp="ERROR no daemon")
    assert got == [("g-101-02", "--reason")] and "NOT offered early" in out and "offered again now" not in out


def test_a_return_uses_up_the_note_that_paid_for_it(home, monkeypatch, tmp_path, capsys):
    """A round's close can write nothing. Without a new note there is no second return."""
    got, out = _main(monkeypatch, tmp_path, capsys, runs=2)
    assert got == [("g-101-02", "--reason")] and "no new knowledge note" in out


# --- the fleet, and other Minds with a body ---------------------------------------------------------------------


def test_a_fleet_agent_never_gets_one(monkeypatch):
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    assert _decide(_asp(_standing()))[0] is None


def test_a_mind_with_a_body_and_no_birth_aspiration_never_gets_one(home):
    assert _decide(_asp(_standing(), tags=("bootstrap",)))[0] is None


def test_the_daily_brief_under_the_same_tags_never_comes_back_early(home):
    brief = _standing(id="g-100-01", title="Daily brief", interval_hours=20)
    assert _decide(_asp(brief))[0] is None
    assert _decide(_asp(brief, _standing()))[0] == "g-101-02"


def test_main_reads_and_writes_nothing_for_a_fleet_agent(monkeypatch, tmp_path, capsys):
    """With an agent named: without one main() stops anyway, and the test would pass with the body check removed."""
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / name)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(sgr, "newest_note", lambda world: pytest.fail("the tree was read"))
    monkeypatch.setattr(sgr, "signal", lambda *a: pytest.fail("a signal was written"))
    assert sgr.main() == 0
    assert capsys.readouterr().out == ""


# --- end to end, and the two call sites -------------------------------------------------------------------------


def _run(monkeypatch, tmp_path, rounds):
    """main() once per round through the real pull-signal-set.sh and a fixture daemon. A round is (the goal closed,
    a note was written); the close clears the signal, as the real one does. A close that writes nothing (closed False)
    leaves the signal, now that many minutes older. Returns the goal after each round."""
    from _daemon_fixture import DaemonFixture
    world, agent_dir = tmp_path / "world", tmp_path / "alpha"
    tree = world / "knowledge" / "tree"
    tree.mkdir(parents=True)
    (agent_dir / "session").mkdir(parents=True)
    queue = world / "aspirations.jsonl"
    goal = _standing(description="t", blocked_by=[], origin_signal="user_directive",
                     verification={"outcomes": ["x"], "checks": [], "preconditions": []})
    asp = {**_asp(goal), "id": "asp-918", "motivation": "t", "scope": "project", "priority": "HIGH",
           "created": "2026-12-23T11:00:00"}
    goal["id"] = "g-918-01"
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    for name in ("aspirations.jsonl", "aspirations-archive.jsonl"):
        (agent_dir / name).write_text("", encoding="utf-8")
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agent_dir", lambda name: agent_dir)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_AGENT_DIR", str(agent_dir))
    seen, start = [], datetime.now().replace(microsecond=0) - timedelta(minutes=5)
    queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
    with DaemonFixture(world):
        for n, (closed, noted, *aged) in enumerate(rounds):
            asp = json.loads(queue.read_text(encoding="utf-8").splitlines()[0])
            if closed:
                asp["goals"][0].update(lastAchievedAt=(start + timedelta(seconds=n)).isoformat(), pull_signal=None)
                queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
            elif aged and asp["goals"][0].get("pull_signal"):
                sig = asp["goals"][0]["pull_signal"]
                sig["set_at"] = (datetime.fromisoformat(sig["set_at"]) - timedelta(minutes=aged[0])).isoformat()
                queue.write_text(json.dumps(asp) + "\n", encoding="utf-8")
            if noted:
                note = tree / f"n{n}.md"
                note.write_text("x", encoding="utf-8")
                os.utime(note, (1000 + n, 1000 + n))
            assert sgr.main() == 0
            seen.append(json.loads(queue.read_text(encoding="utf-8").splitlines()[0])["goals"][0])
    return seen


def test_end_to_end_the_selector_and_the_claim_gate_accept_it(home, monkeypatch, tmp_path, capsys):
    first, without_note, with_note = _run(monkeypatch, tmp_path, [(True, True), (True, False), (True, True)])
    assert not first.get("pull_signal") and not without_note.get("pull_signal")
    assert with_note["pull_signal"]["set_at"]
    gs = importlib.import_module("goal-selector")

    def offered(goal):
        return [r["goal"]["id"] for r in gs.collect_candidates([_asp(goal)], source="world")]

    assert offered(with_note) == ["g-918-01"] and not_due_yet(with_note) is None
    assert offered(without_note) == [] and not_due_yet(without_note) is not None
    assert "g-918-01 offered again now" in capsys.readouterr().out


def test_end_to_end_a_busy_hour_stops_at_four(home, monkeypatch, tmp_path):
    seen = _run(monkeypatch, tmp_path, [(True, True)] * 7)
    assert [bool(g.get("pull_signal")) for g in seen] == [False, True, True, True, True, False, False]


def test_end_to_end_a_round_worked_without_a_claim_uses_up_its_return(home, monkeypatch, tmp_path, capsys):
    """24 December 2026, a home on DEV: the round was worked without a claim, its close answered "already closed" and
    wrote nothing, and the goal stayed on offer for a second round that nobody counted (g-374-17761)."""
    seen = _run(monkeypatch, tmp_path, [
        (True, True), (True, True),             # the mark, then a return
        (False, False, 0.4),                    # the same close tried again: the offer stays
        (False, True, 6),                       # the round, with a note, and a close that writes nothing
        (False, True, 6),                       # upkeep
        (True, True)])                          # the clock's round, closed: the next return
    assert [bool(g.get("pull_signal")) for g in seen] == [False, True, True, False, False, True]
    assert not_due_yet(seen[3]) is not None, "the claim gate refuses it until its clock"
    state = json.loads((tmp_path / "alpha" / "session" / sgr.STATE_NAME).read_text(encoding="utf-8"))
    assert len(state["returns"]) == 2
    assert capsys.readouterr().out.count("no longer offered early") == 1


def test_both_closes_call_it_once_and_after_the_signal_is_cleared():
    call = 'standing-goal-recall.py"'
    recurring = (SCRIPT_DIR / "recurring-close.sh").read_text(encoding="utf-8")
    assert recurring.count(call) == 1
    assert recurring.index("\nfinalize_counters\n") < recurring.index(call)
    other = (SCRIPT_DIR / "iteration-close.sh").read_text(encoding="utf-8")
    assert other.count(call) == 1
    guard = other[:other.index(call)].splitlines()[-2]
    assert guard.strip() == 'if [ "${RECURRING_TALLY_OWNER:-}" != "recurring-close" ]; then'


def test_the_state_file_is_in_the_session_manifest():
    import yaml
    text = (SCRIPT_DIR.parent / "config" / "session-manifest.yaml").read_text(encoding="utf-8")
    assert sgr.STATE_NAME in {e.get("file") for e in yaml.safe_load(text)["files"]}
