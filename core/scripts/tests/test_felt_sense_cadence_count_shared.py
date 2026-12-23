"""felt-sense-cadence-check.count_completed_goals reads the SAME counter as the other gates ().

The felt-sense gate kept its own summing loop, so an aspiration id held in both a live file and its
archive was counted twice: on 2026-11-06 it read 26,984 while fresh-eyes-cadence-check.py
--print-current (which the shared tick recorder stamps) read 18,681. After every ritual the gate
re-fired on the 8,303 gap. These tests pin the delegation and the failure contract.

FAILURE CONTRACT (g-115-16455). The old shape returned 0 on EVERY failure path (rc!=0, timeout,
OSError, unparseable stdout), which made a failed read indistinguishable from a real zero. The
shared _cadence_counter now RAISES CadenceCountError on failure and the gate maps it to None, so a
failed read is a FAILED MEASUREMENT by construction, not by inference from a zero sentinel. The
tests below pin that: failure -> None, never 0.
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


def test_it_delegates_to_the_shared_cadence_counter(mod, monkeypatch):
    """: the gate no longer shells out itself; it delegates to the
    shared _cadence_counter. Pin that the delegation returns the producer's figure.
    """
    import _cadence_counter as cc
    monkeypatch.setattr(cc, "count_current", lambda: 18681)
    assert mod.count_completed_goals() == 18681


@pytest.mark.parametrize("how", ["rc", "timeout", "oserror", "garbage"])
def test_every_failure_path_returns_none_not_zero(mod, monkeypatch, how):
    """ FAILURE CONTRACT. A failed read must map to None, NEVER to 0.
    The old shape returned 0 on every failure path, which the zero-guard could only
    infer from a sentinel indistinguishable from an empty store.

    The failure is injected at the shared counter (the single place a read can fail
    post-fix): count_current raises CadenceCountError, and the gate maps it to None.
    """
    import _cadence_counter as cc

    def boom():
        raise cc.CadenceCountError(f"simulated {how} failure")

    monkeypatch.setattr(cc, "count_current", boom)
    result = mod.count_completed_goals()
    assert result is None, (
        f"failure path {how!r} must return None, got {result!r}. A 0 here is the "
        "OLD defect: a failed read indistinguishable from an empty store."
    )
