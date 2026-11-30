"""test_skip_kind_writers.py - both goal writers guard goal.skip_kind ().

cmd_cycles reads a skipped goal's kind: anything but 'failed' drops the goal from
its failure evidence. So the writers hold two things:
  - only a value in _goal_fields.SKIP_KINDS, or null, is stored;
  - a status write to anything but skipped clears the kind (to None, never
    popped), so a reopened goal later skipped without a kind counts again.

BOTH DOORS. The writers are twins (guard-742): aspirations.py cmd_update_goal
(the CLI) and the daemon's update_goal, which every aspirations-update-goal.sh
call reaches. Cases run on both unless they name one.

MUTANTS EACH CASE KILLS: removing a door's membership refusal reds the refusal
case; removing its clearing block reds the end-of-skip case; clearing on every
status write reds the keeps-on-skipped case; popping instead of setting None
reds the end-of-skip case and the merge case; removing the _validate_goal check
reds the add case.

HERMETIC, with the helpers of test_reopen_stamp_writers.py (tmp world, daemon in
process, CLI with the tmp paths pinned and STORAGE_BACKEND=local, guard-955).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_skip_kind_writers.py -v
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR), str(SCRIPT_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import coordination_merge as cm  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from test_reopen_stamp_writers import (  # noqa: E402
    AGENT, ASP_ID, DOORS, GOAL_ID, _cli_update, _daemon_update, _goal,
    _make_world, _read_goal, _write)


def _open_goal(**kw):
    return _goal(status="pending", completed_at=None, **kw)


def _skipped_goal(**kw):
    return _goal(status="skipped", **kw)


def _refused(door, world, value):
    """Write skip_kind=value through one door; return the refusal text."""
    if door == "daemon":
        with DaemonFixture(world, agent=AGENT) as df:
            status, body = _daemon_update(df.port, "skip_kind", value)
        assert status == 400, (status, body[-800:])
        assert "skip_kind_not_canonical" in body, body[-800:]
        return body
    proc = _cli_update(world, "skip_kind", value)
    assert proc.returncode != 0, proc.stdout[-800:]
    assert "REFUSED: skip_kind" in proc.stderr, proc.stderr[-800:]
    return proc.stderr


@pytest.mark.parametrize("door", DOORS)
def test_a_kind_is_stored(door):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        _write(door, world, ("skip_kind", "moot"))
        assert _read_goal(world)["skip_kind"] == "moot"


@pytest.mark.parametrize("door", DOORS)
def test_a_value_outside_the_set_is_refused_and_nothing_is_written(door):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        text = _refused(door, world, "mooted")
        assert "moot" in text
        assert "skip_kind" not in _read_goal(world)


@pytest.mark.parametrize("door", DOORS)
def test_the_status_write_to_skipped_keeps_the_kind(door):
    """The documented order: the kind first, then status=skipped."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        _write(door, world, ("skip_kind", "declined"), ("status", "skipped"))
        g = _read_goal(world)
        assert (g["status"], g["skip_kind"]) == ("skipped", "declined")


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("new_status", ["pending", "in-progress"])
def test_a_status_write_that_ends_the_skip_clears_the_kind(door, new_status):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _skipped_goal(skip_kind="moot"))
        _write(door, world, ("status", new_status))
        g = _read_goal(world)
        assert g["status"] == new_status
        assert "skip_kind" in g and g["skip_kind"] is None, g.get("skip_kind", "<popped>")


@pytest.mark.parametrize("door", DOORS)
def test_null_clears_the_kind(door):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _skipped_goal(skip_kind="moot"))
        _write(door, world, ("skip_kind", None if door == "daemon" else "null"))
        assert _read_goal(world)["skip_kind"] is None


def _add_goal(port, goal):
    url = (f"http://127.0.0.1:{port}/v1/aspirations/add-goal"
           f"?asp_id={ASP_ID}&source=world")
    req = urllib.request.Request(url, data=json.dumps(goal).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_the_daemon_add_refuses_a_value_outside_the_set():
    """_validate_goal guards the add path too; the same goal without the bad
    value is accepted, so the refusal is the kind's."""
    new = {"title": "Fix: a widget that jams", "status": "pending", "priority": "LOW",
           "category": "framework", "origin_signal": "user_directive",
           "verification": {"outcomes": ["the widget runs"], "checks": []}}
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        with DaemonFixture(world, agent=AGENT) as df:
            status, body = _add_goal(df.port, dict(new, skip_kind="mooted"))
            assert status == 400 and "skip_kind must be one of" in body, (status, body[-800:])
            status, body = _add_goal(df.port, new)
            assert status == 200, (status, body[-800:])


def test_the_cli_goal_validator_refuses_a_value_outside_the_set():
    """The CLI twin of _validate_goal, which its add paths call."""
    spec = importlib.util.spec_from_file_location(
        "aspirations_cli_for_skip_kind", SCRIPT_DIR.parent / "aspirations.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.validate_goal(_open_goal(skip_kind="cleared"))
    with pytest.raises(ValueError, match="skip_kind must be one of"):
        cli.validate_goal(_open_goal(skip_kind="mooted"))


def test_a_cleared_kind_survives_the_merge_with_the_copy_that_held_it():
    """Writer to merge: a pre-reopen copy must not bring the kind back."""
    with tempfile.TemporaryDirectory() as tmpd:
        stale = _skipped_goal(skip_kind="moot")
        world = _make_world(Path(tmpd), dict(stale))
        _write("daemon", world, ("status", "pending"))
        reopened = _read_goal(world)
        for a, b in ((reopened, stale), (stale, reopened)):
            assert cm._merge_goal(dict(a), dict(b))["skip_kind"] is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
