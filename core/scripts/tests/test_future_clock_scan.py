"""test_future_clock_scan.py -- both controls for the future-clock detector (, guard-1790).

POSITIVE: the 2026-11-04 groom evidence strings (probe times 10:35 to 10:41Z while date -u read 10:33:56Z) must flag.
NEGATIVE: a deadline phrase (slots free 11-04 14:00:33, resolves_by 2026-11-09T23:59:59) must not.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = CORE_SCRIPTS / "future-clock-scan.py"
_spec = importlib.util.spec_from_file_location("future_clock_scan", SCRIPT)
fcs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcs)

NOW = datetime(2026, 11, 4, 10, 33, 56)


def test_groom_evidence_strings_flag():
    for t in ("10:35Z", "10:38Z", "10:41Z"):
        assert fcs.future_clock_tokens(f"Probe {t} read the queue", NOW) == [t[:-1]], t


def test_deadline_phrases_do_not_flag():
    assert fcs.future_clock_tokens("slots free 11-04 14:00:33", NOW) == []
    assert fcs.future_clock_tokens("resolves_by 2026-11-09T23:59:59", NOW) == []
    assert fcs.future_clock_tokens("fires at 11:30 tomorrow", NOW) == []


def test_past_and_current_times_do_not_flag():
    assert fcs.future_clock_tokens("probe 10:33Z and 10:34:30Z and 09:12", NOW) == []


def test_replay_counts_flagged_over_scanned(tmp_path):
    rows = [{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z"},
            {"timestamp": "2026-11-04T10:33:56", "content": "slots free 11-04 14:00:33"},
            {"timestamp": "2026-11-04T10:33:56", "content": "nothing typed"},
            {"timestamp": "2025-01-01T00:00:00", "content": "Probe 23:59Z"}]
    p = tmp_path / "rows.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    total, flagged, _ = fcs.replay(p, 7, "timestamp", "content", now=datetime(2026, 11, 5))
    assert (total, flagged) == (3, 1)
    r = subprocess.run([sys.executable, str(SCRIPT), "--replay", str(p), "--days", "36500"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and '"rows_scanned": 4' in r.stdout and '"rows_flagged": 2' in r.stdout


def test_replay_accepts_a_json_array(tmp_path):
    p = tmp_path / "rows.json"
    p.write_text(json.dumps([{"timestamp": "2026-11-04T10:33:56", "content": "Probe 10:41Z"}]), encoding="utf-8")
    total, flagged, _ = fcs.replay(p, 7, "timestamp", "content", now=datetime(2026, 11, 5))
    assert (total, flagged) == (1, 1)
