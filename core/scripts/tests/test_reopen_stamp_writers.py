"""test_reopen_stamp_writers.py - both goal writers stamp a deliberate reopen
(g-115-15270).

WHAT IS PINNED. A status write that moves a goal that is not recurring OUT of a
terminal status stamps `reopened_at` (core/scripts/_reopen_stamp.py) in the same
write, and nothing clears it. The goal merge reads the stamp to tell a reopen
from a copy that never saw the close; that half is pinned in
test_goal_reopen_survives_merge.py, and the last case here joins the two.

BOTH DOORS. The writers are twins (guard-742): aspirations.py cmd_update_goal
(the CLI) and mind_api/src/endpoints/aspirations_write.py update_goal (the
daemon, which every aspirations-update-goal.sh call reaches). A fix wired into
one door only is inert on the other, so every case runs on both.

THE MUTANT EACH CASE KILLS:
  - a reopen stamps the write's own moment: RED when a door's stamp block is
    removed.
  - a stored stamp that is not older is advanced one second: RED when
    next_stamp returns its `now` unconditionally.
  - a write between two open statuses writes no stamp: RED when the old-status
    test is dropped from a door's condition.
  - a write between two closed statuses writes no stamp: RED when the
    new-status test is dropped.
  - a recurring goal is never stamped: RED when the recurring test is dropped.
  - later writes keep the stamp, a re-close included: RED when a write path
    clears or rewrites it.
  - writer to merge, end to end (guard-3871): RED when the stamp block or the
    merge's stamp rule is removed.

HERMETIC. A tmp world. The daemon runs in process (DaemonFixture); the CLI runs
as a subprocess with MIND_WORLD, MIND_META and MIND_AGENT_DIR pinned to the
tmp tree and STORAGE_BACKEND=local (guard-955). The fixture agent has no agent
directory in this repository, so a writer that resolves an agent by NAME finds
nothing real; a test below pins that. No case writes status=completed through
the CLI: that value runs the uncommitted-work gate against the real working
tree (test_completed_by_sid_stamp.py, _cli_update, says why).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_reopen_stamp_writers.py -v
"""
from __future__ import annotations

import importlib.util
import json
import os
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
for _p in (str(SCRIPT_DIR), str(CORE_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _reopen_stamp  # noqa: E402
import coordination_merge as cm  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ledger = _load("git_merge_ayoai_ledger_for_reopen_writer_tests",
               "git-merge-ayoai-ledger.py")

FIELD = _reopen_stamp.FIELD
AGENT = "reopenfixture"           # no agents/<AGENT> directory exists; pinned below
GOAL_ID = "g-910-01"
ASP_ID = "asp-910"
T_CLOSE = "2026-11-18T19:00:00"
T_REOPEN = "2026-11-18T19:25:00"
AHEAD = "2099-01-01T00:00:00"     # a stamp written by a box whose clock runs ahead
DOORS = ("cli", "daemon")


def _goal(**kw) -> dict:
    """A goal that is not recurring, as its first close leaves it, unless kw
    says otherwise."""
    g = {
        "id": GOAL_ID,
        "title": "a one-off fix",
        "description": "fixture goal for the reopen stamp",
        "status": "completed",
        "priority": "MEDIUM",
        "blocked_by": [],
        "completed_at": T_CLOSE,
        "last_modified": T_CLOSE,
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
    }
    g.update(kw)
    return g


def _make_world(tmp: Path, goal: dict) -> Path:
    """A tmp world holding one aspiration with the one goal, plus the tmp meta
    and agent directories the CLI door is pinned to."""
    world = tmp / "world"
    world.mkdir()
    asp = {
        "id": ASP_ID,
        "title": "reopen stamp fixture",
        "motivation": "Pin that both goal writers stamp a reopen",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": [goal],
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


def _goal_in(blob: bytes) -> dict:
    for line in blob.decode("utf-8").splitlines():
        if not line.strip():
            continue
        for g in json.loads(line).get("goals", []):
            if g.get("id") == GOAL_ID:
                return g
    raise AssertionError(f"{GOAL_ID} is missing")


def _read_goal(world: Path) -> dict:
    return _goal_in((world / "aspirations.jsonl").read_bytes())


def _daemon_update(port: int, field: str, value) -> tuple[int, str]:
    """POST the update-goal call aspirations-update-goal.sh makes."""
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={GOAL_ID}&field={field}&source=world")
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


def _cli_update(world: Path, field: str, value: str) -> subprocess.CompletedProcess:
    """Drive the real argparse entry point against the tmp tree.

    `--source` is a TOP-LEVEL argument and must precede the subcommand.
    MIND_SID is removed so no session-scoped path is derived for the fixture
    agent.
    """
    env = dict(os.environ)
    env.update({
        "MIND_WORLD": str(world),
        "MIND_META": str(world.parent / "meta"),
        "MIND_AGENT": AGENT,
        "MIND_AGENT_DIR": str(world.parent / AGENT),
        "STORAGE_BACKEND": "local",
    })
    env.pop("MIND_SID", None)
    return subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "aspirations.py"), "--source", "world",
         "update-goal", GOAL_ID, field, value],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=180)


