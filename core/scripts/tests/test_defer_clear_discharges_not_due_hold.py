#!/usr/bin/env python3
""": clearing a goal's defer ends a not-due release's fleet-wide hold on it.

THE DEFECT. A Body that releases a goal `--reason-kind not-due` holds it out of EVERY box's walk for 12 h
(reducer_selection_policy.latest_not_due_release_at reads release_negatives, deferred_until and the stored
waits, and nothing else then). Clearing the goal's defer is the explicit signal that what it waited for has come,
and it writes none of the three: a goal whose wait ended an hour into the window stayed unselectable for
eleven more hours, until the owner seat lifted it by hand (rb-102572). The defer sweeps clear defers the same
way, so a sweep clear left the hold in place too.

THE FIX. The defer-clear write sets `deferred_until` to its own moment when the selector's own predicate says a hold
is in force (one function, reducer_selection_policy.goal_not_due_release_at, read by the selector and by both
update-goal writers), and names the release it ended. A goal with no hold keeps every field it had.
A recurring goal is held only while a LIVE pull_signal, set before the release, bypasses its schedule
(g-353-13714): the cases named `*-recurring-live-pull-signal` pin that arm at every site, and
`recurring-pull-signal-after-release` and `recurring-pull-signal-aged-out` are its absence controls.

WHAT IS PINNED, site by site, each with a POSITIVE pin (a held goal ends up offerable) AND an ABSENCE control
(a goal with no hold is not touched). The first alone is satisfied by "stamp on every clear", the second by
"never stamp" (guard-4166):
  1. the shared reader, on a goal record, and the selector's use of it
  2. the daemon's update-goal: the live path of every aspirations-update-goal.sh call
  3. the unattended defer sweeps that clear through the daemon client (precondition-defer-recheck, defer-recheck)
  4. the CLI twin of update-goal, which credential-defer-recheck still shells to (guard-742)
  5. the deferred_until clear, in both writers (g-378-18689). A date at or after the release also ends
     the hold, so the defer clear stamps nothing while one stands, and nulling the date next brought the
     hold back (the order of g-391-127 and of pending-agents.py). That write now stamps its own moment
     when it restarts a hold its old date had ended and no defer_reason remains. A goal held before the
     write keeps its hold, and a goal still deferred is left to its defer's own clear.

Hermetic: tmp world; an in-process daemon (DaemonFixture) for 2 and 3; for 4 a subprocess with MIND_WORLD and
MIND_META pinned and STORAGE_BACKEND=local (guard-955).
Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_defer_clear_discharges_not_due_hold.py -q
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent
for _p in (str(SCRIPT_DIR), str(CORE_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _daemon_fixture import DaemonFixture  # noqa: E402
import reducer_selection_policy as R  # noqa: E402
import worker_execute as we  # noqa: E402

# goal-selector.py needs MIND_AGENT to load; restore it right after (guard-1165).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _load(alias, filename):
    """Import a hyphenated core/scripts module (a plain import cannot)."""
    spec = importlib.util.spec_from_file_location(alias, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PRECOND = _load("precondition_defer_recheck_g39149", "precondition-defer-recheck.py")
DEFER_SWEEP = _load("defer_recheck_g39149", "defer-recheck.py")

ASP_ID = "asp-900"
FMT = "%Y-%m-%dT%H:%M:%S"
BARE_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
DEFER_TEXT = "precondition_unmet: the owner's ruling has not landed"
#: Fields a defer clear is entitled to move on a goal with no hold in force.
CLEAR_OWN_FIELDS = ("defer_reason", "defer_reason_set_at", "last_modified")


def _ts(hours_ago: float) -> str:
    return (datetime.now() - timedelta(hours=hours_ago)).strftime(FMT)


def _entry(kind: str, hours_ago: float) -> dict:
    return {"box": "box-a", "agent": "alpha", "kind": kind,
            "reason": "the ruling has not landed", "at": _ts(hours_ago)}


def _verification(*waits) -> dict:
    return {"outcomes": ["x"], "checks": [], "preconditions": list(waits)}


def _wait(anchor: str) -> dict:
    return {"id": "pc-w", "type": "after_time", "anchor": anchor, "delay_seconds": 600}


def _signal(hours_ago: float) -> dict:
    """A pull_signal stamped `hours_ago` ago, in the shape pull_signal_producer writes."""
    return {"set_at": _ts(hours_ago), "by": "t", "reason": "r"}


def _cases() -> dict:
    """case id -> {overrides on the held default goal, stamp: does a clear end the hold?, route}.

    The default goal was released not-due two hours ago and carries a structured defer, which is the
    measured shape. `stamp` is the selector's own answer for that seed, and the first test below checks it
    against the selector, so a seed that is not what its label says cannot make the rest vacuous."""
    return {
        # a hold is in force: the clear must end it
        "plain": {"overrides": {}, "stamp": True, "route": "http"},
        "lapsed-deferred-until": {"overrides": {"deferred_until": _ts(5.0)}, "stamp": True, "route": "http"},
        "wait-before-release": {"overrides": {"verification": _verification(_wait(_ts(3.0)))},
                                "stamp": True, "route": "http"},
        "newest-of-two-releases": {"overrides": {"release_negatives": [_entry("not-due", 5.0), _entry("not-due", 1.0)]},
                                   "stamp": True, "route": "http"},
        "sweep-precondition": {"overrides": {}, "stamp": True, "route": "precondition-sweep"},
        "sweep-defer-recheck": {"overrides": {}, "stamp": True, "route": "defer-sweep"},
        # a recurring goal is held while a live pull_signal, set before the release, bypasses its schedule
        "recurring-live-pull-signal": {
            "overrides": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(5.0)},
            "stamp": True, "route": "http"},
        "sweep-precondition-recurring-live-pull-signal": {
            "overrides": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(5.0)},
            "stamp": True, "route": "precondition-sweep"},
        "sweep-defer-recheck-recurring-live-pull-signal": {
            "overrides": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(5.0)},
            "stamp": True, "route": "defer-sweep"},
        # no hold in force: nothing but the defer's own fields moves
        "no-release-entry": {"overrides": {"release_negatives": []}, "stamp": False, "route": "http"},
        "other-kinds-only": {"overrides": {"release_negatives": [_entry(k, 2.0) for k in
                                                                   ("locus", "progress", "role", "other")]},
                             "stamp": False, "route": "http"},
        "outside-the-window": {"overrides": {"release_negatives": [_entry("not-due", 13.0)]},
                               "stamp": False, "route": "http"},
        "recurring": {"overrides": {"recurring": True, "interval_hours": 24}, "stamp": False, "route": "http"},
        "recurring-pull-signal-after-release": {
            "overrides": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(1.0)},
            "stamp": False, "route": "http"},
        "recurring-pull-signal-aged-out": {
            "overrides": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(30.0)},
            "stamp": False, "route": "http"},
        "deferred-until-after-release": {"overrides": {"deferred_until": _ts(1.0)}, "stamp": False, "route": "http"},
        "deferred-until-ahead": {"overrides": {"deferred_until": _ts(-6.0)}, "stamp": False, "route": "http"},
        "wait-after-release": {"overrides": {"verification": _verification(_wait(_ts(1.0)))},
                               "stamp": False, "route": "http"},
        "sweep-precondition-recurring": {"overrides": {"recurring": True, "interval_hours": 24},
                                         "stamp": False, "route": "precondition-sweep"},
        "sweep-defer-recheck-recurring": {"overrides": {"recurring": True, "interval_hours": 24},
                                          "stamp": False, "route": "defer-sweep"},
    }


STAMPED = [n for n, c in _cases().items() if c["stamp"]]
UNTOUCHED = [n for n, c in _cases().items() if not c["stamp"]]
HTTP_STAMPED = [n for n in STAMPED if _cases()[n]["route"] == "http"]
HTTP_UNTOUCHED = [n for n in UNTOUCHED if _cases()[n]["route"] == "http"]


def _seed_goal(goal_id: str, overrides: dict) -> dict:
    goal = {
        "id": goal_id, "title": "Goal released not-due while it waited on a ruling",
        "description": "Pending, deferred, and released not-due two hours ago",
        "status": "pending", "priority": "MEDIUM", "blocked_by": [], "category": "framework",
        "recurring": False, "defer_reason": DEFER_TEXT, "defer_reason_set_at": _ts(2.0),
        "release_negatives": [_entry("not-due", 2.0)],
        "verification": _verification(),
        "origin_signal": "user_directive", "participants": ["agent"], "last_modified": _ts(2.0),
    }
    goal.update(overrides)
    return goal


def _make_world(tmp: Path, goals: list) -> Path:
    world = tmp / "world"
    world.mkdir()
    asp = {"id": ASP_ID, "title": "not-due hold discharge", "motivation": "Pin the discharge of a not-due hold",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-09-01T00:00:00", "goals": goals}
    (world / "aspirations.jsonl").write_text(json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _read_goals(world: Path) -> dict:
    out = {}
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                out[g["id"]] = g
    return out


def _live_signal_at(goal: dict, now: datetime):
    """When a recurring goal's pull_signal was set, if it is live: set within the last 24 h and not in the
    future. Written out here and not read from pull_signal_producer, so the oracle is not the code under test."""
    sig = goal.get("pull_signal")
    if not goal.get("recurring") or not isinstance(sig, dict) or not sig.get("set_at"):
        return None
    set_at = datetime.strptime(sig["set_at"], FMT)
    return set_at if timedelta(0) <= now - set_at <= timedelta(hours=24) else None


def _held_by_reader(goal: dict, now=None):
    """The hold on a goal RECORD through the long-standing reader and its own arguments, so a test of
    the discharge does not lean on the function the fix adds."""
    now = now or datetime.now()
    verification = goal.get("verification")
    return R.latest_not_due_release_at(
        goal.get("release_negatives"), now, recurring=bool(goal.get("recurring")),
        deferred_until=goal.get("deferred_until"),
        preconditions=verification.get("preconditions") if isinstance(verification, dict) else None,
        pull_signal_set_at=_live_signal_at(goal, now))


def _score(goal: dict) -> dict:
    gs._ACTIVE_DIRECTIVES = []
    return gs.score_goal({"goal": goal, "aspiration": {"id": ASP_ID}, "source": "world"}, {}, [], [])


def _offered(goal: dict):
    """(is the goal offered to a worker's walk, the goals that walk dropped as held not-due), end to end
    from the record through the selector's brief to worker_view."""
    other = {"id": "g-900-99", "title": "a goal beside it", "priority": "MEDIUM"}
    brief = gs._brief_rows([_score(goal), _score(other)], 2)
    kept, census = we.worker_view(brief, 10, box="box-c")
    return goal["id"] in [r["goal_id"] for r in kept], census["not_due_released_skipped"]


def _newest_not_due(goal: dict) -> str:
    return max(e["at"] for e in goal["release_negatives"] if e["kind"] == "not-due")


# --- the clears ---------------------------------------------------------------

def _http_clear(port: int, goal_id: str, field: str = "defer_reason"):
    """POST the update-goal call aspirations-update-goal.sh makes for `<field> null`."""
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={goal_id}&field={field}&source=world")
    req = urllib.request.Request(url, data=json.dumps(None).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, {"http_error": e.read().decode("utf-8")}


def _clear(route: str, port: int, goal_id: str) -> dict:
    """One defer clear by the named route, against the fixture daemon."""
    if route == "http":
        status, body = _http_clear(port, goal_id)
        return {"ok": status == 200, "warnings": body.get("warnings") or [], "body": body}
    sweep = {"precondition-sweep": PRECOND, "defer-sweep": DEFER_SWEEP}[route]
    ok, detail = sweep._clear_defer("world", goal_id)
    return {"ok": bool(ok), "warnings": [], "body": detail}


@pytest.fixture(scope="module")
def daemon_runs():
    """Every case seeded into ONE tmp world and cleared against ONE fixture daemon, then read back."""
    cases = _cases()
    ids = {name: f"g-900-{i + 1:02d}" for i, name in enumerate(cases)}
    seeds = {name: _seed_goal(ids[name], c["overrides"]) for name, c in cases.items()}
    answers = {}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), list(seeds.values()))
        with DaemonFixture(world) as df:
            for name, c in cases.items():
                answers[name] = _clear(c["route"], df.port, ids[name])
        persisted = _read_goals(world)
    return {name: {"seed": seeds[name], "goal": persisted[ids[name]], "answer": answers[name]}
            for name in cases}


