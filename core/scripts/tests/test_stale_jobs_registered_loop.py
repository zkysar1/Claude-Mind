"""A self-authored polling loop is seen by the stale scanner ONLY if it registered ().

Tier A reads registered jobs; Tier B matches known signatures. A bare bash sleep-loop matches neither, so it is
invisible by construction, which is why session-state.md "Self-authored loops MUST register" makes registration
the obligation. Pinned: the same loop appears in Tier A once registered past its lifetime, and appears in NO
tier when unregistered.
"""
from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("stale_jobs_scan", CORE_SCRIPTS / "stale-jobs-scan.py")
sjs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sjs)

LOOP_CMD = "bash -c 'for i in $(seq 1 150); do gh run list; sleep 60; done'"
THRESHOLDS = {"default": 0.5}


@pytest.fixture(autouse=True)
def _no_overlay(monkeypatch):
    monkeypatch.setattr(sjs, "_overlay", dict)
    monkeypatch.setattr(sjs, "_SIGNATURES", None)


def _loop_proc(age_hours: float):
    return {"ProcessId": 4242, "ParentProcessId": 1, "Name": "bash",
            "CommandLine": LOOP_CMD, "CreationDate": datetime.now() - timedelta(hours=age_hours)}


def test_a_registered_loop_past_its_lifetime_is_a_tier_a_candidate():
    proc = _loop_proc(2.0)
    job = {"job_id": "poll-1", "type": "polling-loop", "pid": 4242,
           "launched_at": proc["CreationDate"].isoformat()}
    cands = sjs.identify_candidates([proc], ("alpha", [4242], [job]), [("alpha", [4242], [job])],
                                    {4242}, THRESHOLDS)
    assert [(c["tier"], c["pid"], c["job_id"]) for c in cands] == [("A-registered", 4242, "poll-1")]


def test_the_same_loop_unregistered_is_in_no_tier():
    cands = sjs.identify_candidates([_loop_proc(2.0)], ("alpha", [], []), [], set(), THRESHOLDS)
    assert cands == []
