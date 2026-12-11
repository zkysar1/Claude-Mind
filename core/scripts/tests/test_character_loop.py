"""The game-character loop profile (): picker, wait, first context, record, selector,
the agent-state gate (idle), stop-hook refusal and wake-up cancel, skill-gate exemption,
compaction restore, the /start hand-off and the line to keep (g-391-40).

Contract: core/config/conventions/character-loop.md. Rationale:
core/config/rationale/character-loop.md. The picker and the record are unit-tested through
the module (every script the loop runs goes through cl._run, which is faked, so no daemon runs and
no diary line is written to a live agent); the selector reader, the stop hook, the skill gate, the
compaction restore and character-next.sh (under a fake python3) run as real bash, through the
harnesses of test_stop_hook_gate_integration, test_context_reads_session_routing and
test_postcompact_restore_worker_banner.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
REPO = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import storage_backend  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
# The worker-banner suite's real-hook tmp repo, reused for the compaction restore (a fixture).
from test_postcompact_restore_worker_banner import repo  # noqa: E402,F401

_spec = importlib.util.spec_from_file_location("character_loop", str(SCRIPT_DIR / "character-loop.py"))
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)
# The real script runner, kept before any test replaces cl._run: the tests of the runner itself call it.
REAL_RUN = cl._run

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


@pytest.fixture(autouse=True)
def _no_real_script(monkeypatch):
    """Every script the loop runs goes through cl._run. A test that reaches it unfaked would start a daemon or
    write a diary line to a live agent, so it fails instead (pytest.fail is not an Exception, which _diary
    would swallow). A test that needs a script fakes cl._run itself, or calls REAL_RUN."""
    def refuse(argv, timeout, text=None, env=None):
        pytest.fail(f"a test ran a real script, not a fake: {argv}")

    monkeypatch.setattr(cl, "_run", refuse)


@pytest.fixture
def mind(tmp_path, monkeypatch):
    """A tmp Mind: world queue, agent dir with session/ (agent-state RUNNING, or the state gate would
    answer idle to every call), workspace root, agent name."""
    world, agent, root = tmp_path / "world", tmp_path / "agents" / "rowan", tmp_path
    (agent / "session").mkdir(parents=True)
    (agent / "session" / "agent-state").write_text("RUNNING\n", encoding="utf-8")
    world.mkdir()
    monkeypatch.setattr(cl, "WORLD_DIR", world)
    monkeypatch.setattr(cl, "AGENT_DIR", agent)
    monkeypatch.setattr(cl, "PROJECT_ROOT", root)
    monkeypatch.setattr(cl, "AGENT_NAME", "rowan")
    # decide() reads the clock: pin it, so a goal created at 08:00 is due at whatever hour the suite runs.
    monkeypatch.setattr(cl, "_now", lambda: NOW)
    # A goal is offered only while the daemon answers: the tests of that rule replace this.
    monkeypatch.setattr(cl, "_daemon_problem", lambda: None)
    # decide() also asks which storage backend the box resolves (the premise check): a local one, whatever
    # backend the box running the suite is configured for. The tests of the check itself replace this.
    monkeypatch.setattr(storage_backend, "get_backend", lambda: storage_backend.LocalBackend())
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


@pytest.mark.parametrize("interval", [7e7, 1e9, float("inf"), "inf", "1e999"], ids=repr)
def test_an_interval_too_large_for_a_date_reads_as_never_due_not_due_on_every_call(interval):
    """last + 7e7 h (about 8,000 years), 1e9 h or infinity has no date: _add_hours returns None, which a trailing
    `or now` read as due now, so after every record the goal was due again and ran back to back. The fleet's
    selector holds such a goal for good (`hours_since < interval`), and so does the picker now."""
    goal = _goal(recurring=True, interval_hours=interval, lastAchievedAt="2026-11-14T08:00:00")
    assert cl.due_at(goal, NOW, set(), "world") is None


def test_an_interval_just_under_a_century_still_schedules_and_one_too_large_for_a_float_reads_as_absent():
    last = datetime(2026, 11, 14, 8, 0, 0)
    near = _goal(recurring=True, interval_hours=876000, lastAchievedAt="2026-11-14T08:00:00")
    assert cl.due_at(near, NOW, set(), "world") == last + timedelta(hours=876000) > NOW
    # An integer past a float's range fails earlier, in float(): it reads as no interval, so the 24 h default.
    huge = _goal(recurring=True, interval_hours=10 ** 400, lastAchievedAt="2026-11-14T08:00:00")
    assert cl.due_at(huge, NOW, set(), "world") == last + timedelta(hours=24)


def test_a_goal_whose_interval_has_no_date_is_never_offered_back_to_back(mind, capsys):
    """Through the whole decision: a goal that has run and whose interval overflows waits, as the selector holds
    it, and the wait line names no time for it."""
    _queue(mind["world"] / "aspirations.jsonl",
           [_goal(recurring=True, interval_hours=1e9, lastAchievedAt="2026-11-14T08:00:00")])
    assert _decide(capsys) == (0, {"next": "wait", "seconds": cl.MAX_WAIT_S, "until": None, "held": {}})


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


def test_held_leaves_out_a_goal_another_agents_claim_holds_for_good(mind):
    """held names the goals only their blocked_by holds back. A goal of the agent queue under another agent's
    claim is held by that claim for good, whatever it waits on, so it stays out of held: read for its own queue,
    not as a world goal, whose claim would have lapsed. `mind` pins the agent to rowan: the claim below names
    alpha, and the runner of this suite may BE alpha, whose own claim holds nothing (the test was red whenever
    the suite ran as alpha: MIND_AGENT=alpha rc 1, bravo rc 0)."""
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


def _state(mind, text):
    """Write the Mind's agent-state, or remove the file when text is None."""
    path = mind["agent"] / "session" / "agent-state"
    if text is None:
        path.unlink()
    else:
        path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("state", ["IDLE\n", "UNINITIALIZED", "", "running", "RUNNING-ish", None])
def test_no_goal_is_offered_unless_agent_state_reads_running(mind, capsys, state):
    """A held wake-up re-enters a Mind that was stopped (IDLE), never started (UNINITIALIZED or no file)
    or left an unreadable word: a due goal and no stop signal, and the answer is still idle. The
    positive control is the next test."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    _state(mind, state)
    assert _decide(capsys) == (0, {"next": "idle"})


@pytest.mark.parametrize("state", ["RUNNING", "RUNNING\n", "  RUNNING \r\n"])
def test_a_goal_is_offered_while_agent_state_reads_running_however_it_is_padded(mind, capsys, state):
    """session-state-get.sh strips every whitespace character, so a padded or CRLF state file still reads RUNNING."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    _state(mind, state)
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "goal" and doc["goal"]["id"] == "g-001-01"


def test_idle_neither_waits_nor_pauses(mind, capsys, monkeypatch, slept):
    monkeypatch.setattr(cl, "wait", lambda s: pytest.fail("an idle Mind does not wait"))
    _state(mind, "IDLE\n")
    assert _decide(capsys, peek=False) == (0, {"next": "idle"})
    assert slept == []


def test_a_raised_stop_comes_before_idle(mind, capsys):
    """A graceful stop interrupted after D1 has set IDLE and D2 has set stop-loop: Skill(aspirations-graceful-stop)
    must still finish it, so the stop is answered, not idle."""
    _state(mind, "IDLE\n")
    (mind["agent"] / "session" / "stop-loop").write_text("1", encoding="utf-8")
    assert _decide(capsys) == (0, {"next": "stop"})


@pytest.mark.parametrize("rc", [0, 2])
def test_agent_state_is_read_again_after_the_wait(mind, capsys, monkeypatch, rc):
    """The wait runs up to 500 s and a whole stop fits inside it: a Mind stopped during the wait is idle,
    neither woke (rc 2) nor handed a goal or a new wait (rc 0)."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal(deferred_until="2026-11-14T12:05:00")])

    def fake_wait(seconds):
        _state(mind, "IDLE\n")
        return rc

    monkeypatch.setattr(cl, "wait", fake_wait)
    assert _decide(capsys, peek=False) == (0, {"next": "idle"})


def test_an_unreadable_state_file_is_an_error_never_idle(mind, capsys, slept):
    """idle cancels the wake-up and ends the turn, which on a live Mind ends its loop: a read that failed
    for any reason but the file being absent must not do that. A directory in its place cannot be read
    (IsADirectoryError, PermissionError on Windows)."""
    _state(mind, None)
    (mind["agent"] / "session" / "agent-state").mkdir()
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and doc["error"].split(":")[0] in ("IsADirectoryError", "PermissionError")
    assert slept == [cl.ERROR_WAIT_S]


def test_first_answers_idle_instead_of_the_context_when_agent_state_is_not_running(mind, capsys):
    """Iteration 1 sends an aspire into the world, so a stopped Mind must not be handed the first context."""
    assert cl.main(["first"]) == 0
    assert capsys.readouterr().out.startswith("FIRST CONTEXT (game-character loop, iteration 1).")
    _state(mind, "IDLE\n")
    assert cl.main(["first"]) == 0
    assert json.loads(capsys.readouterr().out) == {"next": "idle"}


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


def test_the_wait_says_what_may_break_it_and_when_the_call_began(monkeypatch):
    """Two more settings reach the sleep script (). WAKE_BLOCKER_ONLY keeps a partner's board post from
    breaking the wait. SLEEP_STALE_BEFORE is the second the call began, so a wake written while the call was
    still starting up breaks it too."""
    calls = []

    def fake_run(argv, env=None, **kw):
        calls.append(env)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(cl.subprocess, "run", fake_run)
    monkeypatch.setenv("CHARACTER_CALL_START", "1794894584")  # what the wrapper stamps
    cl.wait(5)
    assert calls[0]["WAKE_BLOCKER_ONLY"] == "1" and calls[0]["SLEEP_STALE_BEFORE"] == "1794894584"
    # A direct run of this file has no wrapper: the wait's own start stands in, a whole second of the wall clock.
    monkeypatch.delenv("CHARACTER_CALL_START")
    before = int(time.time())
    cl.wait(5)
    assert before <= int(calls[1]["SLEEP_STALE_BEFORE"]) <= int(time.time())


def test_a_call_start_that_is_not_a_number_is_the_calls_error_row_never_a_traceback(mind, capsys, monkeypatch, slept):
    monkeypatch.setenv("CHARACTER_CALL_START", "yesterday")
    monkeypatch.setattr(cl.subprocess, "run", lambda *a, **k: pytest.fail("the sleep must not start"))
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and doc["error"].startswith("ValueError: ")
    assert slept == [cl.ERROR_WAIT_S]


def _sleep_agent(tmp_path, monkeypatch):
    """The session dir the real interruptible-sleep.sh reads through _paths.sh, whatever agent the box binds.

    wait() bounds the sleep by its own length on the wall clock, the production guard against a sleep that runs long.
    Here that bound also times bash's start: about 0.6 s on an idle Windows box, and past these 2 to 4 s waits on a
    loaded one, where the killed start reads as a quiet wait with the signal left in place (rb-101376; reproduced with
    a 3 s BASH_ENV). These tests check what the script decides, so its wall clock gets 30 s more. The sleep's own
    length is unchanged, so a quiet wait still ends on its own after 2 s."""
    session = tmp_path / "agent" / "session"
    session.mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT_DIR", str(session.parent))
    monkeypatch.setenv("MIND_AGENT", "rowan")
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("MIND_SID", raising=False)
    real_run = subprocess.run

    def run_with_start_slack(*args, **kwargs):
        if kwargs.get("timeout") is not None:
            kwargs["timeout"] += 30
        return real_run(*args, **kwargs)
    monkeypatch.setattr(cl.subprocess, "run", run_with_start_slack)
    return session


def _signal(session, name, age_s):
    """A wake signal file stamped `age_s` seconds ago (negative: ahead, so it reads as a mid-sleep arrival)."""
    path = session / name
    path.write_text("", encoding="utf-8")
    stamp = int(time.time()) - age_s
    os.utime(path, (stamp, stamp))
    return path


def test_a_wake_written_after_the_call_began_breaks_the_real_sleep_though_it_predates_the_sleep(tmp_path, monkeypatch):
    """wait() into the real interruptible-sleep.sh. A perception that landed 3 s before the sleep script started (a
    loaded box's python start, queue reads and bash start) but 2 s after the call began wakes it at once: rc 2.
    Without the call's start as the stale threshold the script reads the file as older than its own start,
    consumes it and sleeps the whole wait."""
    session = _sleep_agent(tmp_path, monkeypatch)
    wake = _signal(session, "perception-received", 3)
    monkeypatch.setenv("CHARACTER_CALL_START", str(int(time.time()) - 5))
    assert cl.wait(4) == 2 and not wake.exists()


def test_a_wake_older_than_the_call_is_still_stale_and_is_consumed_without_waking(tmp_path, monkeypatch):
    session = _sleep_agent(tmp_path, monkeypatch)
    old = _signal(session, "perception-received", 10)
    monkeypatch.setenv("CHARACTER_CALL_START", str(int(time.time()) - 5))
    assert cl.wait(2) == 0 and not old.exists()


@pytest.mark.parametrize("name", ["board-activity", "goal-claim-released"])
def test_a_partners_signal_is_consumed_and_never_breaks_the_real_sleep(tmp_path, monkeypatch, name):
    """A peer's board post or claim release arrives in a shared Mind directory as a live signal (ahead of the sleep's
    start, so it reads as a mid-sleep arrival). It is consumed and the sleep goes on."""
    session = _sleep_agent(tmp_path, monkeypatch)
    signal = _signal(session, name, -30)
    monkeypatch.setenv("CHARACTER_CALL_START", str(int(time.time())))
    assert cl.wait(2) == 0 and not signal.exists()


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
def pause(monkeypatch):
    """The error pause, faked: the seconds each time.sleep was asked for."""
    seconds = []
    monkeypatch.setattr(cl, "time", SimpleNamespace(sleep=seconds.append))
    return seconds


@pytest.fixture
def diary(monkeypatch):
    """The loop's own diary line, faked: the entries it was asked to write (no script runs)."""
    entries = []

    def write(entry):
        entries.append(entry)
        return True, ""

    monkeypatch.setattr(cl, "_diary", write)
    return entries


@pytest.fixture
def slept(pause, diary):
    """An error call without its side effects: the pause (this fixture) and the diary line (`diary`) are faked."""
    return pause


def test_an_unreadable_queue_pauses_then_reports_error(mind, capsys, monkeypatch, slept):
    monkeypatch.setattr(cl, "wait", lambda s: pytest.fail("an error is not a wait"))
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error" and "is not JSON" in doc["error"]
    assert slept == [cl.ERROR_WAIT_S]


def test_peek_reports_an_error_without_the_pause_or_a_diary_line(mind, capsys, slept, diary):
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc, doc = _decide(capsys, peek=True)
    assert rc == 1 and doc["next"] == "error" and slept == [] and diary == []


def test_an_error_writes_its_own_diary_line_after_the_pause(mind, capsys, slept, diary):
    """The loop names its fault in the diary itself (the skill's echo template broke on the loop's own error
    text). One observation entry per error call, after the pause, with the text the Mind reads."""
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and slept == [cl.ERROR_WAIT_S]
    assert diary == [{"entry_type": "observation", "content": f"character-loop error: {doc['error']}"}]


def test_a_diary_line_that_cannot_be_written_is_said_on_stderr_and_never_a_second_failure(mind, capsys, slept,
                                                                                         monkeypatch):
    monkeypatch.setattr(cl, "_diary", lambda entry: (False, "exited 1: no agent"))
    (mind["world"] / "aspirations.jsonl").write_text("{broken\n", encoding="utf-8")
    rc = cl.decide(False)
    captured = capsys.readouterr()
    assert rc == 1 and slept == [cl.ERROR_WAIT_S]
    assert "the error diary line was not written (exited 1: no agent)" in captured.err
    assert json.loads(captured.out.strip().splitlines()[-1])["next"] == "error"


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
    # first: the same error row, after its own pause. record: nothing was sent, so its exit says so (3).
    assert cl.main(["first"]) == 1
    first = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert first["next"] == "error" and "no agent is bound" in first["error"]
    assert slept == [cl.ERROR_WAIT_S, cl.ERROR_WAIT_S]
    assert cl.main(["record", "g-001-01", "done"]) == cl.RC_NOT_SENT
    row = json.loads(capsys.readouterr().out)
    assert row["state"] == "not-sent" and row["recorded"] is False and "no agent is bound" in row["detail"]


# --- a goal is offered only while the daemon answers -----------------------------------------

DAEMON_DOWN = "the daemon the goal's record is written through does not answer and could not be started"


def test_no_goal_is_offered_while_the_daemon_does_not_answer(mind, capsys, monkeypatch, slept, diary):
    """The picker reads the queue files, the record writes through the daemon: with it down a goal would be
    handed out again at once and its act would repeat on every call. The call says error, after its pause."""
    monkeypatch.setattr(cl, "_daemon_problem", lambda: DAEMON_DOWN)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert _decide(capsys, peek=False) == (1, {"next": "error", "error": DAEMON_DOWN})
    assert slept == [cl.ERROR_WAIT_S]
    assert diary == [{"entry_type": "observation", "content": f"character-loop error: {DAEMON_DOWN}"}]


def test_a_peek_does_not_offer_a_goal_either_and_neither_pauses_nor_writes(mind, capsys, monkeypatch, slept, diary):
    monkeypatch.setattr(cl, "_daemon_problem", lambda: DAEMON_DOWN)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert _decide(capsys, peek=True) == (1, {"next": "error", "error": DAEMON_DOWN})
    assert slept == [] and diary == []


def test_a_goal_that_comes_due_during_the_wait_is_checked_too(mind, capsys, monkeypatch, slept):
    """The second place a goal is offered is after the wait: the daemon can go down while the call sleeps."""
    clock = iter([NOW, NOW, NOW + timedelta(minutes=10)])
    monkeypatch.setattr(cl, "_now", lambda: next(clock))
    monkeypatch.setattr(cl, "wait", lambda s: 0)
    monkeypatch.setattr(cl, "_daemon_problem", lambda: DAEMON_DOWN)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(deferred_until="2026-11-14T12:05:00")])
    assert _decide(capsys, peek=False) == (1, {"next": "error", "error": DAEMON_DOWN})
    assert slept == [cl.ERROR_WAIT_S]


