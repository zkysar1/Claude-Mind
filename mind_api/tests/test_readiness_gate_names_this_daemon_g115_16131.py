"""The post-start readiness gate names THIS daemon, not whoever's pair is on the root ().

Found (relayed from g-115-13622's spark, captured 2026-11-24): main()'s readiness gate
broke on `lifecycle.is_daemon_alive(project_root)`, which reads whichever pid sits on the
root — so a start whose OWN publish failed (write_pid_and_port_atomic raised, e.g. a
PermissionError on daemon.port) still PASSED the gate when ANOTHER daemon's pair was
published on the root. main() then ran _start_owncloud_sync_thread: a second sweeper on
one mirror, the exact class guard-7940 forbids. g-115-13622 bounded the exit (the server
thread died, so the supervisor loop noticed within one tick) but did NOT stop the sweep
starting.

The gate now requires the runtime files to name THIS process: daemon.pid == os.getpid()
(lifecycle.owns_published_pair, which also refuses a foreign-host-held pair — a pid number
matching on another host is a collision, not ours) AND our server thread still serving.

Pinned, each by its own test:
  * owns_published_pair: True only when daemon.pid names this process and the host marker
    is not held by another live host; a foreign pid, a foreign-host hold, or a lapsed
    foreign marker each read False (the unit-level contract).
  * a child process whose own publish is refused while a LIVE foreign pair sits on the
    root exits 2, prints the "another daemon's" message, and NEVER starts its sweep
    thread (the sweep starter is a stand-in that records if it ever runs).
  * the POSITIVE twin: a normal start publishes its own pair and the gate passes — the
    sweep starter DOES run, so the fix cannot regress the healthy path.

The child runs main() against a throwaway project root with its runtime files in a
throwaway directory; nothing here touches the live daemon.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from mind_api.src import lifecycle

REPO = Path(__file__).resolve().parents[2]

# A healthy child takes a few seconds (imports + route table); generous on a loaded box.
EXIT_BOUND_S = 30


@pytest.fixture(autouse=True)
def _own_runtime_dir(tmp_path, monkeypatch):
    """Per-test runtime dir so no test shares a daemon.pid/port pair with another
    (the g-115-16119 lesson from the sibling readiness tests)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "runtime-own"))


# The driver main() runs in the child. A mode of "foreign-published" simulates the
# incident: the daemon's OWN publish is refused, and a LIVE foreign daemon's pair is
# already on the root, so is_daemon_alive() is True for a pair that is not ours.
FOREIGN_DRIVER = """
import os, pathlib, sys, threading
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m
from mind_api.src import lifecycle

root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._SUPERSEDE_CHECK_SECONDS = 0.2

# The incident's race shape: at SPAWN time no pair is on the root (the alive check
# passes, main() proceeds). The foreign daemon's pair lands DURING this start's own
# publish window — a concurrent publish — and THEN this daemon's OWN publish is refused.
# The stub writes the foreign pair (a genuinely alive pid: the parent test process,
# which is not this child's pid) and then raises. is_daemon_alive stays REAL: with a
# live foreign pid on the root it answers True, exactly as it did in the incident.
# What it cannot tell is WHOSE pair it is — owns_published_pair must read False, and
# that is the contract under test.
foreign_pid = os.getppid()
publish_tried = threading.Event()


def _publish_refused(*a, **k):
    # The concurrent foreign daemon publishes into our window, then OUR publish fails.
    (lifecycle.runtime_dir(root)).mkdir(parents=True, exist_ok=True)
    (lifecycle.pid_file(root)).write_text(str(foreign_pid) + "\\n")
    (lifecycle.port_file(root)).write_text("4321\\n")
    (lifecycle.host_file(root)).write_text(lifecycle.local_host_id(root) + "\\n")
    publish_tried.set()
    raise PermissionError("simulated: daemon.port is held open by another process")


lifecycle.write_pid_and_port_atomic = _publish_refused

sweeps = []
def _sweep_starter(project_root, shutdown):
    def run():
        (pathlib.Path(sys.argv[2]) / "sweep-started").write_text("1")
        shutdown.wait()
    t = threading.Thread(target=run, name="stand-in-sweep", daemon=True)
    t.start()
    sweeps.append(t)
    return t
m._start_owncloud_sync_thread = _sweep_starter

rc = m.main([])
(pathlib.Path(sys.argv[2]) / "main-returned").write_text(str(rc))
if sweeps:
    sweeps[0].join(5)
    (pathlib.Path(sys.argv[2]) / ("sweep-alive" if sweeps[0].is_alive() else "sweep-ended")).write_text("1")
sys.exit(rc)
"""


