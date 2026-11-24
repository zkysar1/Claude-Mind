""" — consolidation-health.py's `--stage` mode and the skill stamp.

consolidation_health's only writer was the precheck skill's Phase 0.5, which no
iteration-open stage dispatched. The fix has two halves, and each case here pins one:

* The stage refreshes the snapshot on every entry (`--stage --apply`) without a model step.
* The slot carries two facts: `computed_at` (the data's age, refreshed by either site) and
  `skill_stamp_at` (when the skill last reached Phase 0.5, set ONLY by `--write`). The stage
  carries the prior stamp forward untouched. If it ever set or advanced the stamp,
  iteration-open's skip verdict would read "the skill just ran" on a box that never loaded it.

Every doubt must fall toward loading the skill: an unreadable slot, a missing stamp and a failed
write all leave the stamp absent or the stage blind, never fresh.
"""
import importlib.util
import json
import pathlib
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location("consolidation_health", _SCRIPTS / "consolidation-health.py")
ch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ch)

SNAP = {"active_count": 3, "avg_completion": 0.5, "near_complete": 1, "stalled": 0,
        "computed_at": "2026-11-21T23:00:00"}
PRIOR_STAMP = "2026-11-21T22:10:00"


@pytest.fixture
def written(monkeypatch):
    """Capture what would be written, with a snapshot that needs no daemon."""
    seen = []
    monkeypatch.setattr(ch, "compute_snapshot", lambda: dict(SNAP))
    monkeypatch.setattr(ch, "_write_slot", lambda payload: seen.append(dict(payload)) or 0)
    monkeypatch.delenv("BODY_ROLE", raising=False)
    return seen


def _slot(monkeypatch, body):
    monkeypatch.setattr(ch._rt, "wm_read", lambda slot=None, as_json=True: body)


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def test_stage_apply_refreshes_the_snapshot_and_carries_the_prior_stamp(monkeypatch, capsys, written):
    _slot(monkeypatch, json.dumps({"computed_at": "2026-11-21T20:00:00", "skill_stamp_at": PRIOR_STAMP}) + "\n")
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
    assert ch.main() == 0
    assert written == [{**SNAP, "skill_stamp_at": PRIOR_STAMP}]
    out = _out(capsys)
    assert out["written"] is True and out["stamp_carried"] is True


def test_stage_apply_with_no_prior_stamp_writes_none(monkeypatch, capsys, written):
    for body in ("null\n", json.dumps({"computed_at": "2026-11-21T20:00:00"}), "not json", ""):
        written.clear()
        _slot(monkeypatch, body)
        monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
        assert ch.main() == 0
        assert written == [SNAP], body
        assert _out(capsys)["stamp_carried"] is False


def test_stage_apply_survives_an_unreadable_slot_and_still_writes_no_stamp(monkeypatch, capsys, written):
    def _boom(slot=None, as_json=True):
        raise RuntimeError("daemon down")
    monkeypatch.setattr(ch._rt, "wm_read", _boom)
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
    assert ch.main() == 0
    assert written == [SNAP]


def test_stage_without_apply_reports_and_writes_nothing(monkeypatch, capsys, written):
    _slot(monkeypatch, json.dumps({"skill_stamp_at": PRIOR_STAMP}))
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage"])
    assert ch.main() == 0
    assert written == []
    assert _out(capsys) == {"written": False, "snapshot": SNAP}


def test_write_is_the_one_setter_of_the_skill_stamp(monkeypatch, capsys, written):
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--write"])
    assert ch.main() == 0
    assert written == [{**SNAP, "skill_stamp_at": SNAP["computed_at"]}]
    assert json.loads(capsys.readouterr().out)["skill_stamp_at"] == SNAP["computed_at"]


def test_print_only_mode_writes_and_stamps_nothing(monkeypatch, capsys, written):
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py"])
    assert ch.main() == 0
    assert written == [] and "skill_stamp_at" not in json.loads(capsys.readouterr().out)


def test_a_worker_body_is_refused_before_any_compute_or_write(monkeypatch, capsys, written):
    monkeypatch.setenv("BODY_ROLE", "worker")
    monkeypatch.setattr(ch, "compute_snapshot", lambda: pytest.fail("a worker must not compute"))
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
    assert ch.main() == 0
    assert written == [] and "worker Body" in _out(capsys)["skipped"]


def test_a_failed_write_is_blind_not_silent(monkeypatch, capsys, written):
    _slot(monkeypatch, "null")
    monkeypatch.setattr(ch, "_write_slot", lambda payload: 1)
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
    assert ch.main() == 1
    blind = _out(capsys)["blind"]
    assert blind and blind[0]["name"] == "consolidation-health"


def test_a_snapshot_that_cannot_be_computed_is_blind_not_silent(monkeypatch, capsys, written):
    def _fatal():
        raise SystemExit(1)   # guard-383: a source error is fatal inside compute_snapshot
    monkeypatch.setattr(ch, "compute_snapshot", _fatal)
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--stage", "--apply"])
    assert ch.main() == 1
    assert written == [] and _out(capsys)["blind"]


def test_apply_without_stage_is_refused(monkeypatch, capsys, written):
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--write", "--apply"])
    with pytest.raises(SystemExit) as exc:
        ch.main()
    assert exc.value.code == 2 and written == []


def test_write_and_stage_are_mutually_exclusive(monkeypatch, capsys, written):
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--write", "--stage"])
    with pytest.raises(SystemExit) as exc:
        ch.main()
    assert exc.value.code == 2 and written == []
