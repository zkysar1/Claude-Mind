"""domain-suite-gate reaps the daemons a suite run leaks under its private runtime dir ().

A timed-out run kills only the runner; the daemon its tests spawned is reparented to PID 1 and
outlived the close (3 to 10 on one box in 2h). Each test starts a real sleeper process whose
environment carries RUNTIME_DIR, runs the reaper, and reads process liveness back. Every case has
its control: a sleeper with a DIFFERENT dir, or a live owner, must survive.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "domain-suite-gate.py"
# By platform, not by whether /proc exists: a Windows box can carry a stray C:\proc left by another test's writes.
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the reaper scans /proc (Linux only)")


def _load():
    spec = importlib.util.spec_from_file_location("domain_suite_gate_reap", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPT.parent))
    spec.loader.exec_module(mod)
    return mod


gate = _load()
procs = []


def sleeper(runtime_dir, tag="sleeper"):
    env = dict(os.environ, RUNTIME_DIR=runtime_dir)
    p = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(120)", tag], env=env)
    procs.append(p)
    time.sleep(0.3)
    return p


def alive(p):
    return p.poll() is None


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()
    procs.clear()


def test_a_holder_of_this_runs_dir_is_reaped_and_a_different_dir_survives():
    mine = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "mine-x")
    other = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "other-x")
    held, control = sleeper(mine), sleeper(other)
    assert gate.reap_runtime_holders(mine) == 1
    held.wait(timeout=10)
    assert not alive(held)
    assert alive(control)


def test_an_orphan_of_an_earlier_run_whose_dir_is_gone_is_reaped_on_the_next_run():
    gone = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "gone-x")
    assert not os.path.exists(gone)
    current = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "current-x")
    orphan, current_holder = sleeper(gone), sleeper(current)
    assert gate.reap_runtime_holders(current, stale_only=True) == 1
    orphan.wait(timeout=10)
    assert not alive(orphan)
    assert alive(current_holder)


def test_a_holder_whose_owner_gate_is_still_running_is_left_alone():
    d = tempfile.mkdtemp(prefix=gate.RT_DIR_PREFIX)
    owner = sleeper(d, tag="domain-suite-gate")
    Path(d, gate.RT_OWNER_FILE).write_text(str(owner.pid))
    holder = sleeper(d)
    current = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "current-y")
    assert gate.reap_runtime_holders(current, stale_only=True) == 0
    assert alive(holder)


def test_a_holder_whose_owner_gate_is_dead_is_reaped():
    d = tempfile.mkdtemp(prefix=gate.RT_DIR_PREFIX)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    Path(d, gate.RT_OWNER_FILE).write_text(str(dead.pid))
    holder = sleeper(d)
    current = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "current-z")
    assert gate.reap_runtime_holders(current, stale_only=True) == 1
    holder.wait(timeout=10)
    assert not alive(holder)


def test_a_dir_with_no_owner_marker_that_still_exists_is_left_alone():
    d = tempfile.mkdtemp(prefix=gate.RT_DIR_PREFIX)
    holder = sleeper(d)
    current = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "current-w")
    assert gate.reap_runtime_holders(current, stale_only=True) == 0
    assert alive(holder)


def test_a_runtime_dir_outside_the_gates_prefix_is_never_reaped_as_stale():
    foreign = os.path.join(tempfile.gettempdir(), "some-other-runtime-dir")
    holder = sleeper(foreign)
    current = os.path.join(tempfile.gettempdir(), gate.RT_DIR_PREFIX + "current-v")
    assert gate.reap_runtime_holders(current, stale_only=True) == 0
    assert alive(holder)