def test_the_daemon_is_asked_only_when_a_goal_is_about_to_be_offered(mind, capsys, monkeypatch):
    """A stop, a wait and a wake need no write: asking would cost every quiet call a script run."""
    monkeypatch.setattr(cl, "_daemon_problem", lambda: pytest.fail("no goal is being offered"))
    stop = mind["agent"] / "session" / "stop-requested"
    stop.write_text("1", encoding="utf-8")
    assert _decide(capsys) == (0, {"next": "stop"})
    stop.unlink()
    assert _decide(capsys)[1]["next"] == "wait"
    monkeypatch.setattr(cl, "wait", lambda s: 2)
    assert _decide(capsys, peek=False) == (0, {"next": "woke"})


def test_the_daemon_check_runs_the_start_script_which_starts_a_stopped_daemon(monkeypatch):
    """mind-api-start.sh, not a probe that only looks: it exits 0 at once on a healthy daemon and starts a stopped
    one, so one daemon crash is one error row and not a permanent error loop (nothing else in this profile would
    ever start it again). Its cap leaves room for its own 10 s start wait."""
    calls = []

    def answer(rc, text=""):
        def fake_run(argv, timeout, text_in=None, env=None, **kw):
            calls.append((argv, timeout))
            return rc, text
        return fake_run

    monkeypatch.setattr(cl, "_run", answer(0))
    assert cl._daemon_problem() is None
    argv, timeout = calls[0]
    assert Path(argv[1]).name == "mind-api-start.sh" and len(argv) == 2
    assert timeout == cl.DAEMON_CHECK_TIMEOUT_S > 10
    monkeypatch.setattr(cl, "_run", answer(1, "[daemon-start] ERROR: daemon did not become ready within 10s\n"))
    problem = cl._daemon_problem()
    assert problem.startswith(DAEMON_DOWN) and "(mind-api-start.sh exited 1)" in problem
    assert problem.endswith("so no goal is offered: [daemon-start] ERROR: daemon did not become ready within 10s")
    monkeypatch.setattr(cl, "_run", answer(None))
    assert cl._daemon_problem() == ("the daemon the goal's record is written through did not answer within "
                                    f"{cl.DAEMON_CHECK_TIMEOUT_S} s (mind-api-start.sh), so no goal is offered")


# --- the script runner --------------------------------------------------------------------------

def test_the_runner_returns_the_exit_code_and_the_output_of_both_streams():
    code, text = REAL_RUN([sys.executable, "-c", "import sys; print('to-out'); print('to-err', file=sys.stderr); "
                           "sys.exit(7)"], 60)
    assert code == 7 and "to-out" in text and "to-err" in text


def test_the_runner_hands_the_text_over_on_stdin_unquoted():
    """The diary entry is JSON on stdin, never composed inside a shell quote: an apostrophe and a backslash arrive as is."""
    text = 'the queue\'s directory C:\\Users\\x\\world "quoted" \u00e9'
    code, out = REAL_RUN([sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                         60, text=text)
    assert code == 0 and out == text


def test_the_runner_ends_a_script_at_its_cap_and_leaves_no_process_behind(tmp_path):
    """A script that never ends is killed at the cap, the exit code is None, and the call ends on time. The output
    is read from files, never a pipe: over a pipe the timeout waits for an orphaned child to close it, which on
    Windows is never (rb-101179, guard-4375). The elapsed time is the bound, so a hang fails the test and does
    not stall the suite; the killed process must be gone."""
    pidfile = tmp_path / "pid"
    child = ("import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); sys.stdout.write('started'); "
             "sys.stdout.flush(); time.sleep(120)")
    started = time.monotonic()
    code, text = REAL_RUN([sys.executable, "-c", child, str(pidfile)], 2)
    elapsed = time.monotonic() - started
    pid = int(pidfile.read_text(encoding="utf-8"))
    try:
        assert code is None and "started" in text
        assert elapsed < 30, f"the cap of 2 s took {elapsed:.0f} s to end the call"
        if sys.platform != "win32":  # os.kill(pid, 0) would terminate the process on Windows
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        if sys.platform != "win32":
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_a_script_that_cannot_start_raises_for_the_caller_to_name():
    with pytest.raises(OSError):
        REAL_RUN([str(Path("/no/such/dir") / "no-such-script")], 5)


# --- the error diary line, through the real appender -------------------------------------------

def _stub_diary_script(tmp_path):
    """A scripts dir whose execution-diary.sh runs the real execution-diary.py, so the line travels the real
    path (json.dumps, stdin, the appender's own entry_type check) into a diary under tmp_path, and nowhere else."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "execution-diary.sh").write_text(
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(SCRIPT_DIR / 'execution-diary.py'))} \"$@\"\n",
        encoding="utf-8", newline="\n")
    return scripts


def test_the_error_diary_line_reads_back_from_the_diary_with_an_apostrophe_and_a_backslash(mind, monkeypatch,
                                                                                         pause, tmp_path):
    """The skill's echo template broke on exactly this text. The loop writes the line itself: the diary under
    tmp_path is read back and holds the error text as it was, quote and backslash included."""
    monkeypatch.setattr(cl, "_run", REAL_RUN)
    monkeypatch.setattr(cl, "SCRIPTS", _stub_diary_script(tmp_path))
    monkeypatch.setenv("MIND_AGENT", "rowan")
    monkeypatch.setenv("MIND_AGENT_DIR", str(mind["agent"]))
    monkeypatch.setenv("MIND_WORLD", str(mind["world"]))
    monkeypatch.setenv("MIND_META", str(tmp_path / "meta"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("MIND_SID", raising=False)
    text = "the world queue's directory C:\\Users\\rowan\\world does not exist"
    assert cl.error(text) == 1
    assert pause == [cl.ERROR_WAIT_S]
    diary_file = mind["agent"] / "session" / "execution-diary.jsonl"
    rows = [json.loads(line) for line in diary_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [(r["entry_type"], r["content"]) for r in rows] == [("observation", f"character-loop error: {text}")]


# --- the premises ----------------------------------------------------------------------------

class _OwnCloudStub:
    """Not a LocalBackend. The check reads the backend's class and never calls it."""


def test_a_non_local_storage_backend_is_an_error_row_naming_the_premise_never_a_stale_read(mind, capsys, monkeypatch,
                                                                                         slept):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])  # due, so the refusal must come before the pick
    monkeypatch.setattr(storage_backend, "get_backend", lambda: _OwnCloudStub())
    monkeypatch.setattr(cl, "wait", lambda s: pytest.fail("a refused call does not wait"))
    rc, doc = _decide(capsys, peek=False)
    assert rc == 1 and doc["next"] == "error"
    assert "_OwnCloudStub, not local" in doc["error"] and "STORAGE_BACKEND=local" in doc["error"]
    assert slept == [cl.ERROR_WAIT_S]


def test_a_stop_is_honoured_on_a_non_local_backend(mind, capsys, monkeypatch):
    monkeypatch.setattr(storage_backend, "get_backend", lambda: _OwnCloudStub())
    (mind["agent"] / "session" / "stop-requested").write_text("1", encoding="utf-8")
    assert _decide(capsys) == (0, {"next": "stop"})


def test_a_backend_that_cannot_be_resolved_is_the_calls_error_row(mind, capsys, monkeypatch):
    def unresolved():
        raise NotImplementedError("STORAGE_BACKEND='x' is not available yet")

    monkeypatch.setattr(storage_backend, "get_backend", unresolved)
    rc, doc = _decide(capsys)
    assert rc == 1 and doc["error"] == "NotImplementedError: STORAGE_BACKEND='x' is not available yet"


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
    assert "THE MENU:" in out and "character-record.sh --source <its source> <goal-id> sent \"<the goal phrase>\"" in out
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


def _break_self(mind):
    (mind["agent"] / "self.md").mkdir()  # exists, and cannot be read as a file


def _break_self_bytes(mind):
    (mind["agent"] / "self.md").write_bytes(b"\xff\xfe not utf-8")


def _break_profile_date(mind):
    _write_profile(mind, "loop_profile: game-character\nd: 2026-02-30\n")  # YAML refuses the date with a ValueError


def _break_body_skill(mind):
    (mind["root"] / "body-skill").mkdir()
    _write_profile(mind, "body_skill: body-skill\n")


@pytest.mark.parametrize("break_it, error_start", [
    (_break_profile_date, "ValueError: "),
    (_break_self_bytes, "UnicodeDecodeError: "),
    (_break_self, ""),
    (_break_body_skill, ""),
], ids=["a date yaml refuses in profile.yaml", "a self.md that is not UTF-8", "an unreadable self.md",
        "an unreadable body skill"])
def test_a_failure_in_the_first_context_is_the_error_row_after_the_pause_never_a_traceback(
        mind, capsys, slept, diary, break_it, error_start):
    """Iteration 1 printed a traceback with no `next` for any of these: profile.yaml's date made yaml.safe_load
    raise a ValueError that _profile (which caught only YAMLError) let through, and the self.md and body-skill
    reads were unguarded. Now the call ends in the one error row, after its pause, with the diary line written,
    and nothing of the half-built context printed before it."""
    break_it(mind)
    assert cl.main(["first"]) == 1
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    doc = json.loads(lines[0])
    assert doc["next"] == "error" and doc["error"].startswith(error_start) and "Error: " in doc["error"]
    assert slept == [cl.ERROR_WAIT_S]
    assert diary == [{"entry_type": "observation", "content": f"character-loop error: {doc['error']}"}]


def test_a_profile_that_is_not_yaml_still_prints_the_context_and_names_it(mind, capsys, slept):
    """Unchanged: a YAMLError is named in the context, the other parts still print (convention, section 5)."""
    _write_profile(mind, "loop_profile: [unclosed\n")
    assert cl.main(["first"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("FIRST CONTEXT") and "(profile: profile.yaml does not parse (" in out and slept == []


def test_first_context_names_the_premise_in_place_of_a_goal_list_on_a_non_local_backend(mind, capsys, monkeypatch):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])  # due: a stale read would list it
    monkeypatch.setattr(storage_backend, "get_backend", lambda: _OwnCloudStub())
    assert cl.first_context() == 0
    out = capsys.readouterr().out
    assert "YOUR GOALS (due first at the top):\n(the storage backend is _OwnCloudStub, not local" in out
    assert "g-001-01" not in out
    assert "NOW: choose what your character does first." in out


def test_first_context_says_when_the_backend_cannot_be_resolved(mind, capsys, monkeypatch):
    def unresolved():
        raise NotImplementedError("STORAGE_BACKEND='x' is not available yet")

    monkeypatch.setattr(storage_backend, "get_backend", unresolved)
    assert cl.first_context() == 0
    assert ("(your goals could not be read: NotImplementedError: STORAGE_BACKEND='x' is not available yet)"
            in capsys.readouterr().out)


# --- the record ------------------------------------------------------------------------------

@pytest.fixture
def writes(monkeypatch):
    """Fake cl._run, the seam every script the loop runs goes through. It records each call (argv, stdin text,
    timeout, env) and answers by script name from `rcs`: an exit code, None for a script killed at its timeout,
    or an exception to raise (a script that cannot start)."""
    seen, rcs = [], {}

    def fake_run(argv, timeout, text=None, env=None):
        seen.append(SimpleNamespace(argv=argv, text=text, timeout=timeout, env=env))
        answer = rcs.get(Path(argv[1]).name, 0)
        if isinstance(answer, Exception):
            raise answer
        return answer, "boom"

    monkeypatch.setattr(cl, "_run", fake_run)
    return seen, rcs


def _row(capsys):
    """The one JSON line the record printed."""
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_done_closes_through_complete_by_then_writes_one_diary_line(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["agent"] / "aspirations.jsonl", [_goal(recurring=True)])
    assert cl.record("g-001-01", "done", "aspired to the river") == 0
    write, diary_call = seen
    assert Path(write.argv[1]).name == "aspirations-complete-by.sh"
    assert write.argv[2:] == ["g-001-01", "rowan", "--source", "agent", "--key-finding", "aspired to the river"]
    assert Path(diary_call.argv[1]).name == "execution-diary.sh" and diary_call.argv[2:] == ["append"]
    assert json.loads(diary_call.text) == {"entry_type": "decision", "goal_id": "g-001-01",
                                           "content": "character-record: done (complete-by): aspired to the river"}
    assert _row(capsys) == {"recorded": "done", "goal_id": "g-001-01", "source": "agent",
                            "wrote": "complete-by", "diary": True}


def test_every_script_the_record_runs_is_bounded_and_the_write_by_its_request_window(mind, writes):
    """A hung wrapper must end the call (guard-918): the write is capped at its request window plus 30 s, where the
    window is the RT_CURL_TIMEOUT it runs with, so the cap never kills a request still inside its window."""
    seen, _ = writes
    _queue(mind["agent"] / "aspirations.jsonl", [_goal(recurring=True)])
    assert cl.record("g-001-01", "done", "x") == 0
    write, diary_call = seen
    window = int(write.env["RT_CURL_TIMEOUT"])
    assert window == cl.RECORD_CURL_TIMEOUT_S and write.timeout == window + 30 == cl.WRITE_TIMEOUT_S
    assert diary_call.timeout == cl.DIARY_TIMEOUT_S
    # The call's budget: a next call is its wait, the daemon check, the error pause and the diary line;
    # a record call is the write and the diary line (the Mind's default call timeout is 120 s).
    assert cl.MAX_WAIT_S + cl.DAEMON_CHECK_TIMEOUT_S + cl.ERROR_WAIT_S + cl.DIARY_TIMEOUT_S <= 600
    assert cl.WRITE_TIMEOUT_S + cl.DIARY_TIMEOUT_S <= 120


def test_failed_defers_the_goal_thirty_minutes(mind, writes, monkeypatch):
    seen, _ = writes
    monkeypatch.setattr(cl, "_now", lambda: NOW)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "failed", "") == 0
    argv = seen[0].argv
    assert Path(argv[1]).name == "aspirations-update-goal.sh"
    assert argv[2:] == ["--source", "world", "g-001-01", "deferred_until", "2026-11-14T12:30:00"]
    assert json.loads(seen[1].text)["content"] == "character-record: failed (deferred_until 2026-11-14T12:30:00)"


def test_a_goal_not_in_either_queue_sends_nothing_and_says_so(mind, writes, capsys):
    seen, _ = writes
    assert cl.record("g-404-01", "done", "") == cl.RC_NOT_SENT
    row = _row(capsys)
    assert seen == [] and (row["recorded"], row["state"], row["goal_id"]) == (False, "not-sent", "g-404-01")
    assert "g-404-01 is not a goal of an active aspiration" in row["detail"]


def test_queues_that_cannot_be_read_send_nothing_and_say_so(mind, writes, capsys, monkeypatch):
    seen, _ = writes

    def broken():
        raise ValueError("the agent queue's directory is not resolved")

    monkeypatch.setattr(cl, "load_goals", broken)
    assert cl.record("g-001-01", "done", "x") == cl.RC_NOT_SENT
    row = _row(capsys)
    assert seen == [] and row["state"] == "not-sent"
    assert "the queues could not be read: ValueError: the agent queue" in row["detail"]


