#!/usr/bin/env python3
"""test_precheck_cycles_skip_kind.py - cmd_cycles reads goal.skip_kind ().

A closer can record why it skipped (the closed set _goal_fields.SKIP_KINDS). A
skipped goal stamped with any kind but 'failed' is a disposition, not a failed
attempt, so repeated_failure does not count it. Everything else keeps counting:
no kind (every goal skipped before the field), 'failed', and any value outside
the set.

The fixtures are shaped like the real window this class produced: two skips from
an approved backlog triage (attempted months before, so they carry 'started')
plus one completed goal. Every case runs on a compact built by the daemon's own
_compact_aspiration, so a kind the keep-set stripped would show up here as a
flag (the g-115-1211 dead-branch rule), and one case proves it does.

Run: python3 -m pytest core/scripts/tests/test_precheck_cycles_skip_kind.py -v
"""

import ast
import sys
import typing
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
for _p in (str(SCRIPT_DIR), str(SCRIPT_DIR.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _goal_fields import NON_FAILURE_SKIP_KINDS, SKIP_KINDS  # noqa: E402
from test_precheck_cycles_filter import (  # noqa: E402
    _DAEMON_ENDPOINT, _real_compact_aspiration, _real_keep_set, _run_cycles)

TRIAGE_NOTE = "Closed in the backlog triage, approved by the owner."


def _skip(gid, closed_at, **extra):
    """An attempted skip: claimed weeks before, closed by a triage."""
    g = {"id": gid, "status": "skipped", "title": f"Fix: widget {gid}",
         "category": "framework", "started": "2026-08-20T09:00:00",
         "completed_at": closed_at, "outcome_note": TRIAGE_NOTE}
    g.update(extra)
    return g


def _done(gid, closed_at, **extra):
    g = {"id": gid, "status": "completed", "title": f"Fix: gadget {gid}",
         "category": "framework", "started": "2026-08-20T09:00:00",
         "completed_at": closed_at, "outcome_note": "done"}
    g.update(extra)
    return g


def _window(first=None, second=None):
    """The triage window: two skips and one completed goal, newest last."""
    return [_skip("g-910-01", "2026-10-28T07:42:00", **(first or {})),
            _skip("g-910-02", "2026-10-28T07:43:00", **(second or {})),
            _done("g-910-03", "2026-10-28T08:00:00")]


def _reasons(goals, compact_fn=None):
    compact_fn = compact_fn or _real_compact_aspiration()
    asp = compact_fn({"id": "asp-test", "status": "active", "goals": goals}, "world")
    return [c.get("reason") for c in _run_cycles({"aspirations": [asp]}).get("cycles", [])]


def test_an_unstamped_triage_window_still_flags():
    """The class reaches the trigger, and a legacy record keeps its old reading."""
    assert _reasons(_window()) == ["repeated_failure"]


@pytest.mark.parametrize("kind", sorted(NON_FAILURE_SKIP_KINDS))
def test_a_disposition_kind_is_not_failure_evidence(kind):
    assert _reasons(_window({"skip_kind": kind}, {"skip_kind": kind})) == []


@pytest.mark.parametrize("kind", ["failed", "mooted", "", None])
def test_failed_unknown_and_empty_kinds_still_count(kind):
    assert _reasons(_window({"skip_kind": kind}, {"skip_kind": kind})) == ["repeated_failure"]


def test_a_value_that_is_not_text_still_counts_without_crashing():
    bad = {"skip_kind": ["moot"]}
    assert _reasons(_window(bad, bad)) == ["repeated_failure"]


def test_the_dropped_skips_let_older_closes_refill_the_window():
    """Dropped before the slice: older genuine skips move into the window."""
    older = [_skip("g-910-04", "2026-10-20T07:00:00"),
             _skip("g-910-05", "2026-10-20T07:01:00")]
    assert _reasons(older + _window({"skip_kind": "declined"}, {"skip_kind": "declined"})) == [
        "repeated_failure"]


def test_a_kind_left_on_a_completed_goal_does_not_drop_it():
    """Only a skipped goal can be a disposition skip. Were the completed goal
    dropped too, two resolved goals would be fewer than the window needs."""
    goals = [_done("g-910-06", "2026-10-28T08:00:00", skip_kind="moot"),
             _skip("g-910-01", "2026-10-28T07:42:00"),
             _skip("g-910-02", "2026-10-28T07:43:00")]
    assert _reasons(goals) == ["repeated_failure"]


def test_the_keep_set_carries_the_kind():
    """Positive control: without skip_kind in the keep-set the stamped window
    flags, so the keep-set entry is load-bearing."""
    assert "skip_kind" in _real_keep_set()
    node = next(n for n in ast.parse(_DAEMON_ENDPOINT.read_text(encoding="utf-8")).body
                if isinstance(n, ast.FunctionDef) and n.name == "_compact_aspiration")
    ns = {"Dict": typing.Dict, "Any": typing.Any,
          "_COMPACT_GOAL_KEEP": _real_keep_set() - {"skip_kind"}}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "_compact_aspiration", "exec"), ns)
    stamped = _window({"skip_kind": "moot"}, {"skip_kind": "moot"})
    assert _reasons(stamped, ns["_compact_aspiration"]) == ["repeated_failure"]
    assert _reasons(stamped) == []


def test_every_non_failure_kind_is_a_registered_kind():
    assert NON_FAILURE_SKIP_KINDS == SKIP_KINDS - {"failed"}
    assert "failed" in SKIP_KINDS


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
