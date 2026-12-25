"""test_priority_raise_unparks_candidate.py — the priority door of the §2 candidate
table (g-115-13783).

THE DEFECT. goal-intake-management.md §3a says HIGH is never parked, and
route_intake applies it when a goal is FILED. A goal also becomes HIGH after it is
filed, by a priority write, and the candidate transition gate ran for
field == "status" only. So a priority write on a candidate was routed by nothing:
the goal read HIGH and stayed at status candidate, where collect_candidates()
(status == pending) never sees it. Two live writers do exactly this —
GitDriftProbe's band-rise raise (agent-watchdog.py, _file_drift_goal) and
dependency-timeout-check's _boost_priority — and measured 2026-11-01 every goal
GitDriftProbe raised in place was HIGH and invisible until a groomer found it.

WHAT THIS SUITE PINS:

  1. The pure rule (gates.candidate_transition.priority_route): a HIGH value on a
     candidate promotes, and every neighbour (other priorities, other fields, other
     statuses) does not.
  2. BOTH write paths (guard-742 twin) take the route: the CLI twin and the live
     daemon. A HIGH priority write on a candidate lands priority AND status
     pending in one write, with one §5 ledger row (verdict promote, promoted_by
     priority-raise). The negative controls leave the goal exactly as before.
  3. THE PRODUCTION DOOR (guard-920): the daemon-only wrapper, and the probe's own
     raise, driven through the wrapper against a fixture daemon with the REAL
     open-goal reader — not a stub of either.
  4. The row spends no groomer's promote cap (a HIGH promote is never capped).
  5. THE DOOR THAT MUST STAY CLOSED: update-goal-fields applies fields beneath
     every gate, so it must keep refusing priority by name (the enumeration of
     priority writers rests on it).
  6. TWIN PARITY, STRUCTURAL: each function carries the gate block and the
     mutation, scoped to the function span (a file-wide grep passes on a deleted
     guard).

Test-hygiene seams (as test_candidate_transition_gate.py, guard-955, g-115-5753):
GATE_LOG_ALLOW_PYTEST=1 is set per test (an autouse fixture) so the ledger writer
runs under pytest; STORAGE_BACKEND=local is mandatory (a tmp-world fixture write must never
land on the production key); the fixture goals are unclaimed so the takeover guard
abstains.

Run: py -3 -m pytest core/scripts/tests/test_priority_raise_unparks_candidate.py -q
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
CLI_PATH = CORE_SCRIPTS / "aspirations.py"
DAEMON_PATH = PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "aspirations_write.py"
UPDATE_WRAPPER = CORE_SCRIPTS / "aspirations-update-goal.sh"

sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(CORE_SCRIPTS))

import groom  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash")
from _daemon_fixture import DaemonFixture  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402
from gates import intake_route  # noqa: E402

@pytest.fixture(autouse=True)
def _allow_ledger_writes(monkeypatch):
    """This suite ASSERTS on ledger rows, so it opts in to the gate's writer
    under pytest, per test. Set at module import (as it was until g-115-13537)
    the flag stayed on for the whole pytest process and reached every later
    test (guard-1167)."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


AGENT = "alpha"
MY_SID = "99999999-0000-4000-8000-999999999998"
PROBE_SIGNAL = "investigate:git-drift-detected-alpha-on-cc-test"


# ---------------------------------------------------------------------------
# Shared fixture shape
# ---------------------------------------------------------------------------

def _goal(goal_id: str, status: str = "candidate", priority: str = "MEDIUM",
          **extra) -> dict:
    g = {
        "id": goal_id,
        "title": f"priority-door fixture {goal_id}",
        "description": "seeded by test_priority_raise_unparks_candidate (g-115-13783)",
        "status": status,
        "priority": priority,
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "spark",
        "participants": ["agent"],
    }
    g.update(extra)
    return g


