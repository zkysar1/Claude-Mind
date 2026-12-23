"""test_defer_first_stamp_writers.py - both goal writers hold a sticky
first-defer stamp (g-115-14583).

WHAT IS PINNED. The stalled-goal ratchet's anti-laundering property held only
for rows carrying `blocked_since`: 12 of the 23 counted rows on 2026-11-08
had no `blocked_since`, and their only clock was `defer_reason_set_at` —
which the defer cascade re-stamps on EVERY defer write. A re-affirmation sweep
or a reason rewrite therefore reset those rows to ~0 days and dropped them out
of `drift_total` with the block unchanged.

The fix: `defer_first_set_at`, stamped ONCE on the first non-empty
defer_reason write (the write's own `last_modified`), never moved by a
re-affirmation or rewrite, cleared to None when the defer clears, and cleared
by the terminal normalizers. The ratchet reads it as a fourth stall clock.

BOTH DOORS. The writers are twins (guard-742): aspirations.py cmd_update_goal
(the CLI) and mind_api/src/endpoints/aspirations_write.py update_goal (the
daemon, which every aspirations-update-goal.sh call reaches). A fix wired into
one door only is inert on the other, so every case runs on both.

THE MUTANT EACH CASE KILLS:
  - a first defer writes no stamp: RED when a door's set-once block is removed.
  - a restated defer MOVES the stamp: RED when the `not goal.get(...)` guard is
    dropped (re-stamp on every write).
  - clearing the defer leaves the stamp: RED when a door's clear block is
    removed (the next episode then inherits the old episode's clock).
  - a terminal status leaves the stamp: RED when the field is dropped from the
    terminal normalizers' clear loop.

HERMETIC, with the helpers of test_reopen_stamp_writers.py (tmp world, daemon
in process, CLI with the tmp paths pinned and STORAGE_BACKEND=local,
guard-955). No case writes status=completed through the CLI (the
uncommitted-work gate would run against the real tree; see
test_completed_by_sid_stamp.py).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_defer_first_stamp_writers.py -v
"""
from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from test_reopen_stamp_writers import (  # noqa: F401
    AGENT, ASP_ID, DOORS, GOAL_ID, _cli_update, _daemon_update, _goal,
    _make_world, _read_goal, _write)

FIELD = "defer_first_set_at"
REASON_A = "precondition_unmet: waiting on a build"
REASON_B = "precondition_unmet: the build is now on fire"


def _open_goal(**kw):
    return _goal(status="pending", completed_at=None, **kw)


def _defer_once(door: str, world: Path):
    """Write the first defer_reason through one door; return the goal."""
    _write(door, world, ("defer_reason", REASON_A))
    return _read_goal(world)


def _clear(door: str, world: Path):
    """Clear defer_reason through one door. The CLI door takes the LITERAL text
    `null` (parse_value maps it to None, aspirations.py:914); the daemon door
    takes a real None, whose JSON body encodes to null (guard-5211)."""
    _write(door, world, ("defer_reason", "null" if door == "cli" else None))


@pytest.mark.parametrize("door", DOORS)
def test_a_first_defer_stamps_the_first_defer_moment(door):
    """The first non-empty defer_reason writes defer_first_set_at with that
    write's own last_modified.

    Mutation expectation: RED when the door's set-once block is removed.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        g = _defer_once(door, world)
        assert FIELD in g, f"{door}: the first defer wrote no {FIELD}"
        assert g[FIELD] == g["last_modified"], (
            f"{door}: the stamp must be the first defer write's own moment")
        assert datetime.fromisoformat(g[FIELD]) <= datetime.now(), (
            f"{door}: {FIELD} is in the future: {g[FIELD]!r}")


@pytest.mark.parametrize("door", DOORS)
def test_a_restatement_does_not_move_the_stamp(door):
    """THE POINT OF THE FIELD. Re-affirming or rewriting the reason moves
    defer_reason_set_at forward (the 120 h expiry reads it) but must NOT move
    defer_first_set_at.

    Mutation expectation: RED when the `not goal.get(...)` guard is dropped.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        first = _defer_once(door, world)
        _write(door, world, ("defer_reason", REASON_B))
        g = _read_goal(world)
        assert g[FIELD] == first[FIELD], (
            f"{door}: a restated defer moved the stamp "
            f"{first[FIELD]!r} -> {g[FIELD]!r}")
        assert g["defer_reason"] == REASON_B
        # The re-stamped sibling moved forward (or stayed), proving the write
        # landed — otherwise the assertion above could pass vacuously.
        assert g["defer_reason_set_at"] >= first["defer_reason_set_at"]


@pytest.mark.parametrize("door", DOORS)
def test_clearing_the_defer_clears_the_stamp(door):
    """The sticky stamp ends with the defer it started. A later defer is a NEW
    episode and stamps a fresh one — it must not inherit the old clock.

    Mutation expectation: RED when a door's clear block is removed.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _open_goal())
        _defer_once(door, world)
        _clear(door, world)
        g = _read_goal(world)
        assert g.get(FIELD) is None, (
            f"{door}: clearing the defer left {FIELD}={g.get(FIELD)!r}")
        # A fresh episode stamps a fresh one.
        _write(door, world, ("defer_reason", REASON_A))
        g = _read_goal(world)
        assert g[FIELD] == g["last_modified"], (
            f"{door}: the new episode did not stamp its own moment")


@pytest.mark.parametrize("door", DOORS)
def test_a_terminal_status_clears_the_stamp(door):
    """A terminal goal carries no active deferral state — the terminal
    normalizers clear defer_reason, defer_reason_set_at and the companions,
    defer_first_set_at included.

    Driven through the normalizer directly (not a status=completed write, which
    the CLI door guards): seed the stamp on a stored goal, run the door's
    normalizer over the aspiration, read it back.

    Mutation expectation: RED when the field is dropped from the normalizer's
    clear loop.
    """
    import json
    import sys
    from pathlib import Path as _P

    with tempfile.TemporaryDirectory() as tmpd:
        goal = _open_goal(defer_reason=REASON_A,
                          defer_reason_set_at="2026-12-18T00:00:00",
                          **{FIELD: "2026-12-18T00:00:00"})
        world = _make_world(_P(tmpd), goal)
        blob = json.loads((world / "aspirations.jsonl").read_text().splitlines()[0])
        blob["goals"][0]["status"] = "completed"
        blob["goals"][0]["completed_at"] = "2026-12-19T00:00:00"
        if door == "cli":
            from aspirations import _normalize_terminal_goals_in as norm  # noqa: E402
        else:
            from mind_api.src.endpoints.aspirations_write import (
                _normalize_terminal_goals_in as norm)  # noqa: E402
        norm(blob)
        g = blob["goals"][0]
        assert g[FIELD] is None, (
            f"{door}: terminal status left {FIELD}={g[FIELD]!r}")
        assert g["defer_reason"] is None
        assert g["defer_reason_set_at"] is None