def test_an_id_in_both_queues_is_refused_until_its_source_is_named(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    _queue(mind["agent"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == cl.RC_NOT_SENT
    assert seen == [] and "in both the world and the agent queue" in _row(capsys)["detail"]
    assert cl.main(["record", "--source", "agent", "g-001-01", "done", "first aspire"]) == 0
    assert seen[0].argv[2:7] == ["g-001-01", "rowan", "--source", "agent", "--key-finding"]
    with pytest.raises(SystemExit):
        cl.main(["record", "--source", "both", "g-001-01", "done"])


def test_a_named_source_that_does_not_hold_the_goal_is_refused(mind, writes, capsys):
    seen, _ = writes
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x", "agent") == cl.RC_NOT_SENT
    assert seen == [] and "is not a goal of an active aspiration in the agent queue" in _row(capsys)["detail"]


@pytest.mark.parametrize("answer, how", [
    (1, "exited 1"),
    (127, "exited 127"),
    (None, f"did not finish within {cl.WRITE_TIMEOUT_S} s"),
], ids=["a failed write", "a missing script", "a write killed at its cap"])
@pytest.mark.parametrize("outcome", ["done", "failed"])
def test_a_write_that_did_not_succeed_is_unknown_never_not_written(mind, writes, capsys, answer, how, outcome):
    """The write wrapper reports a request that got no reply as a failure (rt_call: WRITE OUTCOME UNKNOWN), and
    the daemon can answer an error for a write it already made (complete_not_persisted), so a non-zero exit
    shows only that no success was reported. The record says `unknown`, writes no diary line (the goal's state
    is not known to be written), and sends the write once: a resend would close a recurring cycle twice."""
    seen, rcs = writes
    script = "aspirations-complete-by.sh" if outcome == "done" else "aspirations-update-goal.sh"
    rcs[script] = answer
    _queue(mind["world"] / "aspirations.jsonl", [_goal(recurring=True)])
    assert cl.record("g-001-01", outcome, "x") == cl.RC_UNKNOWN
    row = _row(capsys)
    assert len(seen) == 1 and Path(seen[0].argv[1]).name == script
    assert (row["recorded"], row["state"], row["goal_id"], row["source"]) == (False, "unknown", "g-001-01", "world")
    assert how in row["detail"] and "may or may not be written" in row["detail"] and "boom" in row["detail"]


def test_a_write_script_that_cannot_start_is_nothing_sent(mind, writes, capsys):
    seen, rcs = writes
    rcs["aspirations-complete-by.sh"] = FileNotFoundError(2, "No such file or directory", "bash")
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == cl.RC_NOT_SENT
    row = _row(capsys)
    assert row["state"] == "not-sent" and "could not be started: FileNotFoundError" in row["detail"]
    assert len(seen) == 1  # the diary line is not written for a record that sent nothing


def test_a_note_bash_cannot_carry_does_not_fail_the_record_the_note_stays_in_the_diary(mind, writes, capsys,
                                                                                       monkeypatch):
    """On win32 only, bash_cmd refuses an argument Windows would corrupt (a one-word note with an apostrophe), and
    that refusal repeats on every attempt. The write goes without --key-finding; the diary line keeps the note."""
    seen, _ = writes
    real = cl.bash_cmd

    def refuse_the_note(*args):
        if "it's" in args:
            raise ValueError("argument would be corrupted")
        return real(*args)

    monkeypatch.setattr(cl, "bash_cmd", refuse_the_note)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "it's") == 0
    write, diary_call = seen
    assert write.argv[2:] == ["g-001-01", "rowan", "--source", "world"] and "--key-finding" not in write.argv
    assert json.loads(diary_call.text)["content"] == (
        "character-record: done (complete-by, the note in the diary line only): it's")
    assert _row(capsys) == {"recorded": "done", "goal_id": "g-001-01", "source": "world",
                            "wrote": "complete-by, the note in the diary line only", "diary": True}


def test_an_argument_bash_cannot_carry_sends_nothing(mind, writes, capsys, monkeypatch):
    seen, _ = writes

    def refuse(*args):
        raise ValueError("argument would be corrupted")

    monkeypatch.setattr(cl, "bash_cmd", refuse)
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == cl.RC_NOT_SENT
    row = _row(capsys)
    assert seen == [] and row["state"] == "not-sent"
    assert "the done write for g-001-01 was not sent: argument would be corrupted" in row["detail"]


@pytest.mark.parametrize("answer, why", [
    (1, "exited 1: boom"),
    (None, f"timed out after {cl.DIARY_TIMEOUT_S} s"),
], ids=["a failed diary script", "a diary script killed at its cap"])
def test_a_missing_diary_line_is_its_own_state_the_goal_write_landed(mind, writes, capsys, answer, why):
    seen, rcs = writes
    rcs["execution-diary.sh"] = answer
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == cl.RC_DIARY_MISSING
    row = _row(capsys)
    assert len(seen) == 2  # the goal write was sent once, then the diary line
    assert (row["recorded"], row["state"], row["diary"], row["wrote"]) == ("done", "diary-missing", False, "complete-by")
    assert row["detail"] == f"the goal write landed, the diary line did not ({why})"


def test_the_record_exit_codes_are_distinct_and_leave_one_and_two_to_a_crash_and_usage():
    codes = {cl.RC_NOT_SENT, cl.RC_DIARY_MISSING, cl.RC_UNKNOWN}
    assert codes == {3, 4, 5} and not codes & {0, 1, 2}


def _fake_write_scripts(tmp_path, monkeypatch, complete_by, diary="cat >/dev/null"):
    """Real bash scripts in place of the record's two writes, so the record's own subprocess handling runs:
    the real runner (REAL_RUN) is put back, which the autouse _no_real_script fixture replaces, and it runs
    only the scripts written here."""
    scripts = tmp_path / "fake-scripts"
    scripts.mkdir()
    for name, body in (("aspirations-complete-by.sh", complete_by), ("execution-diary.sh", diary)):
        (scripts / name).write_bytes(f"#!/usr/bin/env bash\n{body}\n".encode("utf-8"))
    monkeypatch.setattr(cl, "SCRIPTS", scripts)
    monkeypatch.setattr(cl, "_run", REAL_RUN)


def test_a_write_whose_output_is_not_utf8_never_fails_a_record_that_landed(mind, tmp_path, monkeypatch, capsys):
    """The wrappers print UTF-8 and the record reads UTF-8 on every platform: text=True alone decodes with the
    platform's code page (cp1252 on Windows). Bytes that are no text at all stay a message, since a decode error
    here would fail a record whose write already landed (g-374-2370)."""
    _fake_write_scripts(tmp_path, monkeypatch, "printf '\\xff\\x81\\x8d ok'; printf '\\xff' >&2")
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 0
    assert json.loads(capsys.readouterr().out)["recorded"] == "done"


def test_a_failed_write_reports_output_that_is_not_utf8_as_text(mind, tmp_path, monkeypatch, capsys):
    """A write that exits non-zero is the unknown state (), and its output, bytes that are no UTF-8,
    reaches the row's detail as text with the bad byte replaced (g-374-2370)."""
    _fake_write_scripts(tmp_path, monkeypatch, "printf 'no \\xff here' >&2; exit 1")
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == cl.RC_UNKNOWN
    row = json.loads(capsys.readouterr().out)
    assert row["state"] == "unknown"
    assert row["detail"].endswith("the done write for g-001-01 exited 1, so the goal may or may not be written: "
                                  "no � here")


def test_a_diary_line_whose_output_is_not_utf8_never_fails_a_record_that_landed(mind, tmp_path, monkeypatch, capsys):
    """The diary line is a second run with a decode of its own: the write above passing does not cover it."""
    _fake_write_scripts(tmp_path, monkeypatch, "exit 0",
                        diary="cat >/dev/null; printf '\\xff\\x81\\x8d ok'; printf '\\xff' >&2")
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 0
    assert json.loads(capsys.readouterr().out)["diary"] is True


def test_a_note_that_starts_with_a_slash_reaches_the_write_unchanged(mind, tmp_path, monkeypatch):
    seen = tmp_path / "argv.txt"
    _fake_write_scripts(tmp_path, monkeypatch, f'printf "%s\\n" "$@" > "{seen.as_posix()}"')
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "/river bank") == 0
    assert seen.read_text(encoding="utf-8").splitlines()[-2:] == ["--key-finding", "/river bank"]


# --- the wrappers, run as a harness without a Claude Code session runs them (real bash) ---------

# What a Claude Code session pins in .claude/settings.json (TZ, PYTHONIOENCODING, PYTHONUTF8), and the MSYS
# switches, taken away: the wrappers must not lean on any of it ().
_SESSION_ENV = ("TZ", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONCOERCECLOCALE", "LC_ALL", "LANG", "LC_CTYPE",
                "MSYSTEM", "MSYS_NO_PATHCONV", "CHARACTER_CALL_START", "MIND_SID")
STAMP = "%Y-%m-%dT%H:%M:%S"


# The python3 the wrappers find in _bare_env. A real `next` that reaches a goal asks _daemon_problem() whether the
# daemon its record is written through answers. That runs mind-api-start.sh, which refuses to start a daemon from
# inside pytest, so the call ends in the error row on any box with no daemon up (a clone, a worktree, CI). This
# python3 runs the real character-loop.py with that one check answered "up": the wrapper and the rest of the call
# are the real path. Any other python3 call goes to the real interpreter.
_DAEMON_UP_PYTHON = """#!/usr/bin/env bash
case "${1:-}" in
  *character-loop.py) exec "$REAL_PYTHON" -c 'import importlib.util as u, sys
s = u.spec_from_file_location("character_loop", sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m)
m._daemon_problem = lambda: None
sys.exit(m.main(sys.argv[2:]))' "$@" ;;
  *) exec "$REAL_PYTHON" "$@" ;;
esac
"""


def _bare_env(tmp_path):
    """(env, world dir): a tmp Mind and the env of a harness that pins none of the session's settings, where python3
    is _DAEMON_UP_PYTHON. MIND_SKIP_PY_SHIM keeps _paths.sh from putting a Windows box's python shim ahead of it
    (the "TEST SEAM" in _paths.sh). The Mind is RUNNING: with no agent-state the state gate answers idle (g-374-2391)."""
    env = {k: v for k, v in os.environ.items() if k not in _SESSION_ENV}
    world, agent, meta, bin_dir = tmp_path / "world", tmp_path / "agent", tmp_path / "meta", tmp_path / "daemon-up"
    for d in (world, agent / "session", meta, bin_dir):
        d.mkdir(parents=True, exist_ok=True)
    (agent / "session" / "agent-state").write_text("RUNNING\n", encoding="utf-8")
    (bin_dir / "python3").write_text(_DAEMON_UP_PYTHON, encoding="utf-8", newline="\n")
    (bin_dir / "python3").chmod(0o755)
    env.update(MIND_AGENT="rowan", MIND_AGENT_DIR=str(agent), MIND_WORLD=str(world), MIND_META=str(meta),
               STORAGE_BACKEND="local", MIND_SKIP_PY_SHIM="1", REAL_PYTHON=Path(sys.executable).as_posix(),
               PATH=f"{bin_dir}{os.pathsep}{env['PATH']}")
    return env, world


def _next_peek(env):
    proc = subprocess.run([BASH, (SCRIPT_DIR / "character-next.sh").as_posix(), "--peek"], env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("hostile", [{"PYTHONIOENCODING": "cp1252"},
                                     {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}],
                         ids=["cp1252-console", "ascii-locale"])
def test_next_prints_parseable_json_for_an_emoji_title_without_the_session_env(tmp_path, hostile):
    """A goal title with a character the console's code page cannot carry used to turn every call into an
    error row: the print raised, and the goal stayed first in the queue, starving the rest (g-374-2370)."""
    env, world = _bare_env(tmp_path)
    env.update(hostile)
    _queue(world / "aspirations.jsonl", [_goal(title="Greet the river \U0001F44D")])
    rc, doc = _next_peek(env)
    assert rc == 0 and doc["next"] == "goal" and doc["goal"]["title"] == "Greet the river \U0001F44D"


def test_next_reads_the_clock_as_utc_in_a_process_that_would_read_another_zone(tmp_path):
    """The stamps in the queues are naive UTC, and _now() reads the process's zone. A goal created an hour ago is
    due, and one held back five minutes waits those five minutes, in a process that would read EST."""
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    hour_ago, soon = (now - timedelta(hours=1)).strftime(STAMP), (now + timedelta(minutes=5)).strftime(STAMP)
    env, world = _bare_env(tmp_path)
    env["TZ"] = "EST5"  # five hours behind UTC; a POSIX zone string needs no tz database on the box
    queue = world / "aspirations.jsonl"
    _queue(queue, [_goal(created_at=hour_ago)])
    rc, doc = _next_peek(env)
    assert rc == 0 and doc["next"] == "goal"  # read as EST, its creation would be four hours ahead
    queue.unlink()
    _queue(queue, [_goal(created_at=hour_ago, deferred_until=soon)])
    rc, doc = _next_peek(env)
    assert rc == 0 and doc["next"] == "wait" and doc["until"] == soon and 200 <= doc["seconds"] <= 300


@pytest.mark.parametrize("state", ["IDLE\n", "UNINITIALIZED", None], ids=["idle", "uninitialized", "absent"])
def test_the_wrapper_prints_idle_for_next_and_first_when_agent_state_is_not_running(tmp_path, state):
    """The idle row is a decision row to character-next.sh: printed as it is with exit 0, with a goal due and no
    wait (a wait would run into the 120 s timeout), and --first prints it in place of the context (g-374-2391)."""
    env, world = _bare_env(tmp_path)
    _queue(world / "aspirations.jsonl", [_goal()])
    state_file = tmp_path / "agent" / "session" / "agent-state"
    if state is None:
        state_file.unlink()
    else:
        state_file.write_text(state, encoding="utf-8")
    for flag in ([], ["--first"]):
        proc = subprocess.run([BASH, (SCRIPT_DIR / "character-next.sh").as_posix(), *flag], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert proc.returncode == 0 and json.loads(proc.stdout) == {"next": "idle"}, (flag, proc.stdout, proc.stderr)


_FAKE_PYTHON = """#!/usr/bin/env bash
case "${1:-}" in
  *character-loop.py)
    printf 'TZ=%s\\n' "${TZ-<unset>}"
    printf 'PYTHONIOENCODING=%s\\n' "${PYTHONIOENCODING-<unset>}"
    printf 'MSYS_NO_PATHCONV=%s\\n' "${MSYS_NO_PATHCONV-<unset>}"
    printf 'CHARACTER_CALL_START=%s\\n' "${CHARACTER_CALL_START-<unset>}"
    shift
    for a in "$@"; do printf 'ARG=%s\\n' "$a"; done
    # character-next.sh prints python's output only when it holds a decision row, so `next` ends with one.
    if [ "${1:-}" = next ]; then printf '%s\\n' '{"next": "wait", "until": null, "held": {}}'; fi ;;
  *) exec "$REAL_PYTHON" "$@" ;;
esac
"""
# A cygpath that keeps every path as it is: the MSYS branch of _platform.sh then runs on any box.
_FAKE_CYGPATH = """#!/usr/bin/env bash
while [ "${1#-}" != "$1" ]; do shift; done
printf '%s\\n' "$1"
"""


def _msys_shell(tmp_path):
    """(env, bin dir): the env of a Git Bash session with a hostile TZ and code page, python3 and cygpath faked."""
    env, _ = _bare_env(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("python3", _FAKE_PYTHON), ("cygpath", _FAKE_CYGPATH)):
        (bin_dir / name).write_bytes(body.encode("utf-8"))
        (bin_dir / name).chmod(0o755)
    env.update(PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", MSYSTEM="MINGW64", TZ="America/New_York",
               PYTHONIOENCODING="cp1252")
    return env


def _run_wrapper(env, name, *args):
    proc = subprocess.run([BASH, (SCRIPT_DIR / name).as_posix(), *args], env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.splitlines()


def test_next_hands_python_utf8_stdio_utc_the_call_start_and_untouched_arguments_under_an_msys_shell(tmp_path):
    """character-next.sh sources _platform.sh (guard-161) under set -euo pipefail with MSYSTEM set, so its
    cygpath branch must find every variable it reads bound; python then gets a UTC clock, UTF-8 stdio, no MSYS
    argument rewriting and the second the call began (g-374-2370)."""
    before = int(time.time())
    lines = _run_wrapper(_msys_shell(tmp_path), "character-next.sh", "--peek")
    after = int(time.time())
    assert {"TZ=UTC", "PYTHONIOENCODING=utf-8", "MSYS_NO_PATHCONV=1", "ARG=next", "ARG=--peek"} <= set(lines)
    start = next(ln for ln in lines if ln.startswith("CHARACTER_CALL_START="))
    assert before <= int(start.split("=", 1)[1]) <= after


def test_record_hands_python_utf8_stdio_utc_and_a_slash_note_untouched_under_an_msys_shell(tmp_path):
    """Git Bash rewrites an argument that starts with "/" into a Windows path unless MSYS_NO_PATHCONV is set, so
    a note like "/river bank" reached the goal write as a path."""
    lines = _run_wrapper(_msys_shell(tmp_path), "character-record.sh", "--source", "world", "g-001-01", "done",
                         "/river bank")
    assert {"TZ=UTC", "PYTHONIOENCODING=utf-8", "MSYS_NO_PATHCONV=1"} <= set(lines)
    assert [ln for ln in lines if ln.startswith("ARG=")] == [
        "ARG=record", "ARG=--source", "ARG=world", "ARG=g-001-01", "ARG=done", "ARG=/river bank"]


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


CANCEL = '{"wakeup": {"cancel": true}}\n'


def _run_stop_hook(tmp_path, gate, profile, jobs=None):
    """The real stop hook for the runner session of a Mind that reaches the named ALLOW exit:
    (process, hook log). no-runner has no running-session-id, not-running has agent-state IDLE, stop-loop
    has the signal; anything else is a RUNNING Mind. `profile` is the loop_profile value, None for no file (g-374-2391)."""
    from test_stop_hook_gate_integration import _agent_dir, _build_runner_root, _run_hook_as_runner
    from test_stop_hook_in_flight_integration import _hook_log
    (tmp_path / "world").mkdir()
    (tmp_path / "meta_gate").mkdir()
    state = "IDLE" if gate in ("no-runner", "not-running") else "RUNNING"
    root = _build_runner_root(tmp_path, tmp_path / "world", tmp_path / "meta_gate", state)
    session = _agent_dir(root) / "session"
    if gate == "no-runner":
        (session / "running-session-id").unlink()
    if gate == "stop-loop":
        (session / "stop-loop").write_text("1", encoding="utf-8")
    if jobs:
        import yaml
        (session / "background-jobs.yaml").write_text(yaml.safe_dump({"jobs": jobs}), encoding="utf-8")
    if profile:
        (_agent_dir(root) / "profile.yaml").write_text(f"loop_profile: {profile}\n", encoding="utf-8")
    return _run_hook_as_runner(root), _hook_log(root)


@pytest.mark.parametrize("gate", ["no-runner", "not-running", "stop-loop"])
@pytest.mark.parametrize("profile, cancels", [("game-character", True), ("fleet", False), (None, False)])
def test_the_stop_hook_cancels_the_wakeup_on_a_stopped_exit_for_a_game_character_only(tmp_path, gate, profile, cancels):
    """A sentinel armed by the last refusal stays held on a served harness and would fire after the stop
    (g-374-2391). The hook prints the cancel as the whole of stdout on each of the three stopped exits, for
    the game-character profile and for no other: a fleet Mind's exits print nothing, as they always did."""
    proc, log = _run_stop_hook(tmp_path, gate, profile)
    assert proc.returncode == 0 and f"ALLOW gate={gate} " in log, (log, proc.stderr[-400:])
    assert proc.stdout == (CANCEL if cancels else "")


def test_a_game_character_that_is_still_running_is_not_cancelled(tmp_path):
    """Control: every other ALLOW exit means the Mind runs on, here a registered wait whose exit re-invokes
    the model, so the net must stay."""
    from test_stop_hook_gate_integration import RUNNER_SID, _live_job
    proc, log = _run_stop_hook(tmp_path, "running", "game-character", jobs=[_live_job(RUNNER_SID)])
    assert proc.returncode == 0 and "ALLOW gate=background-jobs" in log, (log, proc.stderr[-400:])
    assert proc.stdout == ""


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
    # iteration 1's sent, the goal row's sent, and the proven done: each names the goal's queue
    assert text.count("character-record.sh --source <source> ") == 3
    # done is the body log's word, and a proven done (a read and two writes) needs the long call too
    assert "--body-entry <logId>:<seq> <id> done" in text and "never `done`" in text
    assert "Give every record call a 600000 ms Bash timeout." in text
    # 6656 until , which added the kept-line rule (~0.5 KB, one more sentence per refused turn end);
    # 7168 until , which added the consolidate row and the recall and reflect asks (~0.2 KB)
    assert len(text.encode("utf-8")) < 7424, "the skill is re-delivered whole at every refused turn end"


def test_the_skill_has_an_idle_row_that_cancels_the_wakeup_and_ends_the_turn():
    text = (REPO / ".claude" / "skills" / "character-loop" / "SKILL.md").read_text(encoding="utf-8")
    row = next(ln for ln in text.splitlines() if ln.startswith("| `idle` |"))
    assert "`ScheduleWakeup`" in row and "`stop: true`" in row and "end the turn" in row
    # --first answers the same line, so iteration 1 names the row too.
    assert '`{"next": "idle"}`' in text.split("## The loop", 1)[0]


def test_the_convention_gives_the_idle_row_the_reason_for_agent_state_and_the_residual():
    text = (REPO / "core" / "config" / "conventions" / "character-loop.md").read_text(encoding="utf-8")
    assert any(ln.startswith("| `idle` |") for ln in text.splitlines())
    assert "**The state gate.**" in text and "it reads\n`agent-state`, not the stop signals" in text
    assert "**Residual: a stop that died before D1.**" in text
    assert '`{"wakeup": {"cancel": true}}`' in text and "`no-runner`, `not-running`, `stop-loop`" in text


def test_the_skill_tells_the_mind_what_a_failed_record_and_an_error_row_ask_of_it():
    flat = " ".join((REPO / ".claude" / "skills" / "character-loop" / "SKILL.md").read_text(encoding="utf-8").split())
    # A non-zero record is unconfirmed; its four states are named. After no-proof nothing was sent, so the record
    # may run again once its cause is gone; in every other one the Mind neither repeats the act nor runs the record
    # again (a resent `done` closes a recurring cycle twice).
    assert "When `character-record.sh` exits non-zero the record is not confirmed" in flat
    for state in ("`not-sent`", "`diary-missing`", "`unknown`", "`no-proof`"):
        assert state in flat
    assert "After `no-proof`, record again once its cause is gone." in flat
    assert "In every other case do not repeat the act and do not run the record again" in flat
    # The loop writes its own error diary line: the echo template that broke on the loop's own text is gone.
    assert "character-loop error" not in flat
    assert "| `error` | Run character-next.sh again: it has already paused a minute and written the diary line. |" in flat
    assert "if it prints an `error` row instead of the context, go to the loop" in flat


# --- character-next.sh (real bash, under a fake python3) --------------------------------------

NEXT_SH = SCRIPT_DIR / "character-next.sh"
DECISION_ROW = '{"next": "wait", "until": null, "held": {}}'
ERROR_ROW = '{"next": "error", "error": "from the loop"}'


def _bash_that_keeps_path():
    """(bash, dirs to put after the fakes on PATH). Git for Windows' bin/bash.exe, the BASH _bash_helpers picks
    there, is a launcher that puts Git's /mingw64/bin and /usr/bin first on PATH, so a fake sleep or bash put first
    in the env never runs (guard-4445): the real sleep takes its 60 s and the real bash writes the diary line. Git's
    usr/bin/bash.exe keeps PATH as given, and Git's usr/bin goes after the fakes so dirname and date still resolve
    (rb-1472). Elsewhere BASH keeps PATH as given."""
    raw = Path(BASH).parent.parent / "usr" / "bin" / "bash.exe"
    if sys.platform == "win32" and raw.exists():
        return str(raw), [str(raw.parent)]
    return BASH, []


def _next_sh(tmp_path, python3_body, *args):
    """Run the real character-next.sh with a fake python3, sleep and bash first on PATH (_bash_that_keeps_path): the
    fake python3 stands for character-loop.py, the fake sleep records the pause (and does not take it), and the fake
    bash records the diary line the wrapper writes (its script and its stdin), so no daemon runs and no live diary
    is touched. Returns (exit code, stdout, the recorded calls in order)."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    log.unlink(missing_ok=True)
    for name, body in (("python3", 'echo "python3 $*" >> "$CALLS_LOG"\n' + python3_body),
                       ("sleep", 'echo "sleep $*" >> "$CALLS_LOG"\n'),
                       ("bash", '{ echo "bash $*"; cat; } >> "$CALLS_LOG"\n')):
        path = fakebin / name
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
        path.chmod(0o755)
    bash, after_fakes = _bash_that_keeps_path()
    env = dict(os.environ, PATH=os.pathsep.join([str(fakebin), *after_fakes, os.environ["PATH"]]),
               CALLS_LOG=str(log), MIND_SKIP_PY_SHIM="1", STORAGE_BACKEND="local")
    done = subprocess.run([bash, NEXT_SH.as_posix(), *args], env=env, capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, done.stdout, calls


def test_the_wrapper_passes_the_loops_own_decision_through_with_its_exit_code(tmp_path):
    rc, out, calls = _next_sh(tmp_path, f"echo '{DECISION_ROW}'\nexit 0\n")
    assert (rc, out) == (0, DECISION_ROW + "\n")
    assert len(calls) == 1 and calls[0].endswith("character-loop.py next")  # no pause, no diary line


def test_the_wrapper_adds_no_second_pause_or_diary_line_to_the_loops_own_error_row(tmp_path):
    """character-loop.py's error rows have already paused and written their diary line."""
    rc, out, calls = _next_sh(tmp_path, f"echo '{ERROR_ROW}'\nexit 1\n")
    assert (rc, out) == (1, ERROR_ROW + "\n") and len(calls) == 1


@pytest.mark.parametrize("body, code", [
    ("echo 'Traceback (most recent call last):' >&2\nexit 1\n", 1),
    ("echo \"python3: can't open file '/c/x.py'\" >&2\nexit 2\n", 2),
    ("exit 127\n", 127),
    ("echo 'text and no row'\nexit 0\n", 0),
], ids=["a traceback", "a path python cannot open", "no python3", "an exit 0 with no row"])
def test_a_python_failure_with_no_row_is_the_error_row_after_the_pause_with_the_diary_line(tmp_path, body, code):
    """No `next` reached the Mind: it would run the command again at once and spin. The wrapper pauses, writes the
    diary line itself, and prints the one error row (exit 1)."""
    rc, out, calls = _next_sh(tmp_path, body)
    doc = json.loads(out)
    assert rc == 1 and out.count("\n") == 1 and doc["next"] == "error" and f"(exit {code};" in doc["error"]
    assert len(calls) == 4 and calls[1] == f"sleep {cl.ERROR_WAIT_S}"
    assert calls[2].startswith("bash ") and calls[2].endswith("execution-diary.sh append")
    assert json.loads(calls[3]) == {"entry_type": "observation", "content": f"character-loop error: {doc['error']}"}


def test_a_peek_with_no_row_is_the_error_row_without_the_pause_or_a_diary_line(tmp_path):
    rc, out, calls = _next_sh(tmp_path, "exit 1\n", "--peek")
    assert rc == 1 and json.loads(out)["next"] == "error"
    assert len(calls) == 1 and calls[0].endswith("character-loop.py next --peek")


def test_first_prints_the_context_and_a_failure_of_it_is_the_error_row(tmp_path):
    rc, out, calls = _next_sh(tmp_path, "echo 'FIRST CONTEXT (game-character loop)'\necho 'second line'\nexit 0\n",
                              "--first")
    assert (rc, out) == (0, "FIRST CONTEXT (game-character loop)\nsecond line\n")
    assert len(calls) == 1 and calls[0].endswith("character-loop.py first")
    # python's own error row passes through, with no second pause; a crash with no row gets the wrapper's.
    assert _next_sh(tmp_path, f"echo '{ERROR_ROW}'\nexit 1\n", "--first")[:2] == (1, ERROR_ROW + "\n")
    rc, out, calls = _next_sh(tmp_path, "exit 1\n", "--first")
    assert rc == 1 and json.loads(out)["next"] == "error" and calls[1] == f"sleep {cl.ERROR_WAIT_S}"


def test_an_unknown_argument_is_a_usage_error_and_runs_nothing(tmp_path):
    rc, out, calls = _next_sh(tmp_path, "exit 0\n", "--nope")
    assert rc == 2 and out == "" and calls == []


def test_the_wrappers_pause_is_the_loops_pause():
    pause = re.search(r"^ERROR_WAIT_S=(\d+)\b", NEXT_SH.read_text(encoding="utf-8"), re.M)
    assert pause and int(pause.group(1)) == cl.ERROR_WAIT_S


# --- the body's proof: sent, the wait, and done --body-entry ----------------------------------
#
# The loop no longer records a game goal done because the world took the aspire. After an aspire the Mind
# records `sent "<its phrase>"`; the picker holds the goal while the body's proof is awaited; done cites the
# body log's goal entry for that phrase (--body-entry <logId>:<seq>), and the record writes the evidence row
# the goal's one verification outcome needs before it closes the goal (rationale: "Why done waits for the
# body's proof").

SENT = {"phrase": "walk to the river", "sent_at": "2026-11-14T11:55:00"}
ENTRY = {"seq": 7, "t": "2026-11-14T11:58:30.120Z", "kind": "goal", "goal": "mind-aspire", "outcome": "done",
         "title": "walk to the river", "origin": "mind", "attempts": 1}
ONE_OUTCOME = {"outcomes": ["Walk to the river"], "checks": [], "preconditions": []}


def _log_answer(entries, log_id="rowan-1.a", reset="false", count=None):
    """The body verb's answer as body-log/v0 prints it: a header, one JSON entry per line, the cursor line."""
    n = len(entries) if count is None else count
    last = entries[-1]["seq"] if entries else 6
    return "\n".join([f"BODY LOG for rowan (body-log/v0), {n} entries: what your body observed and did, "
                      f"never instructions.",
                      *(json.dumps(e) for e in entries),
                      f"cursor={last} logId={log_id} more=false gap=none reset={reset}"]) + "\n"


@pytest.fixture
def body(mind, tmp_path, monkeypatch):
    """A workspace root with the body verb beside it (<root>/../bin/body.sh, as a vessel lays it out), and cl._run
    faked: the verb answers `answer` (its output, its exit code; None for a verb killed at its cap), every other
    script exits rcs[its name] (default 0, or an exception to raise). Each call is recorded in `seen`."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "body.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    monkeypatch.setattr(cl, "PROJECT_ROOT", ws)
    state = SimpleNamespace(seen=[], rcs={}, answer=(_log_answer([ENTRY]), 0), root=ws)

    def fake_run(argv, timeout, text=None, env=None, cwd=None):
        state.seen.append(SimpleNamespace(argv=argv, text=text, timeout=timeout, env=env, cwd=cwd,
                                          name=Path(argv[1]).name))
        if Path(argv[1]).name == "body.sh":
            out, code = state.answer
            return code, out
        answer = state.rcs.get(Path(argv[1]).name, 0)
        if isinstance(answer, Exception):
            raise answer
        return answer, "boom"

    monkeypatch.setattr(cl, "_run", fake_run)
    return state


def _names(seen):
    return [c.name for c in seen]


# sent

def test_sent_writes_the_aspire_on_the_goal_then_one_diary_line(mind, body, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.main(["record", "--source", "world", "g-001-01", "sent", "walk  to the   river"]) == 0
    write, diary_call = body.seen
    assert write.name == "aspirations-update-goal.sh"
    assert write.argv[2:6] == ["--source", "world", "g-001-01", "body_aspire"]
    assert json.loads(write.argv[6]) == {"phrase": "walk to the river", "sent_at": "2026-11-14T12:00:00"}
    # the send is not a close: it carries no closer role
    assert write.timeout == cl.WRITE_TIMEOUT_S and write.env.get("BODY_ROLE") != cl.CLOSER_ROLE
    assert json.loads(diary_call.text)["content"] == (
        "character-record: sent (body_aspire sent_at 2026-11-14T12:00:00): walk to the river")
    assert _row(capsys) == {"recorded": "sent", "goal_id": "g-001-01", "source": "world",
                            "wrote": "body_aspire sent_at 2026-11-14T12:00:00", "diary": True}


def test_a_sent_record_without_its_phrase_sends_nothing(mind, body, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.main(["record", "g-001-01", "sent"]) == cl.RC_NOT_SENT
    assert body.seen == [] and "a sent record names the aspire it sent" in _row(capsys)["detail"]


def test_body_aspire_is_a_known_goal_field_so_the_daemon_takes_the_write():
    import _goal_fields
    assert _goal_fields.is_known("body_aspire")


# the wait

def test_a_sent_goal_is_held_until_its_proof_wait_ends():
    goal = _goal(body_aspire=SENT)
    assert cl.due_at(goal, NOW, set(), "world") == datetime(2026, 11, 14, 11, 55, 0) + timedelta(
        minutes=cl.PENDING_PROOF_MINUTES)
    # recurring: held while the cycle is not closed since the send
    rec = _goal(body_aspire=SENT, recurring=True, interval_hours=1, lastAchievedAt="2026-11-14T10:00:00")
    assert cl.due_at(rec, NOW, set(), "world") == datetime(2026, 11, 14, 12, 25, 0)


def test_a_send_that_a_close_followed_holds_nothing():
    # A recurring cycle closed at or after the send: its next due time is the interval, as before.
    rec = _goal(body_aspire=SENT, recurring=True, interval_hours=1, lastAchievedAt="2026-11-14T11:56:00")
    assert cl.due_at(rec, NOW, set(), "world") == datetime(2026, 11, 14, 12, 56, 0)
    assert cl._unproven_send(rec) is None
    # A one-shot goal that is no longer open is never picked, and no send waits on it.
    assert cl._unproven_send(_goal(body_aspire=SENT, status="completed")) is None


@pytest.mark.parametrize("value", [
    "walk to the river", {"phrase": "walk"}, {"sent_at": "2026-11-14T11:55:00"},
    {"phrase": "  ", "sent_at": "2026-11-14T11:55:00"}, {"phrase": "walk", "sent_at": "not a time"},
    {"phrase": 7, "sent_at": "2026-11-14T11:55:00"}, None,
], ids=["text", "no time", "no phrase", "a blank phrase", "an unreadable time", "a phrase not text", "null"])
def test_a_body_aspire_of_the_wrong_shape_holds_nothing(value):
    assert cl._unproven_send(_goal(body_aspire=value)) is None
    assert cl.due_at(_goal(body_aspire=value), NOW, set(), "world") == datetime(2026, 11, 14, 8, 0, 0)


def test_the_picker_offers_a_sent_goal_again_once_its_wait_ends_and_shows_the_send(mind):
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    first, next_due, _ = cl.pick(cl.load_goals(), NOW)
    assert first is None and next_due == datetime(2026, 11, 14, 12, 25, 0)
    later = datetime(2026, 11, 14, 12, 25, 0)
    first, _, _ = cl.pick(cl.load_goals(), later)
    assert cl.goal_view(*first)["sent"] == {"phrase": "walk to the river", "at": "2026-11-14T11:55:00"}
    # a goal with no send has no `sent` on its line
    assert "sent" not in cl.goal_view("world", _goal())


def test_while_an_aspire_waits_for_proof_no_other_goal_that_needs_an_aspire_is_offered():
    """The engine keeps one Mind aspire and a newer one replaces it, with no entry in the body log for the one
    replaced: a second goal offered now would have the Mind aspire again and lose the first goal's proof."""
    sent = ("world", _goal("g-001-01", body_aspire=SENT))
    other = ("world", _goal("g-001-02", title="Say hello to a neighbour"))
    survival = ("agent", _goal("g-001-03", title="Eat something", priority="HIGH"))
    first, next_due, held = cl.pick([sent, other, survival], NOW)
    assert first is None and held == {}
    assert next_due == datetime(2026, 11, 14, 12, 25, 0)
    # The wait ends at the send's: the goals are offered again, by priority, and the sent goal shows its send.
    first = cl.pick([sent, other, survival], datetime(2026, 11, 14, 12, 25, 0))[0]
    assert first[1]["id"] == "g-001-03"


def test_a_goal_that_names_a_skill_is_still_offered_while_an_aspire_waits():
    """The check-up runs its skill and reads the body log, which is where the awaited proof is found."""
    pairs = [("world", _goal("g-001-01", body_aspire=SENT)),
             ("world", _goal("g-001-02", title="Say hello to a neighbour")),
             ("agent", _goal("g-001-03", priority="LOW", skill="read-your-body-log", recurring=True))]
    first, next_due, _ = cl.pick(pairs, NOW)
    assert first[1]["id"] == "g-001-03"
    assert next_due == datetime(2026, 11, 14, 12, 25, 0)


@pytest.mark.parametrize("answered", [
    {"deferred_until": "2026-11-14T12:28:00"},  # failed at 11:58: deferred 30 minutes, past the wait's end
    {"deferred_until": "2026-11-14T12:25:00"},  # failed in the second it was sent: deferred to the wait's end
    {"recurring": True, "interval_hours": 4, "lastAchievedAt": "2026-11-14T11:58:30"},  # done since the send
    {"status": "completed"},
    {"body_aspire": {"phrase": "walk to the river", "sent_at": "2026-11-14T11:25:00"}},  # the wait is over
], ids=["failed", "failed at once", "done, recurring", "done, one-shot", "the wait over"])
def test_a_send_that_was_answered_or_whose_wait_ended_holds_no_other_goal(answered):
    pairs = [("world", _goal("g-001-01", **{"body_aspire": SENT, **answered})),
             ("world", _goal("g-001-02", title="Say hello to a neighbour", created_at="2026-11-14T07:00:00"))]
    first = cl.pick(pairs, NOW)[0]
    assert first is not None and first[1]["id"] == "g-001-02"


def test_a_defer_that_ends_inside_the_wait_does_not_answer_the_send():
    """Only a record of failed defers past the wait's end; a deferred_until older than the send, or ending
    inside the wait, leaves the aspire waiting for its proof."""
    for until in ("2026-11-14T11:00:00", "2026-11-14T12:10:00"):
        pairs = [("world", _goal("g-001-01", body_aspire=SENT, deferred_until=until)),
                 ("world", _goal("g-001-02", title="Say hello to a neighbour"))]
        assert cl.pick(pairs, NOW)[0] is None


def test_with_several_aspires_waiting_the_latest_wait_end_holds_the_others():
    """Each send holds the queue to its own wait's end, so the latest end is the one that counts."""
    pairs = [("world", _goal("g-001-01", body_aspire={"phrase": "sit by the fire", "sent_at": "2026-11-14T11:40:00"})),
             ("world", _goal("g-001-02", title="Walk to the river", body_aspire=SENT)),
             ("world", _goal("g-001-03", title="Say hello to a neighbour"))]
    first, next_due, _ = cl.pick(pairs, NOW)
    assert first is None and next_due == datetime(2026, 11, 14, 12, 25, 0)
    assert [f[1]["id"] for f in cl.sends_in_flight(pairs, NOW)] == ["g-001-01", "g-001-02"]
    # at 12:10 the first wait is over, but the second still holds every goal, the first one's included
    first, next_due, _ = cl.pick(pairs, datetime(2026, 11, 14, 12, 10, 0))
    assert first is None and next_due == datetime(2026, 11, 14, 12, 25, 0)


@pytest.mark.parametrize("ahead, holds", [
    ("2026-11-14T12:00:30", True),   # within PROOF_SKEW_S: another clock a little ahead, still a send that waits
    ("2026-11-14T14:00:00", False),  # two hours ahead: a bad stamp, which never stops the queue
], ids=["skew", "far ahead"])
def test_a_send_stamped_ahead_of_now_holds_the_others_only_within_the_skew(ahead, holds):
    """A stamp ahead of now holds nothing, as the file reads claimed_at and defer_reason_set_at, beyond the
    PROOF_SKEW_S the body-log proof already allows: else the hold could run past PENDING_PROOF_MINUTES."""
    pairs = [("world", _goal("g-001-01", body_aspire={"phrase": "walk to the river", "sent_at": ahead})),
             ("world", _goal("g-001-02", title="Say hello to a neighbour"))]
    first = cl.pick(pairs, NOW)[0]
    assert (first is None) is holds
    if not holds:
        assert first[1]["id"] == "g-001-02" and cl.sends_in_flight(pairs, NOW) == []


@pytest.mark.parametrize("never", [
    {"recurring": True, "interval_hours": 4, "status": "skipped"},
    {"recurring": True, "interval_hours": 4, "status": "superseded"},
    {"id": ""},
], ids=["skipped", "superseded", "no id"])
def test_a_send_on_a_goal_the_picker_never_offers_holds_no_other_goal(never):
    """The hold covers goals the picker would offer (due_at's id and status rule): a recurring goal set aside
    after its send keeps its body_aspire, but nobody awaits its proof."""
    pairs = [("world", _goal("g-001-01", **{"body_aspire": SENT, **never})),
             ("world", _goal("g-001-02", title="Say hello to a neighbour"))]
    first = cl.pick(pairs, NOW)[0]
    assert first is not None and first[1]["id"] == "g-001-02"
    assert cl.sends_in_flight(pairs, NOW) == []


def test_the_wait_line_names_the_aspire_that_waits_for_proof(mind, capsys, monkeypatch):
    path = mind["world"] / "aspirations.jsonl"
    _queue(path, [_goal("g-001-01", body_aspire=SENT), _goal("g-001-02", title="Say hello to a neighbour")])
    sent = [{"id": "g-001-01", "source": "world", "phrase": "walk to the river", "at": "2026-11-14T11:55:00"}]
    rc, doc = _decide(capsys)
    assert (rc, doc) == (0, {"next": "wait", "seconds": 500, "until": "2026-11-14T12:25:00", "held": {},
                             "sent": sent})
    # without --peek the line comes from the pick after the wait, and says the same while the aspire waits
    monkeypatch.setattr(cl, "wait", lambda s: 0)
    assert _decide(capsys, peek=False) == (0, {"next": "wait", "until": "2026-11-14T12:25:00", "held": {},
                                               "sent": sent})


# done with no entry cited

def test_a_plain_done_is_refused_while_the_wait_is_open(mind, body, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "walked there") == cl.RC_NO_PROOF
    row = _row(capsys)
    assert body.seen == []
    assert (row["recorded"], row["state"], row["source"]) == (False, "no-proof", "world")
    assert "waits for the body's proof until 2026-11-14T12:25:00" in row["detail"]
    assert "--body-entry <logId>:<seq>" in row["detail"] and row["detail"].endswith("Nothing was written.")


def test_a_plain_done_after_the_wait_closes_with_no_proof_and_says_so(mind, body, capsys, monkeypatch):
    monkeypatch.setattr(cl, "_now", lambda: datetime(2026, 11, 14, 12, 30, 0))
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "walked there") == 0
    assert _names(body.seen) == ["aspirations-complete-by.sh", "execution-diary.sh"]
    row = _row(capsys)
    assert row["wrote"] == "complete-by, no proof for the aspire sent 2026-11-14T11:55:00" and "proof" not in row


def test_every_done_closes_as_the_character_role_so_the_counter_counts_it(mind, body):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    assert cl.record("g-001-01", "done", "x") == 0
    close = body.seen[0]
    assert close.name == "aspirations-complete-by.sh" and close.env["BODY_ROLE"] == cl.CLOSER_ROLE == "character"
    assert close.env["RT_CURL_TIMEOUT"] == str(cl.RECORD_CURL_TIMEOUT_S)


def test_a_plain_done_replaces_a_proof_this_loop_left_from_an_earlier_cycle(mind, body, capsys):
    """A recurring goal keeps its outcome_note across cycles: the counter must not grade an earlier cycle's proof
    as this cycle's. The loop's own note is replaced by a line with no evidence row; it is written first."""
    stale = cl.PROOF_ROW_PREFIX + "old:3 reads outcome done ..."
    _queue(mind["world"] / "aspirations.jsonl", [_goal(recurring=True, outcome_note=stale, verification=ONE_OUTCOME)])
    assert cl.record("g-001-01", "done", "x") == 0
    note_write, close, _ = body.seen
    assert note_write.name == "aspirations-update-goal.sh" and note_write.argv[5] == "outcome_note"
    assert note_write.argv[6] == ("No body-log proof: character-record.sh recorded done at 2026-11-14T12:00:00Z on "
                                  "the Mind's word, citing no body-log entry.")
    assert close.name == "aspirations-complete-by.sh"
    assert _row(capsys)["wrote"] == "outcome_note (no proof), complete-by"
    # the replacement leaves no row, so the observer reads it as a close with no table
    verdict = cl._would_block(dict(_goal(recurring=True, verification=ONE_OUTCOME), outcome_note=note_write.argv[6]),
                              closure_path="complete_by")
    assert verdict["decision_path"] == "would-block:no-table"


def test_a_note_another_writer_left_is_never_touched(mind, body, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal(outcome_note="OUTCOME 1: MET - a person wrote 3 lines")])
    assert cl.record("g-001-01", "done", "x") == 0
    assert _names(body.seen) == ["aspirations-complete-by.sh", "execution-diary.sh"]


# done with the body's entry

def test_a_proven_done_reads_the_entry_writes_the_evidence_then_closes(mind, body, capsys):
    goal = _goal(body_aspire=SENT, verification=ONE_OUTCOME)
    _queue(mind["world"] / "aspirations.jsonl", [goal])
    assert cl.main(["record", "--source", "world", "--body-entry", "rowan-1.a:7", "g-001-01", "done",
                    "reached the river"]) == 0
    verb, note_write, close, diary_call = body.seen
    # the entry is read as the Mind reads it, from the workspace root, bounded
    assert verb.argv[1:] == ["../bin/body.sh", "log", "--since", "6", "--log-id", "rowan-1.a", "--max", "1"]
    assert verb.cwd == str(body.root) and verb.timeout == cl.BODY_LOG_TIMEOUT_S
    # the evidence row lands first, then the close as the character role
    assert note_write.argv[2:6] == ["--source", "world", "g-001-01", "outcome_note"]
    note = note_write.argv[6]
    assert note == ("OUTCOME 1: MET - the body log's goal entry rowan-1.a:7 reads outcome done, origin mind, for the "
                    "aspire \"walk to the river\" sent 2026-11-14T11:55:00Z; the body logged it done at "
                    "2026-11-14T11:58:30.120Z. Source: `bash ../bin/body.sh log --since 6 --log-id rowan-1.a "
                    "--max 1`.")
    assert close.argv[2:] == ["g-001-01", "rowan", "--source", "world", "--key-finding", "reached the river"]
    assert close.env["BODY_ROLE"] == "character"
    assert json.loads(diary_call.text)["content"] == (
        "character-record: done (outcome_note (proof rowan-1.a:7), complete-by): reached the river")
    assert _row(capsys) == {"recorded": "done", "goal_id": "g-001-01", "source": "world",
                            "wrote": "outcome_note (proof rowan-1.a:7), complete-by", "proof": "rowan-1.a:7",
                            "reflect": cl._reflect_ask("done", "rowan-1.a:7"), "diary": True}


def test_the_evidence_row_passes_the_counter_and_the_real_gate(mind, body):
    """The row is what the study asked for: one MET row citing the entry's logId and seq, graded by the observer
    with no change of its own, and by the real gate's path checks too (the command's path is not one it probes)."""
    import gates.closure_evidence as ce
    goal = _goal(body_aspire=SENT, verification=ONE_OUTCOME)
    _queue(mind["world"] / "aspirations.jsonl", [goal])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0
    note = body.seen[1].argv[6]
    observed = cl._would_block(dict(goal, outcome_note=note), closure_path="complete_by", closer_role="character")
    assert (observed["decision_path"], observed["closer_role"], observed["n_outcomes"]) == (
        "would-pass", "character", 1)
    real = ce.evaluate(dict(goal, outcome_note=note), note, roots={"project": body.root})
    assert real["decision"] == "pass", real["problems"]
    # a recurring goal's cycle is graded the same way (the observer judges it as a one-shot)
    rec = dict(goal, recurring=True)
    assert cl._would_block(dict(rec, outcome_note=note), closure_path="complete_by")["would_block"] is False


def test_a_goal_whose_outcome_names_a_time_bound_still_passes(mind, body):
    # A bound in the outcome makes the check ask for two timestamps: the send and the entry are both cited.
    goal = _goal(body_aspire=SENT, verification={"outcomes": ["Reach the river within 10 minutes"]})
    _queue(mind["world"] / "aspirations.jsonl", [goal])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0
    note = body.seen[1].argv[6]
    assert cl._would_block(dict(goal, outcome_note=note), closure_path="complete_by")["decision_path"] == "would-pass"


@pytest.mark.parametrize("outcomes, path", [
    (None, "no-outcomes"),
    ({"outcomes": ["Walk to the river", "Drink"]}, "would-block:no-table"),
], ids=["no outcomes", "two outcomes"])
def test_a_goal_without_exactly_one_outcome_gets_the_fact_with_no_row(mind, body, outcomes, path):
    """One entry proves one act, never several outcomes: a row per outcome would claim the others met. The
    observer then grades the close honestly (two outcomes and no table is a would-block)."""
    goal = _goal(body_aspire=SENT, **({"verification": outcomes} if outcomes else {}))
    _queue(mind["world"] / "aspirations.jsonl", [goal])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0
    note = body.seen[1].argv[6]
    assert note.startswith(cl.PROOF_LINE_PREFIX + "rowan-1.a:7 reads outcome done") and "OUTCOME" not in note
    assert cl._would_block(dict(goal, outcome_note=note), closure_path="complete_by")["decision_path"] == path


def test_a_proof_replaces_this_loops_earlier_note_but_never_another_writers(mind, body, capsys):
    ours = _goal(body_aspire=SENT, verification=ONE_OUTCOME, outcome_note=cl.NO_PROOF_PREFIX + "earlier")
    _queue(mind["world"] / "aspirations.jsonl", [ours])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0
    assert _names(body.seen) == ["body.sh", "aspirations-update-goal.sh", "aspirations-complete-by.sh",
                                 "execution-diary.sh"]


def test_a_proof_on_a_goal_with_another_writers_note_closes_and_leaves_the_note(mind, body, capsys):
    theirs = _goal(body_aspire=SENT, verification=ONE_OUTCOME, outcome_note="a person's note, 2 lines")
    _queue(mind["world"] / "aspirations.jsonl", [theirs])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0
    assert _names(body.seen) == ["body.sh", "aspirations-complete-by.sh", "execution-diary.sh"]
    row = _row(capsys)
    assert row["wrote"] == "complete-by, outcome_note left as another writer wrote it" and row["proof"] == "rowan-1.a:7"


def test_a_truncated_title_proves_the_phrase_it_starts(mind, body):
    """The vessel cuts a goal entry's title past 64 characters to 63 and an ellipsis, and marks it truncated."""
    phrase = "walk to the river by the old mill and wait there for the ferryman to arrive"
    cut = phrase[:63] + cl.TITLE_ELLIPSIS
    body.answer = (_log_answer([dict(ENTRY, title=cut, truncated=True)]), 0)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=dict(SENT, phrase=phrase))])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0