def _make_world(tmp: Path, goals) -> Path:
    world = tmp / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {
        "id": "asp-996",
        "title": "priority door fixtures",
        "motivation": "g-115-13783 regression",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": goals if isinstance(goals, list) else [goals],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _goal_in(world: Path, goal_id: str) -> dict | None:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for g in json.loads(line).get("goals", []):
            if g.get("id") == goal_id:
                return g
    return None


def _ledger_rows(world: Path, goal_id: str) -> list:
    return [json.loads(x) for path in ct.ledger_paths(world)
            for x in path.read_text(encoding="utf-8").splitlines()
            if x.strip() and goal_id in x]


def _env(world: Path, df=None) -> dict:
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_WORLD"] = str(world)
    env["MIND_AGENT"] = AGENT
    env["MIND_SID"] = MY_SID
    if df is not None:
        env["RT_DIR"] = str(df.runtime_dir)   # the seam that holds
    else:   # the CLI child resolves its own meta; the daemon fixture brings one
        env["MIND_META"] = str(world.parent / "meta")
    return env


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------

def _cli_update(world: Path, goal_id: str, field: str,
                value: str) -> subprocess.CompletedProcess:
    """The CLI twin, real argparse and real guards."""
    return subprocess.run(
        [sys.executable, str(CLI_PATH), "update-goal", goal_id, field, value],
        capture_output=True, text=True, env=_env(world), cwd=str(PROJECT_ROOT),
        timeout=120)


def _daemon_post(port: int, path: str, query: dict, payload) -> tuple:
    url = (f"http://127.0.0.1:{port}{path}?"
           + urllib.parse.urlencode(query))
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


def _daemon_update(port: int, goal_id: str, field: str, value: str) -> tuple:
    return _daemon_post(port, "/v1/aspirations/update-goal",
                        {"id": goal_id, "field": field, "source": "world"}, value)


def _wrapper(df, world: Path, *argv) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, UPDATE_WRAPPER.as_posix(), *argv],
        capture_output=True, text=True, env=_env(world, df),
        cwd=str(PROJECT_ROOT), timeout=120)


# The one table both write paths are held to. (id, stored status, stored priority,
# field written, value written, promotes?). The first row is the defect; the rest
# are the controls that keep the route from being a general unparking lever.
CASES = [
    ("g-996-01", "candidate", "MEDIUM", "priority", "HIGH", True),     # the defect
    ("g-996-02", "candidate", "HIGH", "priority", "HIGH", True),       # a legacy HIGH candidate, touched
    ("g-996-03", "candidate", "MEDIUM", "priority", "LOW", False),     # parked priorities stay parked
    ("g-996-04", "candidate", "LOW", "priority", "MEDIUM", False),
    ("g-996-05", "candidate", "HIGH", "title", "renamed", False),      # keyed on the write, not the record
    ("g-996-06", "pending", "MEDIUM", "priority", "HIGH", False),      # not a candidate: no row owed
    ("g-996-07", "blocked", "MEDIUM", "priority", "HIGH", False),
]


def _assert_outcome(world: Path, case, promoted_rows: list) -> None:
    gid, prev_status, prev_priority, field, value, promotes = case
    g = _goal_in(world, gid)
    assert g is not None, f"{gid} vanished from the store"
    assert g[field] == value, f"the {field} write itself did not land: {g!r}"
    if promotes:
        assert g["status"] == "pending", (
            f"a HIGH priority write on a candidate must leave it pending, never "
            f"parked; the store reads {g['status']!r}")
        (row,) = promoted_rows
        assert row["verdict"] == "promote"
        ev = row["evidence"]
        assert (ev["from"], ev["to"]) == ("candidate", "pending")
        assert ev["promoted_by"] == ct.PRIORITY_PROMOTER
        assert (ev["priority_from"], ev["priority_to"]) == (prev_priority, value)
        assert "ts" in row and "agent" in row
    else:
        assert g["status"] == prev_status, (
            f"this write owes no promote, but the status moved "
            f"{prev_status!r} -> {g['status']!r}")
        assert promoted_rows == [], (
            f"no transition committed, so no §5 row may exist: {promoted_rows!r}")


# ---------------------------------------------------------------------------
# 1. THE PURE RULE
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("gid,prev_status,prev_priority,field,value,promotes", CASES)
def test_pure_route_rows(gid, prev_status, prev_priority, field, value, promotes):
    got = ct.priority_route(prev_status, prev_priority, field, value)
    assert got["promote"] is promotes
    if promotes:
        assert got["status"] == "pending" and got["verdict"] == "promote"
        assert got["evidence"] == {"promoted_by": ct.PRIORITY_PROMOTER,
                                   "priority_from": prev_priority, "priority_to": value}
    else:
        assert got["status"] is None and got["verdict"] is None and got["evidence"] == {}


@pytest.mark.parametrize("value", ["HIGH", "high", "High", "MEDIUM", "LOW", "", None, 3])
def test_pure_route_reads_high_the_way_the_filing_door_does(value):
    """Two doors, one meaning of HIGH. route_intake reads the priority
    case-insensitively; a write-time check that disagreed would park what the
    filing door releases."""
    filing = intake_route._is_high({"priority": value})
    assert ct.priority_route("candidate", "MEDIUM", "priority", value)["promote"] is filing


