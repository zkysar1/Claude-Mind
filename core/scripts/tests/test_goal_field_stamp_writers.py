"""test_goal_field_stamp_writers.py - every writer of a stamped goal field stamps it
(g-115-15406).

WHAT IS PINNED. coordination_merge._merge_goal lets the copy with the strictly later
amended_fields[<field>] stamp decide each of blocked_by and blocked_since (that half is
pinned in test_goal_field_amendment_survives_merge.py). A merge tier with no writer
leaves the bug live (rb-5493), and an UNSTAMPED later write loses to an EARLIER stamped
one, so each writer of those two fields stamps, in the same mutation as the field
(core/scripts/_goal_field_stamp.py). The writers, by file and function:

  core/scripts/aspirations.py        cmd_update_goal          the CLI door: the field write
                                     and its blocked_since cascades
  core/scripts/aspirations.py        _clear_stale_blockers    the CLI cascade
  mind_api/src/endpoints/aspirations_write.py  update_goal    the daemon door (twin of the CLI)
  mind_api/src/endpoints/aspirations_write.py  _clear_stale_blockers_inline  the daemon cascade
  core/scripts/_decomposed_dependents.py       apply          the decomposition re-pointer,
                                     called from both doors

dependent-unblock.py and delivery-recheck.py write blocked_by through
aspirations-update-goal.sh, so they ride the door.

The tripwire at the end scans EVERY production source under core/scripts and mind_api/src,
not only the files above: a census on 2026-11-24 (954 files) found 13 functions that write
a stamped field, one of them in a fourth file.

LEFT TO THE BASE PICK, and why (the tripwire at the end names each):
  - creation: _add_goal_once and the aspiration add route set blocked_since on a goal
    that no peer holds yet, so no peer copy carries a stamp to lose to.
    aspirations-file-goalset.py build_body is that route's client: the body of a goal that
    does not exist yet. booked_run.py _goal and primitive-goal-file.py build_goal build such
    bodies too.
  - the terminal normalizers null blocked_since (and blocked_by, in the daemon's
    per-aspiration twin) on a goal that is already terminal. No reader consumes those two
    fields on a terminal goal, and the next write renormalizes whatever a merge hands back.
  - not writers of a goal: dependency-cycle-check.py _build_edge_kinds and main use the two
    field names as edge labels and report keys in a detective-only report.
  - every other goal field, verification.preconditions included.

THE MUTANT EACH GROUP KILLS:
  - the helper never stamps, stamps an unchanged field, or does not advance a stamp that
    is not older: RED in the helper cases and in every writer case.
  - one door's cascade, one door's field-write block or the re-pointer loses its stamp:
    RED in that writer's cases, on that door only.
  - the writer to merge cases (guard-3871) go RED when a stamp is missing or the merge
    tier is removed: a stale peer copy with a LATER last_modified (shape 5) puts the
    removed blocker back.

HERMETIC. A tmp world. The daemon runs in process (DaemonFixture); the CLI runs as a
subprocess with MIND_WORLD, MIND_META and MIND_AGENT_DIR pinned to the tmp tree and
STORAGE_BACKEND=local (guard-955). No case writes status=completed through the CLI: that
value runs the uncommitted-work gate against the real working tree; the terminal write
used here is skipped (the cascade is keyed on every terminal status).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_goal_field_stamp_writers.py -v
"""
from __future__ import annotations

