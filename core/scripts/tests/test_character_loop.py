"""The game-character loop profile (): picker, wait, first context, record, selector,
stop-hook refusal, skill-gate exemption, compaction restore and the /start hand-off.

Contract: core/config/conventions/character-loop.md. Rationale:
core/config/rationale/character-loop.md. The picker and the record are unit-tested through
the module (the wrappers' writes are faked at subprocess.run, so no daemon runs); the selector
reader, the stop hook, the skill gate and the compaction restore run as real bash, through the
harnesses of test_stop_hook_gate_integration, test_context_reads_session_routing and
test_postcompact_restore_worker_banner.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
REPO = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _bash_helpers import BASH  # noqa: E402
# The worker-banner suite's real-hook tmp repo, reused for the compaction restore (a fixture).
from test_postcompact_restore_worker_banner import repo  # noqa: E402,F401

_spec = importlib.util.spec_from_file_location("character_loop", str(SCRIPT_DIR / "character-loop.py"))
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)

NOW = datetime(2026, 11, 14, 12, 0, 0)


def _goal(gid="g-001-01", **over):
    g = {"id": gid, "title": "Check on my body", "status": "pending", "priority": "MEDIUM",
         "participants": ["agent"], "created_at": "2026-11-14T08:00:00"}
    g.update(over)
    return g


def _queue(path: Path, goals, status="active", asp_id="asp-001", title=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    asp = {"id": asp_id, "status": status, "goals": goals}
    if title is not None:
        asp["title"] = title
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asp) + "\n")


@pytest.fixture
def mind(tmp_path, monkeypatch):
    """A tmp Mind: world queue, agent dir with session/, workspace root, agent name."""
    world, agent, root = tmp_path / "world", tmp_path / "agents" / "rowan", tmp_path
    (agent / "session").mkdir(parents=True)
    world.mkdir()
    monkeypatch.setattr(cl, "WORLD_DIR", world)
    monkeypatch.setattr(cl, "AGENT_DIR", agent)
    monkeypatch.setattr(cl, "PROJECT_ROOT", root)
    monkeypatch.setattr(cl, "AGENT_NAME", "rowan")
    # decide() reads the clock: pin it, so a goal created at 08:00 is due at whatever hour the suite runs.
    monkeypatch.setattr(cl, "_now", lambda: NOW)
    return {"world": world, "agent": agent, "root": root}


# --- due_at ----------------------------------------------------------------------------------

def test_recurring_goal_that_never_ran_is_due_since_it_was_created():
    assert cl.due_at(_goal(recurring=True, interval_hours=4), NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)


@pytest.mark.parametrize("fields, hours", [
    ({"interval_hours": 4}, 4),
    ({"remind_days": 2}, 48),
    ({}, 24),
    ({"interval_hours": "not a number"}, 24),
])
def test_recurring_goal_is_due_one_interval_after_its_last_run(fields, hours):
    g = _goal(recurring=True, lastAchievedAt="2026-11-14T10:00:00", **fields)
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 10, 0, 0) + timedelta(hours=hours)


def test_one_shot_goal_is_due_since_it_was_created_and_now_when_undated():
    assert cl.due_at(_goal(), NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)
    assert cl.due_at(_goal(created_at=None), NOW, set(), "world") == NOW


def test_deferred_until_holds_a_goal_back():
    assert cl.due_at(_goal(deferred_until="2026-11-14T12:30:00"), NOW, set(), "world") == datetime(2026, 11, 14, 12, 30, 0)
    # A past deferred_until changes nothing.
    assert cl.due_at(_goal(deferred_until="2026-11-14T07:00:00"), NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)


def test_a_defer_reason_holds_for_the_fleet_timeout_and_not_at_all_with_no_set_time_or_one_ahead():
    """goal-selector.py holds a defer_reason defer_reason_timeout_hours (120) after its set time and
    reads no per-goal timeout, so a goal's own defer_reason_timeout changes nothing here either."""
    for extra in ({}, {"defer_reason_timeout": 2}):
        g = _goal(defer_reason="precondition_unmet: x", defer_reason_set_at="2026-11-14T11:00:00", **extra)
        assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 11, 0, 0) + timedelta(hours=120)
    # Set this very second (writers stamp whole seconds and _now drops microseconds): hours_since reads age 0 as 0.0,
    # not as absent, so the selector holds the full 120 h, and so does the picker.
    g = _goal(defer_reason="precondition_unmet: x", defer_reason_set_at="2026-11-14T12:00:00")
    assert cl.due_at(g, NOW, set(), "world") == NOW + timedelta(hours=120)
    # No set time, or one still ahead: the selector's hours_since reads neither, so it fails open; so does the picker.
    assert cl.due_at(_goal(defer_reason="narrative, no date"), NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)
    g = _goal(defer_reason="precondition_unmet: x", defer_reason_set_at="2026-11-14T13:00:00")
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)


def test_a_past_deferred_until_never_clears_a_defer_reason():
    """'s shape: the reason was stamped again, the date went stale. The fleet holds it; so does the picker."""
    g = _goal(defer_reason="precondition_unmet: x", defer_reason_set_at="2026-11-14T11:00:00",
              deferred_until="2026-11-14T10:00:00")
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 11, 0, 0) + timedelta(hours=120)
    # A date still ahead holds by itself; the reason is read once it has passed.
    g["deferred_until"] = "2026-11-14T12:30:00"
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 12, 30, 0)


@pytest.mark.parametrize("reason", ["human_blocked: the owner's go", "member_paused: from the Planned board",
                                    "HUMAN_BLOCKED: any case"])
def test_a_never_expiring_defer_is_never_picked(reason):
    g = _goal(defer_reason=reason, defer_reason_set_at="2026-01-01T00:00:00")
    assert cl.due_at(g, NOW, set(), "world") is None
    assert cl.due_at(dict(g, deferred_until="2026-11-14T07:00:00"), NOW, set(), "world") is None