@pytest.fixture(scope="module")
def cli_runs():
    """The CLI twin, run the way credential-defer-recheck runs it: one subprocess per goal."""
    cases = {"plain": {}, "recurring": {"recurring": True, "interval_hours": 24},
             "recurring-live-pull-signal": {"recurring": True, "interval_hours": 24, "pull_signal": _signal(5.0)}}
    ids = {name: f"g-900-{i + 1:02d}" for i, name in enumerate(cases)}
    seeds = {name: _seed_goal(ids[name], o) for name, o in cases.items()}
    procs = {}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), list(seeds.values()))
        meta = Path(tmpd) / "meta"
        meta.mkdir()
        env = dict(os.environ)
        env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                    "STORAGE_BACKEND": "local"})
        for name, seed in seeds.items():
            procs[name] = subprocess.run(
                [sys.executable, str(CORE_SCRIPTS / "aspirations.py"), "--source", "world",
                 "update-goal", seed["id"], "defer_reason", "null"],
                capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)
        persisted = _read_goals(world)
    return {name: {"seed": seeds[name], "goal": persisted[ids[name]], "proc": procs[name]} for name in cases}


# --- 1. the shared reader, and the selector's use of it --------------------------

@pytest.mark.parametrize("name", list(_cases()))
def test_every_seed_is_held_exactly_when_its_label_says(name):
    """POSITIVE CONTROL for everything below: the selector's own reading of the seed (its row key, which
    is what a worker's walk drops on) agrees with the label, so a stamped case really starts held and an
    untouched case really starts free. Without it a mis-seeded goal would make the discharge tests vacuous."""
    case = _cases()[name]
    seed = _seed_goal("g-900-50", case["overrides"])
    held = _score(seed).get("not_due_release_at")
    assert bool(held) is case["stamp"], (name, held)
    assert bool(_held_by_reader(seed)) is case["stamp"], name
    if case["stamp"]:
        assert held == _newest_not_due(seed)
        offered, dropped = _offered(seed)
        assert offered is False and dropped == [seed["id"]], "a held seed must start out of the walk"


