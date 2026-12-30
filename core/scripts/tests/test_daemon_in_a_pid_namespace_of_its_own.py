"""An agent outlives the end of its store daemon where each of them runs in a PID namespace of its own.

Found 2026-12-24 on a synthetic home whose two units ran through the hosting launcher's wrapper (arm-pidns-exec).
Each namespace counts from 1. The daemon's number is 2, and among the agent's processes 2 is the program that all of
its commands run in. When the daemon had merely stopped, or hung, or the agent restarted it, the launcher took that
program for the daemon that doesn't answer and ended it: the agent's session was gone, by its own command. The
character loop asks the launcher before every goal it offers.

Pinned on real processes: a daemon and an agent's program in a namespace each, and the launcher itself.
  * the daemon has ended: the agent's next start command brings a new one, and the agent's program lives;
  * the agent restarts a daemon that is well: the same, and the old one, which nobody here can signal, notices its
    successor by the port and stops, without taking the successor's files along.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SCRIPTS.parents[1]
BOUND_S = 60  # a few seconds on a quiet box

# As the wrapper does it: the namespace's first process only waits for its second one, the program, and ends with it.
NAMESPACE = ["unshare", *([] if getattr(os, "geteuid", int)() == 0 else ["--user", "--map-root-user"]),
             "--pid", "--fork", "--kill-child", "--mount-proc", "bash", "-c", '"$@" & wait $!', "_"]

# It looks around every 0.2 s instead of every 10 s, and does not put back files that were cleaned away: at that pace
# it would do so before its successor has started, and that one would give way.
DAEMON = """#!/usr/bin/env bash
exec "$1" -c 'import sys, mind_api.src.__main__ as m
m._SUPERSEDE_CHECK_SECONDS, m.lifecycle.PointerWatch.tick = 0.2, lambda _self: None
sys.exit(m.main([]))' mind_api.src
"""

AGENT = """
import os, pathlib, subprocess, sys, time
told = pathlib.Path(sys.argv[1])
done = subprocess.run(sys.argv[2:], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
told.with_suffix(".new").write_text(f"{os.getpid()} {done.returncode} {done.stderr[-1500:]}")
told.with_suffix(".new").rename(told)
time.sleep(600)
"""


def _until(true, what, *processes):  # what: a function, so that a failure names what was said by then
    deadline = time.monotonic() + BOUND_S
    while not true():
        assert time.monotonic() < deadline, what()
        assert all(p.poll() is None for p in processes), what() + ", and it has ended"
        time.sleep(0.05)


def _daemon(state):
    """(number, port) of the daemon that the files name, if it answers and gives that number; else None."""
    try:
        number, port = (int((state / f"daemon.{name}").read_text()) for name in ("pid", "port"))
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/admin/health", timeout=5) as answer:
            return (number, port) if json.load(answer)["pid"] == number else None
    except (OSError, ValueError):
        return None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PID namespaces are a matter of Linux")
@pytest.mark.parametrize("restart", [False, True], ids=["the daemon has ended", "the agent restarts it"])
def test_the_agents_program_outlives_its_daemon(tmp_path, restart):
    probe = subprocess.run([*NAMESPACE, "true"], capture_output=True, text=True)
    if probe.returncode:
        pytest.skip(f"no PID namespace to be had here: {probe.stderr.strip()[:200]}")
    state, told, launcher = tmp_path / "state", tmp_path / "told", tmp_path / "launch.sh"
    launcher.write_text(DAEMON)
    # Port 0 by name: a checkout's own .env.local may pin the live daemon's port, and the daemon takes what is not set from
    # there. Nor does the launcher learn of the test: it would take the port and the backend out again for its new daemon.
    env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
    env.update(STORAGE_BACKEND="local", MIND_API_PORT="0", TZ="UTC", RUNTIME_DIR=str(state),
               MIND_WORLD=str(tmp_path / "world"), MIND_META=str(tmp_path / "meta"))
    for name in ("state", "world", "meta"):
        (tmp_path / name).mkdir()
    said, agent = tmp_path / "daemon.err", None
    with said.open("wb") as err:
        daemon = subprocess.Popen([*NAMESPACE, "bash", str(launcher), sys.executable], cwd=PROJECT_ROOT, env=env,
                                  stdout=subprocess.DEVNULL, stderr=err)
    try:
        _until(lambda: _daemon(state), lambda: "the daemon does not answer: " + said.read_text(errors="replace")[-800:], daemon)
        assert _daemon(state)[0] == 2, "precondition: the daemon is the second process of its namespace"
        if not restart:  # as a crash does it: its files stay
            daemon.kill()
            daemon.wait(10)
        agent = subprocess.Popen(
            [*NAMESPACE, sys.executable, "-c", AGENT, str(told), "bash", str(SCRIPTS / "mind-api-start.sh"), *(["--restart"] if restart else [])],
            cwd=PROJECT_ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _until(told.is_file, lambda: "the agent's program was ended by its own command", agent)
        number, code, text = told.read_text().split(" ", 2)
        assert (number, code) == ("2", "0"), text
        new = _daemon(state)
        assert new and new[0] != 2, "the start command brought no daemon that answers"
        if restart:
            assert daemon.wait(BOUND_S) == 0, "the old daemon did not stop by itself"
            assert _daemon(state) == new, "the old daemon took its successor's files along"
        assert agent.poll() is None
    finally:
        for process in filter(None, (daemon, agent)):
            process.kill()  # and with it its namespace
            process.wait(10)
