#!/usr/bin/env python3
"""worker-ref-consume.sh keeps the claim heartbeat fresh while its --verify and --post steps run.

THE DEFECT (measured 2026-11-24). The tool-call hooks tick the claim heartbeat only BEFORE a Bash
call. A drain verify arm under WORKER_REF_VERIFY_TIMEOUT_S=4500 outlasts the claim's stale threshold
(OWNERSHIP_STALE_SECONDS, 3900 s): 34 minutes into one drain's verify the reducer's claim was 2447 s
old, and a worker Body that polls its reducer while the claim reads STALE parks for an hour.

THE FIX. Both long steps run through _with_drain_heartbeat: a ticker beside the foreground command
asks _shared_tick.maybe_tick each interval, and stops with the command, or within one interval of
the script's death.

HOW THESE RUN: the --post step, whose module has a TEST-ONLY seam, is pointed at a stub that sleeps
and exits with a chosen code; the tick seam is pointed at a recorder script and the interval at one
second. maybe_tick is never reached (and is pytest-suppressed besides), so nothing outside tmp_path
is written.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
CONSUME = SCRIPTS / "worker-ref-consume.sh"


def _rig(tmp_path, sleep_s, rc):
    """argv and env for a --drain --post run whose step sleeps sleep_s and exits rc, and the tick log."""
    stub = tmp_path / "post_stub.py"
    stub.write_text("import sys, time\ntime.sleep(%s)\nsys.exit(%d)\n" % (sleep_s, rc))
    log = tmp_path / "ticks.log"
    rec = tmp_path / "record_tick.sh"
    rec.write_text('echo "$1 $2" >> "%s"\n' % log.as_posix())
    plan = tmp_path / "plan.json"
    plan.write_text("{}\n")
    env = os.environ.copy()
    env.update({"WORKER_REF_POST_PY": str(stub), "WORKER_REF_DRAIN_TICK": str(rec),
                "WORKER_REF_DRAIN_TICK_EVERY_S": "1",
                "MIND_AGENT": "agent-t", "MIND_SID": "sid-t-0001"})
    argv = [BASH, CONSUME.as_posix(), "--repo", str(tmp_path), "--drain", "--post", "--plan", str(plan)]
    return argv, env, log


def _ticks(log):
    return log.read_text().splitlines() if log.exists() else []


def test_the_post_step_ticks_while_it_runs_and_keeps_its_exit_code(tmp_path):
    argv, env, log = _rig(tmp_path, 3.5, 2)
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2, r.stdout + r.stderr       # the step's UNMEASURED passes through untouched
    time.sleep(0.5)                                     # a tick already in flight may still land
    ticks = _ticks(log)
    assert len(ticks) >= 2, ticks                       # one at the start, more during the 3.5 s step
    assert set(ticks) == {"agent-t sid-t-0001"}         # the session's own agent and sid, in that order
    time.sleep(2.5)
    assert _ticks(log) == ticks                         # and none once the step has returned


def test_no_ticker_without_a_bound_session(tmp_path):
    """Exported but EMPTY, not unset: an unset sid would trip the script's set -u inside the
    ticker and hide a missing gate, while an empty one reaches the tick."""
    argv, env, log = _rig(tmp_path, 1.5, 0)
    env["MIND_SID"] = ""
    r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not log.exists()


@pytest.mark.skipif(os.name != "posix", reason="SIGKILL of one process and its orphans is POSIX")
def test_a_killed_script_stops_its_ticker_within_one_interval(tmp_path):
    """The safety half: a drain that dies must not keep its reducer reading LIVE."""
    argv, env, log = _rig(tmp_path, 30, 0)
    p = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    try:
        deadline = time.time() + 20
        while len(_ticks(log)) < 2 and time.time() < deadline:
            time.sleep(0.2)
        assert len(_ticks(log)) >= 2, "the ticker never started"
        os.kill(p.pid, signal.SIGKILL)                  # only the script dies: no trap, no stop call
        p.wait(timeout=10)
        time.sleep(2.5)                                 # one interval for the ticker to notice, plus slack
        after_death = len(_ticks(log))
        time.sleep(3)
        assert len(_ticks(log)) == after_death
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)            # the orphaned stub step
        except ProcessLookupError:
            pass


def test_both_long_drain_steps_run_through_the_heartbeat_and_the_default_is_maybe_tick():
    src = CONSUME.read_text()
    assert '_with_drain_heartbeat $PYLAUNCH "$VERIFY_PY" --repo' in src
    assert '_with_drain_heartbeat $PYLAUNCH "$POST_PY" --repo' in src
    assert "_shared_tick.maybe_tick(" in src and 'via="drain"' in src
