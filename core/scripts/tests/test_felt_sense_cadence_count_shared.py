"""felt-sense-cadence-check.count_completed_goals reads the SAME counter as the other gates ().

The felt-sense gate kept its own summing loop, so an aspiration id held in both a live file and its
archive was counted twice: on 2026-11-06 it read 26,984 while fresh-eyes-cadence-check.py
--print-current (which the shared tick recorder stamps) read 18,681. After every ritual the gate
re-fired on the 8,303 gap. These tests pin the delegation and the failure sentinel.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location(
        "felt_sense_cadence_check_shared", SCRIPTS / "felt-sense-cadence-check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _asp(aid, listed, evicted=0):
    rec = {"id": aid, "status": "active",
           "goals": [{"id": f"g-{aid}-{i}", "status": "completed"} for i in range(listed)]}
    if evicted:
        rec["archived_census"] = {"by_status": {"completed": evicted}}
    return rec


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_an_id_in_both_files_reads_the_deduped_figure_not_the_double(mod, tmp_path, monkeypatch):
    """End to end on a real store layout: asp-a sits in the live file AND the archive."""
    _write(tmp_path / "aspirations.jsonl", [_asp("asp-a", 2, 10), _asp("asp-c", 3)])
    _write(tmp_path / "aspirations-archive.jsonl", [_asp("asp-a", 1, 10), _asp("asp-b", 1, 5)])
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.delenv("MIND_AGENT", raising=False)
    shared = subprocess.run(
        [sys.executable, str(SCRIPTS / "fresh-eyes-cadence-check.py"), "--print-current"],
        capture_output=True, text=True, timeout=60, env=dict(os.environ))
    assert shared.returncode == 0, shared.stderr
    got = mod.count_completed_goals()
    assert got == int(shared.stdout.strip())
    # asp-a 12 once, asp-b 6, asp-c 3. The pre-fix loop summed every row: 12+3+11+6 = 32.
    assert got == 12 + 6 + 3


def test_it_calls_the_fresh_eyes_counter_with_print_current(mod, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="18681\n", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod.count_completed_goals() == 18681
    assert Path(seen["cmd"][1]).name == "fresh-eyes-cadence-check.py"
    assert seen["cmd"][2] == "--print-current"


@pytest.mark.parametrize("how", ["rc", "timeout", "oserror", "garbage"])
def test_every_failure_path_returns_the_zero_sentinel(mod, monkeypatch, how):
    def fake_run(cmd, **kw):
        if how == "timeout":
            raise subprocess.TimeoutExpired(cmd, 30)
        if how == "oserror":
            raise OSError("no interpreter")
        if how == "rc":
            return subprocess.CompletedProcess(cmd, 1, stdout="18681\n", stderr="boom")
        return subprocess.CompletedProcess(cmd, 0, stdout="not-a-number\n", stderr="")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod.count_completed_goals() == 0