@pytest.mark.parametrize("name", list(_cases()))
def test_the_shared_reader_gives_the_selectors_answer_for_a_goal_record(name):
    """goal_not_due_release_at is the one call both the selector and the update-goal writers make, so it
    must return exactly what the selector emits. Mutation expectation: RED when the reader drops
    `recurring`, `deferred_until`, the stored waits or the live pull_signal from the arguments it passes on."""
    seed = _seed_goal("g-900-50", _cases()[name]["overrides"])
    assert R.goal_not_due_release_at(seed, datetime.now()) == _score(seed).get("not_due_release_at")


def test_the_shared_reader_tolerates_a_record_with_missing_or_odd_fields():
    """The daemon calls it inside a write lock: a goal with no verification block, a non-dict one or
    no release_negatives must answer None, never raise."""
    now = datetime.now()
    assert R.goal_not_due_release_at({}, now) is None
    assert R.goal_not_due_release_at({"release_negatives": None}, now) is None
    held = {"release_negatives": [_entry("not-due", 2.0)]}
    assert R.goal_not_due_release_at(held, now) == held["release_negatives"][0]["at"]
    for odd in (None, "junk", [], {"preconditions": "junk"}):
        assert R.goal_not_due_release_at(dict(held, verification=odd), now) == held["release_negatives"][0]["at"], odd


