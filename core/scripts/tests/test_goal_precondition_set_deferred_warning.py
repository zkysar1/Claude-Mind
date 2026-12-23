"""goal-precondition-set.py warns when a command wait is stored behind a future deferred_until ().

The selector drops such a goal before it evaluates the wait, so the wait cannot wake it until the date
passes. Store, evaluator and gate log are stubs.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from test_goal_precondition_set_board_tags import _Store, _main

COMMAND = {"type": "command_succeeds", "id": "pc-cue", "command": "test -f /nonexistent-g2645",
           "timeout_seconds": 60}
FILE_CHECK = {"type": "file_check", "id": "pc-file", "path": "/nonexistent-g2645", "condition": "exists"}
WARNED = "carries a future deferred_until"


def _store(offset=None):
    """A store whose goal is deferred by `offset` from now (read when the test runs), or not at all."""
    store = _Store()
    if offset is not None:
        store.goal["deferred_until"] = (datetime.now() + offset).isoformat(timespec="seconds")
    return store


def test_a_command_wait_behind_a_future_date_warns_and_is_still_stored(monkeypatch, capsys):
    store = _store(timedelta(days=3))
    rc, _, err, _ = _main(monkeypatch, capsys, store, dict(COMMAND))
    assert rc == 0 and len(store.writes) == 1
    assert WARNED in err and store.goal["deferred_until"] in err and "pc-cue" in err


def test_a_dry_run_warns_and_writes_nothing(monkeypatch, capsys):
    store = _store(timedelta(days=3))
    rc, _, err, _ = _main(monkeypatch, capsys, store, dict(COMMAND), "--dry-run")
    assert rc == 0 and store.writes == [] and WARNED in err


@pytest.mark.parametrize("offset", [None, timedelta(minutes=-1)])
def test_no_future_date_no_warning(monkeypatch, capsys, offset):
    store = _store(offset)
    rc, _, err, _ = _main(monkeypatch, capsys, store, dict(COMMAND))
    assert rc == 0 and WARNED not in err


def test_a_wait_that_is_not_a_command_is_not_warned(monkeypatch, capsys):
    store = _store(timedelta(days=3))
    rc, _, err, _ = _main(monkeypatch, capsys, store, dict(FILE_CHECK))
    assert rc == 0 and WARNED not in err
