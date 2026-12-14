"""Pins priority-review-mismatch.py (): a call is not a review period, and an all-zero
payload must not erase the streaks.

Each case runs the script's own main() against a tmp history file (META_DIR and stdin patched) and
pairs every refusal or no-op with a control on the same fixture that must change state.
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load():
    spec = importlib.util.spec_from_file_location("prm_under_test", CORE_SCRIPTS / "priority-review-mismatch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PRM = _load()

# Three HIGH aspirations (median 10.0) and one MEDIUM aspiration scoring above it.
PAYLOAD = [
    {"asp_id": "asp-1", "priority": "HIGH", "score": 9.0},
    {"asp_id": "asp-2", "priority": "HIGH", "score": 10.0},
    {"asp_id": "asp-3", "priority": "HIGH", "score": 11.0},
    {"asp_id": "asp-9", "priority": "MEDIUM", "score": 15.0},
]
HIST = "priority-review-mismatch-history.yaml"


def _run(monkeypatch, capsys, tmp_path, payload):
    monkeypatch.setattr(PRM, "META_DIR", tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    rc = PRM.main()
    out = capsys.readouterr()
    return rc, out.out, out.err


def _history(tmp_path):
    return yaml.safe_load((tmp_path / HIST).read_text(encoding="utf-8")) or {}


def _seed(tmp_path, hours_ago, run_count=1):
    seen = (datetime.now() - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / HIST).write_text(yaml.safe_dump({"asp-9": {
        "run_count": run_count, "last_observed_score": 15.0, "last_high_median": 10.0, "last_seen": seen}}),
        encoding="utf-8")
    return seen


def test_a_second_call_five_minutes_later_leaves_run_count_unchanged(monkeypatch, capsys, tmp_path):
    seen = _seed(tmp_path, hours_ago=5 / 60, run_count=1)
    rc, _, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
    assert rc == 0
    entry = _history(tmp_path)["asp-9"]
    assert entry["run_count"] == 1 and entry["last_seen"] == seen


def test_a_call_21_hours_later_counts_once(monkeypatch, capsys, tmp_path):
    _seed(tmp_path, hours_ago=21, run_count=1)
    rc, _, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
    assert rc == 0
    assert _history(tmp_path)["asp-9"]["run_count"] == 2


def test_three_calls_in_one_period_never_flag_and_three_periods_do(monkeypatch, capsys, tmp_path):
    for _ in range(3):
        rc, out, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
        assert rc == 0 and json.loads(out)["flagged"] == []
    assert _history(tmp_path)["asp-9"]["run_count"] == 1
    # control, same fixture: two earlier periods already counted, this period is the third
    _seed(tmp_path, hours_ago=21, run_count=2)
    rc, out, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
    flagged = json.loads(out)["flagged"]
    assert [f["asp_id"] for f in flagged] == ["asp-9"] and flagged[0]["run_count"] == 3


def test_an_all_zero_payload_is_refused_and_the_history_is_byte_identical(monkeypatch, capsys, tmp_path):
    _seed(tmp_path, hours_ago=21, run_count=2)
    before = (tmp_path / HIST).read_bytes()
    zero = [dict(e, score=0.0) for e in PAYLOAD]
    rc, out, err = _run(monkeypatch, capsys, tmp_path, zero)
    assert rc == 1 and out == "" and "0.0" in err
    assert (tmp_path / HIST).read_bytes() == before
    # control, same history: a real payload is accepted and counts the period
    rc, _, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
    assert rc == 0 and _history(tmp_path)["asp-9"]["run_count"] == 3


def test_a_flag_inside_the_same_period_reports_the_stored_last_seen(monkeypatch, capsys, tmp_path):
    seen = _seed(tmp_path, hours_ago=5 / 60, run_count=3)
    rc, out, _ = _run(monkeypatch, capsys, tmp_path, PAYLOAD)
    flagged = json.loads(out)["flagged"]
    assert rc == 0 and flagged[0]["run_count"] == 3 and flagged[0]["last_seen"] == seen