def _write(door: str, world: Path, *writes: tuple) -> None:
    """Apply each (field, value) write through one door, in order.

    Every write must succeed: a refusal fails the test with the door's own
    message, so a gate on the fixture is never mistaken for the behaviour
    under test.
    """
    if door == "daemon":
        with DaemonFixture(world, agent=AGENT) as df:
            for field, value in writes:
                status, body = _daemon_update(df.port, field, value)
                assert status == 200, (
                    f"daemon update-goal {field}={value!r}: status={status} "
                    f"body={body[-1500:]!r}")
        return
    for field, value in writes:
        proc = _cli_update(world, field, value)
        assert proc.returncode == 0, (
            f"CLI update-goal {field}={value!r}: rc={proc.returncode}\n"
            f"stdout={proc.stdout[-1500:]}\nstderr={proc.stderr[-1500:]}")


def test_the_fixture_agent_has_no_agent_directory():
    """Keep the fixture agent a NON-agent. A writer that resolves an agent by
    name, not through MIND_AGENT_DIR, must find no real directory to write in.
    If this goes red, a real agent took the name: rename AGENT."""
    assert not (REPO / "agents" / AGENT).exists()


@pytest.mark.parametrize("door", DOORS)
def test_a_reopen_stamps_the_writes_own_moment(door):
    """completed -> pending on a goal that is not recurring stamps the field
    with that write's own last_modified.

    Mutation expectation: RED when the door's stamp block is removed.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal())
        before = datetime.now().isoformat(timespec="seconds")
        _write(door, world, ("status", "pending"))
        after = datetime.now().isoformat(timespec="seconds")
        g = _read_goal(world)
        assert g["status"] == "pending"
        assert FIELD in g, f"{door}: a reopen wrote no {FIELD}"
        assert _reopen_stamp.read(g) == g[FIELD], f"{door}: malformed {g[FIELD]!r}"
        assert g[FIELD] == g["last_modified"], (
            f"{door}: the stamp must be the reopen write's own moment")
        assert before <= g[FIELD] <= after, (before, g[FIELD], after)


@pytest.mark.parametrize("door", DOORS)
def test_a_stamp_that_is_not_older_is_advanced_one_second(door):
    """The stored stamp is ahead of this writer's clock: a box whose clock runs
    ahead reopened the goal, and it was closed again since. The new stamp must
    still be strictly newer, or the merge would read the two copies as one
    epoch.

    Mutation expectation: RED when next_stamp returns its `now`
    unconditionally.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal(**{FIELD: AHEAD}))
        _write(door, world, ("status", "pending"))
        g = _read_goal(world)
        assert g["status"] == "pending"
        assert g[FIELD] == "2099-01-01T00:00:01"


