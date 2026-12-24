"""test_daemon_orphan_prevention_linux.py — Linux counterparts of test_daemon_orphan_prevention.py ().

The Windows file pins four invariants of the daemon kill+spawn pipeline and skips itself off
win32. No live seat of this fleet runs native Windows, so those invariants were tested
nowhere. These four tests pin the same invariants on Linux:

  1. daemon.pid, daemon.port and daemon.parent.pid are written at startup
  2. N consecutive `mind-api-start.sh --restart` cycles leave exactly ONE mind_api.src
     process alive, and it is the one daemon.pid names
  3. `daemon-orphan-sweep.sh` reports a healthy state (rc 0, no orphans) after a restart
  4. `daemon-orphan-sweep.sh --strict` detects an injected orphan (rc 1) and `--clean`
     reaps it (rc 0) while the legit daemon stays alive

SAFETY. The start script's recycle and the sweep's pgrep act on mind_api.src processes
system-wide, so these tests run ONLY inside a private pid namespace over a standalone clone,
launched by run-daemon-orphan-linux-sandbox.sh. The launcher gives its pid 1 a seal
(DAEMON_ORPHAN_PIDNS_SEAL) and this module reads /proc/1/environ to prove the seal: on a
host or in a container pid 1 is an init that never carries it, and every test SKIPS. A
second guard skips when any mind_api.src process is already visible. No test counts or
signals a process outside the namespace it runs in. Marker: daemon_integration, deselected
by the full-suite runner (it needs the launcher).
"""
# allow-bare-bash-file: Linux-only (skipif not linux); a bare bash is the real bash here, no win32 WSL stub (guard-580)
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
START_SH = CORE_SCRIPTS / "mind-api-start.sh"
SWEEP_SH = CORE_SCRIPTS / "daemon-orphan-sweep.sh"
SEAL_VAR = "DAEMON_ORPHAN_PIDNS_SEAL"

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"),
                       reason="Linux counterparts; the Windows file covers win32."),
    pytest.mark.daemon_integration,
]


def _pid1_seal() -> str:
    """The seal value carried by this namespace's pid 1, or '' when it carries none."""
    try:
        raw = Path("/proc/1/environ").read_bytes()
    except OSError:
        return ""
    for item in raw.split(b"\0"):
        if item.startswith(SEAL_VAR.encode() + b"="):
            return item.split(b"=", 1)[1].decode("utf-8", "replace")
    return ""


