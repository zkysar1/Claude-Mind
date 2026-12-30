"""PointerWatch: a serving daemon whose pointer files vanished republishes them.

daemon.pid, daemon.port, daemon.parent.pid and daemon.host are the only way a wrapper finds a
running daemon. A live daemon that lost them three times in 42 h on one box was invisible to
every wrapper, and no deleter logged itself, so the daemon now repairs the set and records
what it saw. These tests pin when it repairs, and every case where it must not.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from mind_api.src import lifecycle


@pytest.fixture(autouse=True)
def _ambient_runtime_dir_unset(monkeypatch):
    """lifecycle.runtime_dir honors RUNTIME_DIR, so an ambient one (the deployment-shaped
    runner exports one for its whole pytest process) puts every test's pid, port and host
    files in ONE shared directory, and a foreign-host marker one test leaves there turns
    the next test's write_pid_and_port_atomic into a no-op. A test that needs its own
    RUNTIME_DIR sets it itself, after this fixture has run."""
    monkeypatch.delenv("RUNTIME_DIR", raising=False)


PORT = 54321
LAUNCHER = 4242  # only ever compared with the number in daemon.parent.pid


class Clock:
    """A settable monotonic clock, so the cooldown is read without sleeping."""

    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _watch(project_root, parent_pid=LAUNCHER, **kw):
    """Publish this process's set and return a watch over it with its clock."""
    clock = Clock()
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), PORT, parent_pid=parent_pid)
    return lifecycle.PointerWatch(project_root, os.getpid(), PORT, parent_pid,
                                  clock=clock, **kw), clock


def _paths(pr):
    return [lifecycle.pid_file(pr), lifecycle.port_file(pr),
            lifecycle.parent_pid_file(pr), lifecycle.host_file(pr)]


def _confirm(watch, clock, passes=2):
    """Run the passes a repair needs, 10 s apart, and return the last pass's result."""
    result = None
    for _ in range(passes):
        result = watch.tick()
        clock.advance(10)
    return result


def test_whole_set_is_left_alone(project_root):
    watch, clock = _watch(project_root)
    before = {p: p.stat().st_mtime_ns for p in _paths(project_root)}
    for _ in range(5):
        assert watch.tick() is None
        clock.advance(10)
    assert {p: p.stat().st_mtime_ns for p in _paths(project_root)} == before
    assert watch.repairs == 0


def test_vanished_set_is_republished_on_the_second_pass(project_root):
    watch, clock = _watch(project_root)
    for p in _paths(project_root):
        p.unlink()

    assert watch.tick() is None                       # first pass: not yet confirmed
    assert not lifecycle.pid_file(project_root).exists()
    clock.advance(10)
    record = watch.tick()                             # second pass: repaired

    assert record["outcome"] == "republished"
    assert record["damaged"] == ["pid", "port", "parent-pid", "host"]
    assert lifecycle.read_pid(project_root) == os.getpid()
    assert lifecycle.read_port(project_root) == PORT
    assert lifecycle.read_parent_pid(project_root) == LAUNCHER
    assert lifecycle.read_host(project_root) == lifecycle.local_host_id(project_root)
    assert lifecycle.is_daemon_alive(project_root)
    assert watch.damaged() == []
    assert watch.tick() is None                       # whole again: nothing more to do


def test_a_single_damaged_pass_is_not_a_loss(project_root):
    """A wrapper's recycle removes the files and respawns inside a second, so one pass is not enough."""
    watch, clock = _watch(project_root)
    lifecycle.pid_file(project_root).unlink()
    assert watch.tick() is None
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), PORT, parent_pid=LAUNCHER)
    clock.advance(10)
    assert watch.tick() is None                       # the set came back: the count starts over
    lifecycle.pid_file(project_root).unlink()
    clock.advance(10)
    assert watch.tick() is None                       # one miss again, still unconfirmed
    assert watch.repairs == 0


@pytest.mark.parametrize("damage, expected", [
    ("pid-removed", ["pid"]),
    ("pid-garbled", ["pid"]),
    ("port-removed", ["port"]),
    ("port-other", ["port"]),
    ("parent-removed", ["parent-pid"]),
    ("parent-other", ["parent-pid"]),
    ("host-removed", ["host"]),
])
def test_partial_damage_is_named_and_repaired(project_root, damage, expected):
    watch, clock = _watch(project_root)
    pid_p, port_p, parent_p, host_p = _paths(project_root)
    {
        "pid-removed": lambda: pid_p.unlink(),
        "pid-garbled": lambda: pid_p.write_text("not-a-pid\n", encoding="utf-8"),
        "port-removed": lambda: port_p.unlink(),
        "port-other": lambda: port_p.write_text("1\n", encoding="utf-8"),
        "parent-removed": lambda: parent_p.unlink(),
        "parent-other": lambda: parent_p.write_text("7\n", encoding="utf-8"),
        "host-removed": lambda: host_p.unlink(),
    }[damage]()

    record = _confirm(watch, clock)

    assert record["outcome"] == "republished"
    assert record["damaged"] == expected
    assert watch.damaged() == []