def test_pure_route_row_stamp_is_a_valid_promoter_and_spends_no_groom_cap():
    assert ct._PROMOTER_RE.match(ct.PRIORITY_PROMOTER), "the stamp must be a legal promoted_by"
    assert ct.PRIORITY_PROMOTER in groom.UNCAPPED_PROMOTERS
    since = groom.parse_naive_iso("2026-11-01T00:00:00")
    rows = [
        {"verdict": "promote", "agent": AGENT, "ts": "2026-11-01T10:00:00",
         "evidence": {"promoted_by": ct.PRIORITY_PROMOTER}},
        {"verdict": "promote", "agent": AGENT, "ts": "2026-11-01T10:00:01", "evidence": {}},
    ]
    # the plain promote is the positive control: the helper does count a row
    assert groom.promotes_in_window(rows, AGENT, since) == 1


# ---------------------------------------------------------------------------
# 2. BOTH WRITE PATHS
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_cli_priority_door(case):
    gid, prev_status, prev_priority, field, value, promotes = case
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal(gid, prev_status, prev_priority))
        res = _cli_update(world, gid, field, value)
        assert res.returncode == 0, (res.returncode, res.stderr)
        _assert_outcome(world, case, _ledger_rows(world, gid))
        # the writer is told, because the promote is an effect it did not name
        assert ("promoted it candidate -> pending" in res.stderr) is promotes, res.stderr


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_daemon_priority_door(case):
    gid, prev_status, prev_priority, field, value, promotes = case
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal(gid, prev_status, prev_priority))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_update(df.port, gid, field, value)
            assert code == 200, (code, body)
            _assert_outcome(world, case, _ledger_rows(world, gid))
            warned = "promoted it candidate -> pending" in " ".join(body.get("warnings", []))
            assert warned is promotes, body.get("warnings")
            if promotes:
                assert body["goal"]["status"] == "pending", (
                    "the response must show the status the caller got, not the one it asked for")


# ---------------------------------------------------------------------------
# 3. THE PRODUCTION DOOR (guard-920)
# ---------------------------------------------------------------------------

def test_wrapper_priority_raise_promotes_through_the_daemon():
    """aspirations-update-goal.sh is daemon-only, so every real priority write
    lands on the daemon. The literal production call shape."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-996-10"))
        with DaemonFixture(world, agent=AGENT) as df:
            res = _wrapper(df, world, "g-996-10", "priority", "HIGH", "--source", "world")
            assert res.returncode == 0, (res.returncode, res.stderr)
            assert "promoted it candidate -> pending" in res.stderr, res.stderr
            g = _goal_in(world, "g-996-10")
            assert (g["priority"], g["status"]) == ("HIGH", "pending"), g
            (row,) = _ledger_rows(world, "g-996-10")
            assert row["verdict"] == "promote"
            assert row["evidence"]["promoted_by"] == ct.PRIORITY_PROMOTER


def _load_watchdog():
    # agent-watchdog.py is hyphenated — load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_priority_door", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Ctx:
    """Minimal stand-in for WatchdogContext. project_root_path is the REAL repo:
    the probe runs the wrapper by a path relative to it."""

    def __init__(self, agent_dir: Path) -> None:
        self.agent_name = AGENT
        self.project_root_path = PROJECT_ROOT
        self.agent_dir = agent_dir


def test_git_drift_probe_raise_unparks_its_candidate_goal(monkeypatch):
    """The reported path, end to end: GitDriftProbe's dedup branch finds the open
    goal with the REAL open-goal reader, raises it with its REAL subprocess call
    through the wrapper to a fixture daemon, and the goal comes out pending.
    Before g-115-13783 it came out HIGH and still candidate (g-115-13560 and
    three others, measured 2026-11-01)."""
    import _paths
    WD = _load_watchdog()
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        goal = _goal("g-996-11", "candidate", "MEDIUM", origin_signal=PROBE_SIGNAL)
        world = _make_world(tmp, goal)
        agent_dir = tmp / "agent"
        agent_dir.mkdir()
        monkeypatch.setattr(WD, "_box_id", lambda: "cc-test")
        probe = WD.GitDriftProbe(_Ctx(agent_dir))
        assert probe._origin_signal() == PROBE_SIGNAL, (
            "the fixture goal must carry the origin_signal the probe itself derives")
        # mp, not monkeypatch: its undo must run BEFORE DaemonFixture.__exit__
        # restores the env. The function-scoped monkeypatch undoes at teardown,
        # after the fixture has exited, and re-set RT_DIR to the fixture's
        # deleted runtime dir for every later test in the process: three rt
        # transport tests then read an empty daemon port (measured 2026-12-16).
        with DaemonFixture(world, agent=AGENT) as df, monkeypatch.context() as mp:
            # Patched only once the fixture is up: starting the daemon imports
            # every endpoint module, and retrieve.py computes WORLD_DIR / "..."
            # at import, so a str patch already in place raised TypeError
            # whenever this test was the first in its process to load them
            # (red solo, green in a long run; measured 2026-12-16).
            monkeypatch.setattr(_paths, "WORLD_DIR", str(world))
            for k, v in _env(world, df).items():
                mp.setenv(k, v)   # the probe's subprocess inherits os.environ
            payload = {"breaches": ["behind=150 (>50)"], "consecutive_breach": 2,
                       "branch": "main", "ahead": 0, "behind": 150, "disk_used_pct": 40,
                       "fetched_this_tick": True, "carrier_refs": [], "priority": "HIGH"}
            out = probe._file_drift_goal(payload)
        assert out["dedup"] is True and out["raised"] == ["g-996-11"], out
        assert out["raise_failed"] == [], out
        g = _goal_in(world, "g-996-11")
        assert (g["priority"], g["status"]) == ("HIGH", "pending"), (
            f"the probe raised the goal and left it parked: {g!r}")
        (row,) = _ledger_rows(world, "g-996-11")
        assert row["verdict"] == "promote"
        assert row["evidence"]["promoted_by"] == ct.PRIORITY_PROMOTER
        assert (row["evidence"]["priority_from"], row["evidence"]["priority_to"]) == (
            "MEDIUM", "HIGH")


# ---------------------------------------------------------------------------
# 5. THE DOOR THAT MUST STAY CLOSED
# ---------------------------------------------------------------------------

def test_update_goal_fields_still_refuses_priority_by_name():
    """update-goal-fields applies its fields BENEATH every gate and cascade, so a
    priority write through it would park a HIGH goal again. It admits an allowlist
    that does not name priority; widening it needs the route proved first."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal("g-996-12"))
        with DaemonFixture(world, agent=AGENT) as df:
            code, body = _daemon_post(df.port, "/v1/aspirations/update-goal-fields",
                                      {"id": "g-996-12", "source": "world"},
                                      {"fields": {"priority": "HIGH"}})
            assert code == 400 and body.get("error") == "invalid_fields", (code, body)
            assert "not writable through update-goal-fields" in body.get("detail", ""), body
            g = _goal_in(world, "g-996-12")
            assert (g["priority"], g["status"]) == ("MEDIUM", "candidate"), g
            assert _ledger_rows(world, "g-996-12") == []