# --- 2 + 3. the daemon's update-goal, and the sweeps that call it -----------------

@pytest.mark.parametrize("name", STAMPED)
def test_a_defer_clear_inside_a_not_due_hold_ends_the_hold(daemon_runs, name):
    """POSITIVE PIN, daemon write path and both sweeps. After the clear the goal is OFFERED again.

    Fails on the code before g-391-49: the clear moved only defer_reason and its clock, so the hold read
    the release for 12 h whatever the defer said. Mutation expectation: RED when the stamp is removed;
    GREEN under "stamp on every clear", which the untouched cases below catch instead."""
    run = daemon_runs[name]
    seed, goal = run["seed"], run["goal"]
    assert run["answer"]["ok"], run["answer"]["body"]
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None, "the clear itself must land"
    assert goal["last_modified"] > seed["last_modified"], "the clear is a write"
    assert goal["deferred_until"] == goal["last_modified"], (
        "a clear that ends a hold sets deferred_until to its own moment (due at once)")
    assert BARE_ISO.match(goal["deferred_until"]), "bare naive ISO: no zone, no fraction (rb-101937)"
    assert datetime.strptime(goal["deferred_until"], FMT) <= datetime.now(), "never a future date (rb-101937)"
    assert goal["release_negatives"] == seed["release_negatives"], "the release record is history, not state to edit"
    assert _held_by_reader(goal) is None, "the selector's reader must no longer hold the goal"
    offered, dropped = _offered(goal)
    assert offered is True and dropped == [], "the goal must be offered to a worker's walk again"