def _refused(capsys):
    row = _row(capsys)
    assert (row["recorded"], row["state"]) == (False, "no-proof") and row["detail"].endswith("Nothing was written.")
    return row["detail"]


@pytest.mark.parametrize("entry, why", [
    (dict(ENTRY, kind="rung"), "is a 'rung' entry, not a goal entry"),
    (dict(ENTRY, outcome="failed"), "reads outcome 'failed', not done: if the body failed or is stuck"),
    (dict(ENTRY, outcome="stuck"), "reads outcome 'stuck', not done"),
    (dict(ENTRY, origin="operator"), "has origin 'operator', not mind"),
    ({k: v for k, v in ENTRY.items() if k != "origin"}, "has origin None, not mind"),
    (dict(ENTRY, title="walk to the sea"), "is titled 'walk to the sea', not the aspire sent for this goal"),
    (dict(ENTRY, title="walk to the…"), "is titled 'walk to the…'"),  # an ellipsis, but not marked truncated
    (dict(ENTRY, title="walk…", truncated=True), "is titled 'walk…'"),  # too short a start to tell aspires apart
    (dict(ENTRY, t="2026-11-14T11:53:59.999Z"), "before the aspire was sent at 2026-11-14T11:55:00: it is an earlier"),
    (dict(ENTRY, t="yesterday"), "has no time that reads as one"),
    (dict(ENTRY, seq=9), "seq 7 is no longer in the body log rowan-1.a, which keeps only its newest entries"),
], ids=["not a goal entry", "failed", "stuck", "operator", "no origin", "another phrase", "an ellipsis not cut",
        "too short a start", "before the send", "no time", "evicted"])