@pytest.mark.parametrize("door", DOORS)
def test_a_write_between_two_open_statuses_writes_no_stamp(door):
    """in-progress -> pending is not a reopen.

    Mutation expectation: RED when the old-status test is dropped from the
    door's condition.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        seed = _goal(status="in-progress")
        del seed["completed_at"]
        world = _make_world(Path(tmpd), seed)
        _write(door, world, ("status", "pending"))
        g = _read_goal(world)
        assert g["status"] == "pending"
        assert FIELD not in g, f"{door}: stamped a write that left no closed status"


@pytest.mark.parametrize("door", DOORS)
def test_a_write_between_two_closed_statuses_writes_no_stamp(door):
    """completed -> skipped stays closed, so it is not a reopen.

    Mutation expectation: RED when the new-status test is dropped from the
    door's condition.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal())
        _write(door, world, ("status", "skipped"))
        g = _read_goal(world)
        assert g["status"] == "skipped"
        assert FIELD not in g, f"{door}: stamped a write that stayed closed"


@pytest.mark.parametrize("door", DOORS)
def test_a_recurring_goal_is_never_stamped(door):
    """A recurring goal leaves completed on every cycle. That is not a reopen,
    and the merge ignores the stamp on a recurring goal.

    Mutation expectation: RED when the recurring test is dropped from the
    door's condition.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal(
            recurring=True, interval_hours=24,
            offload_decision="stays-mind: test fixture"))
        _write(door, world, ("status", "pending"))
        g = _read_goal(world)
        assert g["status"] == "pending"
        assert FIELD not in g, f"{door}: stamped a recurring goal"


@pytest.mark.parametrize("door", DOORS)
def test_later_writes_keep_the_stamp_and_a_reclose_stays_in_its_epoch(door):
    """Nothing clears the stamp. A field write and then a re-close both leave
    it as the reopen wrote it, which is what keeps the re-close protected by
    the merge's terminal-dominates rule.

    Mutation expectation: RED when a write path clears or rewrites the stamp.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal(**{
            "status": "pending", "last_modified": T_REOPEN, FIELD: T_REOPEN}))
        _write(door, world, ("priority", "LOW"), ("status", "skipped"))
        g = _read_goal(world)
        assert g["priority"] == "LOW"
        assert g["status"] == "skipped"
        assert g[FIELD] == T_REOPEN, f"{door}: a later write changed the stamp"


@pytest.mark.parametrize("door", DOORS)
def test_the_written_reopen_survives_a_merge_with_the_closed_copy(door):
    """guard-3871: drive the real writer, then the real merge routes. The record
    the writer leaves on disk, merged with the copy a box still holds from
    before the reopen, stays reopened on every route and in both orders.

    Mutation expectation: RED when the door's stamp block or the merge's
    stamp rule is removed.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _goal())
        stale = (world / "aspirations.jsonl").read_bytes()
        _write(door, world, ("status", "pending"))
        fresh = (world / "aspirations.jsonl").read_bytes()
        reopened = _goal_in(fresh)
        assert FIELD in reopened, f"{door}: precondition, the reopen is stamped"
        # The shape test_goal_reopen_survives_merge.py builds its fixtures on:
        # a reopen keeps the first close's completed_at.
        assert reopened.get("completed_at") == T_CLOSE, (
            f"{door}: the reopen changed completed_at; re-check the merge "
            f"test's fixture shapes")
        routes = [
            ("own-cloud merge(fresh, stale)", cm.merge_aspirations(fresh, stale)),
            ("own-cloud merge(stale, fresh)", cm.merge_aspirations(stale, fresh)),
        ]
        for path in ("aspirations.jsonl", "agents/alpha/aspirations.jsonl"):
            routes.append((f"git {path} ours=fresh",
                           ledger.merge_bytes(path, fresh, stale, base=stale)))
            routes.append((f"git {path} ours=stale",
                           ledger.merge_bytes(path, stale, fresh, base=stale)))
        for label, merged in routes:
            g = _goal_in(merged)
            assert g["status"] == "pending", f"{door}, {label}"
            assert g[FIELD] == reopened[FIELD], f"{door}, {label}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
