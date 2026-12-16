""": the false-claim count is windowed and the existing-goal check sees every open status.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_abbreviated_obligation_audit_window.py
"""
import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "abbreviated-obligation-audit.py"
_spec = importlib.util.spec_from_file_location("abbreviated_obligation_audit_window", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod
_spec.loader.exec_module(mod)


def _log(tmp_path, ages_days, valid=False):
    p = tmp_path / "obligation-audit.jsonl"
    now = datetime.now()
    p.write_text("".join(json.dumps({"timestamp": (now - timedelta(days=a)).strftime("%Y-%m-%dT%H:%M:%S"), "valid": valid}) + "\n" for a in ages_days), encoding="utf-8")
    return p


def test_old_false_rows_leave_the_window(tmp_path):
    p = _log(tmp_path, [1, 5, 40, 90, 100])
    assert mod._count_false_claims(p) == 5              # no window: the whole file, as before
    assert mod._count_false_claims(p, 30) == 2          # window: only the two recent rows


def test_valid_rows_and_unreadable_timestamps(tmp_path):
    p = tmp_path / "a.jsonl"
    p.write_text(json.dumps({"valid": False}) + "\n" + json.dumps({"valid": True, "timestamp": "2026-12-14T00:00:00"}) + "\nnot json\n", encoding="utf-8")
    assert mod._count_false_claims(p, 30) == 1          # no timestamp: counted, the uncertain direction keeps the signal


def test_a_candidate_goal_counts_as_existing_and_a_completed_one_does_not():
    cand = json.dumps([{"goal_id": "g-1", "title": "Investigate: false-abbreviation-claims - x", "status": "candidate"}])
    done = json.dumps([{"goal_id": "g-2", "title": "Investigate: false-abbreviation-claims - x", "status": "completed"}])
    other = json.dumps([{"goal_id": "g-3", "title": "Something else", "status": "pending"}])
    assert mod._open_goal_in_query_output(cand) is True
    assert mod._open_goal_in_query_output(done) is False
    assert mod._open_goal_in_query_output(other) is False
    assert mod._open_goal_in_query_output("not json") is False
    assert mod._open_goal_in_query_output("[]") is False
