"""Concurrent writers on the background-jobs tracker ().

DEFECT (R3-BGJOBS-RACE, predicted from the code 2026-12-15, now MEASURED here).
background-jobs.py kept 2 of 6 rows and a torn file when six register calls ran
at once, exactly as pending-agents.py did before commit 4aefc7f5a9: every
writer read the whole store, changed its copy and wrote it back with nothing
held, and write_data staged every write through ONE shared
background-jobs.tmp. read_data then returns EMPTY, which stop-hook Gate 2.5
reads as "none pending".

THE FIX PINS (mirrors pending-agents.py's 4aefc7f5a9 shape).
1. N registers started together all land, and the file parses, on every round.
2. A register racing a deregister of another row loses neither change.

TEST MECHANICS. The race is between PROCESSES (each call is its own python), so
the test starts real subprocesses; threads would only exercise the in-process
write queue. Each child loads the module the way the sibling test does and
points JOBS_PATH at tmp.
"""
import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]

_CHILD = r'''
import argparse, importlib.util, sys
from pathlib import Path
scripts, jobs, verb, ident = sys.argv[1:5]
sys.path.insert(0, scripts)
spec = importlib.util.spec_from_file_location("bgjobs_child", str(Path(scripts) / "background-jobs.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.JOBS_PATH = Path(jobs)
if verb == "register":
    mod.cmd_register(argparse.Namespace(id=ident, type="processor", goal="g-999-001",
                                        pid=999999, monitor_goal="", completion_check="",
                                        metadata=None, output_artifacts=None, body_sid="sid-x"))
else:
    mod.cmd_deregister(argparse.Namespace(id=ident))
'''


def _start(jobs, verb, ident):
    return subprocess.Popen([sys.executable, "-c", _CHILD, str(SCRIPTS), str(jobs), verb, ident],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "MIND_AGENT": "alpha"})


def _ids(jobs):
    data = yaml.safe_load(jobs.read_text(encoding="utf-8"))  # raises on a torn file
    return sorted(a["job_id"] for a in data["jobs"])


def test_registers_started_together_all_land(tmp_path):
    n = 8
    for rnd in range(4):
        jobs = tmp_path / f"round{rnd}" / "background-jobs.yaml"
        jobs.parent.mkdir()
        procs = [_start(jobs, "register", f"j{i}") for i in range(n)]
        errs = [p.communicate(timeout=120)[1].decode("utf-8", "replace") for p in procs]
        assert all(p.returncode == 0 for p in procs), errs
        assert _ids(jobs) == sorted(f"j{i}" for i in range(n)), f"round {rnd}: rows lost"


def test_register_racing_a_deregister_keeps_both_changes(tmp_path):
    for rnd in range(4):
        jobs = tmp_path / f"round{rnd}" / "background-jobs.yaml"
        jobs.parent.mkdir()
        for ident in ("keep", "drop"):
            assert _start(jobs, "register", ident).wait(timeout=120) == 0
        procs = [_start(jobs, "deregister", "drop")] + [_start(jobs, "register", f"n{i}") for i in range(5)]
        errs = [p.communicate(timeout=120)[1].decode("utf-8", "replace") for p in procs]
        assert all(p.returncode == 0 for p in procs), errs
        assert _ids(jobs) == sorted(["keep"] + [f"n{i}" for i in range(5)]), f"round {rnd}"