@pytest.mark.parametrize("name", UNTOUCHED)
def test_a_defer_clear_with_no_hold_moves_nothing_but_the_defer(daemon_runs, name):
    """ABSENCE CONTROL for the same two sites: with no hold in force the clear is what it was. Every other
    field the goal had, deferred_until included, comes back exactly as seeded.

    Mutation expectation: RED under "stamp on every clear" and under a reader that ignores `recurring`,
    the window, the entry kind or a releaser's own deferred_until; GREEN when the stamp is removed."""
    run = daemon_runs[name]
    seed, goal = run["seed"], run["goal"]
    assert run["answer"]["ok"], run["answer"]["body"]
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None, "the clear itself must land"
    assert goal.get("deferred_until") == seed.get("deferred_until"), "deferred_until is not this clear's to move"
    for key, value in seed.items():
        if key not in CLEAR_OWN_FIELDS:
            assert goal.get(key) == value, key
    assert not [w for w in run["answer"]["warnings"] if "not-due release" in w]


@pytest.mark.parametrize("name", HTTP_STAMPED)
def test_the_discharge_names_the_release_it_ended(daemon_runs, name):
    """The caller sees one line naming the release it discharged: the daemon returns it in warnings[] and
    aspirations-update-goal.sh prints those to stderr. With two not-due entries it names the NEWEST one,
    the one the hold was reading."""
    run = daemon_runs[name]
    released = _newest_not_due(run["seed"])
    named = [w for w in run["answer"]["warnings"] if released in w]
    assert len(named) == 1, run["answer"]["warnings"]
    assert "not-due release" in named[0] and run["seed"]["id"] in named[0], named[0]


# --- 4. the CLI twin ----------------------------------------------------------------

def test_the_cli_twin_ends_the_hold_and_names_the_release(cli_runs):
    """POSITIVE PIN for the twin credential-defer-recheck shells to (guard-742): same stamp, same readback,
    and the line goes to stderr. Mutation expectation: RED when only the daemon copy carries the fix."""
    run = cli_runs["plain"]
    seed, goal, proc = run["seed"], run["goal"], run["proc"]
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None
    assert goal["deferred_until"] == goal["last_modified"] and BARE_ISO.match(goal["deferred_until"])
    assert _held_by_reader(goal) is None and _offered(goal) == (True, [])
    assert _newest_not_due(seed) in proc.stderr and "not-due release" in proc.stderr, proc.stderr


def test_the_cli_twin_ends_the_hold_on_a_recurring_goal_under_a_live_pull_signal(cli_runs):
    """POSITIVE PIN for the twin on the arm  added: a recurring goal held because a live pull_signal
    bypasses its schedule is discharged by the same clear. Mutation expectation: RED when the twin reads the
    goal without its pull_signal."""
    run = cli_runs["recurring-live-pull-signal"]
    seed, goal, proc = run["seed"], run["goal"], run["proc"]
    assert _held_by_reader(seed) is not None, "the seed must start held"
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None
    assert goal["deferred_until"] == goal["last_modified"] and BARE_ISO.match(goal["deferred_until"])
    assert _held_by_reader(goal) is None and _offered(goal) == (True, [])
    assert _newest_not_due(seed) in proc.stderr and "not-due release" in proc.stderr, proc.stderr


def test_the_cli_twin_leaves_a_goal_with_no_hold_alone(cli_runs):
    """ABSENCE CONTROL for the twin: a recurring goal with no live pull_signal is not held, so its clear
    stamps nothing."""
    run = cli_runs["recurring"]
    seed, goal, proc = run["seed"], run["goal"], run["proc"]
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert goal["defer_reason"] is None and goal.get("deferred_until") == seed.get("deferred_until")
    assert "not-due release" not in proc.stderr


# --- 5. the deferred_until clear () ----------------------------------------

_NO_DEFER = {"defer_reason": None, "defer_reason_set_at": None}