def _run_driver(project_root, tmp_path, monkeypatch, driver_text, argv_extra=()):
    marks = tmp_path / "marks"
    marks.mkdir(exist_ok=True)
    driver = tmp_path / "driver.py"
    driver.write_text(driver_text.replace("__REPO__", repr(str(REPO))), encoding="utf-8")
    err = tmp_path / "child.err"
    env = {k: v for k, v in os.environ.items()
           if k not in ("RUNTIME_DIR", "MIND_API_PORT", "MIND_API_BIND")}
    env["STORAGE_BACKEND"] = "local"
    env["RUNTIME_DIR"] = str(tmp_path / "runtime")
    with err.open("wb") as ef:
        proc = subprocess.Popen(
            [sys.executable, str(driver), str(project_root), str(marks), *argv_extra],
            cwd=str(project_root), env=env, stdout=subprocess.DEVNULL, stderr=ef)
        try:
            rc = proc.wait(timeout=EXIT_BOUND_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)
            seen = sorted(p.name for p in marks.iterdir())
            tail = err.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise AssertionError(
                f"the daemon process outlived its bound: still running after {EXIT_BOUND_S}s, "
                f"marks {seen}\n{tail}")
    return rc, err.read_text(encoding="utf-8", errors="replace"), marks


def test_owns_published_pair_is_false_for_a_foreign_pid(project_root):
    """Unit contract: a pair naming a DIFFERENT pid is not ours, even on this host."""
    d = lifecycle.runtime_dir(project_root)
    d.mkdir(parents=True, exist_ok=True)
    lifecycle.pid_file(project_root).write_text("999999\n")
    lifecycle.port_file(project_root).write_text("4321\n")
    lifecycle.host_file(project_root).write_text(lifecycle.local_host_id(project_root) + "\n")
    assert lifecycle.owns_published_pair(project_root) is False


def test_owns_published_pair_is_true_for_our_own_pid(project_root):
    """Unit contract: the pid file naming THIS process (and no foreign hold) is ours."""
    d = lifecycle.runtime_dir(project_root)
    d.mkdir(parents=True, exist_ok=True)
    lifecycle.pid_file(project_root).write_text(str(os.getpid()) + "\n")
    lifecycle.port_file(project_root).write_text("4321\n")
    lifecycle.host_file(project_root).write_text(lifecycle.local_host_id(project_root) + "\n")
    assert lifecycle.owns_published_pair(project_root) is True


def test_owns_published_pair_is_false_under_a_foreign_host_hold(project_root, monkeypatch):
    """A pid number matching on ANOTHER host is a collision, not ours ()."""
    d = lifecycle.runtime_dir(project_root)
    d.mkdir(parents=True, exist_ok=True)
    lifecycle.pid_file(project_root).write_text(str(os.getpid()) + "\n")
    lifecycle.port_file(project_root).write_text("4321\n")
    # Another host, freshly heartbeating -> foreign_host_hold returns that host.
    lifecycle.host_file(project_root).write_text("some-other-host\n")
    monkeypatch.setattr(lifecycle, "foreign_host_hold", lambda *a, **k: "some-other-host")
    assert lifecycle.owns_published_pair(project_root) is False