@pytest.mark.parametrize("gid", [None, "", 5, True, ["g-001-01"]], ids=repr)
def test_a_goal_whose_id_is_not_text_is_never_picked(gid):
    """character-record.sh names a goal by its id as text, so any other id would be served on every
    call and never recorded. The fleet's selector reads only a non-empty string id too."""
    assert cl.due_at(_goal(gid=gid), NOW, set(), "world") is None


def test_another_agents_claim_holds_a_goal_as_the_fleet_holds_it(mind):
    """goal-selector.py offers only pending goals, and lets another agent's claim lapse in the world
    queue only: claim_timeout_hours after claimed_at (at most twice a recurring goal's interval), with
    no hold when claimed_at is absent or ahead. So that claim holds a pending world goal until it
    lapses, and an in-progress goal, or any goal of the agent queue, for good. Our own claim holds nothing."""
    fresh = {"claimed_by": "alpha", "claimed_at": "2026-11-14T11:30:00"}
    assert cl.due_at(_goal(**fresh), NOW, set(), "world") == datetime(2026, 11, 14, 15, 30, 0)
    # Claimed this very second: held the whole 4 h.
    at_now = {"claimed_by": "alpha", "claimed_at": "2026-11-14T12:00:00"}
    assert cl.due_at(_goal(**at_now), NOW, set(), "world") == datetime(2026, 11, 14, 16, 0, 0)
    created = datetime(2026, 11, 14, 8, 0, 0)
    lapsed = {"claimed_by": "alpha", "claimed_at": "2026-11-14T07:00:00"}
    # Lapsed at 11:00, an hour ago: due since then, as a past deferred_until makes a goal due since it.
    assert cl.due_at(_goal(**lapsed), NOW, set(), "world") == datetime(2026, 11, 14, 11, 0, 0)
    assert cl.due_at(_goal(claimed_by="alpha"), NOW, set(), "world") == created  # no claimed_at
    assert cl.due_at(_goal(claimed_by="alpha", claimed_at="2026-11-14T13:00:00"), NOW, set(), "world") == created  # ahead
    for claim in (fresh, lapsed, {"claimed_by": "alpha"}):
        assert cl.due_at(_goal(status="in-progress", **claim), NOW, set(), "world") is None
        assert cl.due_at(_goal(**claim), NOW, set(), "agent") is None
    own = {"claimed_by": "rowan", "claimed_at": "2026-11-14T11:30:00"}
    for status in ("pending", "in-progress"):
        for source in ("world", "agent"):
            assert cl.due_at(_goal(status=status, **own), NOW, set(), source) == created
    g = _goal(recurring=True, interval_hours=1, lastAchievedAt="2026-11-14T11:00:00", **fresh)
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 14, 13, 30, 0)


def test_blocked_by_holds_a_goal_while_the_goal_it_names_is_live(mind):
    pairs = [("world", _goal("g-001-01", blocked_by=["g-001-02"])),
             ("world", _goal("g-001-02")),
             ("world", _goal("g-001-03", blocked_by="g-001-02")),
             ("world", _goal("g-001-04", blocked_by="g-001-05")),
             ("world", _goal("g-001-05", status="completed")),
             ("world", _goal("g-001-06", blocked_by=["g-404-99", 7, {"id": "g-001-02"}]))]
    live = cl._live_ids(pairs)
    assert live == {"g-001-01", "g-001-02", "g-001-03", "g-001-04", "g-001-06"}
    assert cl.due_at(pairs[0][1], NOW, live, "world") is None  # its prerequisite is still pending
    assert cl.due_at(pairs[2][1], NOW, live, "world") is None  # the same, named as a bare string
    assert cl.due_at(pairs[3][1], NOW, live, "world") is not None  # its prerequisite is done
    assert cl.due_at(pairs[5][1], NOW, live, "world") is not None  # names no live goal: gone, or not an id
    first, _, held = cl.pick(pairs, NOW)
    assert first[1]["id"] == "g-001-02"
    assert held == {"g-001-01": ["g-001-02"], "g-001-03": ["g-001-02"]}


def test_held_names_at_most_ten_goals_each_prerequisite_once():
    """A long chain must not make every wait line long: the first GOALS_MAX_LINES held goals, in queue order,
    each with its live prerequisites once and sorted, whatever order its blocked_by names them in."""
    pairs = [("world", _goal("g-002-01", deferred_until="2026-11-14T12:20:00")),
             ("world", _goal("g-002-02", deferred_until="2026-11-14T12:40:00"))] + [
        ("world", _goal(f"g-001-{n:02d}", blocked_by=["g-002-02", "g-002-01", "g-002-01", "g-404-99"]))
        for n in range(1, 13)]
    first, next_due, held = cl.pick(pairs, NOW)
    assert first is None and next_due == datetime(2026, 11, 14, 12, 20, 0)
    assert list(held) == [f"g-001-{n:02d}" for n in range(1, cl.GOALS_MAX_LINES + 1)]
    assert all(deps == ["g-002-01", "g-002-02"] for deps in held.values())


def test_held_leaves_out_a_goal_another_agents_claim_holds_for_good():
    """held names the goals only their blocked_by holds back. A goal of the agent queue under another agent's
    claim is held by that claim for good, whatever it waits on, so it stays out of held: read for its own queue,
    not as a world goal, whose claim would have lapsed."""
    claim = {"claimed_by": "alpha", "claimed_at": "2026-11-14T07:00:00"}
    pairs = [("world", _goal("g-002-01", deferred_until="2026-11-14T12:20:00")),
             ("agent", _goal("g-001-01", blocked_by=["g-002-01"], **claim)),
             ("world", _goal("g-001-02", blocked_by=["g-002-01"]))]
    first, next_due, held = cl.pick(pairs, NOW)
    assert first is None and next_due == datetime(2026, 11, 14, 12, 20, 0)
    assert held == {"g-001-02": ["g-002-01"]}