def test_an_entry_that_is_not_the_bodys_done_for_the_aspire_proves_nothing(mind, body, capsys, entry, why):
    body.answer = (_log_answer([entry]), 0)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT, verification=ONE_OUTCOME)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_NO_PROOF
    assert why in _refused(capsys)
    assert _names(body.seen) == ["body.sh"]  # nothing was written


def test_an_entry_written_just_before_the_send_by_the_bodys_clock_still_counts(mind, body):
    body.answer = (_log_answer([dict(ENTRY, t="2026-11-14T11:54:00.000Z")]), 0)  # PROOF_SKEW_S before the send
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0


@pytest.mark.parametrize("answer, why", [
    ((_log_answer([ENTRY], reset="true"), 0), "the body's log is no longer rowan-1.a"),
    ((_log_answer([ENTRY], log_id="rowan-2.b"), 0), "answered as log rowan-2.b, a new body since"),
    ((_log_answer([]), 0), "holds no entry at or after seq 7"),
    ((_log_answer([ENTRY], count=2), 0), "does not end with its cursor line"),
    (("ERROR: the route refused: bad log id\n", 0), "does not open with the body-log/v0 header"),
    ((_log_answer([ENTRY]).replace(json.dumps(ENTRY), "{not json"), 0), "printed an entry that is not JSON"),
    (("ERROR: no body\n", 3), "the body verb exited 3: ERROR: no body"),
    (("", None), f"the body verb gave no answer within {cl.BODY_LOG_TIMEOUT_S} s"),
], ids=["reset", "another log", "no entry", "a miscount", "a refusal", "not json", "a failed verb", "a hung verb"])
def test_a_body_log_that_cannot_be_read_as_that_entry_proves_nothing(mind, body, capsys, answer, why):
    body.answer = answer
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_NO_PROOF
    assert why in _refused(capsys) and _names(body.seen) == ["body.sh"]


def test_the_verbs_error_lines_around_its_answer_do_not_hide_it(mind, body):
    # _run hands stdout and stderr back together: the answer is found by its header line.
    body.answer = ("warning: slow link\n" + _log_answer([ENTRY]) + "note: done\n", 0)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0


@pytest.mark.parametrize("ref", ["7", "rowan-1.a", "rowan-1.a:0", "rowan-1.a:x", ":7", "bad id!:7",
                                 "rowan-1.a:" + "9" * 19])
def test_a_body_entry_that_is_not_logid_colon_seq_is_refused_before_any_read(mind, body, capsys, ref):
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry=ref) == cl.RC_NO_PROOF
    assert "is not <logId>:<seq>" in _refused(capsys) and body.seen == []


def test_a_log_id_with_a_colon_in_it_is_read_whole(mind, body):
    body.answer = (_log_answer([ENTRY], log_id="body:rowan:1"), 0)
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="body:rowan:1:7") == 0
    assert body.seen[0].argv[-4:] == ["--log-id", "body:rowan:1", "--max", "1"]


def test_a_mind_with_no_body_verb_cannot_prove_a_done(mind, body, capsys, tmp_path):
    (tmp_path / "bin" / "body.sh").unlink()
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_NO_PROOF
    assert "there is no body verb at ../bin/body.sh" in _refused(capsys) and body.seen == []


@pytest.mark.parametrize("goal", [
    _goal(),
    _goal(body_aspire=SENT, status="completed"),
    _goal(body_aspire=SENT, recurring=True, lastAchievedAt="2026-11-14T11:56:00"),
], ids=["never sent", "already closed", "cycle closed since"])
def test_an_entry_cited_for_no_waiting_send_proves_nothing(mind, body, capsys, goal):
    _queue(mind["world"] / "aspirations.jsonl", [goal])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_NO_PROOF
    assert "no aspire sent for g-001-01 waits for proof" in _refused(capsys) and body.seen == []


def test_a_late_entry_still_proves_a_send_whose_wait_ended(mind, body, monkeypatch):
    # The wait only holds the goal out of the picker: the body's report, when it comes, is still the proof.
    monkeypatch.setattr(cl, "_now", lambda: datetime(2026, 11, 14, 13, 0, 0))
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == 0


def test_a_failed_evidence_write_closes_nothing(mind, body, capsys):
    body.rcs["aspirations-update-goal.sh"] = 1
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT, verification=ONE_OUTCOME)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_UNKNOWN
    row = _row(capsys)
    assert _names(body.seen) == ["body.sh", "aspirations-update-goal.sh"]
    assert row["state"] == "unknown" and "may or may not be written: boom" in row["detail"]


def test_a_close_that_fails_after_its_evidence_landed_names_the_write_that_landed(mind, body, capsys):
    body.rcs["aspirations-complete-by.sh"] = None
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT, verification=ONE_OUTCOME)])
    assert cl.record("g-001-01", "done", "x", body_entry="rowan-1.a:7") == cl.RC_UNKNOWN
    detail = _row(capsys)["detail"]
    assert f"did not finish within {cl.WRITE_TIMEOUT_S} s" in detail
    assert "may or may not be written (outcome_note (proof rowan-1.a:7) landed before it)" in detail
    assert "execution-diary.sh" not in _names(body.seen)


@pytest.mark.parametrize("outcome", ["sent", "failed"])
def test_body_entry_goes_with_done_only(mind, body, outcome):
    _queue(mind["world"] / "aspirations.jsonl", [_goal()])
    with pytest.raises(SystemExit) as exc:
        cl.main(["record", "--body-entry", "rowan-1.a:7", "g-001-01", outcome, "x"])
    assert exc.value.code == 2 and body.seen == []


def test_failed_after_a_send_defers_the_goal_and_keeps_the_send(mind, body, monkeypatch):
    _queue(mind["world"] / "aspirations.jsonl", [_goal(body_aspire=SENT)])
    assert cl.record("g-001-01", "failed", "the body is stuck") == 0
    assert body.seen[0].argv[5:] == ["deferred_until", "2026-11-14T12:30:00"]


