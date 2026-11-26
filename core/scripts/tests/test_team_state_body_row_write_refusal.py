"""A Body-row write never CREATES the agent row it belongs to (): the shared predicate,
its exception, the CLI twin, and the clear factory's tombstone exception.

The daemon handler is pinned in mind_api/tests/test_team_state_write_body_row_refusal.py; this
file holds what both callers share (_team_state) plus the CLI twin, so guard-742 parity is
asserted rather than assumed.

WHY THE PREDICATE READS THE ROW AND NOT A FILE CHECK (g-115-15506). "On the roster" is the composed roster's
own test (compose_agent_status): a stored row that is not a retirement tombstone. The write lock
hands the modifier that row (the shard, the core-residual seed when no shard exists yet, or {}
when the agent has neither), so the check and the write see one row and a shard another box
wrote counts (locked_modify_yaml refreshes from the store first).

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_team_state_body_row_write_refusal.py -q
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import yaml  # noqa: E402

from _team_state import (  # noqa: E402
    BodyRowWriteRefused,
    _is_retired,
    body_row_write_refusal,
    is_body_row_subpath,
    make_clear_body_row_modifier,
    row_path,
)

SID = "sid-live-0001"
RETIRED_AT = "2026-10-02T15:30:08"


def _tombstone(last_active="2026-10-01T05:55:08"):
    return {"last_active": last_active, "retired": True, "retired_at": RETIRED_AT}


# --- is_body_row_subpath: where the prefix match ends ------------------------

@pytest.mark.parametrize("subpath,expected", [
    ("in_flight_bodies", True),
    (f"in_flight_bodies.{SID}", True),
    (f"in_flight_bodies.{SID}.goal_id", True),
    ("in_flight", False),                    # the reducer row is a different field
    ("in_flight_bodies_archive", False),     # a sibling key that shares the prefix
    ("last_active", False),
    ("beliefs.in_flight_bodies", False),
    ("", False),                             # a whole-row set is registration
])
def test_is_body_row_subpath(subpath, expected):
    assert is_body_row_subpath(subpath) is expected


# --- body_row_write_refusal: the stored row decides --------------------------

@pytest.mark.parametrize("row", [{}, None, "not-a-row", [], 0])
def test_no_stored_row_is_refused(row):
    assert body_row_write_refusal(row) == "no-row"


def test_a_live_row_is_not_refused():
    assert body_row_write_refusal({"last_active": "2026-11-24T12:00:00"}) is None


def test_a_tombstoned_row_is_refused_as_retired():
    assert body_row_write_refusal(_tombstone()) == "retired"


def test_a_revived_row_is_not_refused():
    """A heartbeat newer than retired_at lifts the tombstone, exactly as the roster composition
    reads it: the predicate and the roster must never disagree about who is on it."""
    row = _tombstone(last_active="2026-11-01T00:00:00")
    assert _is_retired(row) is False
    assert body_row_write_refusal(row) is None


# --- the exception text: names the agent and a way forward -------------------

def test_no_row_message_names_the_agent_and_the_remedy():
    e = BodyRowWriteRefused("ghost-agent", "no-row")
    msg = str(e)
    assert (e.agent, e.reason) == ("ghost-agent", "no-row")
    assert msg.startswith("refused: agent_status.ghost-agent has no row")
    assert "CREATE" in msg and "heartbeat" in msg and "binding" in msg


def test_retired_message_names_the_tombstone_and_the_way_back():
    msg = str(BodyRowWriteRefused("old-agent", "retired"))
    assert msg.startswith("refused: agent_status.old-agent carries a retirement tombstone")
    assert "retired_at" in msg


# --- the clear factory: a tombstoned row keeps its last_active ---------------

def _apply(row, sid=SID, now="2026-11-24T14:00:00"):
    status = {}
    mod = make_clear_body_row_modifier("alpha", sid, now_fn=lambda: now, status=status)
    return mod(row), status


def test_clear_on_a_tombstoned_row_removes_the_entry_and_keeps_it_retired():
    row = _tombstone()
    row["in_flight_bodies"] = {SID: {"goal_id": None, "claimed_at": "2026-10-15T08:58:42"}}
    out, st = _apply(row)
    assert st["removed"] is True
    assert "in_flight_bodies" not in out
    assert out["last_active"] == "2026-10-01T05:55:08"
    assert _is_retired(out) is True


def test_null_sweep_on_a_tombstoned_row_keeps_it_retired():
    row = _tombstone()
    row["in_flight_bodies"] = {"sid-dead-0003": None}
    out, st = _apply(row, sid="whatever")
    assert (st["removed"], st["nulls_swept"]) == (False, 1)
    assert out["last_active"] == "2026-10-01T05:55:08"
    assert _is_retired(out) is True


def test_clear_on_a_live_row_still_stamps_last_active():
    """The control for the two tests above: the durability stamp (merge is LWW on last_active)
    stays for every row that is not a tombstone."""
    out, st = _apply({"last_active": "2026-01-01T00:00:00",
                      "in_flight_bodies": {SID: {"goal_id": "g-1"}}})
    assert st["removed"] is True
    assert out["last_active"] == "2026-11-24T14:00:00"


# --- CLI twin (isolated tmp world, never the live store) ---------------------

def _cli(world, *args, agent="alpha"):
    env = dict(os.environ)
    env["MIND_WORLD"] = str(world)
    env["MIND_AGENT"] = agent
    env["STORAGE_BACKEND"] = "local"          # guard-955
    return subprocess.run(
        [sys.executable, str(CORE_SCRIPTS / "team-state.py"), "update", *args],
        capture_output=True, text=True, env=env, cwd=str(REPO_ROOT), timeout=120)


def _value():
    return '{"goal_id": "g-1-01", "title": "a goal", "claimed_at": "2026-11-24T13:00:00", "phase": null}'


def test_cli_refuses_a_body_row_for_an_unknown_name_and_creates_no_shard():
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        r = _cli(world, "--field", f"agent_status.ghost-agent.in_flight_bodies.{SID}",
                 "--value", _value())
        assert r.returncode != 0, r.stdout
        assert "refused: agent_status.ghost-agent has no row" in r.stderr
        assert not row_path(world, "ghost-agent").exists()


def test_cli_refuses_a_body_row_for_a_tombstoned_agent_and_leaves_the_row():
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        p = row_path(world, "old-agent")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(_tombstone(), sort_keys=False), encoding="utf-8")
        before = p.read_bytes()
        r = _cli(world, "--field", f"agent_status.old-agent.in_flight_bodies.{SID}",
                 "--value", _value())
        assert r.returncode != 0
        assert "retirement tombstone" in r.stderr
        assert p.read_bytes() == before


def test_cli_accepts_a_body_row_for_a_live_shard():
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        p = row_path(world, "live-agent")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("last_active: '2026-11-24T12:00:00'\n", encoding="utf-8")
        r = _cli(world, "--field", f"agent_status.live-agent.in_flight_bodies.{SID}",
                 "--value", _value())
        assert r.returncode == 0, r.stderr
        stored = yaml.safe_load(p.read_text(encoding="utf-8"))
        assert stored["in_flight_bodies"][SID]["goal_id"] == "g-1-01"


def test_cli_registration_by_heartbeat_still_creates_the_row():
    """The control: the gate is scoped to the body-row map, so a new agent can still join."""
    with tempfile.TemporaryDirectory() as d:
        world = Path(d)
        r = _cli(world, "--field", "agent_status.new-agent.last_active",
                 "--value", '"2026-11-24T13:00:00"')
        assert r.returncode == 0, r.stderr
        assert row_path(world, "new-agent").exists()


# --- parity (guard-742): one predicate, both callers -------------------------

def test_cli_and_daemon_share_one_predicate_and_one_exception():
    """Not a style check: a hand-mirrored copy in either caller is two things that can drift,
    and the CLI twin is the one nothing in production exercises."""
    cli = (CORE_SCRIPTS / "team-state.py").read_text(encoding="utf-8")
    daemon = (REPO_ROOT / "mind_api" / "src" / "world" / "team_state_write.py").read_text(
        encoding="utf-8")
    for src, who in ((cli, "CLI"), (daemon, "daemon")):
        for name in ("body_row_write_refusal", "BodyRowWriteRefused", "is_body_row_subpath"):
            assert name in src, f"{who} lost the shared {name}"
            assert f"def {name}" not in src and f"class {name}" not in src, (
                f"{who} re-defines {name} instead of importing it")