@pytest.mark.parametrize("successor", ["live", "unknown"])
def test_a_successors_pair_is_never_rewritten(project_root, successor):
    """daemon.pid naming a different process, whatever its liveness, is not this daemon's to rewrite."""
    watch, clock = _watch(project_root)
    child = None
    try:
        if successor == "live":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            pid = child.pid
        else:
            pid = 4_000_001
        lifecycle.write_pid_and_port_atomic(project_root, pid, 6000, parent_pid=None)
        snapshot = {p: p.read_bytes() for p in _paths(project_root) if p.exists()}
        for _ in range(6):
            assert watch.tick() is None
            clock.advance(10)
        assert {p: p.read_bytes() for p in _paths(project_root) if p.exists()} == snapshot
        assert watch.repairs == 0
    finally:
        if child is not None:
            child.kill()
            child.wait()


@pytest.mark.parametrize("age", [0, lifecycle.HOST_HOLD_SECONDS + 600], ids=["held", "lapsed"])
def test_another_hosts_record_is_never_rewritten(project_root, age):
    watch, clock = _watch(project_root)
    host_p = lifecycle.host_file(project_root)
    host_p.write_text("some-other-host\n", encoding="utf-8")
    stamp = time.time() - age
    os.utime(host_p, (stamp, stamp))
    lifecycle.pid_file(project_root).unlink()
    for _ in range(6):
        assert watch.tick() is None
        clock.advance(10)
    assert not lifecycle.pid_file(project_root).exists()
    assert lifecycle.read_host(project_root) == "some-other-host"


def _be_a_wsl_guest_on_a_windows_drive(monkeypatch):
    monkeypatch.setattr(os, "uname", lambda: types.SimpleNamespace(release="6.6.87.2-microsoft-standard-WSL2"),
                        raising=False)
    monkeypatch.setattr(lifecycle, "_on_windows_drive", lambda path: True)


def test_a_wsl_guests_watch_leaves_a_native_daemons_record_alone(project_root, monkeypatch):
    """A guest daemon started over a native daemon's state dir must not repair what is not its own: the
    native marker names the bare nodename and the guest's name is qualified, so it is another host's record."""
    watch, clock = _watch(project_root)
    native_name = lifecycle.read_host(project_root)
    _be_a_wsl_guest_on_a_windows_drive(monkeypatch)
    lifecycle.pid_file(project_root).unlink()
    for _ in range(6):
        assert watch.tick() is None
        clock.advance(10)
    assert not lifecycle.pid_file(project_root).exists()
    assert lifecycle.read_host(project_root) == native_name


def test_a_wsl_guests_watch_repairs_its_own_set(project_root, monkeypatch):
    """No self-lockout: the name the guest publishes is the name its watch expects."""
    _be_a_wsl_guest_on_a_windows_drive(monkeypatch)
    watch, clock = _watch(project_root)
    assert lifecycle.read_host(project_root).endswith("+wsl")
    for p in _paths(project_root):
        p.unlink()
    record = _confirm(watch, clock)
    assert record["outcome"] == "republished"
    assert lifecycle.read_host(project_root).endswith("+wsl")
    assert lifecycle.is_daemon_alive(project_root)


def test_repairs_are_a_cooldown_apart(project_root):
    watch, clock = _watch(project_root, cooldown_seconds=60)
    lifecycle.pid_file(project_root).unlink()
    first = _confirm(watch, clock)
    assert first["outcome"] == "republished"
    repaired_at = clock.now - 10                      # _confirm advanced once after the repair
    lifecycle.pid_file(project_root).unlink()         # the deleter strikes again

    repairs = []
    for _ in range(9):
        clock.advance(10)
        record = watch.tick()
        if record is not None:
            repairs.append((clock.now - repaired_at, record["outcome"]))

    assert repairs == [(60.0, "republished")]         # the first confirmed pass 60 s after the last repair
    assert lifecycle.read_pid(project_root) == os.getpid()


def test_a_failed_write_is_reported_and_retried_after_the_cooldown(project_root, monkeypatch):
    watch, clock = _watch(project_root, cooldown_seconds=60)
    lifecycle.pid_file(project_root).unlink()
    real = lifecycle.write_pid_and_port_atomic
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "write_pid_and_port_atomic", flaky)
    failed = _confirm(watch, clock)
    assert failed["outcome"] == "write-failed" and "disk full" in failed["error"]
    assert watch.repairs == 0 and not lifecycle.pid_file(project_root).exists()

    for _ in range(5):                                # inside the cooldown: no second attempt
        assert watch.tick() is None
        clock.advance(10)
    assert len(calls) == 1
    retried = watch.tick()
    assert retried["outcome"] == "republished" and len(calls) == 2
    assert lifecycle.read_pid(project_root) == os.getpid()