def test_a_goal_that_can_never_come_due_is_named_in_the_wait_line(mind, capsys):
    """A cycle, a goal waiting on itself, or a prerequisite only someone else can run holds its goal
    for ever, as on the fleet. The wait line names each one, so it never reads as a quiet queue."""
    _queue(mind["world"] / "aspirations.jsonl", [
        _goal("g-001-01", blocked_by=["g-001-01"]),
        _goal("g-001-02", blocked_by=["g-001-03"]), _goal("g-001-03", blocked_by="g-001-02"),
        _goal("g-001-04", blocked_by=["g-001-05"]), _goal("g-001-05", participants=["user"])])
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "wait" and doc["until"] is None
    assert doc["held"] == {"g-001-01": ["g-001-01"], "g-001-02": ["g-001-03"], "g-001-03": ["g-001-02"],
                           "g-001-04": ["g-001-05"]}


@pytest.mark.parametrize("over", [
    {"status": "completed"}, {"status": "blocked"}, {"status": "skipped"}, {"status": "decomposed"},
    {"status": "candidate"}, {"participants": ["user"]},
])
def test_goals_the_profile_never_picks(over):
    assert cl.due_at(_goal(**over), NOW, set(), "world") is None


def test_in_progress_goals_and_goals_naming_no_participants_are_picked():
    assert cl.due_at(_goal(status="in-progress"), NOW, set(), "world") is not None
    assert cl.due_at(_goal(participants=None), NOW, set(), "world") is not None
    assert cl.due_at(_goal(participants=["agent", "user"]), NOW, set(), "world") is not None


def _local(text):
    """The naive time _now()'s clock reads at the instant `text` names (written with an offset)."""
    return datetime.fromtimestamp(datetime.fromisoformat(text).timestamp())


def test_a_timestamp_with_an_offset_is_read_on_the_process_clock_beside_naive_ones():
    # Comparing an aware datetime with a naive one raises TypeError; _when converts it first. The date is
    # a day ahead, so it is the later of the two in every zone the suite may run in.
    g = _goal(created_at="2026-11-14T09:00:00+01:00", deferred_until="2026-11-15T12:30:00")
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 15, 12, 30, 0)
    assert cl.due_at(_goal(created_at="2026-11-14T09:00:00+01:00"), NOW, set(), "world") == _local("2026-11-14T09:00:00+01:00")
    g = _goal(recurring=True, interval_hours=4, lastAchievedAt="2026-11-14T13:00:00+02:00")
    assert cl.due_at(g, NOW, set(), "world") == _local("2026-11-14T13:00:00+02:00") + timedelta(hours=4)


def test_a_timestamp_with_an_offset_is_converted_to_the_process_zone_not_to_utc():
    """_now() reads the process's zone, so an offset stamp must land in that zone. Run in a process
    five hours off UTC: the stamp reads as the same instant on its clock (UTC would be 5 h off)."""
    probe = ("import importlib.util, sys\n"
             "from datetime import datetime\n"
             "spec = importlib.util.spec_from_file_location('cl', sys.argv[1])\n"
             "cl = importlib.util.module_from_spec(spec)\n"
             "spec.loader.exec_module(cl)\n"
             "text = '2026-11-14T12:00:00+00:00'\n"
             "local = datetime.fromtimestamp(datetime.fromisoformat(text).timestamp())\n"
             "print(cl._when(text) == local, local.hour)\n")
    proc = subprocess.run([sys.executable, "-c", probe, str(SCRIPT_DIR / "character-loop.py")],
                          capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, TZ="EST5", STORAGE_BACKEND="local"))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == ["True", "7"]  # 7: 12:00 UTC is 07:00 in EST5, so the zone took


def test_a_time_out_of_range_reads_as_absent_and_one_bad_record_never_stops_the_queue(mind, capsys):
    """The fleet reads an unreadable time as absent (_parse_iso, hours_since), never as a failure."""
    assert cl.due_at(_goal(created_at="9999-12-31T23:59:59-05:00"), NOW, set(), "world") == NOW
    g = _goal(recurring=True, interval_hours=10 ** 400, lastAchievedAt="2026-11-14T10:00:00")
    assert cl.due_at(g, NOW, set(), "world") == datetime(2026, 11, 15, 10, 0, 0)  # the 24 h default
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", created_at="9999-12-31T23:59:59-05:00"),
                                                 _goal("g-001-02", priority="HIGH")])
    assert _decide(capsys)[1]["goal"]["id"] == "g-001-02"


@pytest.fixture(scope="module")
def goal_selector():
    spec = importlib.util.spec_from_file_location("goal_selector_parity", str(SCRIPT_DIR / "goal-selector.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("participants", [
    None, [], ["agent"], ["user"], ["agent", "user"], ["rowan"], ["rowan", "user"], ["alpha"],
    ["alpha", "user"], ["alpha", "rowan"], ["user", "user"], [None], "agent", "user", "rowan",
    "alpha", "", 7, {"agent": True},
], ids=repr)
def test_eligibility_is_the_fleet_rule(mind, goal_selector, participants):
    """The picker copies goal-selector.py's rule; this pins the copy to the original."""
    fleet = goal_selector._is_agent_eligible(goal_selector._ensure_list(participants, ["agent"]), "rowan")
    assert cl._eligible(participants) == fleet


def test_the_copied_fleet_constants_match_their_originals(goal_selector):
    assert cl.NEVER_EXPIRING_DEFER_PREFIXES == goal_selector._NEVER_EXPIRING_DEFER_PREFIXES
    # aspirations.py is read, not imported (it is the store's writer): its set literal, by name.
    tree = ast.parse((SCRIPT_DIR / "aspirations.py").read_text(encoding="utf-8"))
    terminal = [ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "TERMINAL_GOAL_STATUSES" for t in node.targets)]
    assert terminal == [set(cl.TERMINAL_STATUSES)]
    # goal-selector.py reads both timeouts from this file at every select.
    import yaml
    multi_agent = yaml.safe_load((REPO / "core" / "config" / "aspirations.yaml").read_text(encoding="utf-8"))["multi_agent"]
    assert cl.CLAIM_TIMEOUT_H == multi_agent["claim_timeout_hours"]
    assert cl.DEFAULT_DEFER_TIMEOUT_H == multi_agent["defer_reason_timeout_hours"]


# --- pick ------------------------------------------------------------------------------------

