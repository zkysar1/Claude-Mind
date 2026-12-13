#!/usr/bin/env python3
""": clearing a goal's defer ends a not-due release's fleet-wide hold on it.

THE DEFECT. A Body that releases a goal `--reason-kind not-due` holds it out of EVERY box's walk for 12 h
(reducer_selection_policy.latest_not_due_release_at reads release_negatives, deferred_until and the stored
waits, and nothing else). Clearing the goal's defer is the explicit signal that what it waited for has come,
and it writes none of the three: a goal whose wait ended an hour into the window stayed unselectable for
eleven more hours, until the owner seat lifted it by hand (rb-102572). The defer sweeps clear defers the same
way, so a sweep clear left the hold in place too.

THE FIX. The defer-clear write sets `deferred_until` to its own moment when the selector's own predicate says a hold
is in force (one function, reducer_selection_policy.goal_not_due_release_at, read by the selector and by both
update-goal writers), and names the release it ended. A goal with no hold keeps every field it had.

WHAT IS PINNED, site by site, each with a POSITIVE pin (a held goal ends up offerable) AND an ABSENCE control
(a goal with no hold is not touched). The first alone is satisfied by "stamp on every clear", the second by
"never stamp" (guard-4166):
  1. the shared reader, on a goal record, and the selector's use of it
  2. the daemon's update-goal: the live path of every aspirations-update-goal.sh call
  3. the unattended defer sweeps that clear through the daemon client (precondition-defer-recheck, defer-recheck)
  4. the CLI twin of update-goal, which credential-defer-recheck still shells to (guard-742)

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
        # no hold in force: nothing but the defer's own fields moves
        "no-release-entry": {"overrides": {"release_negatives": []}, "stamp": False, "route": "http"},
        "other-kinds-only": {"overrides": {"release_negatives": [_entry(k, 2.0) for k in
                                                                   ("locus", "progress", "role", "other")]},
                             "stamp": False, "route": "http"},
        "outside-the-window": {"overrides": {"release_negatives": [_entry("not-due", 13.0)]},
                               "stamp": False, "route": "http"},
        "recurring": {"overrides": {"recurring": True, "interval_hours": 24}, "stamp": False, "route": "http"},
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


def _held_by_reader(goal: dict, now=None):
    """The hold on a goal RECORD through the long-standing reader and its own arguments, so a test of
    the discharge does not lean on the function the fix adds."""
    verification = goal.get("verification")
    return R.latest_not_due_release_at(
        goal.get("release_negatives"), now or datetime.now(), recurring=bool(goal.get("recurring")),
        deferred_until=goal.get("deferred_until"),
        preconditions=verification.get("preconditions") if isinstance(verification, dict) else None)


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

def _http_clear(port: int, goal_id: str):
    """POST the update-goal call aspirations-update-goal.sh makes for `defer_reason null`."""
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={goal_id}&field=defer_reason&source=world")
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
    cases = {"plain": {}, "recurring": {"recurring": True, "interval_hours": 24}}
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
    `recurring`, `deferred_until` or the stored waits from the arguments it passes on."""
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


def test_the_cli_twin_leaves_a_goal_with_no_hold_alone(cli_runs):
    """ABSENCE CONTROL for the twin: a recurring goal is never held, so its clear stamps nothing."""
    run = cli_runs["recurring"]
    seed, goal, proc = run["seed"], run["goal"], run["proc"]
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert goal["defer_reason"] is None and goal.get("deferred_until") == seed.get("deferred_until")
    assert "not-due release" not in proc.stderr