def test_the_record_carries_the_evidence(project_root):
    watch, clock = _watch(project_root)
    spawn_log = lifecycle.runtime_dir(project_root) / "spawn.log"
    lines = [f"2026-12-02T19:{n:02d}:00 wrapper line {n}\n".encode() for n in range(8)]
    spawn_log.write_bytes(b"\x00\x00old line\n" + b"".join(lines) + b"x" * 300 + b"\n")
    lifecycle.pid_file(project_root).unlink()

    record = _confirm(watch, clock)

    assert record["file_age_s"]["pid"] is None
    assert isinstance(record["file_age_s"]["host"], float)   # the heartbeat's age dates the loss
    assert isinstance(record["launcher_alive"], bool)
    tail = record["spawn_log_tail"]
    assert len(tail) == 5 and tail[-1] == "x" * 160 and "wrapper line 7" in tail[-2]
    assert "\x00" not in "".join(tail)
    assert record["uptime_s"] == 10.0


def test_a_failing_evidence_probe_does_not_block_the_repair(project_root, monkeypatch):
    watch, clock = _watch(project_root)

    def broken(pid):
        raise RuntimeError("probe broke")

    monkeypatch.setattr(lifecycle, "is_pid_alive", broken)
    lifecycle.pid_file(project_root).unlink()

    record = _confirm(watch, clock)

    assert record["outcome"] == "republished"
    assert "probe broke" in record["evidence_error"]
    assert lifecycle.read_pid(project_root) == os.getpid()


def test_without_a_launcher_pid_no_parent_file_is_expected(project_root):
    watch, clock = _watch(project_root, parent_pid=None)
    assert not lifecycle.parent_pid_file(project_root).exists()
    assert watch.damaged() == []
    lifecycle.pid_file(project_root).unlink()

    record = _confirm(watch, clock)

    assert record["damaged"] == ["pid"]
    assert "launcher_alive" not in record
    assert not lifecycle.parent_pid_file(project_root).exists()


def _events(rt: Path) -> list:
    log = rt / "daemon.log"
    if not log.exists():
        return []
    events = []
    for line in log.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(ValueError):
            events.append(json.loads(line))
    return events


@pytest.mark.daemon_integration
def test_a_live_daemon_republishes_pointer_files_deleted_under_it(tmp_path, monkeypatch):
    """End to end through python -m mind_api.src in a private RUNTIME_DIR.

    The files are removed from under the serving daemon. Within two idle passes (10 s apart)
    it publishes the same pid and port again and logs what it saw.

    A start refuses to run beside a second service of the same tree, and a test that ran
    earlier may have left one. That rule has tests of its own, so the daemon here is given a
    `ps` that names nobody, and a stand-in for such a leftover runs while it starts (g-374-18401).
    """
    repo = Path(lifecycle.__file__).resolve().parents[2]
    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    env = dict(os.environ)
    env["RUNTIME_DIR"] = str(rt)
    env["STORAGE_BACKEND"] = "local"          # guard-955
    # The MIND_* names win over the repo's .env.local; without them this daemon would serve, and
    # compete for, the live mirror (guard-7940).
    for name, aliases in (("world", ("MIND_WORLD", "WORLD_PATH")), ("meta", ("MIND_META", "META_PATH"))):
        d = tmp_path / name
        d.mkdir()
        for var in aliases:
            env[var] = str(d)
    empty_ps = tmp_path / "bin" / "ps"
    empty_ps.parent.mkdir()
    empty_ps.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    empty_ps.chmod(0o755)
    env["PATH"] = f"{empty_ps.parent}{os.pathsep}{env.get('PATH', '')}"
    leftover = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "-m", "mind_api.src"],
                                cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    err_path = tmp_path / "daemon.stderr"
    with open(err_path, "w", encoding="utf-8") as err:
        proc = subprocess.Popen([sys.executable, "-m", "mind_api.src", "--port", "0"],
                                cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=err)
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and proc.poll() is None:
            # Until its lock is gone the start itself looks for these files, and it ends when they are missing.
            if any(e.get("event") == "started" for e in _events(rt)) and not (rt / "daemon.spawn.lock").exists():
                break
            time.sleep(0.2)
        if os.path.exists("/proc/self/cwd"):      # control: the stand-in is what the rule looks for
            assert leftover.pid in lifecycle.find_unreferenced_daemon_pids(repo)
        leftover.kill()
        started = [e for e in _events(rt) if e.get("event") == "started"]
        assert started, (f"the daemon never published; stderr tail: "
                         f"{err_path.read_text(encoding='utf-8')[-2000:]}")
        pid, port = started[0]["pid"], started[0]["port"]
        # Control: the set is whole before anything is removed.
        assert lifecycle.read_pid(repo) == pid and lifecycle.read_port(repo) == port

        for path in _paths(repo):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            if lifecycle.is_daemon_alive(repo):
                break
            time.sleep(0.5)

        assert proc.poll() is None, "the daemon exited instead of repairing"
        assert lifecycle.read_pid(repo) == pid and lifecycle.read_port(repo) == port
        assert lifecycle.read_host(repo) == lifecycle.local_host_id(repo)
        repaired = [e for e in _events(rt) if e.get("event") == "pointers-republished"]
        assert repaired, _events(rt)
        assert {"pid", "port", "host"} <= set(repaired[0]["damaged"]), repaired[0]
        assert repaired[0]["pid"] == pid and repaired[0]["port"] == port
    finally:
        leftover.kill()
        leftover.wait()
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=15)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