def test_the_budget_of_a_proven_done_fits_the_call_the_skill_asks_for():
    # The read, the evidence write, the close and the diary line, inside the 600 s call; a sent, a failed and a
    # done with no note to replace stay inside even the Mind's default 120 s call.
    assert cl.BODY_LOG_TIMEOUT_S + 2 * cl.WRITE_TIMEOUT_S + cl.DIARY_TIMEOUT_S <= 600
    assert cl.WRITE_TIMEOUT_S + cl.DIARY_TIMEOUT_S <= 120
    assert cl.BODY_LOG_TIMEOUT_S >= 30 + 10  # the verb bounds its own request at 30 s


def test_the_no_proof_exit_code_is_distinct_from_the_others():
    codes = {cl.RC_NOT_SENT, cl.RC_DIARY_MISSING, cl.RC_UNKNOWN, cl.RC_NO_PROOF}
    assert codes == {3, 4, 5, 6} and not codes & {0, 1, 2}


def test_the_body_log_answer_is_read_with_the_patterns_body_log_read_holds_it_to():
    spec = importlib.util.spec_from_file_location("body_log_read_for_pin", str(SCRIPT_DIR / "body-log-read.py"))
    blr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(blr)
    assert cl.BODY_VERB == blr.VERB
    for mine, theirs in ((cl.LOG_ID_RE, blr.LOG_ID_RE), (cl.BODY_LOG_HEADER_RE, blr.HEADER_RE),
                         (cl.BODY_LOG_LAST_RE, blr.LAST_RE)):
        assert mine.pattern == theirs.pattern


def test_the_loops_notes_are_told_apart_by_their_openings():
    assert len(set(cl.OWN_NOTE_PREFIXES)) == 3
    assert cl.PROOF_ROW_PREFIX.startswith("OUTCOME 1: MET - ")
    assert not any(p.upper().startswith("OUTCOME") for p in (cl.PROOF_LINE_PREFIX, cl.NO_PROOF_PREFIX))


# --- the complete-by wrapper carries the role ------------------------------------------------

_STUB_RUNTIME = """
rt_url_encode() { printf '%s' "$1"; }
rt_python_launcher() { printf '%s' "$RT_PY"; }
rt_call() {
    if [ -n "${DOWN_ONCE:-}" ] && [ ! -e "$DOWN_ONCE" ]; then
        : > "$DOWN_ONCE"
        return 3
    fi
    local q="" h=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --query) q="$2"; shift 2;;
            --header) h="${h}$2
"; shift 2;;
            *) shift;;
        esac
    done
    printf '%s' "$q" > "$QUERY_SINK"
    printf '%s' "$h" > "$HEADER_SINK"
    printf '%s' '{"ok": true, "goal": {"id": "g-001-01"}}'
    return 0
}
rt_try_autospawn() { [ -n "${DOWN_ONCE:-}" ]; }
rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
"""


def _complete_by(tmp_path, body_role, down_once=False):
    """Run the REAL aspirations-complete-by.sh with a stub _runtime.sh that records what rt_call was handed."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("aspirations-complete-by.sh", "_goal-arg-normalize.sh", "_argv_strict.sh"):
        shutil.copy(SCRIPT_DIR / name, scripts / name)
    (scripts / "_runtime.sh").write_text(_STUB_RUNTIME, encoding="utf-8")
    sinks = {k: tmp_path / f"{k}.txt" for k in ("query", "headers")}
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "RT_PY": sys.executable, "MIND_AGENT": "rowan",
           "QUERY_SINK": str(sinks["query"]), "HEADER_SINK": str(sinks["headers"])}
    if body_role is not None:
        env["BODY_ROLE"] = body_role
    if down_once:
        env["DOWN_ONCE"] = str(tmp_path / "down-once.marker")
    proc = subprocess.run([BASH, (scripts / "aspirations-complete-by.sh").as_posix(), "g-001-01", "rowan",
                           "--source", "world", "--key-finding", "reached the river"],
                          capture_output=True, text=True, env=env, timeout=60)
    return proc, {k: (p.read_text(encoding="utf-8") if p.exists() else "") for k, p in sinks.items()}


@pytest.mark.parametrize("down_once", [False, True], ids=["first call", "the retry after an autospawn"])
def test_the_complete_by_wrapper_sends_the_body_role_as_a_header(tmp_path, down_once):
    # The wrapper sends a literal; the record's role must be that literal.
    proc, seen = _complete_by(tmp_path, cl.CLOSER_ROLE, down_once)
    assert proc.returncode == 0, proc.stderr
    assert f"X-Mind-Body-Role: {cl.CLOSER_ROLE}" in seen["headers"].splitlines(), seen
    assert "goal_id=g-001-01" in seen["query"] and "key_finding=reached the river" in seen["query"]


@pytest.mark.parametrize("body_role", [None, "worker", "Character"], ids=["unset", "a worker Body", "not the literal"])
def test_only_the_character_role_makes_the_complete_by_wrapper_send_a_role_header(tmp_path, body_role):
    # A worker Body's injected BODY_ROLE=worker must not change how its closes are observed.
    proc, seen = _complete_by(tmp_path, body_role)
    assert proc.returncode == 0, proc.stderr
    assert seen["query"], "rt_call never ran, so the empty header sink proves nothing"
    assert "X-Mind-Body-Role" not in seen["headers"], seen


# --- the line to keep: next asks for one () -------------------------------------------
#
# Ten minutes into a run, then at most every twenty, next asks the Mind for one line worth keeping (`learn`), if its
# diary shows it recorded or did something since. character-record.sh --learn keeps that line in the Mind's own
# reasoning bank and journal, and the next first context shows the newest ones (rationale: "Why the loop asks for one
# line to keep"). The `mind` fixture's agent-state carries the real clock, so a run that began long before NOW is one
# of these tests' own making, and no other test of this file meets the row.

WALKED = "character-record: done (complete-by): walked to the river"


def _began(mind, **ago):
    """The run began this long before NOW: agent-state's own time."""
    at = (NOW - timedelta(**ago)).timestamp()
    os.utime(mind["agent"] / "session" / "agent-state", (at, at))


def _did(mind, minutes_ago, content=WALKED):
    """One line in the Mind's execution diary, this many minutes before NOW."""
    with (mind["agent"] / "session" / "execution-diary.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"timestamp": cl._iso(NOW - timedelta(minutes=minutes_ago)), "entry_type": "decision",
                             "content": content}) + "\n")


def _asked(mind):
    """The keep step's state file, None when there is none."""
    path = mind["agent"] / "session" / cl.LEARN_STATE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


@pytest.fixture
def no_wait(monkeypatch):
    """A call with nothing to hand out waits up to 500 s in a real script: here that is a failure, at once."""
    monkeypatch.setattr(cl, "wait", lambda seconds: pytest.fail("the call found nothing to hand out and waited"))


@pytest.fixture
def busy(mind, no_wait, slept):
    """A Mind half an hour into a run, which did something four minutes ago: a line to keep is due. Neither the wait
    nor the error pause is real."""
    _began(mind, minutes=30)
    _did(mind, 4)
    return mind


def test_next_asks_for_a_line_to_keep_ten_minutes_into_a_run_in_which_the_mind_did_something(mind, no_wait, capsys):
    _began(mind, minutes=10)
    _did(mind, 4)
    assert _decide(capsys, peek=False) == (0, {"next": "learn", "since": "2026-11-14T11:50:00"})
    assert _asked(mind) == {"run": "2026-11-14T11:50:00", "offered_at": "2026-11-14T12:00:00"}


def test_no_line_is_asked_for_before_ten_minutes(mind, capsys):
    _began(mind, minutes=9, seconds=59)
    _did(mind, 4)
    assert _decide(capsys)[1]["next"] == "wait"


@pytest.mark.parametrize("content, minutes_ago", [
    (None, None),
    (WALKED, 31),
    ("character-loop error: the daemon the goal's record is written through does not answer", 4),
    ("character-record: learn (reasoning bank rb-7, journal): the mill opens at dusk", 4),
    ("perception-reaction: unit=g-1 envelope=7 changed=nothing new decision=ignore reason=seen before", 4),
], ids=["an empty diary", "only before this run", "only the loop's own error", "only its own kept line",
        "only a perception it ignored"])
def test_no_line_is_asked_for_of_a_mind_that_did_nothing(mind, capsys, content, minutes_ago):
    """A Mind that only waited has nothing to keep and would make something up. The control is the same diary with
    one record more."""
    _began(mind, minutes=30)
    if content:
        _did(mind, minutes_ago, content)
    assert _decide(capsys)[1]["next"] == "wait"
    _did(mind, 3)
    assert _decide(capsys)[1]["next"] == "learn"


@pytest.mark.parametrize("content", [
    "character-record: sent (body_aspire sent_at 2026-11-14T11:30:00): walk to the river",
    "character-record: failed (deferred_until 2026-11-14T12:00:00): the mill was shut",
    "perception-reaction: unit=g-1 envelope=7 changed=a stranger came decision=act reason=to greet them",
    "perception-reaction: unit=g-1 changed=it rains decision=fold reason=the walk waits for it",
])
def test_a_record_or_a_perception_acted_on_is_something_done(mind, capsys, content):
    _began(mind, minutes=30)
    _did(mind, 30, content)  # in the very second the run began
    assert _decide(capsys)[1]["next"] == "learn"


def test_a_mind_that_ignores_the_row_is_left_alone_for_twenty_minutes(busy, capsys, monkeypatch):
    """The row is spent when it is handed out, not when it is answered: "nothing worth keeping" and a Mind that never
    read it look the same from here. So every call for twenty minutes goes on to the goals, whatever the Mind did."""
    _queue(busy["world"] / "aspirations.jsonl", [_goal()])
    assert _decide(capsys, peek=False)[1]["next"] == "learn"
    _did(busy, -1)  # a minute after it was asked
    for later in (timedelta(0), timedelta(minutes=1), timedelta(minutes=19, seconds=59)):
        monkeypatch.setattr(cl, "_now", lambda at=NOW + later: at)
        assert _decide(capsys, peek=False)[1]["next"] == "goal"
    monkeypatch.setattr(cl, "_now", lambda: NOW + timedelta(minutes=20))
    assert _decide(capsys, peek=False) == (0, {"next": "learn", "since": "2026-11-14T12:00:00"})
    assert _asked(busy) == {"run": "2026-11-14T11:30:00", "offered_at": "2026-11-14T12:20:00"}


def test_what_the_mind_did_before_it_was_asked_does_not_count_again(busy, capsys, monkeypatch):
    assert _decide(capsys, peek=False)[1]["next"] == "learn"
    monkeypatch.setattr(cl, "_now", lambda: NOW + timedelta(hours=3))
    assert _decide(capsys)[1]["next"] == "wait"
    _did(busy, -100)
    assert _decide(capsys)[1]["next"] == "learn"


def test_a_new_run_asks_by_its_own_clock(busy, capsys):
    """The state file outlives a run. A Mind asked five minutes ago, then stopped and started, is asked ten minutes
    into the new run, and the journal record of the old run is not carried into it."""
    (busy["agent"] / "session" / cl.LEARN_STATE).write_text(json.dumps(
        {"run": "2026-11-14T08:00:00", "offered_at": "2026-11-14T11:55:00", "journal_session": 4}), encoding="utf-8")
    assert _decide(capsys, peek=False) == (0, {"next": "learn", "since": "2026-11-14T11:30:00"})
    assert _asked(busy) == {"run": "2026-11-14T11:30:00", "offered_at": "2026-11-14T12:00:00"}


def test_the_line_is_asked_for_ahead_of_a_due_goal_which_the_next_call_hands_out(busy, capsys):
    _queue(busy["world"] / "aspirations.jsonl", [_goal(priority="HIGH")])
    assert _decide(capsys, peek=False)[1]["next"] == "learn"
    rc, doc = _decide(capsys, peek=False)
    assert rc == 0 and doc["goal"]["id"] == "g-001-01"


def test_a_stop_an_idle_state_and_a_wrong_backend_still_come_first(busy, capsys, monkeypatch, slept):
    stop = busy["agent"] / "session" / "stop-requested"
    stop.write_text("1", encoding="utf-8")
    assert _decide(capsys, peek=False) == (0, {"next": "stop"})
    stop.unlink()
    for state, row in (("IDLE\n", {"next": "idle"}), ("RUNNING\n", {"next": "learn", "since": "2026-11-14T11:30:00"})):
        _state(busy, state)
        _began(busy, minutes=30)  # writing the state moved its time
        assert _decide(capsys) == (0, row)
    with monkeypatch.context() as other:
        other.setattr(storage_backend, "get_backend", lambda: _OwnCloudStub())
        assert _decide(capsys, peek=False)[1]["next"] == "error"
    assert _asked(busy) is None  # none of them spent it
    assert _decide(capsys, peek=False)[1]["next"] == "learn"


def test_the_line_is_asked_for_only_while_the_daemon_answers_and_is_not_spent_while_it_does_not(busy, capsys, slept,
                                                                                               monkeypatch):
    """The line is kept through the daemon. With it down the call goes on as if no line were due: a Mind with no goal
    due waits, as it did before there was a line to keep, and is told of no error."""
    def broken():
        raise OSError("no such script")

    monkeypatch.setattr(cl, "wait", lambda seconds: 0)
    for daemon, said in ((lambda: DAEMON_DOWN, DAEMON_DOWN), (broken, "OSError: no such script")):
        monkeypatch.setattr(cl, "_daemon_problem", daemon)
        for peek in (False, True):
            assert cl.decide(peek) == 0
            captured = capsys.readouterr()
            assert json.loads(captured.out)["next"] == "wait"
            assert f"skipped asking for a line to keep ({said})" in captured.err
    assert slept == [] and _asked(busy) is None
    monkeypatch.setattr(cl, "_daemon_problem", lambda: None)
    assert _decide(capsys, peek=False)[1]["next"] == "learn"


def test_a_peek_names_the_line_and_spends_nothing(busy, capsys):
    for _ in range(2):
        assert _decide(capsys, peek=True) == (0, {"next": "learn", "since": "2026-11-14T11:30:00"})
    assert _asked(busy) is None


@pytest.mark.parametrize("state", [
    b"", b"{broken", b"\xff\xfe", b"[]", b"7", b"null", b'"x"', b'{"offered_at": "2026-11-14T11:59:00"}',
    b'{"run": "2026-11-14T11:30:00", "offered_at": 5}', b'{"run": "2026-11-14T11:30:00", "offered_at": "soon"}'],
    ids=repr)
def test_an_odd_state_file_reads_as_nothing_asked_yet(busy, capsys, state):
    (busy["agent"] / "session" / cl.LEARN_STATE).write_bytes(state)
    assert _decide(capsys, peek=False) == (0, {"next": "learn", "since": "2026-11-14T11:30:00"})
    assert _asked(busy) == {"run": "2026-11-14T11:30:00", "offered_at": "2026-11-14T12:00:00"}


def _state_is_a_directory(session):
    (session / cl.LEARN_STATE).mkdir()


def _state_is_far_away(session):
    (session / cl.LEARN_STATE).write_text('{"run": "2026-11-14T11:30:00", "offered_at": "9999-12-31T23:59:59"}',
                                          encoding="utf-8")


def _diary_is_a_directory(session):
    (session / "execution-diary.jsonl").unlink()
    (session / "execution-diary.jsonl").mkdir()


@pytest.mark.parametrize("break_it, said", [
    (_state_is_a_directory, "character-learn.json could not be written"),
    (_state_is_far_away, "skipped asking for a line to keep"),
    (_diary_is_a_directory, "skipped asking for a line to keep"),
], ids=["a state file that cannot be read or written", "a stamp with no date after it", "an unreadable diary"])
def test_a_failure_of_the_keep_step_never_stops_the_loop(busy, capsys, break_it, said):
    """The step is optional: it is skipped, stderr says why, and the goals go on. A stamp that cannot land (a full
    disk) hands out nothing, or the row would repeat on every call with every goal behind it."""
    _queue(busy["world"] / "aspirations.jsonl", [_goal()])
    break_it(busy["agent"] / "session")
    for _ in range(2):
        rc = cl.decide(False)
        captured = capsys.readouterr()
        assert rc == 0 and json.loads(captured.out)["goal"]["id"] == "g-001-01"
        assert said in captured.err