def _dud_cases() -> dict:
    """case id -> {overrides on the default goal, writes: the fields set to null in order, end}.

    end `stamped`: the writes leave the goal offerable, deferred_until at the last write's moment.
    end `held`: the release held the goal before the write (no date, or a date from before it) and still does.
    end `deferred`: a defer_reason still holds the goal, so the null stands as written.
    end `free`: no hold for the null to restart; the write is a plain clear."""
    ahead = _ts(-1.5)
    wait_before = _verification(_wait(_ts(2.1)))  # anchored before the 2 h release: keeps the hold
    return {
        "g-391-127-order": {"overrides": {"deferred_until": ahead, "verification": wait_before},
                            "writes": ["defer_reason", "deferred_until"], "end": "stamped"},
        "reverse-order": {"overrides": {"deferred_until": ahead, "verification": wait_before},
                          "writes": ["deferred_until", "defer_reason"], "end": "stamped"},
        "date-ahead": {"overrides": dict(_NO_DEFER, deferred_until=_ts(-6.0)),
                       "writes": ["deferred_until"], "end": "stamped"},
        "date-passed-after-release": {"overrides": dict(_NO_DEFER, deferred_until=_ts(1.0)),
                                      "writes": ["deferred_until"], "end": "stamped"},
        "date-before-release": {"overrides": dict(_NO_DEFER, deferred_until=_ts(5.0)),
                                "writes": ["deferred_until"], "end": "held"},
        "no-date": {"overrides": dict(_NO_DEFER), "writes": ["deferred_until"], "end": "held"},
        "still-deferred": {"overrides": {"deferred_until": ahead}, "writes": ["deferred_until"], "end": "deferred"},
        "no-release-entry": {"overrides": dict(_NO_DEFER, deferred_until=ahead, release_negatives=[]),
                             "writes": ["deferred_until"], "end": "free"},
        "other-kinds-only": {"overrides": dict(_NO_DEFER, deferred_until=ahead, release_negatives=[
                                 _entry(k, 2.0) for k in ("locus", "progress", "role", "other")]),
                             "writes": ["deferred_until"], "end": "free"},
        "outside-the-window": {"overrides": dict(_NO_DEFER, deferred_until=ahead,
                                                 release_negatives=[_entry("not-due", 13.0)]),
                               "writes": ["deferred_until"], "end": "free"},
        "recurring": {"overrides": dict(_NO_DEFER, deferred_until=ahead, recurring=True, interval_hours=24),
                      "writes": ["deferred_until"], "end": "free"},
        "wait-after-release": {"overrides": dict(_NO_DEFER, deferred_until=ahead,
                                                 verification=_verification(_wait(_ts(1.0)))),
                               "writes": ["deferred_until"], "end": "free"},
    }


def _dud_names(end: str) -> list:
    return [n for n, c in _dud_cases().items() if c["end"] == end]


def _named_holds(answers: list) -> list:
    return [w for a in answers for w in a["warnings"] if "not-due release" in w]


@pytest.fixture(scope="module")
def dud_runs():
    """Every section-5 case in ONE tmp world against ONE fixture daemon, its writes in order, read back."""
    cases = _dud_cases()
    ids = {name: f"g-900-{i + 31:02d}" for i, name in enumerate(cases)}
    seeds = {name: _seed_goal(ids[name], c["overrides"]) for name, c in cases.items()}
    answers = {}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), list(seeds.values()))
        with DaemonFixture(world) as df:
            for name, c in cases.items():
                answers[name] = []
                for field in c["writes"]:
                    status, body = _http_clear(df.port, ids[name], field)
                    answers[name].append({"field": field, "ok": status == 200,
                                          "warnings": body.get("warnings") or [], "body": body})
        persisted = _read_goals(world)
    return {name: {"seed": seeds[name], "goal": persisted[ids[name]], "answers": answers[name]}
            for name in cases}


@pytest.fixture(scope="module")
def cli_dud_runs():
    """Five section-5 cases through the CLI twin, one subprocess per write, in order (guard-742)."""
    cases = {n: c for n, c in _dud_cases().items() if n in (
        "g-391-127-order", "reverse-order", "date-before-release", "still-deferred", "recurring")}
    ids = {name: f"g-900-{i + 51:02d}" for i, name in enumerate(cases)}
    seeds = {name: _seed_goal(ids[name], c["overrides"]) for name, c in cases.items()}
    procs = {}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), list(seeds.values()))
        meta = Path(tmpd) / "meta"
        meta.mkdir()
        env = dict(os.environ)
        env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                    "STORAGE_BACKEND": "local"})
        for name, c in cases.items():
            procs[name] = [subprocess.run(
                [sys.executable, str(CORE_SCRIPTS / "aspirations.py"), "--source", "world",
                 "update-goal", seeds[name]["id"], field, "null"],
                capture_output=True, text=True, env=env, cwd=str(PROJECT_ROOT), timeout=120)
                for field in c["writes"]]
        persisted = _read_goals(world)
    return {name: {"seed": seeds[name], "goal": persisted[ids[name]], "procs": procs[name]} for name in cases}