def _mind_api_pids() -> list[int]:
    """pids whose argv is a python running -m mind_api.src (the sweep's own predicate).
    A zombie has an empty cmdline and is not counted."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            argv = Path(f"/proc/{entry}/cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        argv = [a.decode("utf-8", "replace") for a in argv if a]
        if not argv or "python" not in os.path.basename(argv[0]):
            continue
        if any(a == "-m" and b == "mind_api.src" for a, b in zip(argv, argv[1:])):
            found.append(int(entry))
    return sorted(found)


def _wait_for_count(n: int, timeout: float = 8.0) -> list[int]:
    deadline = time.monotonic() + timeout
    pids = _mind_api_pids()
    while len(pids) != n and time.monotonic() < deadline:
        time.sleep(0.1)
        pids = _mind_api_pids()
    return pids


@pytest.fixture
def sandbox(tmp_path):
    """A private runtime for one test, or a skip when the pid-namespace seal is not proven."""
    want = os.environ.get(SEAL_VAR, "")
    if not want or _pid1_seal() != want:
        pytest.skip("not inside the private pid namespace of "
                    "run-daemon-orphan-linux-sandbox.sh (pid 1 carries no matching seal)")
    visible = _mind_api_pids()
    if visible:
        pytest.skip(f"mind_api.src processes already visible in this namespace: {visible}")
    rt = tmp_path / "rt"
    rt.mkdir()
    parent = tmp_path / "deploy-parent"
    parent.mkdir()
    env = dict(os.environ)
    for name in ("MIND_AGENT", "MIND_SID", "MIND_API_PORT"):
        env.pop(name, None)
    for name in ("WORLD_PATH", "META_PATH"):
        d = tmp_path / name.lower()
        d.mkdir()
        env[name] = str(d)
    env.update({
        "RUNTIME_DIR": str(rt),
        "STORAGE_BACKEND": "local",
        "RT_NO_AUTOSPAWN": "1",
        "MIND_RESTART_FORCE_RATE": "1",
        # The sweep looks for sibling deployments' pidfiles under this parent; an empty one
        # makes its keep-set exactly this runtime's pair.
        "ORPHAN_SWEEP_DEPLOY_PARENT": str(parent),
    })
    try:
        yield {"rt": rt, "env": env}
    finally:
        for name in ("daemon.pid", "daemon.parent.pid"):
            try:
                os.kill(int((rt / name).read_text().strip()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        shutil.rmtree(rt, ignore_errors=True)


def _state(rt: Path) -> dict:
    out = {}
    for name in ("daemon.pid", "daemon.port", "daemon.parent.pid"):
        p = rt / name
        out[name] = p.read_text(encoding="utf-8").strip() if p.exists() else None
    return out


def _start(sb, *args):
    # The one start that is asked for. The launcher obeys RT_NO_AUTOSPAWN too (), so it goes without.
    env = {k: v for k, v in sb["env"].items() if k != "RT_NO_AUTOSPAWN"}
    return subprocess.run(["bash", str(START_SH), *args], capture_output=True, text=True,
                          timeout=60, cwd=str(PROJECT_ROOT), env=env)


def _sweep(sb, *args):
    return subprocess.run(["bash", str(SWEEP_SH), *args], capture_output=True, text=True,
                          timeout=30, cwd=str(PROJECT_ROOT), env=sb["env"])


def _spawn_log(sb) -> str:
    p = sb["rt"] / "spawn.log"
    return p.read_text(encoding="utf-8", errors="replace")[-3000:] if p.exists() else "<no spawn.log>"


def test_pid_port_and_parent_pid_files_are_written_at_startup(sandbox):
    """The daemon publishes daemon.pid, daemon.port and daemon.parent.pid, and the pid it
    names is a live mind_api.src process."""
    rc = _start(sandbox, "--restart")
    assert rc.returncode == 0, f"--restart rc={rc.returncode} err={rc.stderr!r}\n{_spawn_log(sandbox)}"
    state = _state(sandbox["rt"])
    assert state["daemon.pid"], f"daemon.pid not written: {state}"
    assert state["daemon.port"], f"daemon.port not written: {state}"
    assert state["daemon.parent.pid"], (
        "daemon.parent.pid not written: the kill path reads it to reap the launcher side "
        f"(g-115-764 v3): {state}")
    assert state["daemon.pid"] != state["daemon.parent.pid"]
    assert int(state["daemon.pid"]) in _mind_api_pids(), (
        f"daemon.pid {state['daemon.pid']} names no mind_api.src process: {_mind_api_pids()}")


def test_n_restarts_leave_exactly_one_daemon(sandbox):
    """Ten back-to-back --restart cycles leave exactly one mind_api.src process, and it is
    the one daemon.pid names. Counted from /proc, so a daemon the kill path missed shows."""
    rc = _start(sandbox, "--restart")
    assert rc.returncode == 0, f"baseline --restart rc={rc.returncode}\n{_spawn_log(sandbox)}"
    for i in range(10):
        prev = _state(sandbox["rt"])["daemon.pid"]
        rc = _start(sandbox, "--restart")
        assert rc.returncode == 0, f"cycle {i} rc={rc.returncode} err={rc.stderr!r}\n{_spawn_log(sandbox)}"
        cur = _state(sandbox["rt"])["daemon.pid"]
        assert cur and cur != prev, f"cycle {i}: daemon.pid did not advance ({prev} -> {cur})"
    pids = _wait_for_count(1)
    final = _state(sandbox["rt"])["daemon.pid"]
    assert pids == [int(final)], (
        f"after 10 restarts expected exactly [{final}] alive, found {pids}\n{_spawn_log(sandbox)}")


def test_sweep_reports_clean_when_no_orphans(sandbox):
    """daemon-orphan-sweep.sh exits 0 on a healthy runtime, KEEPs the published daemon and
    reports no orphans."""
    rc = _start(sandbox, "--restart")
    assert rc.returncode == 0, f"--restart rc={rc.returncode}\n{_spawn_log(sandbox)}"
    pid = _state(sandbox["rt"])["daemon.pid"]
    out = _sweep(sandbox, "--strict")
    assert out.returncode == 0, f"sweep rc={out.returncode}\n{out.stdout}\n{out.stderr}"
    assert f"KEEP  PID={pid}" in out.stdout, f"published daemon {pid} not KEPT:\n{out.stdout}"
    assert "Orphans found: 0" in out.stdout, f"expected no orphans:\n{out.stdout}"


def test_sweep_strict_detects_and_clean_reaps_injected_orphan(sandbox):
    """--strict exits 1 on an injected orphan, --clean reaps it and exits 0, and the
    published daemon survives both. The injected process carries the literal
    '-m mind_api.src' the sweep's pgrep matches, in a program that sleeps."""
    rc = _start(sandbox, "--restart")
    assert rc.returncode == 0, f"--restart rc={rc.returncode}\n{_spawn_log(sandbox)}"
    legit = int(_state(sandbox["rt"])["daemon.pid"])
    inject = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)", "-m", "mind_api.src"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pids = _wait_for_count(2, timeout=5.0)
        assert sorted(pids) == sorted([legit, inject.pid]), (
            f"injection not visible as a second mind_api.src process: {pids} "
            f"(legit {legit}, injected {inject.pid})")
        strict = _sweep(sandbox, "--strict")
        assert strict.returncode == 1, f"--strict rc={strict.returncode}\n{strict.stdout}"
        assert f"ORPH  PID={inject.pid}" in strict.stdout, strict.stdout
        assert f"KEEP  PID={legit}" in strict.stdout, strict.stdout
        clean = _sweep(sandbox, "--clean")
        assert clean.returncode == 0, f"--clean rc={clean.returncode}\n{clean.stdout}\n{clean.stderr}"
        inject.wait(timeout=10)
        assert _wait_for_count(1) == [legit], (
            f"after --clean expected only the legit daemon {legit}: {_mind_api_pids()}")
        again = _sweep(sandbox, "--strict")
        assert again.returncode == 0, f"--strict after --clean rc={again.returncode}\n{again.stdout}"
    finally:
        if inject.poll() is None:
            inject.kill()
            inject.wait()


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