def test_a_refused_publish_with_a_live_foreign_pair_does_not_start_the_sweep(project_root, tmp_path):
    """The incident, end to end: own publish refused, a LIVE foreign pair on the root.

    Before the fix the gate broke on is_daemon_alive (True for the foreign pair), main()
    reached _start_owncloud_sync_thread, and a second sweeper started. After the fix the
    gate reads owns_published_pair (False — the pid is not ours), so the sweep starter
    never runs and the child exits 2 with the named message."""
    rc, text, marks = _run_driver(project_root, tmp_path, None, FOREIGN_DRIVER)
    assert rc == 2, f"expected refusal exit 2, got {rc}. stderr tail: {text[-1500:]}"
    assert "another daemon's" in text, (
        "the gate did not name the foreign pair on stderr. tail: " + text[-1500:])
    assert not (marks / "sweep-started").exists(), (
        "the sweep thread started for a daemon that never published its own pair")


@pytest.mark.parametrize("files", ["none", "of-a-machine-that-is-gone", pytest.param(
    "of-this-machine-before-its-reboot", marks=pytest.mark.skipif(os.name == "nt", reason="reads a command line"))])
def test_a_healthy_start_still_starts_its_sweep(project_root, tmp_path, files):
    """The positive twin: a normal start publishes its own pair, the gate passes, the
    sweep starter runs. The fix must not regress the healthy path.

    Also over the pair of a machine that is gone, on a shared drive that takes its time, when the number in it
    is some living program's here (the parent test process): the start is allowed (g-115-12404), so the gate
    must wait for this start's own pair. It took the old one for a live daemon's, and the start was refused.
    A machine that has its old name again refused already before that, on every start."""
    driver = """
import os, pathlib, signal, sys, threading, time
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m
from mind_api.src import lifecycle

root = pathlib.Path(sys.argv[1])
if sys.argv[3] != "none":
    lifecycle.runtime_dir(root).mkdir(parents=True, exist_ok=True)
    lifecycle.pid_file(root).write_text(str(os.getppid()) + "\\n")
    lifecycle.port_file(root).write_text("4321\\n")
    here = sys.argv[3] == "of-this-machine-before-its-reboot"
    lifecycle.host_file(root).write_text((lifecycle.local_host_id(root) if here else "a-machine-that-is-gone") + "\\n")
    os.utime(lifecycle.host_file(root), (1, 1))
    _publish = lifecycle.write_pid_and_port_atomic
    def _publish_slowly(*a, **k):
        time.sleep(0.5)
        return _publish(*a, **k)
    lifecycle.write_pid_and_port_atomic = _publish_slowly
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._SUPERSEDE_CHECK_SECONDS = 0.2
sweeps = []
def _sweep_starter(project_root, shutdown):
    def run():
        (pathlib.Path(sys.argv[2]) / "sweep-started").write_text("1")
        shutdown.wait()
    t = threading.Thread(target=run, name="stand-in-sweep", daemon=True)
    t.start()
    sweeps.append(t)
    return t
m._start_owncloud_sync_thread = _sweep_starter

# Ask the daemon to stop itself once its sweep has started: main() returns 0 through the normal path.
def _stop_soon():
    while not (pathlib.Path(sys.argv[2]) / "sweep-started").exists():
        time.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)
threading.Thread(target=_stop_soon, daemon=True).start()

rc = m.main([])
(pathlib.Path(sys.argv[2]) / "main-returned").write_text(str(rc))
sys.exit(rc)
"""
    rc, text, marks = _run_driver(project_root, tmp_path, None, driver, argv_extra=(files,))
    assert rc == 0, f"healthy start should exit 0, got {rc}. stderr tail: {text[-1500:]}"
    assert (marks / "sweep-started").exists(), (
        "the sweep thread did NOT start on a healthy publish — the fix regressed the "
        "positive path. stderr tail: " + text[-1500:])