def test_pick_orders_by_priority_then_oldest_due_then_id():
    pairs = [
        ("world", _goal("g-001-05", priority="LOW", created_at="2026-11-14T01:00:00")),
        ("world", _goal("g-001-04", priority="HIGH", created_at="2026-11-14T09:00:00")),
        ("agent", _goal("g-001-03", priority="HIGH", created_at="2026-11-14T09:00:00")),
        ("world", _goal("g-001-02", priority="HIGH", created_at="2026-11-14T10:00:00")),
    ]
    first = cl.pick(pairs, NOW)[0]
    assert first[0] == "agent" and first[1]["id"] == "g-001-03"


def test_pick_returns_the_earliest_future_due_when_nothing_is_ready():
    pairs = [
        ("world", _goal("g-001-01", recurring=True, interval_hours=4, lastAchievedAt="2026-11-14T11:00:00")),
        ("world", _goal("g-001-02", deferred_until="2026-11-14T12:20:00")),
        ("world", _goal("g-001-03", status="completed")),
    ]
    first, next_due, held = cl.pick(pairs, NOW)
    assert first is None and held == {}
    assert next_due == datetime(2026, 11, 14, 12, 20, 0)
    assert cl.pick([], NOW) == (None, None, {})


def test_wait_seconds_is_capped_under_the_foreground_call_limit_and_never_zero():
    assert cl.wait_seconds(None, NOW) == cl.MAX_WAIT_S == 500
    assert cl.wait_seconds(NOW + timedelta(hours=3), NOW) == 500
    assert cl.wait_seconds(NOW + timedelta(seconds=42.2), NOW) == 43
    assert cl.wait_seconds(NOW - timedelta(seconds=5), NOW) == 1


# --- the queues ------------------------------------------------------------------------------

def test_load_goals_reads_world_then_agent_and_skips_inactive_aspirations(mind):
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01")])
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-002-01")], status="paused", asp_id="asp-002")
    _queue(mind["agent"] / "aspirations.jsonl", [_goal("g-003-01")], asp_id="asp-003")
    assert [(s, g["id"]) for s, g in cl.load_goals()] == [("world", "g-001-01"), ("agent", "g-003-01")]


def test_missing_queue_files_are_empty_queues(mind):
    assert cl.load_goals() == []


