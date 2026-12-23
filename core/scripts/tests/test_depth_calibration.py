"""Tests for depth-calibration.py: reflect-on-outcome Step 0.75 decided by script."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
PY = SCRIPTS / "depth-calibration.py"
SH = SCRIPTS / "depth-calibration.sh"

_spec = importlib.util.spec_from_file_location("depth_calibration", PY)
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)


def _run(payload, ledger: Path, script=PY):
    cmd = [sys.executable, str(script)] if script == PY else [BASH, Path(script).as_posix()]
    env = dict(os.environ, MIND_AGENT=os.environ.get("MIND_AGENT", "t"))
    return subprocess.run(
        cmd + ["--ledger", str(ledger)],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True, text=True, env=env, timeout=30,
    )


@pytest.mark.parametrize(
    "est,actual,verdict",
    [
        ("routine", "routine", "on_target"),
        ("standard", "deep", "under_estimated_depth"),
        ("routine", "deep", "under_estimated_depth"),
        ("deep", "standard", "over_estimated_depth"),
        ("standard", "routine_spark", "over_estimated_depth"),
        ("routine", "routine_spark", "on_target"),
    ],
)
def test_compare_verdicts(est, actual, verdict):
    assert dc.compare({"estimated_depth": est, "outcome_class": actual})["verdict"] == verdict


def test_compare_skips_without_estimate():
    for rec in ({"outcome_class": "deep"}, {"estimated_depth": "huge", "outcome_class": "deep"},
                {"estimated_depth": "deep"}):
        assert dc.compare(rec) == {"verdict": "skipped", "estimated": None, "actual": None}


def test_mismatch_appends_one_ledger_line(tmp_path):
    ledger = tmp_path / "meta" / "depth-calibration.jsonl"
    rec = {"goal_id": "g-1-01", "category": "infra", "estimated_depth": "standard",
           "estimated_seconds": 360, "outcome_class": "deep", "actual_seconds": 2400,
           "date": "2026-12-18"}
    p = _run(rec, ledger)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out == {"verdict": "under_estimated_depth", "estimated": "standard",
                   "actual": "deep", "logged": True}
    lines = ledger.read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == {
        "goal_id": "g-1-01", "category": "infra", "estimated": "standard", "actual": "deep",
        "estimated_seconds": 360, "actual_seconds": 2400,
        "error_direction": "under_estimated_depth", "date": "2026-12-18"}


def test_on_target_and_skipped_log_nothing(tmp_path):
    ledger = tmp_path / "l.jsonl"
    for rec in ({"estimated_depth": "deep", "outcome_class": "deep"}, {"outcome_class": "deep"}):
        p = _run(rec, ledger)
        assert p.returncode == 0
        assert json.loads(p.stdout)["logged"] is False
    assert not ledger.exists()


@pytest.mark.parametrize("payload", ["not json", "[1, 2]", ""])
def test_bad_input_exits_2(tmp_path, payload):
    p = _run(payload, tmp_path / "l.jsonl")
    assert p.returncode == 2
    assert not (tmp_path / "l.jsonl").exists()


def test_wrapper_runs(tmp_path):
    ledger = tmp_path / "l.jsonl"
    p = _run({"estimated_depth": "deep", "outcome_class": "routine", "goal_id": "g"}, ledger, SH)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["verdict"] == "over_estimated_depth"
    assert len(ledger.read_text().splitlines()) == 1