# A driver for the two ownership-failure modes that are NOT the foreign-pair case:
#   * "refused": our own publish is refused with NO foreign pair on the root —
#     the honest "we could not become ready" case, exit 1, never blamed on a phantom.
#   * "stale": a foreign pair naming a DEAD pid sits on the root — not live, so it
#     is not another daemon's live owner; the gate must NOT exit 2 (that would wedge
#     the root after every crash).
FAILURE_DRIVER = """
import os, pathlib, sys, threading
sys.path.insert(0, __REPO__)
from mind_api.src import __main__ as m
from mind_api.src import lifecycle

mode = sys.argv[3]
root = pathlib.Path(sys.argv[1])
m._project_root = lambda: root
for _name in ("_load_env_local", "_apply_environment_registry", "_ensure_owncloud_roots"):
    setattr(m, _name, lambda *a, **k: None)
m._live_sweep_owner_refusal = lambda *a, **k: None
m._SUPERSEDE_CHECK_SECONDS = 0.2

_real_publish = lifecycle.write_pid_and_port_atomic


def _publish_refused(*a, **k):
    if mode == "stale":
        # A dead foreign pid (a pid that does not exist) + a foreign host marker.
        (lifecycle.runtime_dir(root)).mkdir(parents=True, exist_ok=True)
        (lifecycle.pid_file(root)).write_text("999999\\n")
        (lifecycle.port_file(root)).write_text("4321\\n")
        (lifecycle.host_file(root)).write_text("some-dead-host\\n")
        raise PermissionError("simulated: daemon.port is held open by another process")
    # "refused": our own publish is refused, nothing foreign on the root at all.
    raise PermissionError("simulated: daemon.port is held open by another process")


lifecycle.write_pid_and_port_atomic = _publish_refused
sweeps = []
def _sweep_starter(project_root, shutdown):
    def run():
        (pathlib.Path(sys.argv[2]) / "sweep-started").write_text("1")
        shutdown.wait()
    t = threading.Thread(target=run, name="stand-in-sweep", daemon=True)
    t.start()
    sweeps.append(t)
    return t
m._start_owncloud_sync_thread = _sweep_starter

rc = m.main([])
(pathlib.Path(sys.argv[2]) / "main-returned").write_text(str(rc))
sys.exit(rc)
"""


def test_a_refused_publish_with_no_foreign_pair_exits_1_not_2(project_root, tmp_path):
    """Our own publish is refused and NO foreign pair is on the root: the honest
    "we could not become ready" case. The gate must NOT blame a phantom daemon
    (exit 2); it is exit 1, and the sweep never starts."""
    rc, text, marks = _run_driver(project_root, tmp_path, None, FAILURE_DRIVER,
                                  argv_extra=("refused",))
    assert rc == 1, f"expected exit 1, got {rc}. stderr tail: {text[-1500:]}"
    assert "another daemon's" not in text, (
        "the gate blamed a foreign daemon for our own failed publish. tail: "
        + text[-1500:])
    assert not (marks / "sweep-started").exists(), (
        "the sweep thread started for a daemon that never published its own pair")


def test_a_stale_foreign_pair_is_not_a_live_owner(project_root, tmp_path):
    """A foreign pair naming a DEAD pid is not another daemon's LIVE owner. The
    gate must not exit 2 (that would wedge the root after every crash); it is
    exit 1, and the sweep never starts."""
    rc, text, marks = _run_driver(project_root, tmp_path, None, FAILURE_DRIVER,
                                  argv_extra=("stale",))
    assert rc != 2, f"a dead foreign pid must not produce exit 2, got {rc}. stderr tail: {text[-1500:]}"
    assert not (marks / "sweep-started").exists(), (
        "the sweep thread started for a daemon that never published its own pair")


def test_a_refusing_daemon_does_not_touch_the_foreign_pair(project_root, tmp_path):
    """The real invariant the goal protects: a daemon that refuses a foreign pair
    must not clear, rewrite or otherwise touch the foreign pid file — that pair is
    not ours. Assert the foreign pid file is byte-for-byte unchanged after the run."""
    rc, text, marks = _run_driver(project_root, tmp_path, None, FOREIGN_DRIVER)
    assert rc == 2, f"expected refusal exit 2, got {rc}. stderr tail: {text[-1500:]}"
    # FOREIGN_DRIVER wrote os.getppid() into the pid file before refusing; the
    # refusing daemon must leave it exactly as it found it. The CHILD's runtime dir
    # is tmp_path/"runtime" (set by _run_driver), not the parent's autouse one.
    pid_file = tmp_path / "runtime" / "daemon.pid"
    assert pid_file.exists(), "the foreign pid file vanished"
    # The child wrote os.getppid(), which IS this pytest process's pid.
    assert pid_file.read_text().strip() == str(os.getpid()), (
        "the refusing daemon touched the foreign pid file")