@pytest.mark.parametrize("name", list(_dud_cases()))
def test_each_deferred_until_seed_starts_where_its_label_says(name):
    """POSITIVE CONTROL for section 5, through the long-standing reader. A `stamped` or `deferred` seed is
    free while its date stands and held once the date is gone; a `held` seed is held already; a `free`
    seed is held neither way. A mis-seeded case cannot make the pins below vacuous."""
    case = _dud_cases()[name]
    seed = _seed_goal("g-900-50", case["overrides"])
    bare = dict(seed, deferred_until=None)
    if case["end"] in ("stamped", "deferred"):
        assert _held_by_reader(seed) is None, "its date ends the hold while it stands"
        assert _held_by_reader(bare) == _newest_not_due(seed), "nulling the date restarts the hold"
    elif case["end"] == "held":
        assert _held_by_reader(seed) == _newest_not_due(seed), "the release holds the goal already"
    else:
        assert _held_by_reader(seed) is None and _held_by_reader(bare) is None, name


@pytest.mark.parametrize("name", _dud_names("stamped"))
def test_a_deferred_until_clear_does_not_bring_back_a_hold_its_date_had_ended(dud_runs, name):
    """POSITIVE PIN, daemon. After the writes the goal is offered: deferred_until is the last write's own
    moment, bare naive ISO, not ahead, at or after the release, and the release record is untouched.

    Fails on the code before g-378-18689 for every case but reverse-order, where the defer clear runs
    last and its g-391-49 stamp ends the hold. Mutation expectation: RED when the stamp is removed."""
    run = dud_runs[name]
    seed, goal = run["seed"], run["goal"]
    assert all(a["ok"] for a in run["answers"]), [a["body"] for a in run["answers"]]
    assert goal["defer_reason"] is None and goal["defer_reason_set_at"] is None
    assert goal["last_modified"] > seed["last_modified"], "the clears are writes"
    assert goal["deferred_until"] == goal["last_modified"], "due at the last write's own moment"
    assert BARE_ISO.match(goal["deferred_until"]), "bare naive ISO: no zone, no fraction (rb-101937)"
    stamped = datetime.strptime(goal["deferred_until"], FMT)
    assert stamped <= datetime.now(), "never a future date (rb-101937)"
    assert stamped >= datetime.strptime(_newest_not_due(seed), FMT), "at or after the release it ends"
    assert goal["release_negatives"] == seed["release_negatives"]
    assert _held_by_reader(goal) is None, "the selector's reader must not hold the goal"
    assert _offered(goal) == (True, []), "the goal must be offered to a worker's walk"


@pytest.mark.parametrize("name", [n for n in _dud_names("stamped")
                                  if _dud_cases()[n]["writes"][-1] == "deferred_until"])
def test_the_deferred_until_stamp_names_the_release_and_the_old_date(dud_runs, name):
    """The deferred_until write returns one line naming the release it kept ended and the date it
    replaced; a defer clear before it, with the date still standing, named nothing."""
    run = dud_runs[name]
    seed, last = run["seed"], run["answers"][-1]
    lines = [w for w in last["warnings"] if "g-378-18689" in w]
    assert len(lines) == 1, last["warnings"]
    assert seed["id"] in lines[0] and _newest_not_due(seed) in lines[0], lines[0]
    assert seed["deferred_until"] in lines[0], lines[0]
    assert _named_holds(run["answers"][:-1]) == [], "the earlier defer clear ended no hold"


def test_reverse_order_leaves_the_discharge_to_the_defer_clear(dud_runs):
    """deferred_until first, defer_reason second: the first write sees a defer still standing and stamps
    nothing; the defer clear then reads the hold the null left and ends it (g-391-49). One stamp, by the
    write that made the goal due. Mutation expectation: RED when the defer_reason condition is dropped
    from the deferred_until branch (the first write would stamp, and the clear would find no hold)."""
    run = dud_runs["reverse-order"]
    first, second = run["answers"]
    assert _named_holds([first]) == [], first["warnings"]
    named = [w for w in second["warnings"] if "g-391-49" in w]
    assert len(named) == 1 and _newest_not_due(run["seed"]) in named[0], second["warnings"]


@pytest.mark.parametrize("name", _dud_names("held"))
def test_a_deferred_until_clear_ends_no_hold_it_did_not_restart(dud_runs, name):
    """MINIMAL-VARIANT PIN. The release held the goal before the write (no date, or a date from before
    the release), so the null restarts nothing and ends nothing: deferred_until ends empty, the hold still
    reads and no line is returned. A write that changed no hold must not lift a Body's not-due decision
    (as _retire_spent_waits). Mutation expectation: RED when the check on the old date is dropped."""
    run = dud_runs[name]
    seed, goal = run["seed"], run["goal"]
    assert all(a["ok"] for a in run["answers"]), [a["body"] for a in run["answers"]]
    assert goal.get("deferred_until") is None
    assert _held_by_reader(goal) == _newest_not_due(seed), "the release still holds the goal"
    assert _named_holds(run["answers"]) == []
    for key, value in seed.items():
        if key not in ("deferred_until", "last_modified"):
            assert goal.get(key) == value, key


