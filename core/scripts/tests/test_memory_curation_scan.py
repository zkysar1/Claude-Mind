"""Tests for memory-curation-scan.py (learning-gate curation scan)."""

import importlib.util
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "memory-curation-scan.py"
_spec = importlib.util.spec_from_file_location("memory_curation_scan", SCRIPT)
mcs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mcs)


def write_store(path, n_noise, n_dead, n_good=2):
    rows = []
    for i in range(n_noise):
        rows.append({"id": "x-n%03d" % i, "utilization": {"retrieval_count": 9, "times_helpful": 0}})
    for i in range(n_dead):
        rows.append({"id": "x-d%03d" % i, "utilization": {"retrieval_count": 0, "times_helpful": 0}})
    for i in range(n_good):
        rows.append({"id": "x-g%03d" % i, "utilization": {"retrieval_count": 3, "times_helpful": 2}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_summary_caps_lists_and_keeps_full_counts():
    rep = {"n_total": 100, "n_tracked": 90,
           "zero_hit_high_exposure": ["a%d" % i for i in range(40)],
           "never_retrieved": ["b%d" % i for i in range(3)]}
    s = mcs.summarize(rep, 25)
    assert s["zero_hit_high_exposure_count"] == 40 and len(s["zero_hit_high_exposure"]) == 25
    assert s["zero_hit_high_exposure"][0] == "a0"
    assert s["never_retrieved_count"] == 3 and s["never_retrieved"] == ["b0", "b1", "b2"]
    assert s["n_total"] == 100 and s["n_tracked"] == 90


def test_build_slot_runs_the_real_report_over_both_stores(tmp_path):
    write_store(tmp_path / "reasoning-bank.jsonl", 30, 4)
    write_store(tmp_path / "guardrails.jsonl", 1, 0)
    slot = mcs.build_slot(tmp_path, 25, now=datetime(2026, 12, 18, 17, 0, 0))
    rb, gd = slot["reasoning-bank"], slot["guardrails"]
    assert rb["zero_hit_high_exposure_count"] == 30 and len(rb["zero_hit_high_exposure"]) == 25
    assert rb["never_retrieved_count"] == 4
    assert gd["zero_hit_high_exposure"] == ["x-n000"] and gd["never_retrieved"] == []
    assert slot["scanned_at"] == "2026-12-18T17:00:00" and slot["sample_cap"] == 25


def test_one_failed_store_is_marked_and_the_other_kept(tmp_path):
    write_store(tmp_path / "guardrails.jsonl", 2, 2)
    slot = mcs.build_slot(tmp_path, 25)          # no reasoning-bank.jsonl
    assert "error" in slot["reasoning-bank"]
    assert slot["guardrails"]["never_retrieved_count"] == 2


def test_main_writes_slot_through_writer(tmp_path, capsys):
    write_store(tmp_path / "reasoning-bank.jsonl", 3, 1)
    write_store(tmp_path / "guardrails.jsonl", 0, 5)
    got = []
    mcs.main(["--world-dir", str(tmp_path), "--sample", "2"], writer=got.append)
    out = json.loads(capsys.readouterr().out)
    assert out["written"] is True
    assert got[0]["reasoning-bank"]["zero_hit_high_exposure"] == ["x-n000", "x-n001"]
    assert out["stores"]["guardrails"] == {"n_total": 7, "zero_hit_high_exposure_count": 0,
                                           "never_retrieved_count": 5}
    assert "never_retrieved" not in out["stores"]["guardrails"]


def test_main_both_failed_leaves_slot_alone(tmp_path, capsys):
    got = []
    mcs.main(["--world-dir", str(tmp_path)], writer=got.append)
    out = json.loads(capsys.readouterr().out)
    assert got == [] and out["written"] is False and "both reports failed" in out["reason"]


def test_main_writer_failure_reported_not_raised(tmp_path, capsys):
    write_store(tmp_path / "reasoning-bank.jsonl", 1, 1)
    write_store(tmp_path / "guardrails.jsonl", 1, 1)

    def boom(_slot):
        raise RuntimeError("daemon down")
    assert mcs.main(["--world-dir", str(tmp_path)], writer=boom) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["written"] is False and "daemon down" in out["reason"]


def test_cli_dry_run_never_writes(tmp_path):
    write_store(tmp_path / "reasoning-bank.jsonl", 1, 0)
    write_store(tmp_path / "guardrails.jsonl", 0, 1)
    proc = subprocess.run([sys.executable, str(SCRIPT), "--world-dir", str(tmp_path), "--dry-run"],
                          capture_output=True, text=True)
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["written"] is False and out["reason"] == "dry run"
    assert out["stores"]["reasoning-bank"]["zero_hit_high_exposure_count"] == 1
