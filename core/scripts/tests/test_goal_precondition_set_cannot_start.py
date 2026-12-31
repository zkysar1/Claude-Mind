"""goal-precondition-set.py step 4f: a check that cannot start here is not stored as "not met yet" ().

g-391-433 was handed back behind a world script called by its name in core/scripts. The shell answered rc 127 at
once, the writer read that as an unmet wait, and nothing could ever open it. The evaluator already tells the two
apart (PredicateResult.launch_failed). The commands here really run; the goal store is a stub.
"""
from __future__ import annotations

import io
import json
import sys

import pytest

from test_goal_precondition_set import PCS, _Store

MISSING = "bash core/scripts/no-such-script-g353.sh --pr 12"
SAYS_NO = "bash core/scripts/env-read.sh has NO_SUCH_NAME_G353"


def _wait(command=MISSING, **extra):
    return {"id": "pc-check", "type": "command_succeeds", "command": command, "timeout_seconds": 60, **extra}


def _holding(*waits):
    """A goal that already stores these waits and no other."""
    store = _Store()
    store.goal["verification"]["preconditions"] = list(waits)
    return store


def _main(monkeypatch, capsys, store, entry, *flags):
    logged = []
    import _gate_log
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: logged.append(a))
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(entry)))
    try:
        rc = PCS.main(["--source", "world", store.goal["id"], "--entry-stdin", *flags])
    except SystemExit as exc:
        rc = exc.code
    _out, err = capsys.readouterr()
    return rc, err, [a[1] for a in logged if a[0] == "precondition-cannot-start"]


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_a_check_with_a_missing_script_is_refused_with_the_shells_words_and_the_way_out(monkeypatch, capsys, flags):
    store = _holding()
    rc, err, rows = _main(monkeypatch, capsys, store, _wait(), *flags)
    assert rc == PCS.RC_USAGE and store.writes == [] and rows == ["block"]
    for part in ("NOTHING WAS WRITTEN", "rc=127", "no-such-script-g353.sh", "bash world/scripts/<name>", "pull", "box_local"):
        assert part in err, part


def test_a_check_that_starts_and_says_no_is_stored(monkeypatch, capsys):
    store = _holding()
    rc, err, rows = _main(monkeypatch, capsys, store, _wait(SAYS_NO))
    assert rc == 0, err
    assert len(store.writes) == 1 and rows == []


def test_a_check_that_belongs_to_one_box_is_stored(monkeypatch, capsys):
    store = _holding()
    rc, err, rows = _main(monkeypatch, capsys, store, _wait(box_local=True))
    assert rc == 0, err
    assert len(store.writes) == 1 and rows == []


def test_a_check_beside_a_host_pin_is_stored(monkeypatch, capsys):
    store = _holding({"id": "pc-host", "type": "host_is", "host": "h"})
    rc, err, rows = _main(monkeypatch, capsys, store, _wait())
    assert rc == 0, err
    assert len(store.writes) == 1 and rows == []


def test_a_wait_the_goal_already_holds_is_not_asked(monkeypatch, capsys):
    """It introduces nothing: the call can only renew its marks, and a refusal would take that away."""
    store = _holding(_wait(net_at="2099-01-01T00:00:00"))
    rc, err, rows = _main(monkeypatch, capsys, store, _wait())
    assert rc == 0, err
    assert rows == []
