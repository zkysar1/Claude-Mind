"""Tier A never lists or kills a registered job that a protect set names ().

Tier A reads this agent's registered jobs and does not consult do_not_kill, because every
registered pid is in it. Before g-115-15203 it did not consult the overlay's protect_hook
either, so a registered long-running service the hook protects was listed once past its
threshold, and `scan --auto-kill` would kill it whenever the run had MAX_KILLS_PER_RUN or
fewer candidates. These tests drive the public kill path (cmd_scan with --auto-kill) at 1, 2
and 3 protected jobs, the counts at which the cap does not stop a kill, each beside a positive
control that kills the same jobs unprotected.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("stale_jobs_scan", CORE_SCRIPTS / "stale-jobs-scan.py")
sjs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sjs)

THRESHOLDS = {"default": 12, "widget-service": 24}
AGE_HOURS = 48


@pytest.fixture(autouse=True)
def _no_overlay(monkeypatch):
    monkeypatch.setattr(sjs, "_overlay", dict)
    monkeypatch.setattr(sjs, "_SIGNATURES", None)


def _service(pid, cmdline=None):
    """A live process past its threshold, and the job record that registered it."""
    born = datetime.now() - timedelta(hours=AGE_HOURS)
    proc = {"ProcessId": pid, "ParentProcessId": 1, "Name": "python3",
            "CommandLine": cmdline or f"python3 /srv/widget/widget-service.py --port {9100 + pid % 100}",
            "CreationDate": born}
    job = {"job_id": f"widget-{pid}", "type": "widget-service", "pid": pid,
           "launched_at": born.isoformat()}
    return proc, job


def _scan(monkeypatch, tmp_path, services, protected):
    """Run `scan --auto-kill` over these registered services. Returns (killed pids, report row)."""
    procs = [proc for proc, _ in services]
    jobs = [job for _, job in services]
    pids = {job["pid"] for job in jobs}
    killed = []

    def _record_kill(cand):
        killed.append(cand["pid"])
        return {"pid": cand["pid"], "outcome": "graceful"}

    monkeypatch.setattr(sjs, "LOG_DIR", tmp_path)
    monkeypatch.setattr(sjs, "REPORT_FILE", tmp_path / "report.jsonl")
    monkeypatch.setattr(sjs, "KILL_LOG", tmp_path / "kills.jsonl")
    monkeypatch.setattr(sjs, "load_config", lambda: {"thresholds": dict(THRESHOLDS)})
    monkeypatch.setattr(sjs, "get_all_processes", lambda: list(procs))
    monkeypatch.setattr(sjs, "read_all_agent_registries", lambda: [("tester", set(pids), list(jobs))])
    monkeypatch.setattr(sjs, "read_this_agent_registry", lambda: ("tester", set(pids), list(jobs)))
    monkeypatch.setattr(sjs, "protect_hook_pids", lambda all_procs: (set(protected), None))
    monkeypatch.setattr(sjs, "kill_candidate", _record_kill)
    sjs.cmd_scan(argparse.Namespace(auto_kill=True))
    rows = (tmp_path / "report.jsonl").read_text(encoding="utf-8").splitlines()
    return killed, json.loads(rows[-1])


@pytest.mark.parametrize("n", [1, 2, 3])
def test_registered_jobs_the_protect_hook_names_are_never_listed_or_killed(monkeypatch, tmp_path, n):
    services = [_service(5000 + i) for i in range(n)]
    killed, row = _scan(monkeypatch, tmp_path, services, protected={5000 + i for i in range(n)})
    assert killed == []
    assert row["candidates"] == []
    assert row["registered_spared"] == n


@pytest.mark.parametrize("n", [1, 2, 3])
def test_positive_control_the_same_jobs_unprotected_are_listed_and_killed(monkeypatch, tmp_path, n):
    services = [_service(5000 + i) for i in range(n)]
    killed, row = _scan(monkeypatch, tmp_path, services, protected=set())
    assert sorted(killed) == [5000 + i for i in range(n)]
    assert [c["tier"] for c in row["candidates"]] == ["A-registered"] * n
    assert "registered_spared" not in row


def test_only_the_unprotected_job_of_a_mixed_set_is_killed(monkeypatch, tmp_path):
    services = [_service(5000), _service(5001), _service(5002)]
    killed, row = _scan(monkeypatch, tmp_path, services, protected={5000, 5001})
    assert killed == [5002]
    assert [c["pid"] for c in row["candidates"]] == [5002]
    assert row["registered_spared"] == 2


def test_a_registered_job_matching_a_protected_signature_is_never_killed(monkeypatch, tmp_path):
    services = [_service(5000, cmdline="node /opt/tools/node_modules/@anthropic-ai/claude-code/cli.mjs")]
    killed, row = _scan(monkeypatch, tmp_path, services, protected=set())
    assert killed == []
    assert row["candidates"] == []
    assert row["registered_spared"] == 1
