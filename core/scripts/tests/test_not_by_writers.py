"""test_not_by_writers.py - every goal writer guards goal.not_by ().

not_by names the agents an independent read must not come from: the claim gate
refuses each of them and the selector drops the goal from their candidates. A
value that gate cannot read (not a list, an entry that is no agent name, the
routing value 'either') must never be stored, or the exclusion silently stops
holding; and a not_by that refuses the goal's own intended_agent leaves a goal
nobody can claim.

BOTH UPDATE DOORS (guard-742): aspirations.py cmd_update_goal (the CLI) and the
daemon's update_goal, which every aspirations-update-goal.sh call reaches. Then
the CLI goal validator its add paths call. The daemon's two add paths are pinned
in mind_api/tests/test_independent_read_claim.py.

MUTANTS EACH CASE KILLS: removing a door's not_by refusal reds that door's
refusal case; removing the validate_goal check reds the validator case.

HERMETIC, with the helpers of test_reopen_stamp_writers.py (tmp world, daemon in
process, CLI with the tmp paths pinned and STORAGE_BACKEND=local, guard-955).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_not_by_writers.py -v
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR), str(SCRIPT_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _daemon_fixture import DaemonFixture  # noqa: E402
from test_reopen_stamp_writers import (  # noqa: E402
    AGENT, DOORS, _cli_update, _daemon_update, _goal, _make_world, _read_goal, _write)


def _open_goal(**kw):
    return _goal(status="pending", completed_at=None, **kw)


def _value(door, value):
    """The daemon door takes the JSON value; the CLI door takes its text."""
    return value if door == "daemon" else json.dumps(value)


@pytest.mark.parametrize("door", DOORS)
def test_a_not_by_list_is_stored(door):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        _write(door, world, ("not_by", _value(door, ["bravo"])))
        assert _read_goal(world)["not_by"] == ["bravo"]


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("bad", [["either"], ["Bravo Agent"]])
def test_a_malformed_not_by_is_refused_and_nothing_is_written(door, bad):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        if door == "daemon":
            with DaemonFixture(world, agent=AGENT) as df:
                status, body = _daemon_update(df.port, "not_by", bad)
            assert status == 400 and "not_by_invalid" in body, (status, body[-800:])
        else:
            proc = _cli_update(world, "not_by", json.dumps(bad))
            assert proc.returncode != 0, proc.stdout[-800:]
            assert "REFUSED: not_by entries" in proc.stderr, proc.stderr[-800:]
        assert "not_by" not in _read_goal(world)


@pytest.mark.parametrize("door", DOORS)
def test_null_clears_not_by(door):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal(not_by=["bravo"]))
        _write(door, world, ("not_by", _value(door, None)))
        assert _read_goal(world).get("not_by") is None


def test_the_cli_goal_validator_refuses_a_bad_not_by():
    """The CLI twin of the daemon's add-path check, which its add paths call."""
    spec = importlib.util.spec_from_file_location(
        "aspirations_cli_for_not_by", SCRIPT_DIR.parent / "aspirations.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.validate_goal(_open_goal(not_by=["bravo"]))
    with pytest.raises(ValueError, match="not_by entries must be agent names"):
        cli.validate_goal(_open_goal(not_by=["either"]))
    with pytest.raises(ValueError, match="intended_agent 'bravo' is also in not_by"):
        cli.validate_goal(_open_goal(not_by=["bravo"], intended_agent="bravo"))
