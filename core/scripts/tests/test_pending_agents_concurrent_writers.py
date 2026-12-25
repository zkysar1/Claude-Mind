"""Concurrent writers on the pending-agents tracker ().

DEFECT. Every writer in ``pending-agents.py`` read the tracker, changed its
copy and wrote it back with nothing held, and ``write_data`` staged every
write through ONE shared ``pending-agents.tmp``. Measured 2026-12-15 on a
live fan-out: six ``register`` calls started in the same second (one per
background agent) left 2 of 6 rows and a torn tail (``:35'``), and the file
no longer parsed. ``read_data`` then returns EMPTY, which stop-hook Gate 2.5
reads as "none pending".

THE FIX PINS.
1. N registers started together all land, and the file parses, on every round.
2. A register racing a deregister of another row loses neither change.

TEST MECHANICS. The race is between PROCESSES (each call is its own python),
so the test starts real subprocesses; threads would only exercise the
in-process write queue. Each child loads the module the way the sibling
test_pending_agents_defer_clear.py does and points ``PENDING_PATH`` at tmp.
"""
import os
import subprocess
import sys
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]

_CHILD = r'''
import argparse, importlib.util, sys
from pathlib import Path
scripts, pending, verb, ident = sys.argv[1:5]
sys.path.insert(0, scripts)
spec = importlib.util.spec_from_file_location("pagents_child", str(Path(scripts) / "pending-agents.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.PENDING_PATH = Path(pending)
mod._clear_defers_for_removed = lambda rows: None  # no daemon in this test
if verb == "register":
    mod.cmd_register(argparse.Namespace(id=ident, team="t-conc", goal="g-999-001",
                                        purpose="p", timeout=30, body_sid="sid-x"))
else:
    mod.cmd_deregister(argparse.Namespace(id=ident))
'''


def _start(pending, verb, ident):
    # The module resolves an agent dir at import; the child then points PENDING_PATH at this test's file.
    root = str(Path(pending).parent)
    env = dict(os.environ, MIND_AGENT="test-agent-isolated", MIND_AGENT_DIR=root, MIND_WORLD=root, MIND_META=root)
    return subprocess.Popen([sys.executable, "-c", _CHILD, str(SCRIPTS), str(pending), verb, ident],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _ids(pending):
    data = yaml.safe_load(pending.read_text(encoding="utf-8"))  # raises on a torn file
    return sorted(a["agent_id"] for a in data["agents"])


def test_registers_started_together_all_land(tmp_path):
    n = 8
    for rnd in range(4):
        pending = tmp_path / f"round{rnd}" / "pending-agents.yaml"
        pending.parent.mkdir()
        procs = [_start(pending, "register", f"a{i}") for i in range(n)]
        errs = [p.communicate(timeout=120)[1].decode("utf-8", "replace") for p in procs]
        assert all(p.returncode == 0 for p in procs), errs
        assert _ids(pending) == sorted(f"a{i}" for i in range(n)), f"round {rnd}: rows lost"


def test_register_racing_a_deregister_keeps_both_changes(tmp_path):
    for rnd in range(4):
        pending = tmp_path / f"round{rnd}" / "pending-agents.yaml"
        pending.parent.mkdir()
        for ident in ("keep", "drop"):
            assert _start(pending, "register", ident).wait(timeout=120) == 0
        procs = [_start(pending, "deregister", "drop")] + [_start(pending, "register", f"n{i}") for i in range(5)]
        errs = [p.communicate(timeout=120)[1].decode("utf-8", "replace") for p in procs]
        assert all(p.returncode == 0 for p in procs), errs
        assert _ids(pending) == sorted(["keep"] + [f"n{i}" for i in range(5)]), f"round {rnd}"