import ast
import copy
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO = CORE_SCRIPTS.parent.parent
for _p in (str(SCRIPT_DIR), str(CORE_SCRIPTS), str(REPO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _decomposed_dependents as DD  # noqa: E402
import _goal_field_stamp as stamp  # noqa: E402
import aspirations as cli_mod  # noqa: E402
import coordination_merge as cm  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from _goal_fields import GOAL_KNOWN_FIELDS  # noqa: E402
from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ledger = _load("git_merge_ayoai_ledger_for_goal_field_stamp_tests",
               "git-merge-ayoai-ledger.py")

AGENT = "stampfixture"            # no agents/<AGENT> directory exists; pinned below
ASP_ID = "asp-911"
T_BLOCK = "2026-11-18T09:00:00"   # when a dependent was blocked
T_LM = "2026-11-18T10:00:00"      # its last_modified before the write
AHEAD = "2099-01-01T00:00:00"     # a stamp written by a box whose clock runs ahead
AHEAD_PLUS_1 = "2099-01-01T00:00:01"
STALE_LATER = "2026-11-25T00:00:00"
DOORS = ("cli", "daemon")
FIXED_TIMES = {T_BLOCK, T_LM, AHEAD, AHEAD_PLUS_1, STALE_LATER}

BLOCKER, DEP_ALL, DEP_PART, OTHER, BYSTANDER = (
    "g-911-01", "g-911-02", "g-911-03", "g-911-04", "g-911-05")
TARGET, SECOND = "g-911-10", "g-911-06"
PARENT, DEP_LIVE, DEP_DONE = "g-911-20", "g-911-21", "g-911-22"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _goal(gid: str, status: str = "pending", **kw) -> dict:
    g = {
        "id": gid,
        "title": f"fixture {gid}",
        "description": f"fixture goal {gid}",
        "status": status,
        "priority": "MEDIUM",
        "blocked_by": [],
        "last_modified": T_LM,
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
    }
    g.update(kw)
    return g


def _blocked(gid: str, blocked_by, **kw) -> dict:
    return _goal(gid, status="blocked", blocked_by=copy.deepcopy(blocked_by),
                 blocked_since=T_BLOCK, **kw)


def _cascade_goals(ahead: bool = False) -> list:
    held = {stamp.MAP_FIELD: {"blocked_by": AHEAD, "blocked_since": AHEAD}} if ahead else {}
    return [
        _goal(BLOCKER),
        _blocked(DEP_ALL, [BLOCKER], **held),    # waits on the blocker alone
        _blocked(DEP_PART, [BLOCKER, OTHER]),    # keeps a second blocker
        _goal(OTHER),
        _blocked(BYSTANDER, [OTHER]),            # not waiting on the blocker
    ]


def _decomp_goals() -> list:
    return [
        _goal(PARENT, status="in-progress"),
        _goal(f"{PARENT}-a", parent_goal=PARENT, origin_signal=f"decomposition:{PARENT}"),
        _goal(f"{PARENT}-b", parent_goal=PARENT, origin_signal=f"decomposition:{PARENT}",
              blocked_by=[f"{PARENT}-a"]),
        _blocked(DEP_LIVE, [PARENT]),
        _goal(DEP_DONE, status="completed", blocked_by=[PARENT], completed_at=T_LM),
    ]


# name -> (the goals before, the writes: (goal id, field, value))
SCENARIOS = {
    "cascade": (_cascade_goals, [(BLOCKER, "status", "skipped")]),
    "cascade-ahead": (lambda: _cascade_goals(ahead=True), [(BLOCKER, "status", "skipped")]),
    "set": (lambda: [_goal(TARGET), _goal(OTHER)], [(TARGET, "blocked_by", [OTHER])]),
    "extend": (lambda: [_blocked(TARGET, [OTHER]), _goal(OTHER), _goal(SECOND)],
               [(TARGET, "blocked_by", [OTHER, SECOND])]),
    "clear": (lambda: [_blocked(TARGET, [OTHER]), _goal(OTHER)],
              [(TARGET, "blocked_by", [])]),
    "clear-ahead": (lambda: [_blocked(TARGET, [OTHER],
                                      **{stamp.MAP_FIELD: {"blocked_by": AHEAD}}), _goal(OTHER)],
                    [(TARGET, "blocked_by", [])]),
    "same": (lambda: [_blocked(TARGET, [OTHER]), _goal(OTHER)],
             [(TARGET, "blocked_by", [OTHER])]),
    "mark-blocked": (lambda: [_goal(TARGET, blocked_by=[OTHER]), _goal(OTHER)],
                     [(TARGET, "status", "blocked")]),
    "unrelated": (lambda: [_blocked(TARGET, [OTHER]), _goal(OTHER)],
                  [(TARGET, "priority", "LOW")]),
    "decomposed": (_decomp_goals, [(PARENT, "status", "decomposed")]),
}


def _make_world(tmp: Path, goals: list) -> Path:
    """A tmp world holding one aspiration with these goals, plus the tmp meta and
    agent directories the CLI door is pinned to."""
    world = tmp / "world"
    world.mkdir()
    asp = {
        "id": ASP_ID,
        "title": "goal field stamp fixture",
        "motivation": "Pin that every writer of a stamped goal field stamps it",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": copy.deepcopy(goals),
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=True) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    (tmp / "meta").mkdir()
    agent_dir = tmp / AGENT
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _goals_in(blob: bytes) -> dict:
    out = {}
    for line in blob.decode("utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                out[g["id"]] = g
    return out


def _daemon_update(port: int, goal_id: str, field: str, value) -> tuple:
    """POST the update-goal call aspirations-update-goal.sh makes."""
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={goal_id}&field={field}&source=world")
    req = urllib.request.Request(
        url, data=json.dumps(value).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _cli_update(world: Path, goal_id: str, field: str, value) -> subprocess.CompletedProcess:
    """Drive the real argparse entry point against the tmp tree. --source is a
    TOP-LEVEL argument and precedes the subcommand; MIND_SID is removed so no
    session-scoped path is derived for the fixture agent."""
    env = dict(os.environ)
    env.update({
        "MIND_WORLD": str(world),
        "MIND_META": str(world.parent / "meta"),
        "MIND_AGENT": AGENT,
        "MIND_AGENT_DIR": str(world.parent / AGENT),
        "STORAGE_BACKEND": "local",
    })
    env.pop("MIND_SID", None)
    text = value if isinstance(value, str) else json.dumps(value)
    return subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "aspirations.py"), "--source", "world",
         "update-goal", goal_id, field, text],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=180)


def _write(door: str, world: Path, writes: list) -> None:
    """Apply each (goal id, field, value) through one door, in order. A refusal
    fails the test with the door's own message, so a gate on the fixture is never
    mistaken for the behaviour under test."""
    if door == "daemon":
        with DaemonFixture(world, agent=AGENT) as df:
            for goal_id, field, value in writes:
                status, body = _daemon_update(df.port, goal_id, field, value)
                assert status == 200, (
                    f"daemon update-goal {goal_id} {field}={value!r}: status={status} "
                    f"body={body[-1500:]!r}")
        return
    for goal_id, field, value in writes:
        proc = _cli_update(world, goal_id, field, value)
        assert proc.returncode == 0, (
            f"CLI update-goal {goal_id} {field}={value!r}: rc={proc.returncode}\n"
            f"stdout={proc.stdout[-1500:]}\nstderr={proc.stderr[-1500:]}")


_RUNS: dict = {}


def _run(door: str, name: str) -> dict:
    """One scenario through one door, once per process: the bytes before and after, the
    goals after, and the clock window the write ran in (second resolution)."""
    key = (door, name)
    if key not in _RUNS:
        make_goals, writes = SCENARIOS[name]
        with tempfile.TemporaryDirectory() as tmpd:
            world = _make_world(Path(tmpd), make_goals())
            before = (world / "aspirations.jsonl").read_bytes()
            t0 = _now()
            _write(door, world, writes)
            t1 = _now()
            after = (world / "aspirations.jsonl").read_bytes()
        _RUNS[key] = {"before": before, "after": after, "goals": _goals_in(after),
                      "t0": t0, "t1": t1}
    return _RUNS[key]


def _stamps_of(g: dict) -> dict:
    held = g.get(stamp.MAP_FIELD)
    return dict(held) if isinstance(held, dict) else {}


def _assert_stamped_in_window(door: str, r: dict, g: dict, fields: list) -> None:
    stamps = _stamps_of(g)
    assert sorted(stamps) == sorted(fields), (
        f"{door}: {g['id']} carries stamps for {sorted(stamps)}, expected {sorted(fields)}")
    for f in fields:
        assert stamp.read(g, f) == stamps[f], f"{door}: malformed stamp {stamps[f]!r}"
        assert r["t0"] <= stamps[f] <= r["t1"], (door, g["id"], f, stamps[f], r["t0"], r["t1"])


# --- the helper: the writers' contract ----------------------------------------------

def test_the_one_definition_is_shared_by_every_writer_and_the_merge():
    """guard-742: no door, cascade or merge carries a twin of the helper."""
    assert cli_mod._goal_field_stamp is stamp
    assert aw._goal_field_stamp is stamp
    assert DD._goal_field_stamp is stamp
    assert stamp.MAP_FIELD == cm._AMEND_STAMP_FIELD
    assert stamp.STAMPED_FIELDS is cm._GOAL_STAMPED_FIELDS


def test_the_stamp_map_is_a_registered_goal_field():
    """An unregistered goal field is a census-ratchet regression and is refused by the
    update endpoint (core/scripts/_goal_fields.py)."""
    assert stamp.MAP_FIELD in GOAL_KNOWN_FIELDS


def test_a_goal_no_stamped_field_changed_on_is_left_byte_identical():
    g = {"id": "g-1", "blocked_by": ["g-2"], "blocked_since": T_BLOCK}
    before = stamp.snapshot(g)
    kept = copy.deepcopy(g)
    assert stamp.stamp_changes(g, before, T_LM) == []
    assert g == kept and stamp.MAP_FIELD not in g


def test_only_the_field_that_changed_is_stamped():
    g = {"id": "g-1", "blocked_by": ["g-2", "g-3"], "blocked_since": T_BLOCK}
    before = stamp.snapshot(g)
    g["blocked_by"] = ["g-3"]
    assert stamp.stamp_changes(g, before, T_LM) == ["blocked_by"]
    assert g[stamp.MAP_FIELD] == {"blocked_by": T_LM}


def test_both_fields_are_stamped_when_both_changed():
    g = {"id": "g-1", "blocked_by": ["g-2"], "blocked_since": T_BLOCK}
    before = stamp.snapshot(g)
    g["blocked_by"] = []
    g["blocked_since"] = None
    assert stamp.stamp_changes(g, before, T_LM) == ["blocked_by", "blocked_since"]
    assert g[stamp.MAP_FIELD] == {"blocked_by": T_LM, "blocked_since": T_LM}


def test_a_rewrite_to_the_value_it_held_does_not_stamp():
    """A no-op write must not outrank a peer's real change.

    Mutation expectation: RED when the comparison is dropped and every field is stamped.
    """
    g = {"id": "g-1", "blocked_by": ["g-2"], "blocked_since": T_BLOCK}
    before = stamp.snapshot(g)
    g["blocked_by"] = ["g-2"]
    g["blocked_since"] = T_BLOCK
    assert stamp.stamp_changes(g, before, T_LM) == []
    assert stamp.MAP_FIELD not in g


def test_a_change_of_list_order_is_a_change():
    g = {"id": "g-1", "blocked_by": ["g-2", "g-3"]}
    before = stamp.snapshot(g)
    g["blocked_by"] = ["g-3", "g-2"]
    assert stamp.stamp_changes(g, before, T_LM) == ["blocked_by"]


def test_an_absent_key_reads_as_none():
    absent = {"id": "g-1"}
    before = stamp.snapshot(absent)
    absent["blocked_since"] = None
    assert stamp.stamp_changes(absent, before, T_LM) == [], "absent to None is no change"
    nulled = {"id": "g-1", "blocked_since": None}
    before = stamp.snapshot(nulled)
    del nulled["blocked_since"]
    assert stamp.stamp_changes(nulled, before, T_LM) == [], "None to absent is no change"
    emptied = {"id": "g-1"}
    before = stamp.snapshot(emptied)
    emptied["blocked_by"] = []
    assert stamp.stamp_changes(emptied, before, T_LM) == ["blocked_by"]


def test_an_in_place_mutation_of_the_list_is_seen():
    """snapshot copies, so a writer that edits the list it holds is still detected."""
    g = {"id": "g-1", "blocked_by": ["g-2", "g-3"]}
    before = stamp.snapshot(g)
    g["blocked_by"].remove("g-2")
    assert stamp.stamp_changes(g, before, T_LM) == ["blocked_by"]


@pytest.mark.parametrize("held, now, expected", [
    (None, T_LM, T_LM),
    ("2026-11-18T09:59:59", T_LM, T_LM),
    (T_LM, T_LM, "2026-11-18T10:00:01"),
    (AHEAD, T_LM, AHEAD_PLUS_1),
    ("2026-11-18T23:59:59", "2026-11-18T00:00:00", "2026-11-19T00:00:00"),
])
def test_a_stamp_is_strictly_newer_than_the_stamp_the_copy_holds(held, now, expected):
    """A writer that has seen a stamp writes a later one, in the same second or on a box
    whose clock runs behind.

    Mutation expectation: RED when next_stamp returns its now unconditionally.
    """
    g = {"id": "g-1", "blocked_by": ["g-2"]}
    if held is not None:
        g[stamp.MAP_FIELD] = {"blocked_by": held}
    before = stamp.snapshot(g)
    g["blocked_by"] = []
    stamp.stamp_changes(g, before, now)
    assert g[stamp.MAP_FIELD]["blocked_by"] == expected


def test_a_malformed_held_stamp_is_ignored_and_a_non_dict_map_is_replaced():
    for held in ({"blocked_by": "yesterday"}, {"blocked_by": 5}, "not a map", ["x"]):
        g = {"id": "g-1", "blocked_by": ["g-2"], stamp.MAP_FIELD: held}
        before = stamp.snapshot(g)
        g["blocked_by"] = []
        stamp.stamp_changes(g, before, T_LM)
        assert g[stamp.MAP_FIELD] == {"blocked_by": T_LM}, held


def test_the_map_keeps_the_keys_it_does_not_own_and_is_written_sorted():
    g = {"id": "g-1", "blocked_by": ["g-2"], "blocked_since": T_BLOCK,
         stamp.MAP_FIELD: {"zeta_field": T_BLOCK, "alpha_field": T_BLOCK}}
    before = stamp.snapshot(g)
    g["blocked_by"] = []
    g["blocked_since"] = None
    stamp.stamp_changes(g, before, T_LM)
    assert list(g[stamp.MAP_FIELD]) == ["alpha_field", "blocked_by", "blocked_since", "zeta_field"]
    assert g[stamp.MAP_FIELD]["zeta_field"] == T_BLOCK


def test_read_returns_a_well_formed_stamp_only():
    assert stamp.read({stamp.MAP_FIELD: {"blocked_by": T_LM}}, "blocked_by") == T_LM
    assert stamp.read({stamp.MAP_FIELD: {"blocked_by": "2026-11-18"}}, "blocked_by") is None
    assert stamp.read({stamp.MAP_FIELD: {"blocked_by": "2026-13-45T25:61:61"}}, "blocked_by") is None
    assert stamp.read({stamp.MAP_FIELD: "x"}, "blocked_by") is None
    assert stamp.read({}, "blocked_by") is None


def test_a_writer_that_cannot_name_its_moment_fails_and_leaves_the_goal_alone():
    g = {"id": "g-1", "blocked_by": ["g-2"]}
    before = stamp.snapshot(g)
    g["blocked_by"] = []
    kept = copy.deepcopy(g)
    with pytest.raises(ValueError):
        stamp.stamp_changes(g, before, "2026-11-18")
    assert g == kept


# --- the re-pointer: DD.apply -------------------------------------------------------

def _decomp_items() -> list:
    return [{"id": ASP_ID, "goals": copy.deepcopy(_decomp_goals())}]


def test_apply_stamps_each_goal_it_repoints_and_nothing_else():
    items = _decomp_items()
    lines = DD.apply(items, DD.plan(items, PARENT), PARENT, T_LM)
    by_id = {g["id"]: g for g in items[0]["goals"]}
    live = by_id[DEP_LIVE]
    assert live["blocked_by"] == [f"{PARENT}-b"]
    assert live[stamp.MAP_FIELD] == {"blocked_by": T_LM}, "blocked_since was not touched"
    assert live["blocked_since"] == T_BLOCK and live["last_modified"] == T_LM
    assert stamp.MAP_FIELD not in by_id[DEP_DONE], "a finished goal is left to the strip"
    assert by_id[DEP_DONE]["blocked_by"] == [PARENT]
    assert len(lines) == 1


def test_apply_cannot_be_called_without_the_writes_own_moment():
    """The stamp needs a moment, and the module reads no clock: a caller that forgets it
    must fail, not skip the stamp."""
    items = _decomp_items()
    with pytest.raises(TypeError):
        DD.apply(items, DD.plan(items, PARENT), PARENT)


def test_a_refusal_stamps_nothing():
    items = [{"id": ASP_ID, "goals": [_goal(PARENT), _blocked(DEP_LIVE, [PARENT])]}]
    plan = DD.plan(items, PARENT)
    before = copy.deepcopy(items)
    assert plan["refuse"] is True
    assert DD.apply(items, plan, PARENT, T_LM) == []
    assert items == before


# --- the cascades, function level: shapes the doors cannot easily build ----------------

def _cascade(door: str, items: list, resolved: set) -> None:
    if door == "cli":
        cli_mod._clear_stale_blockers(items, resolved, delivery_gate=False)
    else:
        aw._clear_stale_blockers_inline(items, resolved)


@pytest.mark.parametrize("door", DOORS)
def test_a_legacy_string_blocked_by_is_stamped_when_the_cascade_empties_it(door):
    items = [{"id": ASP_ID, "goals": [_goal(BLOCKER),
                                      _blocked(DEP_ALL, BLOCKER)]}]
    t0 = _now()
    _cascade(door, items, {BLOCKER})
    t1 = _now()
    g = items[0]["goals"][1]
    assert g["blocked_by"] == [] and g["blocked_since"] is None and g["status"] == "pending"
    for f in ("blocked_by", "blocked_since"):
        assert t0 <= stamp.read(g, f) <= t1, (door, f, g.get(stamp.MAP_FIELD))


def test_a_blocker_the_delivery_gate_holds_changes_nothing_and_stamps_nothing(monkeypatch):
    """The CLI cascade keeps an edge whose deliverable is definitively unreachable: no
    write, so no stamp (the stamp rides the change, not the call)."""
    fake = type(sys)("_delivery_gate")
    fake.held_blocker_ids = lambda lookup, resolved: (list(resolved), {})
    monkeypatch.setitem(sys.modules, "_delivery_gate", fake)
    items = [{"id": ASP_ID, "goals": [_goal(BLOCKER), _blocked(DEP_ALL, [BLOCKER])]}]
    kept = copy.deepcopy(items)
    cli_mod._clear_stale_blockers(items, {BLOCKER}, delivery_gate=True)
    assert items == kept


# --- both doors, end to end -------------------------------------------------------------

@pytest.mark.parametrize("door", DOORS)
def test_a_terminal_write_stamps_every_dependent_it_releases(door):
    """A cascade dependent keeps its last_modified, so its blocked_by and blocked_since
    carry their own stamps.

    Mutation expectation: RED on this door when its cascade loses the stamp.
    """
    r = _run(door, "cascade")
    g = r["goals"]
    assert g[BLOCKER]["status"] == "skipped"
    full = g[DEP_ALL]
    assert full["blocked_by"] == [] and full["blocked_since"] is None
    assert full["status"] == "pending", "the g-115-6262 restore still runs"
    _assert_stamped_in_window(door, r, full, ["blocked_by", "blocked_since"])
    part = g[DEP_PART]
    assert part["blocked_by"] == [OTHER] and part["blocked_since"] == T_BLOCK
    _assert_stamped_in_window(door, r, part, ["blocked_by"])
    for dep in (full, part):
        assert dep["last_modified"] == T_LM, (
            f"{door}: the cascade must not move last_modified: the claim rule reads a "
            f"null-claim side with a later last_modified as a release (g-115-2547)")


@pytest.mark.parametrize("door", DOORS)
def test_a_goal_the_cascade_does_not_reach_is_byte_identical(door):
    r = _run(door, "cascade")
    assert r["goals"][BYSTANDER] == _goals_in(r["before"])[BYSTANDER]
    assert r["goals"][OTHER] == _goals_in(r["before"])[OTHER]


@pytest.mark.parametrize("door", DOORS)
def test_a_cascade_stamp_that_is_not_older_is_advanced_one_second(door):
    """The dependent already holds a stamp ahead of this box's clock.

    Mutation expectation: RED when next_stamp returns its now unconditionally.
    """
    full = _run(door, "cascade-ahead")["goals"][DEP_ALL]
    assert full[stamp.MAP_FIELD] == {"blocked_by": AHEAD_PLUS_1, "blocked_since": AHEAD_PLUS_1}


@pytest.mark.parametrize("door", DOORS)
def test_a_decomposed_write_stamps_the_dependents_it_repoints(door):
    """The re-pointer stamps with the decomposing write's own moment; the strip that
    follows stamps the finished dependent whose edge it removes.

    Mutation expectation: RED on both doors when apply loses its stamp, on this door
    alone when the door's strip does.
    """
    r = _run(door, "decomposed")
    g = r["goals"]
    assert g[PARENT]["status"] == "decomposed"
    live = g[DEP_LIVE]
    assert live["blocked_by"] == [f"{PARENT}-b"] and live["blocked_since"] == T_BLOCK
    assert live[stamp.MAP_FIELD] == {"blocked_by": g[PARENT]["last_modified"]}, (
        f"{door}: the re-pointer stamps with the write's own last_modified")
    assert live["last_modified"] == T_LM
    done = g[DEP_DONE]
    assert done["blocked_by"] == []
    _assert_stamped_in_window(door, r, done, ["blocked_by"])


@pytest.mark.parametrize("door", DOORS)
def test_setting_blocked_by_stamps_it_and_the_blocked_since_it_starts(door):
    """A direct write: the generic field write and the blocked_by to blocked_since
    cascade are one mutation, so both stamps carry the write's own last_modified.

    Mutation expectation: RED on this door when its field-write block loses the stamp.
    """
    r = _run(door, "set")
    t = r["goals"][TARGET]
    assert t["blocked_by"] == [OTHER] and t["blocked_since"]
    assert t[stamp.MAP_FIELD] == {"blocked_by": t["last_modified"],
                                  "blocked_since": t["last_modified"]}


@pytest.mark.parametrize("door", DOORS)
def test_extending_blocked_by_stamps_it_but_not_the_blocked_since_it_kept(door):
    t = _run(door, "extend")["goals"][TARGET]
    assert t["blocked_by"] == [OTHER, SECOND] and t["blocked_since"] == T_BLOCK
    assert t[stamp.MAP_FIELD] == {"blocked_by": t["last_modified"]}


@pytest.mark.parametrize("door", DOORS)
def test_clearing_blocked_by_stamps_it_and_the_blocked_since_it_nulls(door):
    t = _run(door, "clear")["goals"][TARGET]
    assert t["blocked_by"] == [] and t["blocked_since"] is None
    assert t[stamp.MAP_FIELD] == {"blocked_by": t["last_modified"],
                                  "blocked_since": t["last_modified"]}


@pytest.mark.parametrize("door", DOORS)
def test_a_direct_stamp_that_is_not_older_is_advanced_one_second(door):
    t = _run(door, "clear-ahead")["goals"][TARGET]
    assert t[stamp.MAP_FIELD] == {"blocked_by": AHEAD_PLUS_1, "blocked_since": t["last_modified"]}


@pytest.mark.parametrize("door", DOORS)
def test_marking_a_goal_blocked_stamps_the_blocked_since_it_starts(door):
    """The status=blocked cascade sets blocked_since when it was unset."""
    t = _run(door, "mark-blocked")["goals"][TARGET]
    assert t["status"] == "blocked" and t["blocked_since"]
    assert t[stamp.MAP_FIELD] == {"blocked_since": t["last_modified"]}


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name", ["same", "unrelated"])
def test_a_write_that_changes_neither_field_writes_no_stamp(door, name):
    """A rewrite of the same list, or a write to another field, must not outrank a
    peer's real change.

    Mutation expectation: RED when the door stamps without comparing.
    """
    t = _run(door, name)["goals"][TARGET]
    assert stamp.MAP_FIELD not in t, f"{door}: stamped a write that changed neither field"


# --- the two doors agree (guard-742) ------------------------------------------------------

def _project(goals: dict) -> dict:
    """The stamped surface of every goal, with each moment of the run replaced by a
    placeholder so the two doors' clocks do not matter."""
    def norm(v):
        if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", v):
            return v if v in FIXED_TIMES else "<now>"
        if isinstance(v, dict):
            return {k: norm(x) for k, x in v.items()}
        return v
    keys = ("status", "blocked_by", "blocked_since", stamp.MAP_FIELD)
    return {gid: {k: norm(g.get(k)) for k in keys if k in g} for gid, g in goals.items()}


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_the_cli_and_the_daemon_leave_the_same_stamped_surface(name):
    cli, daemon = _run("cli", name), _run("daemon", name)
    assert _project(cli["goals"]) == _project(daemon["goals"]), name


# --- writer to merge, end to end (guard-3871) ----------------------------------------------

def _stale_later(before: bytes, goal_ids: list) -> bytes:
    """The copy a peer still holds from before the write, whose last_modified has since
    moved on an unrelated edit: shape 5 of the handler probe, the one a last_modified
    bump cannot cover."""
    lines = []
    for line in before.decode("utf-8").splitlines():
        if not line.strip():
            continue
        asp = json.loads(line)
        for g in asp["goals"]:
            if g["id"] in goal_ids:
                g["last_modified"] = STALE_LATER
                g["priority"] = "LOW"
        lines.append(json.dumps(asp, ensure_ascii=True))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _merge_routes(fresh: bytes, stale: bytes) -> list:
    routes = [
        ("own-cloud merge(fresh, stale)", cm.merge_aspirations(fresh, stale)),
        ("own-cloud merge(stale, fresh)", cm.merge_aspirations(stale, fresh)),
    ]
    for path in ("aspirations.jsonl", "agents/alpha/aspirations.jsonl"):
        routes.append((f"git {path} ours=fresh",
                       ledger.merge_bytes(path, fresh, stale, base=stale)))
        routes.append((f"git {path} ours=stale",
                       ledger.merge_bytes(path, stale, fresh, base=stale)))
    return routes


@pytest.mark.parametrize("door", DOORS)
def test_a_released_dependent_stays_released_through_a_merge_with_a_stale_peer(door):
    r = _run(door, "cascade")
    stale = _stale_later(r["before"], [DEP_ALL, DEP_PART])
    for label, merged in _merge_routes(r["after"], stale):
        g = _goals_in(merged)
        assert g[DEP_ALL]["blocked_by"] == [], f"{door}, {label}"
        assert g[DEP_ALL]["blocked_since"] is None, f"{door}, {label}"
        assert g[DEP_ALL]["status"] == "pending", f"{door}, {label}"
        assert g[DEP_PART]["blocked_by"] == [OTHER], f"{door}, {label}"
        assert g[DEP_PART]["blocked_since"] == T_BLOCK, f"{door}, {label}"


@pytest.mark.parametrize("door", DOORS)
def test_a_repointed_dependent_stays_repointed_through_a_merge_with_a_stale_peer(door):
    r = _run(door, "decomposed")
    stale = _stale_later(r["before"], [DEP_LIVE])
    for label, merged in _merge_routes(r["after"], stale):
        assert _goals_in(merged)[DEP_LIVE]["blocked_by"] == [f"{PARENT}-b"], f"{door}, {label}"


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("name", ["clear", "set"])
def test_a_direct_write_survives_a_merge_with_a_stale_peer(door, name):
    r = _run(door, name)
    written = r["goals"][TARGET]
    stale = _stale_later(r["before"], [TARGET])
    for label, merged in _merge_routes(r["after"], stale):
        g = _goals_in(merged)[TARGET]
        assert g["blocked_by"] == written["blocked_by"], f"{door}, {name}, {label}"
        assert g["blocked_since"] == written["blocked_since"], f"{door}, {name}, {label}"


# --- the tripwire: a new writer that does not stamp fails here ------------------------------

STAMPED = set(stamp.STAMPED_FIELDS)
# Every production source under these roots is scanned, not only the three files that hold the
# stamping writers: a census of the production tree (2026-11-24, 954 files) found 13 functions
# that write a stamped field, and the goal's own list named one of them in a fourth file. A file
# that starts writing blocked_by or blocked_since fails below until it stamps or is named.
GUARDED_ROOTS = (("core/scripts", "*.py"), ("mind_api/src", "**/*.py"))
# (file, function) -> why leaving the function to the base pick is right.
LEFT_TO_THE_BASE_PICK = {
    ("mind_api/src/endpoints/aspirations_write.py", "_add_goal_once"):
        "creation: sets blocked_since on a goal no peer holds yet, so no peer copy "
        "carries a stamp to lose to",
    ("mind_api/src/endpoints/aspirations_write.py", "add"):
        "creation: the aspiration add route, same reason",
    ("core/scripts/aspirations.py", "_normalize_terminal_goal"):
        "terminal normalizer: nulls blocked_since on a goal that is already terminal; no "
        "reader consumes it there and the next write renormalizes",
    ("mind_api/src/endpoints/aspirations_write.py", "_normalize_terminal_goals_in"):
        "terminal normalizer, per aspiration (also nulls blocked_by): same reason",
    ("mind_api/src/endpoints/aspirations_write.py", "_normalize_terminal_goals_cli_parity"):
        "terminal normalizer, whole store (the CLI's semantics): same reason",
    ("core/scripts/aspirations-file-goalset.py", "build_body"):
        "creation: builds the body of an add-goal POST for a goal that does not exist yet and "
        "points its blocked_by at the ids the add route assigned; the add route is left above",
    ("core/scripts/booked_run.py", "_goal"):
        "creation: builds the body of a booked run's add-goal call for a goal that does not "
        "exist yet, its blocked_by naming the run's open skill-check goals; same reason",
    ("core/scripts/primitive-goal-file.py", "build_goal"):
        "creation: builds the body of a cognitive-primitive goal that does not exist yet, "
        "with an empty blocked_by, for aspirations-add-goal.sh; same reason",
    ("core/scripts/decompose-stamp.py", "stamp"):
        "creation: stamps the bodies of sub-goals that do not exist yet and prints them; the "
        "decompose skill files them through the add route, left above",
    ("core/scripts/hypothesis-form.py", "build"):
        "creation: builds the body of a hypothesis's resolve goal, filed through "
        "aspirations-add-goal.sh; same reason",
    ("core/scripts/groom-candidates.py", "apply"):
        "not a direct writer: names blocked_by as an argument of aspirations-update-goal.sh, "
        "whose route (update_goal, pinned below) stamps it",
    ("core/scripts/dependency-cycle-check.py", "_build_edge_kinds"):
        "not a goal writer: a detective-only cycle report that uses the field name as an edge label",
    ("core/scripts/dependency-cycle-check.py", "main"):
        "not a goal writer: the same report's payload keys",
}
# The writers this file pins: the scan must find every one, or it proves nothing.
STAMPING_WRITERS = {
    ("core/scripts/aspirations.py", "cmd_update_goal"),
    ("core/scripts/aspirations.py", "_clear_stale_blockers"),
    ("mind_api/src/endpoints/aspirations_write.py", "update_goal"),
    ("mind_api/src/endpoints/aspirations_write.py", "_clear_stale_blockers_inline"),
    ("core/scripts/_decomposed_dependents.py", "apply"),
}


def _is_stamped_key(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in STAMPED


def _own_nodes(fn):
    """The nodes of one function, not those of a function nested inside it."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _writes_of(fn) -> bool:
    """True when the function assigns, deletes, pops, sets a default for or updates a
    stamped field by its literal name, or stores under a computed key beside a literal
    that names one (the normalizers' loop over a tuple of field names)."""
    names_one_in_a_literal = False
    stores_under_a_computed_key = False
    for n in _own_nodes(fn):
        if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                if isinstance(t, ast.Subscript):
                    if _is_stamped_key(t.slice):
                        return True
                    if not isinstance(t.slice, ast.Constant):
                        stores_under_a_computed_key = True
        elif isinstance(n, ast.Delete):
            if any(isinstance(t, ast.Subscript) and _is_stamped_key(t.slice) for t in n.targets):
                return True
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in ("pop", "setdefault") and n.args and _is_stamped_key(n.args[0]):
                return True
            if n.func.attr == "update":
                if any(kw.arg in STAMPED for kw in n.keywords):
                    return True
                for arg in n.args:
                    if isinstance(arg, ast.Dict) and any(
                            k is not None and _is_stamped_key(k) for k in arg.keys):
                        return True
            if n.func.attr in ("append", "extend", "remove", "insert", "clear"):
                recv = n.func.value
                if isinstance(recv, ast.Subscript) and _is_stamped_key(recv.slice):
                    return True
        elif isinstance(n, (ast.Tuple, ast.List, ast.Set)):
            if any(_is_stamped_key(e) for e in n.elts):
                names_one_in_a_literal = True
    return names_one_in_a_literal and stores_under_a_computed_key


def _references_the_helper(fn) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "_goal_field_stamp" for n in ast.walk(fn))


def _production_files() -> list:
    found = []
    for root, pattern in GUARDED_ROOTS:
        for p in sorted((REPO / root).glob(pattern)):
            rel = p.relative_to(REPO)
            if "tests" in rel.parts or p.name.startswith("test_"):
                continue
            found.append(rel.as_posix())
    return found


@functools.lru_cache(maxsize=1)
def _scan() -> tuple:
    """(writers, unstamped): every function in the production sources that writes a stamped
    field, and those that do not reference the helper. One scan per process."""
    writers, unstamped = set(), set()
    for rel in _production_files():
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _writes_of(fn):
                writers.add((rel, fn.name))
                if not _references_the_helper(fn):
                    unstamped.add((rel, fn.name))
    return writers, unstamped


def test_the_scan_finds_every_writer_this_file_pins():
    """Positive control: a scan that cannot see the known writers cannot clear a new one."""
    writers, _ = _scan()
    assert STAMPING_WRITERS <= writers, sorted(STAMPING_WRITERS - writers)
    assert LEFT_TO_THE_BASE_PICK.keys() <= writers, sorted(LEFT_TO_THE_BASE_PICK.keys() - writers)


def test_every_writer_of_a_stamped_field_stamps_or_is_named_as_left_to_the_base_pick():
    """The day a function starts writing blocked_by or blocked_since without stamping,
    this fails, and an unstamped later write loses to an earlier stamped one in the
    merge. Add the stamp (snapshot before, stamp_changes after the last mutation), or
    name the function in LEFT_TO_THE_BASE_PICK with the reason."""
    _, unstamped = _scan()
    new = sorted(unstamped - LEFT_TO_THE_BASE_PICK.keys())
    assert not new, f"writers of {sorted(STAMPED)} that do not stamp: {new}"
    gone = sorted(set(LEFT_TO_THE_BASE_PICK) - unstamped)
    assert not gone, f"entries that no longer describe an unstamped writer: {gone}"


def test_the_batch_field_route_cannot_write_a_stamped_field():
    """update-goal-fields applies its fields beneath the per-field pipeline; a stamped
    field there would be written with no stamp."""
    assert not (set(aw._BATCH_ALLOWED_FIELDS) & STAMPED)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
