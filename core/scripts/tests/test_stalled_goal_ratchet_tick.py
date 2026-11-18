"""stalled-goal-ratchet-tick.sh: the ratchet's own cadence (, unit 6).

The tick moves only the TRIGGER of stalled-goal-ratchet.sh off the deferrable battery's budget
and the BLIND-lane fallback. Each test pins one property the cadence depends on, against a staged
copy of the wrapper with a stub runner standing in for the ratchet (the ratchet's own gate,
`--if-older-than-hours`, is tested in test_stalled_goal_ratchet.py):

  * it asks the ratchet for a reading only when the shared one is 2 h old, via the flag;
  * a box asks at most every 30 min, a fresh lock blocks it, a stale lock is reclaimed;
  * the run is backgrounded, and holds the lock while in flight;
  * a failing run is logged and still stamps, so it is retried once per interval;
  * iteration-close.sh calls it fail-open beside its siblings.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402

TICK = SCRIPTS / "stalled-goal-ratchet-tick.sh"
ITER_CLOSE = SCRIPTS / "iteration-close.sh"

STUB = """\
#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_OUT"
if [ -n "${STUB_WAIT_FOR:-}" ]; then
    end=$(( $(date +%s) + 12 ))
    while [ ! -e "$STUB_WAIT_FOR" ] && [ "$(date +%s)" -lt "$end" ]; do sleep 0.05; done
fi
echo "FRESH: stub reading"
exit "${STUB_RC:-0}"
"""

_SCRUB = ("STALLED_GOAL_RATCHET_TICK_RUNNER", "STALLED_GOAL_RATCHET_TICK_STATE_DIR",
          "STALLED_GOAL_RATCHET_TICK_SYNC", "MIND_AGENT", "MIND_AGENT_DIR", "MIND_SID",
          "STUB_OUT", "STUB_RC", "STUB_WAIT_FOR")
LOCK_RECLAIM_S = 2 * 3600


class Box:
    """One staged root and every seam. The script and `_paths.sh` are COPIED (guard-2534);
    world and meta are tmp dirs and the backend is local (guard-955)."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in ("stalled-goal-ratchet-tick.sh", "_paths.sh", "_platform.sh"):
            shutil.copy2(SCRIPTS / name, scripts / name)
        self.tick = scripts / "stalled-goal-ratchet-tick.sh"
        self.world, self.meta = self.root / "world", self.root / "meta"
        self.world.mkdir()
        self.meta.mkdir()
        self.stub = tmp_path / "stub-runner.sh"
        self.stub.write_text(STUB, encoding="utf-8", newline="\n")
        self.out = tmp_path / "stub-calls.txt"
        self.state = tmp_path / "state"
        self.stamp = self.state / ".stalled-goal-ratchet-tick-last-run"
        self.lock = self.state / ".stalled-goal-ratchet-tick-lock"
        self.log = self.state / "stalled-goal-ratchet-tick.log"

    def run(self, *, sync=True, timeout=60, **extra):
        env = os.environ.copy()
        for name in _SCRUB:
            env.pop(name, None)
        env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(self.world),
                    "MIND_META": str(self.meta), "STUB_OUT": str(self.out),
                    "STALLED_GOAL_RATCHET_TICK_RUNNER": str(self.stub),
                    "STALLED_GOAL_RATCHET_TICK_STATE_DIR": str(self.state)})
        if sync:
            env["STALLED_GOAL_RATCHET_TICK_SYNC"] = "1"
        env.update({k: str(v) for k, v in extra.items()})
        return subprocess.run(bash_cmd(self.tick), cwd=str(self.root), env=env,
                              capture_output=True, text=True, timeout=timeout)

    def calls(self):
        if not self.out.exists():
            return []
        return [ln for ln in self.out.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))


def test_the_tick_asks_for_a_reading_every_two_hours_and_logs_one_pass(tmp_path):
    box = Box(tmp_path)
    r = box.run()
    assert r.returncode == 0, r.stderr
    assert box.calls() == ["--if-older-than-hours 2"]
    log = box.log.read_text(encoding="utf-8")
    assert "stalled-goal-ratchet tick rc=0 " in log and "FRESH: stub reading" in log, log
    assert box.stamp.exists() and not box.lock.exists()


def test_a_second_call_inside_thirty_minutes_is_throttled(tmp_path):
    box = Box(tmp_path)
    assert box.run().returncode == 0 and box.run().returncode == 0
    assert len(box.calls()) == 1