def test_a_deferred_until_clear_on_a_goal_still_deferred_stamps_nothing(dud_runs):
    """A defer_reason still holds the goal, so the null stands as written; the defer's own clear ends the
    hold later (reverse-order pins that). A past date never sits on a deferred goal: the scorer's
    deferred_readiness term reads any past date. Mutation expectation: RED when the defer_reason condition
    is dropped."""
    run = dud_runs["still-deferred"]
    seed, goal = run["seed"], run["goal"]
    assert all(a["ok"] for a in run["answers"]), [a["body"] for a in run["answers"]]
    assert goal["defer_reason"] == seed["defer_reason"] and goal.get("deferred_until") is None
    assert _named_holds(run["answers"]) == []


@pytest.mark.parametrize("name", _dud_names("free"))
def test_a_deferred_until_clear_with_no_hold_to_restart_is_a_plain_clear(dud_runs, name):
    """ABSENCE CONTROL: with no hold for the null to restart, deferred_until ends empty, every other field
    comes back as seeded and no line is returned. Mutation expectation: RED under "stamp on every
    deferred_until clear"."""
    run = dud_runs[name]
    seed, goal = run["seed"], run["goal"]
    assert all(a["ok"] for a in run["answers"]), [a["body"] for a in run["answers"]]
    assert goal.get("deferred_until") is None
    for key, value in seed.items():
        if key not in ("deferred_until", "last_modified"):
            assert goal.get(key) == value, key
    assert _named_holds(run["answers"]) == []


def test_the_cli_twin_does_not_bring_back_a_hold_a_date_had_ended(cli_dud_runs):
    """POSITIVE PIN, CLI twin (guard-742): the  order ends offerable, and the deferred_until
    write's stderr names the release. Mutation expectation: RED when only the daemon copy carries the fix."""
    run = cli_dud_runs["g-391-127-order"]
    seed, goal, procs = run["seed"], run["goal"], run["procs"]
    assert all(p.returncode == 0 for p in procs), [(p.stdout, p.stderr) for p in procs]
    assert goal["defer_reason"] is None and goal["deferred_until"] == goal["last_modified"]
    assert BARE_ISO.match(goal["deferred_until"])
    assert _held_by_reader(goal) is None and _offered(goal) == (True, [])
    assert "not-due release" not in procs[0].stderr, procs[0].stderr
    assert "g-378-18689" in procs[1].stderr and _newest_not_due(seed) in procs[1].stderr, procs[1].stderr


def test_the_cli_twin_ends_reverse_order_by_the_defer_clear(cli_dud_runs):
    """reverse-order through the twin: the deferred_until write, with the defer still standing, prints
    nothing; the defer clear then ends the hold (g-391-49) and the goal is offered, so both orders end
    with no hold in both writers. Mutation expectation: RED when the defer_reason condition is dropped
    from the twin's deferred_until branch."""
    run = cli_dud_runs["reverse-order"]
    seed, goal, procs = run["seed"], run["goal"], run["procs"]
    assert all(p.returncode == 0 for p in procs), [(p.stdout, p.stderr) for p in procs]
    assert goal["defer_reason"] is None and goal["deferred_until"] == goal["last_modified"]
    assert _held_by_reader(goal) is None and _offered(goal) == (True, [])
    assert "not-due release" not in procs[0].stderr, procs[0].stderr
    assert "g-391-49" in procs[1].stderr and _newest_not_due(seed) in procs[1].stderr, procs[1].stderr


@pytest.mark.parametrize("name", ["date-before-release", "still-deferred", "recurring"])
def test_the_cli_twin_stamps_nothing_where_the_daemon_stamps_nothing(cli_dud_runs, name):
    """ABSENCE CONTROLS for the twin: a goal held before the write, a goal still deferred, and a goal no
    hold can reach all keep the null as written and every other field as seeded, with nothing on stderr."""
    run = cli_dud_runs[name]
    seed, goal, procs = run["seed"], run["goal"], run["procs"]
    assert all(p.returncode == 0 for p in procs), [(p.stdout, p.stderr) for p in procs]
    assert goal.get("deferred_until") is None and goal.get("defer_reason") == seed.get("defer_reason")
    for key, value in seed.items():
        if key not in ("deferred_until", "last_modified"):
            assert goal.get(key) == value, key
    assert not [p.stderr for p in procs if "not-due release" in p.stderr]