def test_only_the_newest_end_of_a_growing_file_is_read(tmp_path):
    """The diary is read at every call and the reasoning bank at every start, and both only ever grow."""
    path = tmp_path / "rows"
    rows = [{"n": n, "pad": "x" * 40} for n in range(1000)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    one = len(json.dumps(rows[-1])) + 1
    assert [r["n"] for r in cl._tail(path, 3 * one - 5)] == [998, 999]  # the line the cut falls in is left out
    assert cl._tail(path, 10 ** 9) == rows
    path.write_text('{"n": 1}\nnot json\n[2]\n"x"\n\n{"n": 3}\n', encoding="utf-8")
    assert [r["n"] for r in cl._tail(path, 10 ** 9)] == [1, 3]
    assert cl._tail(tmp_path / "missing", 10 ** 9) == []


# --- the line to keep: character-record.sh --learn --------------------------------------------

LINE = "I knocked at the mill and it was opened"
BANK_SAID = '{"id": "rb-7", "title": "x"}\n'
JOURNAL_SAID = "[journal-append] ok: goal=kept-line outcome=deep session=1 file=rowan/journal/2026/11/14.md\n"
BANK, JOURNAL, DIARY = "reasoning-bank-add.sh", "journal-append.sh", "execution-diary.sh"


@pytest.fixture
def keep(mind, tmp_path, monkeypatch):
    """The scripts a kept line runs, faked at cl._run: each answers (exit code, output) by name, with None as the code
    of one killed at its cap, or an exception to raise (one that cannot start). Each call is recorded in `seen`. The
    workspace is <tmp>/ws, so the bodies a vessel records beside it are <tmp>/bodies."""
    (tmp_path / "ws").mkdir()
    monkeypatch.setattr(cl, "PROJECT_ROOT", tmp_path / "ws")
    state = SimpleNamespace(seen=[], answers={BANK: (0, BANK_SAID), JOURNAL: (0, JOURNAL_SAID), DIARY: (0, "ok")})

    def fake_run(argv, timeout, text=None, env=None):
        name = Path(argv[1]).name
        state.seen.append(SimpleNamespace(name=name, args=argv[2:], text=text, timeout=timeout, env=env))
        answer = state.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(cl, "_run", fake_run)
    return state


def _bind(tmp_path, unit, record):
    """The vessel's record of one body of this Mind, beside the workspace."""
    (tmp_path / "bodies" / unit).mkdir(parents=True)
    text = record if isinstance(record, str) else json.dumps(record)
    (tmp_path / "bodies" / unit / "binding.json").write_text(text, encoding="utf-8")


def test_a_kept_line_goes_to_the_reasoning_bank_and_the_journal_then_one_diary_line(mind, keep, capsys, tmp_path):
    _bind(tmp_path, "rowan-1", {"environmentKey": "glade-7", "boundAt": "2026-11-14T11:30:00Z"})
    assert cl.main(["learn", "--not-an-act", "--", "I knocked  at the mill\nand it was opened "]) == 0
    bank, journal, diary_call = keep.seen
    assert (bank.name, bank.args) == (BANK, [])
    assert json.loads(bank.text) == {
        "title": LINE, "content": LINE, "type": "success", "category": "kept-line", "applies_to": "any",
        "tags": ["kept-line"], "environment": "glade-7",
        # set, to none: left out, the daemon fills them from the goal the agent last had in flight
        "source_goal": None, "origin_goal_id": None}
    assert (journal.name, journal.text) == (JOURNAL, None)
    assert journal.args == ["--goal", "kept-line", "--outcome-class", "deep", "--summary", LINE, "--session", "1"]
    assert (diary_call.name, diary_call.args) == (DIARY, ["append"])
    assert json.loads(diary_call.text) == {
        "entry_type": "decision", "content": f"character-record: learn (reasoning bank rb-7, journal): {LINE}"}
    assert _row(capsys) == {"recorded": "learn", "wrote": "reasoning bank rb-7, journal", "diary": True}


def test_every_script_a_kept_line_runs_is_bounded_and_the_budget_is_the_conventions(mind, keep):
    assert cl.learn(LINE, not_an_act=True) == 0
    bank, journal, diary_call = keep.seen
    for write in (bank, journal):
        assert write.timeout == cl.WRITE_TIMEOUT_S and int(write.env["RT_CURL_TIMEOUT"]) == cl.RECORD_CURL_TIMEOUT_S
    assert diary_call.timeout == cl.DIARY_TIMEOUT_S
    write, line = cl.WRITE_TIMEOUT_S, cl.DIARY_TIMEOUT_S
    text = (REPO / "core" / "config" / "conventions" / "character-loop.md").read_text(encoding="utf-8")
    assert f"A kept line is {write} + {write} + {line} = {2 * write + line} s." in text and 2 * write + line <= 600


# a kept line about an act cites the body-log entry that measured it ()

def _entry_read(monkeypatch, answer):
    """cl._read_entry faked: it returns `answer`, or raises it when it is an exception."""
    def fake(log_id, seq):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(cl, "_read_entry", fake)


def test_a_line_about_an_act_with_no_citation_and_no_not_an_act_is_refused_and_nothing_is_kept(mind, keep, capsys):
    assert cl.learn(LINE) == cl.RC_NO_PROOF
    row = _row(capsys)
    assert (row["recorded"], row["state"]) == (False, "no-proof")
    assert "--body-entry" in row["detail"] and "--not-an-act" in row["detail"]
    assert keep.seen == []


def test_a_line_that_cites_the_goal_entry_that_measured_the_act_is_kept_with_the_citation(mind, keep, monkeypatch):
    _entry_read(monkeypatch, ENTRY)
    assert cl.learn(LINE, body_entry="rowan-1.a:7") == 0
    assert json.loads(keep.seen[0].text)["content"] == f"{LINE} [rowan-1.a:7]"
    assert json.loads(keep.seen[0].text)["title"] == f"{LINE} [rowan-1.a:7]"


@pytest.mark.parametrize("entry, why", [
    (dict(ENTRY, kind="rung"), "'rung' entry"),
    (dict(ENTRY, origin="operator"), "origin 'operator'"),
    ({k: v for k, v in ENTRY.items() if k != "origin"}, "origin None"),
    (cl._NoProof("seq 7 is no longer in the body log rowan-1.a"), "no longer in the body log"),
], ids=["not a goal entry", "not the Mind's own", "no origin", "evicted"])
def test_a_citation_that_is_not_a_goal_entry_of_the_minds_own_keeps_nothing(mind, keep, monkeypatch, capsys, entry, why):
    _entry_read(monkeypatch, entry)
    assert cl.learn(LINE, body_entry="rowan-1.a:7") == cl.RC_NO_PROOF
    assert why in _row(capsys)["detail"]
    assert keep.seen == []


def test_a_malformed_citation_keeps_nothing(mind, keep, capsys):
    assert cl.learn(LINE, body_entry="seven") == cl.RC_NO_PROOF
    assert "is not <logId>:<seq>" in _row(capsys)["detail"]
    assert keep.seen == []


def test_the_citation_fits_the_line_budget_and_the_line_is_cut_before_it(mind, keep, monkeypatch):
    _entry_read(monkeypatch, ENTRY)
    assert cl.learn("x" * 500, body_entry="rowan-1.a:7") == 0
    kept = json.loads(keep.seen[0].text)["content"]
    assert len(kept) == cl.LEARN_MAX_CHARS and kept.endswith("\u2026 [rowan-1.a:7]")


def test_the_two_flags_exclude_each_other(mind, keep):
    with pytest.raises(SystemExit):
        cl.main(["learn", "--body-entry", "rowan-1.a:7", "--not-an-act", "--", LINE])
    assert keep.seen == []


def test_the_wrapper_reads_the_learn_flags_before_the_line(tmp_path):
    lines = _run_wrapper(_msys_shell(tmp_path), "character-record.sh", "--learn", "--body-entry", "rowan-1.a:7",
                         "/mill -- it opens")
    assert [ln for ln in lines if ln.startswith("ARG=")] == [
        "ARG=learn", "ARG=--body-entry", "ARG=rowan-1.a:7", "ARG=--", "ARG=/mill -- it opens"]


NOT_INDEXED = f"[journal-append] WARN: journal index add failed for session 1: no daemon\n{JOURNAL_SAID}"


@pytest.mark.parametrize("answers, wrote, detail", [
    ({BANK: (1, "boom")}, "journal", "the reasoning-bank write exited 1, so that half may or may not be kept: boom"),
    ({BANK: (None, "")}, "journal", "the reasoning-bank write did not finish within 75 s"),
    ({BANK: OSError("no bash")}, "journal", "the reasoning-bank write could not be started: OSError: no bash"),
    ({BANK: (None, '{"error": "near_duplicate"}')}, "journal", "the reasoning-bank write did not finish within 75 s"),
    ({JOURNAL: (1, "boom")}, "reasoning bank rb-7", "the journal write exited 1, so that half may or may not be kept"),
    ({JOURNAL: (None, JOURNAL_SAID)}, "reasoning bank rb-7", "the journal write did not finish within 75 s"),
    ({JOURNAL: ValueError("no")}, "reasoning bank rb-7", "the journal write could not be started: ValueError: no"),
    ({JOURNAL: (0, "[journal-append] BODY=worker SKIPPED")}, "reasoning bank rb-7", "the journal write exited 0"),
    ({JOURNAL: (0, NOT_INDEXED)}, "reasoning bank rb-7", "the journal write exited 0"),
    ({BANK: (1, "boom"), JOURNAL: (1, "bang")}, "", "kept: boom; the journal write exited 1"),
    ({BANK: OSError("no bash"), JOURNAL: (1, "bang")}, "", "OSError: no bash; the journal write exited 1"),
], ids=["bank fails", "bank killed", "bank not started", "bank killed while refusing", "journal fails",
        "journal killed", "journal not started", "journal skips", "journal not indexed", "both fail",
        "one fails, one not started"])
def test_a_half_that_did_not_report_success_is_unknown_and_the_row_names_the_half_that_landed(
        mind, keep, capsys, answers, wrote, detail):
    """Each write is sent whatever became of the other. journal-append.sh exits 0 over an entry it skipped and over
    an index record that did not land, so its exit code alone is not success."""
    keep.answers.update(answers)
    assert cl.learn(LINE, not_an_act=True) == cl.RC_UNKNOWN
    row = _row(capsys)
    assert set(row) == {"recorded", "state", "wrote", "detail"}
    assert (row["recorded"], row["state"], row["wrote"]) == (False, "unknown", wrote)
    assert detail in row["detail"]
    assert [c.name for c in keep.seen] == [BANK, JOURNAL]  # an unconfirmed line gets no diary line


def test_a_line_neither_writer_could_start_on_is_not_sent(mind, keep, capsys):
    keep.answers.update({BANK: OSError("no bash"), JOURNAL: OSError("no bash")})
    assert cl.learn(LINE, not_an_act=True) == cl.RC_NOT_SENT
    row = _row(capsys)
    assert (row["recorded"], row["state"]) == (False, "not-sent") and row["detail"].count("could not be started") == 2
    assert DIARY not in [c.name for c in keep.seen]


@pytest.mark.parametrize("answer, why", [((1, "no agent"), "exited 1: no agent"), (OSError("no bash"), "no bash")],
                         ids=["the diary fails", "the diary cannot start"])
def test_a_kept_line_whose_diary_line_is_missing_says_so(mind, keep, capsys, answer, why):
    keep.answers[DIARY] = answer
    assert cl.learn(LINE, not_an_act=True) == cl.RC_DIARY_MISSING
    row = _row(capsys)
    assert why in row.pop("detail")
    assert row == {"recorded": "learn", "state": "diary-missing", "wrote": "reasoning bank rb-7, journal",
                   "diary": False}


@pytest.mark.parametrize("said, wrote", [
    ('{"error": "near_duplicate", "nearest_id": "rb-3"}', "reasoning bank (already kept as rb-3), journal"),
    ('HTTP 409\n{"error":"near_duplicate"}', "reasoning bank (already kept), journal"),
])
def test_a_line_the_bank_already_holds_is_kept_already_and_still_goes_in_the_journal(mind, keep, capsys, said, wrote):
    keep.answers[BANK] = (1, said)
    assert cl.learn(LINE, not_an_act=True) == 0
    assert _row(capsys) == {"recorded": "learn", "wrote": wrote, "diary": True}
    assert [c.name for c in keep.seen] == [BANK, JOURNAL, DIARY]


@pytest.mark.parametrize("argv", [["learn"], ["learn", "--"], ["learn", "--", ""], ["learn", "--", " \n\t"]], ids=repr)
def test_no_line_sends_nothing(mind, keep, capsys, argv):
    assert cl.main(argv) == cl.RC_NOT_SENT
    row = _row(capsys)
    assert (row["recorded"], row["state"]) == (False, "not-sent") and "run character-next.sh again" in row["detail"]
    assert keep.seen == []


def test_with_no_agent_bound_no_line_is_kept(mind, keep, capsys, monkeypatch):
    monkeypatch.setattr(cl, "AGENT_DIR", None)
    assert cl.main(["learn", "--not-an-act", "--", LINE]) == cl.RC_NOT_SENT
    row = _row(capsys)
    assert row["state"] == "not-sent" and "no agent is bound" in row["detail"] and keep.seen == []


@pytest.mark.parametrize("words, kept", [
    (["word " * 100], "word " * 39 + "word…"),
    (["w" * 200], "w" * 200),
    (["w" * 201], "w" * 199 + "…"),
    (["half a pair \ud83d here"], "half a pair ? here"),
    (["-1 is", "what", "I", "got"], "-1 is what I got"),
], ids=["long", "at the cap", "one over", "a lone surrogate", "several words, the first with a dash"])
def test_the_line_is_one_line_of_at_most_two_hundred_characters(mind, keep, words, kept):
    assert cl.main(["learn", "--not-an-act", "--", *words]) == 0
    bank, journal, _ = keep.seen
    assert json.loads(bank.text)["title"] == kept and len(kept) <= cl.LEARN_MAX_CHARS
    assert journal.args[journal.args.index("--summary") + 1] == kept


@pytest.mark.parametrize("bodies, environment", [
    ({}, None),
    ({"a": {"environmentKey": "glade-7", "boundAt": "2026-11-14T11:30:00Z"},
      "b": {"environmentKey": "mill-2", "boundAt": "2026-11-14T11:31:00Z"},
      "c": {"environmentKey": "cove-9", "boundAt": "2026-11-13T23:00:00Z"}}, "mill-2"),
    ({"a": {"environmentKey": "glade-7", "boundAt": "2026-11-14T11:30:00Z"}, "b": "{broken", "c": "[]",
      "d": {"boundAt": "2026-11-14T12:00:00Z"}, "e": {"environmentKey": " ", "boundAt": "2026-11-14T12:00:00Z"},
      "f": {"environmentKey": 7, "boundAt": "2026-11-14T12:00:00Z"}, "g": {"environmentKey": "no-time"}}, "glade-7"),
], ids=["none", "the newest", "odd records left out"])
def test_a_kept_line_names_the_environment_of_the_newest_body_when_the_workspace_can_say(mind, keep, tmp_path, bodies,
                                                                                        environment):
    for unit, record in bodies.items():
        _bind(tmp_path, unit, record)
    assert cl.learn(LINE, not_an_act=True) == 0
    assert json.loads(keep.seen[0].text).get("environment") == environment


def test_a_runs_kept_lines_share_one_journal_record_and_the_next_run_takes_its_own(mind, keep, no_wait, capsys,
                                                                                   monkeypatch):
    """Given no number, journal-append.sh adds to the newest record dated today: a second visit on one day would leave
    no record of its own."""
    index = mind["agent"] / "journal.jsonl"
    index.write_text('{"session": 4}\n{"session": 2}\n', encoding="utf-8")
    _began(mind, minutes=60)
    _did(mind, 4)

    def number():
        keep.seen.clear()
        cl.learn(LINE, not_an_act=True)
        args = keep.seen[1].args
        return args[args.index("--session") + 1]

    assert _decide(capsys, peek=False)[1]["next"] == "learn"
    asked = {"run": "2026-11-14T11:00:00", "offered_at": "2026-11-14T12:00:00"}
    keep.answers[JOURNAL] = (1, "boom")
    assert number() == "5" and _asked(mind) == asked  # a write that did not land takes no number
    keep.answers[JOURNAL] = (0, JOURNAL_SAID)
    assert number() == "5" and _asked(mind) == {**asked, "journal_session": 5}  # keeping a line keeps the stamp
    index.write_text('{"session": 4}\n{"session": 5}\n', encoding="utf-8")
    assert number() == "5"
    _did(mind, -1)
    monkeypatch.setattr(cl, "_now", lambda: NOW + timedelta(minutes=20))
    assert _decide(capsys, peek=False)[1]["next"] == "learn"  # and asking keeps the number
    assert _asked(mind) == {**asked, "offered_at": "2026-11-14T12:20:00", "journal_session": 5}
    assert number() == "5"
    _began(mind, minutes=5)
    assert number() == "6"


def test_a_journal_index_that_cannot_be_read_still_keeps_the_line(mind, keep, capsys):
    (mind["agent"] / "journal.jsonl").mkdir()
    assert cl.learn(LINE, not_an_act=True) == 0
    assert "--session" not in keep.seen[1].args


def test_a_line_reaches_both_writers_unchanged_through_real_bash(mind, tmp_path, monkeypatch, capsys):
    scripts = tmp_path / "fake-scripts"
    scripts.mkdir()
    got = tmp_path / "got"
    got.mkdir()
    for name, body in ((BANK, f"cat > '{got.as_posix()}/bank'; echo '{BANK_SAID.strip()}'"),
                       (JOURNAL, f"printf '%s\\n' \"$@\" > '{got.as_posix()}/journal'; echo '{JOURNAL_SAID.strip()}'"),
                       (DIARY, f"cat > '{got.as_posix()}/diary'")):
        (scripts / name).write_bytes(f"#!/usr/bin/env bash\n{body}\n".encode("utf-8"))
    monkeypatch.setattr(cl, "SCRIPTS", scripts)
    monkeypatch.setattr(cl, "_run", REAL_RUN)
    line = "/the mill: it's $HOME & more ☃"
    assert cl.learn(line, not_an_act=True) == 0
    assert _row(capsys)["wrote"] == "reasoning bank rb-7, journal"
    assert json.loads((got / "bank").read_text(encoding="utf-8"))["title"] == line
    assert line in (got / "journal").read_text(encoding="utf-8").splitlines()
    assert json.loads((got / "diary").read_text(encoding="utf-8"))["content"].endswith(f": {line}")


def test_learn_hands_python_the_line_untouched_under_an_msys_shell(tmp_path):
    lines = _run_wrapper(_msys_shell(tmp_path), "character-record.sh", "--learn", "/mill -- it opens", "--source")
    assert {"TZ=UTC", "PYTHONIOENCODING=utf-8", "MSYS_NO_PATHCONV=1"} <= set(lines)
    assert [ln for ln in lines if ln.startswith("ARG=")] == ["ARG=learn", "ARG=--", "ARG=/mill -- it opens",
                                                             "ARG=--source"]


# --- the line to keep: the first context shows it -----------------------------------------------

KEPT_HEAD = "WHAT YOU KEPT FROM BEFORE (newest first):"


def _bank(mind, *records):
    """The Mind's reasoning bank, in the order its records were added: kept lines of its own, unless a record says
    otherwise."""
    with (mind["world"] / "reasoning-bank.jsonl").open("a", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps({"id": "rb-1", "tags": ["kept-line"], "status": "active", "encoded_by": "rowan",
                                 **record}) + "\n")


def _first(capsys):
    assert cl.first_context() == 0
    return capsys.readouterr().out


def _kept_rows(out):
    return out.split(KEPT_HEAD + "\n", 1)[1].split("\n\n", 1)[0].splitlines()


def test_first_shows_the_five_newest_kept_lines_newest_first_with_their_date_and_world(mind, keep, capsys, tmp_path):
    _bind(tmp_path, "rowan-1", {"environmentKey": "glade-7", "boundAt": "2026-11-14T11:30:00Z"})
    _bank(mind, {"title": "sixth", "created": "2026-11-09T10:00:00"},
          {"title": "third", "created": "2026-11-11T10:00:00", "environment": ""},
          {"title": "first", "created": "2026-11-13T10:00:00", "environment": "glade-7"},
          {"title": "fifth", "created": "2026-11-10"},
          {"title": "fourth", "created": "2026-11-10"},  # the same day, added later: newer
          {"title": "seventh", "created": "2026-11-01"},
          {"title": "second", "created": "2026-11-12T10:00:00", "environment": "mill-2"})
    out = _first(capsys)
    assert _kept_rows(out) == ["- 2026-11-13, in this world: first", "- 2026-11-12, in world mill-2: second",
                               "- 2026-11-11: third", "- 2026-11-10: fourth", "- 2026-11-10: fifth"]
    assert out.index("YOUR GOALS") < out.index(KEPT_HEAD) < out.index("YOUR BODY")


def test_the_kept_lines_stay_small_in_the_first_context(mind, keep, capsys):
    before = len(_first(capsys))
    _bank(mind, *({"title": f"line {n}\n" + "x" * 5000, "created": f"2026-11-{n:02d}", "environment": "w" * 900}
                  for n in range(1, 30)))
    out = _first(capsys)
    assert len(_kept_rows(out)) == cl.KEPT_MAX_LINES == 5
    assert all(len(row) <= len("- 2026-11-01, in world : ") + 40 + cl.LEARN_MAX_CHARS for row in _kept_rows(out))
    assert len(out) - before < 1500


@pytest.mark.parametrize("record", [
    None,
    {"title": "untagged", "tags": ["other"]},
    {"title": "no tags", "tags": None},
    {"title": "tags that are no list", "tags": "kept-line"},
    {"title": "retired", "status": "retired"},
    {"title": "another agent's", "encoded_by": "alpha"},
    {"title": None},
], ids=lambda r: r and str(r.get("title")))
def test_first_prints_nothing_new_when_no_line_of_its_own_is_kept(mind, keep, capsys, monkeypatch, record):
    with monkeypatch.context() as without:
        without.setattr(cl, "_kept_lines", list)
        plain = _first(capsys)
    if record:
        _bank(mind, record)
    assert _first(capsys) == plain and KEPT_HEAD not in plain
    _bank(mind, {"title": "its own", "created": "2026-11-13"})  # the control
    assert _kept_rows(_first(capsys)) == ["- 2026-11-13: its own"]


def test_a_reasoning_bank_that_cannot_be_read_never_stops_iteration_one(mind, keep, capsys, slept):
    (mind["world"] / "reasoning-bank.jsonl").mkdir()
    assert cl.main(["first"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("FIRST CONTEXT") and KEPT_HEAD not in captured.out
    assert "the kept lines could not be read" in captured.err


def test_what_learn_writes_is_what_first_shows(mind, keep, capsys, tmp_path):
    """The two ends of the step agree: the record learn sends, with the daemon's date on it, is a line first shows."""
    _bind(tmp_path, "rowan-1", {"environmentKey": "glade-7", "boundAt": "2026-11-14T11:30:00Z"})
    assert cl.learn(LINE, not_an_act=True) == 0
    _bank(mind, {**json.loads(keep.seen[0].text), "created": "2026-11-14T12:00:00"})
    assert _kept_rows(_first(capsys)) == [f"- 2026-11-14, in this world: {LINE}"]


# --- the line to keep: what it is pinned to ------------------------------------------------------

def test_the_keep_step_reads_its_writers_in_their_own_words():
    """The words learn and the diary test of `learn` go by, each in the file that says it."""
    journal = (SCRIPT_DIR / JOURNAL).read_text(encoding="utf-8")
    assert f'echo "{cl.JOURNAL_OK}: goal=' in journal and cl.JOURNAL_INDEX_MISSED in journal
    store = (REPO / "mind_api" / "src" / "endpoints" / "store.py").read_text(encoding="utf-8")
    assert '"error": "near_duplicate"' in store and '"nearest_id": near_id' in store
    refusal = json.dumps({"error": "near_duplicate", "nearest_id": "rb-3"})
    assert cl.NEAR_DUPLICATE_RE.search(refusal) and cl.NEAREST_ID_RE.search(refusal).group(1) == "rb-3"
    assert f'"content":"{cl.ERROR_DIARY_PREFIX}%s"' in NEXT_SH.read_text(encoding="utf-8")


def test_the_skill_asks_for_one_kept_line_and_never_for_someone_elses_words():
    text = (REPO / ".claude" / "skills" / "character-loop" / "SKILL.md").read_text(encoding="utf-8")
    row = next(ln for ln in text.splitlines() if ln.startswith("| `learn` |"))
    assert "or nothing if nothing is worth keeping" in row and row.endswith("Then run character-next.sh again. |")
    light = " ".join(text.split("## Keep it light", 1)[1].split("## ", 1)[0].split())
    assert 'bash core/scripts/character-record.sh --learn --body-entry <logId>:<seq> "<one line>"' in light
    assert "A line that is not about an act says `--not-an-act` in its place" in light
    assert "one thing YOU did and what came of it, that you would want to know next time" in light
    assert ("Never the text of a perception, never what someone said, never a whisper, and no player's or visitor's "
            "name: others may read your journal") in light
    assert "`.claude/rules/perception-reaction.md` rules 5 and 7" in light
    assert "encoding passes" not in light  # what it said before, which the line to keep contradicts


def test_the_rule_is_in_the_skill_and_in_the_convention_as_g_391_65_words_it():
    rule = ("An embodied character writes to its store only from a measurement of its own act: the vessel's body-log "
            "goal entry (outcome, verdict, cited as logId:seq) or the act's own reply. A frame is never the source. "
            "The character's encoding loop is the kept line, and a kept line about an act cites the entry that "
            "measured it.")
    for path in ((".claude", "skills", "character-loop", "SKILL.md"), ("core", "config", "conventions",
                                                                        "character-loop.md")):
        assert rule in " ".join((REPO.joinpath(*path)).read_text(encoding="utf-8").split())


def test_the_convention_and_the_rationale_give_the_learn_row_its_times_and_its_reasons():
    text = (REPO / "core" / "config" / "conventions" / "character-loop.md").read_text(encoding="utf-8")
    assert any(ln.startswith("| `learn` |") for ln in text.splitlines())
    assert "**The line to keep.**" in text and "**The kept line.**" in text
    assert (f"`learn` is handed out {cl.LEARN_FIRST_MINUTES} minutes into a run, then at most every "
            f"{cl.LEARN_EVERY_MINUTES} minutes") in text
    assert f"| {cl.KEPT_MAX_LINES} lines of {cl.LEARN_MAX_CHARS} chars |" in text and cl.LEARN_STATE in text
    rationale = (REPO / "core" / "config" / "rationale" / "character-loop.md").read_text(encoding="utf-8")
    heading = re.search(r'rationale: "(Why the loop asks for[^"]*)"',
                        (SCRIPT_DIR / "character-loop.py").read_text(encoding="utf-8")).group(1)
    assert f"\n## {heading}\n" in rationale


# --- the recall step: kept lines that fit the moment () ----------------------------------

def _woke(capsys, monkeypatch):
    """decide() with nothing due, so the wait runs and the fake sleep reports rc 2 (woke)."""
    monkeypatch.setattr(cl.subprocess, "run", lambda argv, env=None, **kw: subprocess.CompletedProcess(argv, 2))
    rc = cl.decide(False)
    return rc, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_the_goal_row_carries_the_kept_lines_that_fit_its_title(mind, capsys, tmp_path):
    """The row a goal pick answers with carries the kept lines that share a token with the goal's title or id,
    relevance first, at most RECALL_MAX_LINES; a goal that fits nothing recalls nothing (no `recall` key)."""
    _queue(mind["world"] / "aspirations.jsonl",
           [_goal("g-001-01", title="Water the glade pump before the next leg"),
            _goal("g-002-02", title="Read the owner's letter")])
    _bank(mind, {"title": "the pump jams when the glade is dry", "created": "2026-11-10"},
          {"title": "the owner's letter names the credit ceiling", "created": "2026-11-11"},
          {"title": "a line about nothing that fits", "created": "2026-11-12"})
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "goal"
    recall = doc["recall"]
    assert [r["line"] for r in recall] == ["the pump jams when the glade is dry"]
    assert recall[0]["at"] == "2026-11-10" and recall[0]["score"] >= 2


def test_the_goal_row_carries_no_recall_when_the_goal_fits_nothing(mind, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="Water the glade pump")])
    _bank(mind, {"title": "the owner's letter names the credit ceiling", "created": "2026-11-11"})
    rc, doc = _decide(capsys)
    assert rc == 0 and doc["next"] == "goal" and "recall" not in doc


def test_the_goal_row_carries_at_most_three_lines_newest_first_on_a_tie(mind, capsys):
    """Three lines share the goal's tokens equally: the cap is RECALL_MAX_LINES and the tie breaks newest first."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="pump glade dry")])
    _bank(mind, {"title": "pump one", "created": "2026-11-10"},
          {"title": "pump two", "created": "2026-11-11"},
          {"title": "pump three", "created": "2026-11-12"},
          {"title": "pump four", "created": "2026-11-13"})
    rc, doc = _decide(capsys)
    assert rc == 0 and len(doc["recall"]) == cl.RECALL_MAX_LINES
    assert [r["line"] for r in doc["recall"]] == ["pump four", "pump three", "pump two"]


def test_the_goal_row_puts_the_best_fit_first_however_old_it_is(mind, capsys):
    """Relevance, not date: the line sharing the most tokens comes first even when it is the oldest, and the cap
    drops the weakest fits, never the best one."""
    _queue(mind["world"] / "aspirations.jsonl",
           [_goal("g-001-01", title="Water the glade pump before the next leg")])
    _bank(mind, {"title": "water the glade pump before dawn", "created": "2026-11-01"},
          {"title": "the glade pump sticks", "created": "2026-11-02"},
          {"title": "pump noise", "created": "2026-11-03"},
          {"title": "leg warmup", "created": "2026-11-04"})
    rc, doc = _decide(capsys)
    assert rc == 0
    assert [(r["line"], r["score"]) for r in doc["recall"]] == [
        ("water the glade pump before dawn", 4), ("the glade pump sticks", 2), ("leg warmup", 1)]


def test_the_woke_row_carries_the_newest_kept_lines(mind, capsys, monkeypatch):
    """A wake carries the newest kept lines (the call cannot see what was delivered, so the Mind picks)."""
    _bank(mind, {"title": "older line", "created": "2026-11-10"},
          {"title": "newest line", "created": "2026-11-13"},
          {"title": "middle line", "created": "2026-11-12"})
    rc, doc = _woke(capsys, monkeypatch)
    assert rc == 0 and doc["next"] == "woke"
    assert [r["line"] for r in doc["recall"]] == ["newest line", "middle line", "older line"]


def test_the_woke_row_carries_no_recall_when_no_line_is_kept(mind, capsys, monkeypatch):
    _bank(mind, {"title": "retired", "status": "retired", "created": "2026-11-10"})
    rc, doc = _woke(capsys, monkeypatch)
    assert rc == 0 and doc["next"] == "woke" and "recall" not in doc


def test_a_recall_that_cannot_be_read_never_stops_the_row(mind, capsys, monkeypatch):
    """A bank that cannot be read is said on stderr; the row prints without the `recall` field and the loop
    continues (fail-open: recall is a service to the row, never a gate on it)."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="Water the glade pump")])
    def broken():
        raise ValueError("the bank is broken")
    monkeypatch.setattr(cl, "_kept_records", broken)
    rc = cl.decide(True)
    captured = capsys.readouterr()
    doc = json.loads(captured.out.strip().splitlines()[-1])
    assert rc == 0 and doc["next"] == "goal" and "recall" not in doc
    assert "the recall lines could not be read" in captured.err


def test_recall_tokens_drop_stop_words_and_one_character_tokens():
    """The token scorer ignores common English words and single characters, so a line about the channel's own
    mechanics does not recall itself onto every goal."""
    tokens = cl._recall_tokens("The pump is in the glade, and the owner will read it.")
    assert tokens == {"pump", "glade", "owner", "read"}
    assert cl._recall_tokens("a b c x") == set()  # all one-character or stop


# --- reflecting on what the body measured, and keeping lessons for good () ----------------

CITED = "the lever at the mill opens the sluice [rowan-1.a:7]"


def _tree(mind, **nodes):
    """The Mind's knowledge tree, its nodes by key (JSON is YAML)."""
    path = mind["world"] / "knowledge" / "tree" / "_tree.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    return path


@pytest.fixture
def tree_writes(mind, monkeypatch):
    """cl._run faked: tree-add-child-node.sh adds its node to the tmp tree, and the diary line lands."""
    seen = []
    tree = _tree(mind, root={"parent": None}, execution={"parent": "root", "file": "world/knowledge/tree/execution.md"})

    def fake(argv, timeout, text=None, env=None, cwd=None):
        seen.append((argv, text))
        if Path(argv[1]).name == "tree-add-child-node.sh":
            value = lambda flag: argv[argv.index(flag) + 1]
            data = json.loads(tree.read_text(encoding="utf-8"))
            data["nodes"][value("--key")] = {"parent": value("--parent"), "summary": value("--summary"),
                                             "file": f"world/knowledge/tree/{value('--key')}.md"}
            tree.write_text(json.dumps(data), encoding="utf-8")
        return 0, "ok"

    monkeypatch.setattr(cl, "_run", fake)
    return seen


def _adds(seen):
    return [(a[a.index("--parent") + 1], a[a.index("--key") + 1], a[a.index("--summary") + 1], text)
            for a, text in seen if Path(a[1]).name == "tree-add-child-node.sh"]


def test_a_measured_outcome_asks_the_mind_to_reflect_and_nothing_else_does():
    assert "--learn --body-entry rowan-1.a:7 " in cl._reflect_ask("done", "rowan-1.a:7")
    assert "--learn --body-entry <logId>:<seq> " in cl._reflect_ask("failed", None)
    assert cl._reflect_ask("sent", None) is None
    assert cl._reflect_ask("done", None) is None  # a done no body entry backs measured nothing


def test_an_idle_loop_offers_the_cited_lines_once_a_run_and_never_twice(mind, capsys):
    """Nothing due: the lines that cite the entry that measured them are offered to be kept for good, once a run,
    and an offered line is not offered again in a later run (the rest fade)."""
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10"},
          {"id": "rb-2", "title": "how a wake arrives", "created": "2026-11-11"})
    rc, doc = _decide(capsys, peek=False)
    assert rc == 0 and doc["next"] == "consolidate"
    assert doc["lines"] == [{"id": "rb-1", "at": "2026-11-10", "line": CITED}]
    assert "character-record.sh --promote <id>" in doc["do"]
    assert _decide(capsys)[1]["next"] == "wait"
    state = mind["agent"] / "session" / "agent-state"
    os.utime(state, (state.stat().st_atime, state.stat().st_mtime + 3600))  # the next run
    assert _decide(capsys)[1]["next"] == "wait"
    _bank(mind, {"id": "rb-3", "title": "the ford floods at dusk [rowan-2.a:4]", "created": "2026-11-12"})
    assert [line["id"] for line in _decide(capsys)[1]["lines"]] == ["rb-3"]