def test_the_throttle_boundary_holds_on_both_sides(tmp_path):
    box = Box(tmp_path)
    box.state.mkdir()
    box.stamp.write_text("")
    box.age(box.stamp, 29 * 60)
    assert box.run().returncode == 0 and box.calls() == []
    box.age(box.stamp, 31 * 60)
    assert box.run().returncode == 0 and len(box.calls()) == 1


def test_a_stamp_dated_in_the_future_is_due(tmp_path):
    box = Box(tmp_path)
    box.state.mkdir()
    box.stamp.write_text("")
    box.age(box.stamp, -3600)
    assert box.run().returncode == 0 and len(box.calls()) == 1


def test_a_fresh_lock_blocks_the_run_and_is_left_alone(tmp_path):
    box = Box(tmp_path)
    box.lock.mkdir(parents=True)
    box.age(box.lock, LOCK_RECLAIM_S - 100)
    assert box.run().returncode == 0 and box.calls() == []
    assert box.lock.is_dir() and not box.stamp.exists()


def test_a_stale_lock_is_reclaimed_and_the_run_proceeds(tmp_path):
    box = Box(tmp_path)
    box.lock.mkdir(parents=True)
    box.age(box.lock, LOCK_RECLAIM_S + 100)
    r = box.run()
    assert r.returncode == 0 and len(box.calls()) == 1, r.stderr
    assert not box.lock.exists() and box.stamp.exists()


def test_a_failing_run_is_logged_and_still_stamps(tmp_path):
    """Retried once per interval, not once per iteration; the tick itself stays rc 0."""
    box = Box(tmp_path)
    r = box.run(STUB_RC=2)
    assert r.returncode == 0
    assert "stalled-goal-ratchet tick rc=2 " in box.log.read_text(encoding="utf-8")
    assert box.stamp.exists() and not box.lock.exists()


def test_the_run_is_backgrounded_and_holds_the_lock_while_in_flight(tmp_path):
    box = Box(tmp_path)
    gate = tmp_path / "release"
    # A tick that did not background would block until the gate opens, and the gate opens only
    # after run() returns: the default bound caps only a FAILING run.
    r = box.run(sync=False, STUB_WAIT_FOR=gate)
    assert r.returncode == 0, r.stderr
    assert box.lock.is_dir() and not box.stamp.exists(), "the tick returned before the run ended"
    gate.write_text("go")
    deadline = time.time() + 60
    while time.time() < deadline and (box.lock.exists() or not box.stamp.exists()):
        time.sleep(0.1)
    assert box.stamp.exists() and not box.lock.exists()


def _code_lines(path):
    return [(i, ln) for i, ln in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if ln.strip() and not ln.lstrip().startswith("#")]


def test_the_runner_line_passes_the_two_hour_window_through_the_flag_and_nothing_else():
    starts = [ln for _n, ln in _code_lines(TICK) if '"$RUNNER"' in ln]
    assert len(starts) == 1, starts
    assert re.search(r'bash "\$RUNNER" --if-older-than-hours "\$READING_EVERY_H" 2>&1\)"; rc=\$\?',
                     starts[0]), starts[0]
    text = TICK.read_text(encoding="utf-8")
    assert re.search(r"^READING_EVERY_H=2\b", text, re.M), "the window is 2 h, the floor's basis"
    assert re.search(r"^ASK_EVERY_S=1800\b", text, re.M)
    assert 'RUNNER="${STALLED_GOAL_RATCHET_TICK_RUNNER:-$SCRIPT_DIR/stalled-goal-ratchet.sh}"' in text


def _enclosing_function(lines, index):
    for i in range(index, -1, -1):
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{", lines[i])
        if m:
            return m.group(1)
    return None


def test_iteration_close_calls_the_tick_fail_open_beside_its_siblings():
    text = ITER_CLOSE.read_text(encoding="utf-8")
    lines = text.splitlines()
    ours = [i for i, ln in enumerate(lines)
            if 'stalled-goal-ratchet-tick.sh"' in ln and not ln.lstrip().startswith("#")]
    sib = [i for i, ln in enumerate(lines)
           if 'intake-pressure-tick.sh"' in ln and not ln.lstrip().startswith("#")]
    assert len(ours) == 1 and len(sib) == 1, (ours, sib)
    assert lines[ours[0]].strip() == 'bash "$SCRIPT_DIR/stalled-goal-ratchet-tick.sh" \\'
    assert lines[ours[0] + 1].strip() == '>>"$CORE_ROOT/logs/iteration-close-stderr.log" 2>&1 || true'
    assert _enclosing_function(lines, ours[0]) == _enclosing_function(lines, sib[0]) is not None
    assert "STALLED_GOAL_RATCHET_TICK" not in text, "the test seams must not reach the call site"