# ---------------------------------------------------------------------------
# 6. TWIN PARITY — structural (guard-742)
# ---------------------------------------------------------------------------

def _func_span(path: Path, pattern: str) -> str:
    """Source text of the first top-level def matching `pattern`, up to the NEXT
    top-level def (a file-wide grep cannot see a guard deleted from one function
    and left in another)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, ln in enumerate(lines) if re.match(pattern, ln)), None)
    assert start is not None, f"no def matching {pattern!r} in {path.name}"
    end = next((j for j in range(start + 1, len(lines))
                if re.match(r"^(async )?def ", lines[j])), len(lines))
    return "\n".join(lines[start:end])


PRIORITY_DOOR_MARKERS = {
    "the shared rule": "_ct_priority_route(",
    "the in-lock decision": '_pr["promote"]',
    "the status rides the write": 'goal["status"] = _pr["status"]',
    "the ledger row is due": '"evidence": _pr["evidence"]',
}


def test_both_write_paths_carry_the_priority_door():
    for path, pattern in ((CLI_PATH, r"^def cmd_update_goal\("),
                          (DAEMON_PATH, r"^(async )?def update_goal\(")):
        body = _func_span(path, pattern)
        missing = [label for label, marker in PRIORITY_DOOR_MARKERS.items()
                   if marker not in body]
        assert not missing, (
            f"{path.name}::{pattern} is missing priority-door wiring {missing} — "
            f"the route is half-applied.")


def test_the_status_is_set_after_every_refusal_point_and_before_the_commit():
    """Atomicity, structurally: the status assignment sits at the single
    `goal[field] = value` mutation site, so a refusal earlier in the function
    leaves neither the priority nor the status written."""
    for path, pattern in ((CLI_PATH, r"^def cmd_update_goal\("),
                          (DAEMON_PATH, r"^(async )?def update_goal\(")):
        body = _func_span(path, pattern)
        # the ASSIGNMENT line: the same text also sits in a comment higher up
        mutate = re.search(r"^\s*goal\[field\] = value\s*$", body, re.M)
        assert mutate, f"{path.name}: lost its single `goal[field] = value` mutation site"
        promote = body.index('goal["status"] = _pr["status"]')
        assert 0 < promote - mutate.end() < 600, (
            f"{path.name}: the promote must follow the field write at the same site")