def test_the_framework_seed_aspirations_are_skipped_by_id_and_title(mind):
    """init-world.sh and init-agent.sh copy these seeds into every Mind. Their goals are pending
    and eligible (the control below), so only the skip keeps a character off them."""
    config = mind["root"] / "core" / "config"
    config.mkdir(parents=True)
    for name in cl.FRAMEWORK_SEED_FILES:
        shutil.copy2(REPO / "core" / "config" / name, config / name)
    for name, queue in (("world-aspirations-initial.jsonl", mind["world"]),
                        ("agent-aspirations-initial.jsonl", mind["agent"]),
                        ("agent-aspirations-onboard.jsonl", mind["agent"])):
        with (queue / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
            fh.write((config / name).read_text(encoding="utf-8").strip() + "\n")
    seeded = [g for base in (mind["world"], mind["agent"])
              for asp in cl._read_queue(base / "aspirations.jsonl") for g in asp.get("goals") or []]
    assert len(seeded) >= 10 and all(cl.due_at(g, NOW, set(), "world") is not None for g in seeded)
    assert cl.load_goals() == []
    # A vessel writer takes the next free id: same id as a seed, its own title, so it is picked.
    _queue(mind["agent"] / "aspirations.jsonl", [_goal("g-001-99")], asp_id="asp-001",
           title="Live in my world through my body")
    assert [(s, g["id"]) for s, g in cl.load_goals()] == [("agent", "g-001-99")]


def test_a_line_that_is_not_json_is_an_error_never_nothing_due(mind):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    with (mind["world"] / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    with pytest.raises(ValueError, match="aspirations.jsonl:2 is not JSON"):
        cl.load_goals()


def test_records_of_the_wrong_shape_are_skipped_never_a_traceback(mind, capsys):
    with (mind["world"] / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
        for asp in ({"id": "asp-001", "status": "active", "goals": 5},
                    {"id": ["asp-002"], "title": ["a list"], "status": "active", "goals": [_goal("g-002-01")]},
                    ["not", "an", "aspiration"]):
            fh.write(json.dumps(asp) + "\n")
    assert [g["id"] for _, g in cl.load_goals()] == ["g-002-01"]
    assert _decide(capsys)[1]["goal"]["id"] == "g-002-01"


def test_a_raw_line_separator_inside_a_value_stays_in_its_record(mind):
    title = "first line second line\u0085third"
    (mind["world"] / "aspirations.jsonl").write_text(
        json.dumps({"id": "asp-001", "status": "active", "goals": [_goal(title=title)]}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    assert [g["title"] for _, g in cl.load_goals()] == [title]


@pytest.mark.parametrize("which, source", [("WORLD_DIR", "world"), ("AGENT_DIR", "agent")])
def test_a_queue_directory_unresolved_or_missing_is_an_error_never_an_empty_queue(mind, monkeypatch, which, source):
    """Read as an empty queue, either would idle the Mind without a word."""
    monkeypatch.setattr(cl, which, None)
    with pytest.raises(ValueError, match=f"the {source} queue's directory is not resolved"):
        cl.load_goals()
    monkeypatch.setattr(cl, which, mind["root"] / "no-such-dir")
    with pytest.raises(ValueError, match=f"the {source} queue's directory .*no-such-dir does not exist"):
        cl.load_goals()


# --- decide ----------------------------------------------------------------------------------

def _decide(capsys, peek=True):
    rc = cl.decide(peek)
    return rc, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_a_raised_stop_comes_before_any_goal(mind, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    for name in ("stop-requested", "stop-loop"):
        (mind["agent"] / "session" / name).write_text("1", encoding="utf-8")
        assert _decide(capsys) == (0, {"next": "stop"})
        (mind["agent"] / "session" / name).unlink()


def test_peek_names_the_due_goal_with_its_source_and_skill(mind, capsys):
    _queue(mind["agent"] / "aspirations.jsonl", [_goal(skill="read-your-body-log", recurring=True)])
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "goal"
    assert doc["goal"] == {"id": "g-001-01", "title": "Check on my body", "skill": "read-your-body-log",
                           "priority": "MEDIUM", "recurring": True, "source": "agent"}


def test_peek_with_nothing_due_reports_the_wait_without_waiting(mind, capsys, monkeypatch):
    monkeypatch.setattr(cl, "wait", lambda s: pytest.fail("peek must not wait"))
    soon = (NOW + timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%S")
    _queue(mind["world"] / "aspirations.jsonl", [_goal(deferred_until=soon)])
    rc, doc = _decide(capsys)
    assert (rc, doc) == (0, {"next": "wait", "seconds": 120, "until": soon, "held": {}})


def test_the_wait_runs_with_no_debounce_and_a_wake_reports_woke(mind, capsys, monkeypatch):
    calls = []

    def fake_run(argv, env=None, **kw):
        calls.append((argv, env, kw))
        return subprocess.CompletedProcess(argv, 2)

    monkeypatch.setattr(cl.subprocess, "run", fake_run)
    assert _decide(capsys, peek=False) == (0, {"next": "woke"})
    argv, env, kw = calls[0]
    assert argv[1].endswith("core/scripts/interruptible-sleep.sh") and argv[2] == "500"
    assert env["WAKE_DEBOUNCE_SECONDS"] == "0"
    # The wall clock bounds the wait at the same length, and no output pipe is held.
    assert kw["timeout"] == 500 and kw["stdout"] is subprocess.DEVNULL


def test_a_wait_cut_by_the_wall_clock_ends_like_a_quiet_wait(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(cl.subprocess, "run", fake_run)
    assert cl.wait(37) == 0 and seen["timeout"] == 37


def test_a_stop_raised_during_the_wait_is_reported_as_stop(mind, capsys, monkeypatch):
    def fake_wait(seconds):
        (mind["agent"] / "session" / "stop-requested").write_text("1", encoding="utf-8")
        return 0

    monkeypatch.setattr(cl, "wait", fake_wait)
    assert _decide(capsys, peek=False) == (0, {"next": "stop"})


def test_after_a_quiet_wait_it_decides_again_in_the_same_call(mind, capsys, monkeypatch):
    clock = iter([NOW, NOW, NOW + timedelta(minutes=10)])
    monkeypatch.setattr(cl, "_now", lambda: next(clock))
    monkeypatch.setattr(cl, "wait", lambda s: 0)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(deferred_until="2026-11-14T12:05:00")])
    rc, doc = _decide(capsys, peek=False)
    assert rc == 0 and doc["next"] == "goal" and doc["goal"]["id"] == "g-001-01"


def test_a_quiet_wait_with_still_nothing_due_says_wait(mind, capsys, monkeypatch):
    monkeypatch.setattr(cl, "wait", lambda s: 0)
    assert _decide(capsys, peek=False) == (0, {"next": "wait", "until": None, "held": {}})


def test_the_wait_line_after_the_wait_names_what_is_held_then(mind, capsys, monkeypatch):
    """character-next.sh runs without --peek, so its wait line comes from the pick AFTER the wait: a goal
    filed during the wait shows in it, and only a prerequisite that is still live is named."""
    path = mind["world"] / "aspirations.jsonl"
    later = {"deferred_until": "2026-11-14T12:20:00"}
    before = [_goal("g-001-01", blocked_by=["g-001-02", "g-404-99", "g-001-02"]), _goal("g-001-02", **later)]
    _queue(path, before)

    def fake_wait(seconds):
        path.write_text("", encoding="utf-8")
        _queue(path, before + [_goal("g-001-03", blocked_by="g-001-02")])
        return 0

    monkeypatch.setattr(cl, "wait", fake_wait)
    assert _decide(capsys, peek=False) == (0, {"next": "wait", "until": "2026-11-14T12:20:00",
                                               "held": {"g-001-01": ["g-001-02"], "g-001-03": ["g-001-02"]}})


def test_a_title_utf8_cannot_carry_is_printed_as_its_escape_never_an_error(mind, capsys):
    """A stored "\\ud83d" decodes to a lone surrogate, which UTF-8 cannot carry: print raises on it, so the
    goal would be an error on every call and starve the queue. It prints as its escape, which reads back as
    the same value. capsys writes strict UTF-8, as the framework's processes do."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="Wave \ud83d hello", priority="HIGH"),
                                                 _goal("g-001-02")])
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "goal" and doc["goal"]["title"] == "Wave \ud83d hello"
    assert cl.first_context() == 0
    assert "- g-001-01 [HIGH] Wave \\ud83d hello " in capsys.readouterr().out


@pytest.fixture
def slept(monkeypatch):
    """The error pause, faked: the seconds each time.sleep was asked for."""
    seconds = []
    monkeypatch.setattr(cl, "time", SimpleNamespace(sleep=seconds.append))
    return seconds


def test_an_unreadable_queue_pauses_then_reports_error(mind, capsys, monkeypatch, slept):
    monkeypatch.setattr(cl, "wait", lambda s: pytest.fail("an error is not a wait"))
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and "is not JSON" in doc["error"]
    assert slept == [cl.ERROR_WAIT_S]


def test_peek_reports_an_error_without_the_pause(mind, capsys, slept):
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc, doc = _decide(capsys, peek=True)
    assert rc == 1 and doc["next"] == "error" and slept == []


def test_any_failure_in_the_pick_is_an_error_decision_after_the_pause(mind, capsys, monkeypatch, slept):
    def broken(pairs, now):
        raise TypeError("unhashable type: 'list'")

    monkeypatch.setattr(cl, "pick", broken)
    assert _decide(capsys, peek=False) == (1, {"next": "error", "error": "TypeError: unhashable type: 'list'"})
    assert slept == [cl.ERROR_WAIT_S]


def test_a_failure_after_the_wait_is_an_error_decision_after_the_pause(mind, capsys, monkeypatch, slept):
    reads = iter([[], ValueError("the world queue's directory is not resolved")])

    def load():
        got = next(reads)
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(cl, "load_goals", load)
    monkeypatch.setattr(cl, "wait", lambda s: 0)
    assert _decide(capsys, peek=False) == (
        1, {"next": "error", "error": "ValueError: the world queue's directory is not resolved"})
    assert slept == [cl.ERROR_WAIT_S]


@pytest.mark.parametrize("where", ["stop_raised", "wait"])
def test_a_failure_reading_a_signal_or_starting_the_sleep_is_an_error_decision(mind, capsys, monkeypatch, slept,
                                                                                 where):
    """Not only the queue reads: whatever fails in the call ends in the one error line, after the pause."""
    def broken(*args):
        raise FileNotFoundError(2, "No such file or directory", "bash")

    monkeypatch.setattr(cl, where, broken)
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and doc["error"].startswith("FileNotFoundError: ")
    assert slept == [cl.ERROR_WAIT_S]


def test_a_failed_sleep_script_pauses_then_reports_error(mind, capsys, monkeypatch, slept):
    monkeypatch.setattr(cl, "wait", lambda s: 127)
    assert _decide(capsys, peek=False) == (1, {"next": "error", "error": "interruptible-sleep.sh exited 127"})
    assert slept == [cl.ERROR_WAIT_S]


def test_no_bound_agent_is_an_error_never_an_empty_queue(mind, capsys, monkeypatch, slept):
    monkeypatch.setattr(cl, "AGENT_DIR", None)
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and "no agent is bound" in doc["error"]
    assert slept == [cl.ERROR_WAIT_S]
    assert cl.main(["first"]) == 1 and cl.main(["record", "g-001-01", "done"]) == 1
    assert capsys.readouterr().err.count("no agent is bound") == 2


# --- the first context -----------------------------------------------------------------------

def _write_profile(mind, text):
    (mind["agent"] / "profile.yaml").write_text(text, encoding="utf-8")


def test_first_context_carries_the_five_parts_and_stays_small(mind, capsys):
    (mind["agent"] / "self.md").write_text("---\nrevision_id: x\n---\n\n# Self\n\n" + "I tend the river. " * 400,
                                           encoding="utf-8")
    goals = [_goal(f"g-001-{n:02d}", title=f"Seeded goal number {n} " + "x" * 150, recurring=True,
                   interval_hours=4, skill="act-through-your-body") for n in range(1, 16)]
    _queue(mind["world"] / "aspirations.jsonl", goals)
    rules = mind["root"] / ".harness" / "rules"
    rules.mkdir(parents=True)
    (rules / "body.md").write_text(
        "---\nname: body\ndescription: An act on your world is an aspire. Use Bash: tool units, then tool aspire.\n"
        "---\n\n# Body\n\nLong body text.\n", encoding="utf-8")
    _write_profile(mind, "focus: null\nloop_profile: game-character\nbody_skill: .harness/rules/body.md\n")
    assert cl.first_context() == 0
    out = capsys.readouterr().out
    assert out.startswith("FIRST CONTEXT (game-character loop, iteration 1).")
    assert "I tend the river." in out and " ..." in out
    assert "- g-001-01 [MEDIUM] Seeded goal number 1 " in out
    assert "(every 4 h, skill act-through-your-body, source world)" in out
    assert "(+5 more)" in out
    assert ("YOUR BODY: An act on your world is an aspire. Use Bash: tool units, then tool aspire. "
            "(from .harness/rules/body.md)") in out
    assert "URGENT (answer before any goal): someone speaks to you, " in out and "(the defaults;" in out
    assert "THE MENU:" in out and "character-record.sh --source <its source> <goal-id> done" in out
    assert "with a 600000 ms Bash timeout:  bash core/scripts/character-next.sh" in out
    assert len(out.encode("utf-8")) < 4096


def test_first_context_reads_urgent_kinds_and_names_what_is_missing(mind, capsys):
    _write_profile(mind, "urgent_kinds:\n  - farewell\n  - someone speaks to you\nbody_skill: nowhere.md\n")
    cl.first_context()
    out = capsys.readouterr().out
    assert "URGENT (answer before any goal): farewell, someone speaks to you (from your profile)" in out
    assert "YOUR BODY: (the body skill nowhere.md is missing)" in out
    assert "WHO YOU ARE:\n(no self.md)" in out and "YOUR GOALS (due first at the top):\n(none)" in out


def test_first_context_without_a_profile_says_so(mind, capsys):
    cl.first_context()
    out = capsys.readouterr().out
    assert "YOUR BODY: (your profile names no body skill: body_skill is not set)" in out
    assert "(profile: no profile.yaml)" in out


def test_first_context_leaves_out_a_goal_its_blocked_by_holds(mind, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", blocked_by=["g-001-02"]),
                                                 _goal("g-001-02", title="Go first")])
    cl.first_context()
    out = capsys.readouterr().out
    assert "- g-001-02 [MEDIUM] Go first " in out and "g-001-01" not in out


def test_a_goal_another_agent_holds_for_good_is_never_picked_or_shown(mind, capsys):
    """An agent-queue goal under another agent's claim, lapsed or not, stays that agent's: in the pick and
    in the first context alike, so both must pass the goal's queue to due_at."""
    _queue(mind["agent"] / "aspirations.jsonl", [
        _goal("g-001-01", priority="HIGH", claimed_by="alpha", claimed_at="2026-11-14T07:00:00"),
        _goal("g-001-02", title="Mine to do")])
    assert _decide(capsys)[1]["goal"]["id"] == "g-001-02"
    cl.first_context()
    out = capsys.readouterr().out
    assert "- g-001-02 [MEDIUM] Mine to do " in out and "g-001-01" not in out


def test_first_context_says_when_the_goals_cannot_be_read(mind, capsys, monkeypatch):
    def broken():
        raise ValueError("aspirations.jsonl:3 is not JSON (Expecting value)")

    monkeypatch.setattr(cl, "load_goals", broken)
    assert cl.first_context() == 0
    out = capsys.readouterr().out
    assert ("YOUR GOALS (due first at the top):\n(your goals could not be read: ValueError: "
            "aspirations.jsonl:3 is not JSON") in out
    assert "NOW: choose what your character does first." in out


# --- the record ------------------------------------------------------------------------------

@pytest.fixture
def writes(monkeypatch):
    """Fake subprocess.run: records each argv (and stdin), answers rc from `rcs` by script name."""
    seen, rcs = [], {}

    def fake_run(argv, input=None, **kw):
        seen.append((argv, input))
        script = Path(argv[1]).name
        return subprocess.CompletedProcess(argv, rcs.get(script, 0), stdout="", stderr="boom")

    monkeypatch.setattr(cl.subprocess, "run", fake_run)
    return seen, rcs


def test_done_closes_through_complete_by_then_writes_one_diary_line(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["agent"] / "aspirations.jsonl", [_goal(recurring=True)])
    assert cl.record("g-001-01", "done", "aspired to the river") == 0
    (argv, _), (diary_argv, diary_in) = seen
    assert Path(argv[1]).name == "aspirations-complete-by.sh"
    assert argv[2:] == ["g-001-01", "rowan", "--source", "agent", "--key-finding", "aspired to the river"]
    assert Path(diary_argv[1]).name == "execution-diary.sh" and diary_argv[2:] == ["append"]
    assert json.loads(diary_in) == {"entry_type": "decision", "goal_id": "g-001-01",
                                    "content": "character-record: done (complete-by): aspired to the river"}
    assert json.loads(capsys.readouterr().out) == {"recorded": "done", "goal_id": "g-001-01", "source": "agent",
                                                   "wrote": "complete-by", "diary": True}


def test_failed_defers_the_goal_thirty_minutes(mind, writes, monkeypatch):
    seen, _ = writes
    monkeypatch.setattr(cl, "_now", lambda: NOW)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "failed", "") == 0
    argv = seen[0][0]
    assert Path(argv[1]).name == "aspirations-update-goal.sh"
    assert argv[2:] == ["--source", "world", "g-001-01", "deferred_until", "2026-11-14T12:30:00"]
    assert json.loads(seen[1][1])["content"] == "character-record: failed (deferred_until 2026-11-14T12:30:00)"


def test_a_goal_not_in_either_queue_is_refused(mind, writes, capsys):
    seen, _ = writes
    assert cl.record("g-404-01", "done", "") == 1
    assert seen == [] and "g-404-01 is not a goal of an active aspiration" in capsys.readouterr().err


def test_queues_that_cannot_be_read_are_reported_before_any_write(mind, writes, capsys, monkeypatch):
    seen, _ = writes

    def broken():
        raise ValueError("the agent queue's directory is not resolved")

    monkeypatch.setattr(cl, "load_goals", broken)
    assert cl.record("g-001-01", "done", "x") == 1
    assert seen == [] and "the queues could not be read: ValueError: the agent queue" in capsys.readouterr().err


def test_an_id_in_both_queues_is_refused_until_its_source_is_named(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    _queue(mind["agent"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 1
    assert seen == [] and "in both the world and the agent queue" in capsys.readouterr().err
    assert cl.main(["record", "--source", "agent", "g-001-01", "done", "first aspire"]) == 0
    assert seen[0][0][2:7] == ["g-001-01", "rowan", "--source", "agent", "--key-finding"]
    with pytest.raises(SystemExit):
        cl.main(["record", "--source", "both", "g-001-01", "done"])


def test_a_named_source_that_does_not_hold_the_goal_is_refused(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x", "agent") == 1
    assert seen == [] and "is not a goal of an active aspiration in the agent queue" in capsys.readouterr().err


def test_a_failed_goal_write_is_reported_and_writes_no_diary_line(mind, writes, capsys):
    seen, rcs = writes
    rcs["aspirations-complete-by.sh"] = 1
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 1
    assert len(seen) == 1 and "the done write for g-001-01 failed (rc=1): boom" in capsys.readouterr().err


def test_a_note_bash_cannot_carry_is_refused_before_any_write(mind, writes, capsys, monkeypatch):
    """On win32 only, bash_cmd refuses an argument Windows would corrupt; the record says so, rc 1."""
    seen, _ = writes

    def refuse(*args):
        raise ValueError("argument would be corrupted")

    monkeypatch.setattr(cl, "bash_cmd", refuse)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "it's") == 1
    assert seen == [] and "the done write for g-001-01 was not sent: argument would be corrupted" in capsys.readouterr().err


def test_a_failed_diary_line_is_reported_with_rc_1(mind, writes, capsys):
    _, rcs = writes
    rcs["execution-diary.sh"] = 1
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["diary"] is False and "the diary line did not" in captured.err


# --- the selector reader (real bash) -----------------------------------------------------------

@pytest.mark.parametrize("profile, want", [
    (None, "fleet"),
    ("focus: null\n", "fleet"),
    ("loop_profile: game-character\n", "game-character"),
    ('loop_profile: "game-character"  # written at birth\n', "game-character"),
    ("loop_profile: 'game-character'\r\n", "game-character"),
    ("loop_profile: fleet\n", "fleet"),
    ("loop_profile: game-characters\n", "fleet"),
    ("persona:\n  loop_profile: game-character\n", "fleet"),
    ("loop_profile: game-character", "game-character"),
    ("focus: null\nloop_profile: game-character", "game-character"),
])
def test_loop_profile_get_reads_one_top_level_line(tmp_path, profile, want):
    if profile is not None:
        (tmp_path / "profile.yaml").write_bytes(profile.encode("utf-8"))
    proc = subprocess.run([BASH, (SCRIPT_DIR / "loop-profile-get.sh").as_posix(), tmp_path.as_posix()],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout == want + "\n", proc.stderr


# --- the stop hook (real bash, the reducer fixture) -----------------------------------------------

def _payload(proc) -> dict:
    for line in (proc.stdout or "").splitlines():
        if line.strip().startswith("{") and '"decision"' in line:
            return json.loads(line)
    raise AssertionError(f"no decision payload: {proc.stdout!r} {proc.stderr[-400:]!r}")


def test_the_stop_hook_names_character_loop_for_a_game_character_and_aspirations_otherwise(tmp_path):
    from test_stop_hook_gate_integration import _agent_dir, _drive, _run_hook_as_runner

    proc, root = _drive(tmp_path)
    fleet = _payload(proc)
    assert fleet["reason"].startswith("Turn ended without a Skill(aspirations) re-entry")
    (_agent_dir(root) / "profile.yaml").write_text("loop_profile: game-character\n", encoding="utf-8")
    doc = _payload(_run_hook_as_runner(root))
    assert doc["decision"] == "block"
    assert doc["reason"].startswith(
        "Turn ended without a character-loop step. Your FIRST action MUST be: Skill('character-loop'), "
        "then resume its loop with: bash core/scripts/character-next.sh (Bash timeout 600000 ms). "
        "This Mind does not run the aspirations loop.")
    # The harness delivers the first Skill(...) the reason names (Zak-Code ADR-0187): it must be ours.
    assert re.findall(r"Skill\(\s*'?([\w.-]+)", doc["reason"])[0] == "character-loop"
    assert "Skill('aspirations')" not in doc["reason"] and "Skill(aspirations)" not in doc["reason"]
    assert doc["wakeup"] == fleet["wakeup"] == {"prompt": "<<autonomous-loop-dynamic>>", "delay_seconds": 600}
    # The appended lines after the opening sentence are shared by both profiles.
    tail = fleet["reason"].split("Call the Skill tool IMMEDIATELY.", 1)[1]
    assert doc["reason"].endswith(tail)


def test_the_skill_gate_lets_character_loop_re_enter_like_the_fleet_loop():
    """The stop hook re-delivers Skill('character-loop'), so the dedup gate must exempt it
    (guard-803). Control: an ordinary skill is still refused the second time."""
    import test_context_reads_session_routing as crsr
    with crsr._agent(bound=[crsr.SID_A]) as (env, _adir):
        hook_env = {k: v for k, v in env.items() if k != "MIND_AGENT"}

        def skill(name):
            return crsr._hook(hook_env, "context-reads-skill-gate.sh", {
                "tool_name": "Skill", "session_id": crsr.SID_A, "tool_input": {"skill": name}}).returncode

        assert [skill("character-loop"), skill("character-loop")] == [0, 0]
        assert [skill("respond"), skill("respond")] == [0, 2]


def test_a_compaction_sends_a_game_character_back_to_its_own_loop(repo):
    """zakcode hands the SessionStart(compact) banner to the model at every compaction
    (rb-11496). The real hook runs in the worker-banner suite's tmp repo as the reducer session;
    the same session without the profile gets the fleet banner (the control)."""
    import test_postcompact_restore_worker_banner as pcw
    import _paths
    shutil.copy2(SCRIPT_DIR / "loop-profile-get.sh", repo / "core" / "scripts" / "loop-profile-get.sh")
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / pcw.AGENT
    pcw._bind(repo, pcw.RUNNER_SID)
    (agent_dir / "session" / "running-session-id").write_text(pcw.RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "iteration-checkpoint.json").write_text(json.dumps({
        "goal_id": pcw.GOAL, "aspiration_id": "asp-375", "source": "world",
        "phase": "selected", "selected_at": "2026-11-14T07:00:00"}), encoding="utf-8")

    fleet = pcw._run(repo, pcw.RUNNER_SID)
    assert fleet.returncode == 0 and "Re-enter /aspirations loop" in fleet.stdout, (fleet.stdout, fleet.stderr)

    (agent_dir / "profile.yaml").write_text("loop_profile: game-character\n", encoding="utf-8")
    mine = pcw._run(repo, pcw.RUNNER_SID)
    assert mine.returncode == 0, mine.stderr
    assert "post-compaction, game-character loop" in mine.stdout
    assert ("Skill('character-loop'), then run its loop: bash core/scripts/character-next.sh"
            " (Bash timeout 600000 ms)") in mine.stdout
    for fleet_word in ("/aspirations", "Skill(aspirations)", "ScheduleWakeup", pcw.GOAL):
        assert fleet_word not in mine.stdout, fleet_word


# --- the /start hand-off and the skill -------------------------------------------------------------

def test_start_hands_a_game_character_to_character_loop_after_the_stop_branch():
    text = (REPO / ".claude" / "skills" / "start" / "SKILL.md").read_text(encoding="utf-8")
    lines = text.splitlines()
    at = next(n for n, ln in enumerate(lines) if "STOP PENDING" in ln and "RUNNING (autonomous)" in ln)
    marker = lines[at]
    # init-mind.sh runs for minutes inside this one call, and zakcode's default timeout is 120 s.
    assert "with a 600000 ms timeout" in lines[at - 1]
    stop, character, boot = (marker.index(s) for s in (
        "session-signal-exists.sh stop-requested",
        '[ "$(MIND_AGENT=<agent-name> bash core/scripts/loop-profile-get.sh)" = game-character ]',
        "invoke Skill(boot) NOW"))
    assert stop < character < boot
    branch = marker[character:boot]
    # init-mind.sh rewrites profile.yaml on a first boot, so the selector is read again after it.
    init = branch.index("init-mind.sh <agent-name>")
    reread = branch.index('[ "$(MIND_AGENT=<agent-name> bash core/scripts/loop-profile-get.sh)" = game-character ]', init)
    assert init < reread < branch.index("session-persona-set.sh true")
    assert "invoke Skill(character-loop) NOW, not Skill(boot)" in branch
    assert len(text.encode("utf-8")) <= 65536, "start/SKILL.md must fit one skill injection"


def test_the_skill_names_its_scripts_and_has_a_return_protocol():
    text = (REPO / ".claude" / "skills" / "character-loop" / "SKILL.md").read_text(encoding="utf-8")
    assert "user-invocable: false" in text and "## Return Protocol" in text
    for script in ("character-next.sh --first", "character-next.sh", "character-record.sh",
                   "Skill(aspirations-graceful-stop)"):
        assert script in text
    assert "Bash, with a 600000 ms timeout: `bash core/scripts/character-next.sh`" in text
    assert text.count("character-record.sh --source <source> ") == 2
    assert len(text.encode("utf-8")) < 6144, "the skill is re-delivered whole at every refused turn end"