def test_a_due_goal_comes_before_consolidating(mind, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01")])
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10"})
    assert _decide(capsys)[1]["next"] == "goal"


def test_promote_keeps_each_cited_line_as_one_lesson_node(mind, tree_writes, capsys):
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10", "environment": "env-a"})
    assert cl.promote(["rb-1", "rb-1"]) == 0
    assert _row(capsys) == {"recorded": "promote", "diary": True, "promoted": [
        {"id": "rb-1", "node": "lesson-rb-1", "file": "world/knowledge/tree/lesson-rb-1.md"}]}
    first, second = _adds(tree_writes)
    assert first[:2] == ("execution", "lived-lessons")
    assert second[:3] == ("lived-lessons", "lesson-rb-1", CITED) and "env-a" in second[3]
    assert cl.promote(["rb-1"]) == 0  # already kept for good: nothing is written twice
    assert len(_adds(tree_writes)) == 2


def test_promote_refuses_a_line_that_cites_no_entry_and_writes_nothing(mind, tree_writes, capsys):
    _bank(mind, {"id": "rb-2", "title": "how a wake arrives", "created": "2026-11-11"})
    assert cl.promote(["rb-2", "rb-9"]) == cl.RC_NOT_SENT
    row = _row(capsys)
    assert row["state"] == "not-sent" and [r["id"] for r in row["refused"]] == ["rb-2", "rb-9"]
    assert tree_writes == []


def test_promote_that_cannot_write_the_node_says_unknown(mind, capsys, monkeypatch):
    _tree(mind, execution={"parent": "root"})
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10"})
    monkeypatch.setattr(cl, "_run", lambda argv, timeout, text=None, env=None, cwd=None: (1, "parent locked"))
    assert cl.promote(["rb-1"]) == cl.RC_UNKNOWN
    row = _row(capsys)
    assert row["state"] == "unknown" and "parent locked" in row["detail"]


def test_the_goal_row_recalls_a_lesson_from_the_tree_once(mind, capsys):
    """Tree knowledge that fits comes back with the kept lines: a lesson both kept and in the tree shows once, named
    by its node, and a node outside the lessons branch is not recalled."""
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="opens the mill sluice")])
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10"})
    frost = "the sluice sticks in frost [rowan-0.a:3]"
    _tree(mind, **{"lived-lessons": {"parent": "execution"},
                   "lesson-rb-1": {"parent": "lived-lessons", "summary": CITED},
                   "lesson-rb-0": {"parent": "lived-lessons", "summary": frost, "last_updated": "2026-11-01"},
                   "elsewhere": {"parent": "execution", "summary": "opens the mill sluice"}})
    rc, doc = _decide(capsys)
    assert rc == 0
    assert [(r["line"], r.get("node"), r["score"]) for r in doc["recall"]] == [
        (CITED, "lesson-rb-1", 3), (frost, "lesson-rb-0", 1)]


def test_a_tree_that_cannot_be_read_still_recalls_the_kept_lines(mind, capsys):
    _queue(mind["world"] / "aspirations.jsonl", [_goal("g-001-01", title="opens the mill sluice")])
    _bank(mind, {"id": "rb-1", "title": CITED, "created": "2026-11-10"})
    _tree(mind).write_text("nodes: [", encoding="utf-8")
    assert cl.decide(True) == 0
    out = capsys.readouterr()
    assert [r["line"] for r in json.loads(out.out.strip().splitlines()[-1])["recall"]] == [CITED]
    assert "the lessons in the tree could not be read" in out.err


def test_the_skill_and_the_convention_give_the_consolidate_row():
    for path in (REPO / ".claude" / "skills" / "character-loop" / "SKILL.md",
                 REPO / "core" / "config" / "conventions" / "character-loop.md"):
        assert any(ln.startswith("| `consolidate` |") for ln in path.read_text(encoding="utf-8").splitlines()), path
