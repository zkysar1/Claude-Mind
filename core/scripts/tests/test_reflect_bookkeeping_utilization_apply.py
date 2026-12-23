"""Pins for reflect-bookkeeping.py utilization-delta --apply.

reflect-on-outcome Step 7.7f used to have the model work out each loaded entry's
counters and make one increment call per (id, field). --apply runs them all in one
call. These tests replace _run_wrapper with a recorder, so no store is touched.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"
SKILL = SCRIPTS_DIR.parent.parent / ".claude" / "skills" / "reflect-on-outcome" / "SKILL.md"

DELIB = {
    "loaded_items": [{"id": "rb-001", "key": "k-rb"}, {"id": "guard-042"}, {"id": "rb-009"},
                     {"id": "sig-003"}],
    "active_ids": ["rb-001", "sig-003"],
    "skipped_ids": ["guard-042"],
    "most_valuable_source": "rb:rb-001",
    "least_valuable_source": "guard:guard-042",
}


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_util", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_util"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def rb():
    return _import()


def _run(rb, capsys, monkeypatch, *, apply, rc_for=None, delib=DELIB, cycle_id=None):
    calls = []

    def fake(name, *argv, stdin=None):
        calls.append((name, *argv))
        rc = (rc_for or {}).get(argv[0], 0)
        return rc, '{\n  "id": "%s",\n  "spooled": true\n}' % argv[0], "boom" if rc else ""

    monkeypatch.setattr(rb, "_run_wrapper", fake)
    ns = argparse.Namespace(deliberation=json.dumps(delib), apply=apply,
                            cycle_id=cycle_id, init_stats=False)
    with pytest.raises(SystemExit) as exc:
        rb.cmd_utilization_delta(ns)
    return exc.value.code, json.loads(capsys.readouterr().out), calls


def test_without_apply_runs_nothing(rb, capsys, monkeypatch):
    code, out, calls = _run(rb, capsys, monkeypatch, apply=False)
    assert code == 0 and calls == []
    assert out["delta_count"] == 3 and "applied" not in out


def test_apply_runs_one_call_per_id_and_field(rb, capsys, monkeypatch):
    code, out, calls = _run(rb, capsys, monkeypatch, apply=True)
    assert ("reasoning-bank-increment.sh", "rb-001", "utilization.times_active",
            "--expect-key", "k-rb") in calls
    assert ("reasoning-bank-increment.sh", "rb-001", "utilization.times_helpful",
            "--expect-key", "k-rb") in calls
    assert ("guardrails-increment.sh", "guard-042", "utilization.times_skipped") in calls
    assert ("guardrails-increment.sh", "guard-042", "utilization.times_noise") in calls
    assert all(c[1] != "rb-009" for c in calls)  # loaded, no delta, no call
    assert len(out["applied"]) == 4 and all(a["spooled"] for a in out["applied"])


def test_unknown_store_id_fails_without_a_call(rb, capsys, monkeypatch):
    code, out, calls = _run(rb, capsys, monkeypatch, apply=True)
    assert code == 3
    assert out["failed"] == [{"id": "sig-003", "field": "utilization.times_active",
                              "error": "unknown_store_id"}]
    assert all(c[1] != "sig-003" for c in calls)


def test_a_failed_wrapper_is_reported_and_the_rest_still_run(rb, capsys, monkeypatch):
    delib = dict(DELIB, loaded_items=DELIB["loaded_items"][:3], active_ids=["rb-001"])
    code, out, calls = _run(rb, capsys, monkeypatch, apply=True, rc_for={"guard-042": 1},
                            delib=delib)
    assert code == 3
    assert {f["id"] for f in out["failed"]} == {"guard-042"}
    assert len(out["applied"]) == 2  # rb-001's two increments


def test_batch_micro_flags_are_refused(rb, capsys, monkeypatch):
    code, out, calls = _run(rb, capsys, monkeypatch, apply=True, cycle_id="c-1")
    assert code == 2 and calls == []
    assert out["error"] == "apply_flag_not_for_utilization_delta"


def test_skill_step_77f_uses_one_apply_call():
    # Step 7.7f lives in the hypothesis mode file the skill routes to.
    mode = SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-hypothesis-2.md"
    assert "core/config/reflect-modes/outcome-hypothesis-2.md" in SKILL.read_text(encoding="utf-8")
    text = mode.read_text(encoding="utf-8")
    step = text[text.index("## Step 7.7f:"):text.index("## Step 8:")]
    part2 = step[step.index("# Part 2"):step.index("# OWNER-SCOPED")]
    assert "reflect-bookkeeping.sh utilization-delta --apply" in part2
    assert "reasoning-bank-increment.sh {id}" not in part2
    assert "Read back updated record" not in part2
