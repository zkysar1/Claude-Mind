"""test_daemon_drain_wait.py —  regression tests.

INCIDENT. A daemon recycle used to cut the writes other sessions had in flight: both kill
sites (core/scripts/_runtime.sh rt_daemon_kill, core/scripts/mind-api-start.sh
_kill_escalate) sent SIGTERM, probed /v1/admin/health for ~1.5 s and force-killed the
rest. The daemon closes its listening socket the moment it starts stopping, so the probe
read "gone" almost at once whether or not the process had finished its requests, and the
force-kill then cut every one still running. The caller saw a connection reset (curl 56,
WRITE OUTCOME UNKNOWN). Writes on a worker box take seconds (median 4-9 s per write
endpoint in a log of 91,230 requests), so a recycle that landed on one cut seconds of work.

THE FIX has two halves that only work together (pinned in mind_api/tests/test_server_drain.py
for the daemon half): the daemon drains the requests it is serving before it exits, and
core/scripts/_daemon_drain_wait.sh makes both kill sites wait (bounded) for the PROCESS to
exit before the force-kill. This file pins the shell half:

  1. the helper's parsing of MIND_API_DRAIN_SECONDS equals the daemon's, case by case
     (a shell bound that differed would force-kill a drain still in progress);
  2. the helper's timing: returns when the process exits, gives up at the bound and leaves
     the kill to its caller, is off at 0, is a no-op on a Windows shell, never reads a
     zombie as a live daemon;
  3. the REAL rt_daemon_kill and the REAL mind-api-start.sh --restart against a fake daemon
     that, on SIGTERM, closes its socket and keeps "finishing a request": the request
     completes (marker written, clean exit) with the drain, and is cut without it;
  4. the callers that find the spawn lock HELD wait through the drain window instead of
     reporting "daemon unreachable" for a restart that is going to succeed.

Every behavioural case has a CONTROL that differs in one variable (MIND_API_DRAIN_SECONDS=0
restores the old behaviour exactly), so a green result is the drain and not the timing.

The fake daemon is a separate process the harness signals by its KNOWN pid, and every
runtime dir is a private tmp dir: nothing here can touch this box's live daemon.
"""
from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent
HELPER_SH = CORE_SCRIPTS / "_daemon_drain_wait.sh"
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"
START_SH = CORE_SCRIPTS / "mind-api-start.sh"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH as GIT_BASH  # noqa: E402
from _hermetic_env import hermetic_env, scratch_dir  # noqa: E402

posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the helper deliberately returns at once for a native-Windows daemon "
           "(no signal delivery, unreliable kill -0), so there is nothing to wait for",
)


def _b(p) -> str:
    """C:\\a\\b -> /c/a/b for Git-Bash (msys) consumption."""
    s = str(p).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _sh(script: str, env_extra: dict | None = None, *, strict: bool = True,
        timeout: float = 90.0):
    """Run a bash script under hermetic_env() (+ env_extra); return (CompletedProcess, seconds).

    strict prepends `set -euo pipefail`, the strictest mode a caller of the helper runs
    under. The _runtime.sh harnesses carry their own `set -uo pipefail` and pass strict=False,
    as the existing runtime tests do."""
    env = hermetic_env()
    env.update(env_extra or {})
    t0 = time.monotonic()
    r = subprocess.run(
        [GIT_BASH, "-c", ("set -euo pipefail\n" if strict else "") + script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, cwd=str(PROJECT_ROOT), env=env,
    )
    return r, time.monotonic() - t0


def _server():
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from mind_api.src import server
    return server


# --- 1. parsing: the shell twin of server.drain_seconds() ---------------------

# (raw env value, expected seconds). The same table as test_server_drain.py: the expected
# values are written out, not computed from either implementation, so the two cannot drift
# together.
PARSE_CASES = [
    (None, 10), ("", 10), ("0", 0), ("7", 7), (" 7 ", 7), ("007", 7),
    ("30", 30), ("31", 30), ("99999999999999999999", 30),
    ("-5", 10), ("+5", 10), ("2.5", 10), ("abc", 10),
    ("\u0663", 10),                     # a non-ASCII digit
    ("010", 10), ("08", 8),             # bash arithmetic reads a leading 0 as octal
    ("18446744073709551616", 30),       # 2**64: $(( 10#... )) wraps to 0, i.e. drain OFF
]


@pytest.mark.parametrize("raw, expected", PARSE_CASES)
def test_shell_and_daemon_parse_the_variable_identically(monkeypatch, raw, expected):
    env_extra = {} if raw is None else {"MIND_API_DRAIN_SECONDS": raw}
    r, _ = _sh(f'source "{_b(HELPER_SH)}"; daemon_drain_seconds', env_extra)
    assert r.returncode == 0, r.stderr
    assert r.stdout == str(expected), (raw, r.stdout, r.stderr)

    if raw is None:
        monkeypatch.delenv("MIND_API_DRAIN_SECONDS", raising=False)
    else:
        monkeypatch.setenv("MIND_API_DRAIN_SECONDS", raw)
    assert _server().drain_seconds() == expected


@pytest.mark.parametrize("raw, expected", [
    (None, 12), ("0", 0), ("5", 7), ("31", 32), ("abc", 12),
])
def test_window_is_bound_plus_margin_and_zero_when_off(raw, expected):
    env_extra = {} if raw is None else {"MIND_API_DRAIN_SECONDS": raw}
    r, _ = _sh(f'source "{_b(HELPER_SH)}"; daemon_drain_window_seconds', env_extra)
    assert r.returncode == 0, r.stderr
    assert r.stdout == str(expected), (raw, r.stdout)


def test_shell_constants_are_the_daemons_constants():
    r, _ = _sh(f'source "{_b(HELPER_SH)}"; '
               'echo "$_DDW_DEFAULT_SECONDS $_DDW_MAX_SECONDS $_DDW_MARGIN_SECONDS"')
    assert r.returncode == 0, r.stderr
    default, cap, margin = (int(x) for x in r.stdout.split())
    server = _server()
    assert (default, cap) == (server.DEFAULT_DRAIN_SECONDS, server.MAX_DRAIN_SECONDS)
    # The shell gives up AFTER the daemon's own bound, or it would cut a drain in progress.
    assert margin >= 1
    # The holder's worst case (bound + margin, plus the 5 s the rest of the exit may take)
    # stays inside the wrapper spawn lock's 45 s stale TTL.
    assert cap + margin + 5 < 45


# --- 2. the helper's timing ----------------------------------------------------

def _sleeper(seconds: float) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait_script(pid: int, prelude: str = "") -> str:
    return (
        f'source "{_b(HELPER_SH)}"\n{prelude}\n'
        '_logfn() { echo "LOG: $*"; }\n'
        f'rc=0; daemon_drain_wait {pid} _logfn || rc=$?\n'
        'echo "rc=$rc"\n'
    )


@posix_only
def test_pid_running_is_true_for_a_live_process_and_false_once_it_is_gone():
    p = _sleeper(60)
    try:
        r, _ = _sh(f'source "{_b(HELPER_SH)}"; if daemon_pid_running {p.pid}; '
                   'then echo running; else echo gone; fi')
        assert r.stdout.strip() == "running", (r.stdout, r.stderr)
    finally:
        p.kill()
        p.wait()
    r, _ = _sh(f'source "{_b(HELPER_SH)}"; if daemon_pid_running {p.pid}; '
               'then echo running; else echo gone; fi')
    assert r.stdout.strip() == "gone", (r.stdout, r.stderr)


@posix_only
@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_a_zombie_is_not_a_running_daemon():
    """kill -0 succeeds on a process that has exited but is not yet reaped by its parent.
    A daemon whose parent never reaps would otherwise read 'still running' for the whole
    bound on every restart."""
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        state = ""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError, IndexError):
                state = Path(f"/proc/{p.pid}/stat").read_text().rsplit(") ", 1)[1].split()[0]
            if state == "Z":
                break
            time.sleep(0.02)
        assert state == "Z", f"premise: expected an unreaped zombie, saw state {state!r}"
        os.kill(p.pid, 0)       # premise: kill -0 still says it is alive
        r, _ = _sh(f'source "{_b(HELPER_SH)}"; if daemon_pid_running {p.pid}; '
                   'then echo running; else echo gone; fi')
        assert r.stdout.strip() == "gone", (r.stdout, r.stderr)
    finally:
        p.wait()


@posix_only
def test_wait_returns_when_the_process_exits_inside_the_bound():
    # The notice and the "~X.Ys" figure are TICK counts (0.1 s nominal), so machine load
    # stretches a tick and fewer of them fit in the sleeper's lifetime. The notice needs 10
    # ticks, so a sleeper of S seconds shows it only while a tick stays under S/10 s:
    # 0.15 s for a 1.5 s sleeper, 0.4 s for this 4 s one.
    p = _sleeper(4.0)
    try:
        r, dt = _sh(_wait_script(p.pid), {"MIND_API_DRAIN_SECONDS": "10"})
    finally:
        p.kill()
        p.wait()
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "rc=0" in r.stdout, r.stdout
    assert "draining in-flight requests" in r.stdout, r.stdout
    m = re.search(r"exited after a drain of ~(\d+)\.(\d)s", r.stdout)
    assert m, r.stdout
    assert 0.5 <= int(m.group(1)) + int(m.group(2)) / 10 <= 8.0, r.stdout
    assert 3.0 <= dt <= 15.0, dt


@posix_only
def test_wait_gives_up_at_the_bound_and_leaves_the_kill_to_the_caller():
    p = _sleeper(60)
    try:
        r, dt = _sh(_wait_script(p.pid), {"MIND_API_DRAIN_SECONDS": "1"})
        still_running = p.poll() is None
    finally:
        p.kill()
        p.wait()
    assert "rc=1" in r.stdout, (r.stdout, r.stderr)
    assert "force-killing; requests it had not finished are cut" in r.stdout, r.stdout
    assert 2.9 <= dt <= 20.0, dt        # (1 s bound + 2 s margin) x 10 ticks of 0.1 s
    assert still_running, "the helper decides WHEN to kill; it must not kill"


@posix_only
def test_wait_is_off_when_the_drain_is_switched_off():
    p = _sleeper(60)
    try:
        r, dt = _sh(_wait_script(p.pid), {"MIND_API_DRAIN_SECONDS": "0"})
    finally:
        p.kill()
        p.wait()
    assert "rc=0" in r.stdout and "LOG:" not in r.stdout, (r.stdout, r.stderr)
    assert dt < 8.0, dt         # a 60 s sleeper and the default wait would take 12 s


@posix_only
def test_wait_is_a_no_op_under_a_windows_shell():
    """Default bound (12 s with the margin) against a process that never exits: it only
    returns at once because uname reports a Windows shell."""
    p = _sleeper(60)
    try:
        r, dt = _sh(_wait_script(p.pid, 'uname() { echo MINGW64_NT-10.0-19045; }'))
    finally:
        p.kill()
        p.wait()
    assert "rc=0" in r.stdout and "LOG:" not in r.stdout, (r.stdout, r.stderr)
    assert dt < 8.0, dt         # the default wait against a process that never exits: 12 s


@posix_only
def test_wait_returns_at_once_for_a_process_that_is_already_gone():
    p = _sleeper(0)
    p.wait()
    r, dt = _sh(_wait_script(p.pid), {"MIND_API_DRAIN_SECONDS": "10"})
    assert "rc=0" in r.stdout and "LOG:" not in r.stdout, (r.stdout, r.stderr)
    assert dt < 8.0, dt         # waiting out the bound would take 12 s


# --- 3. the real kill sites against a fake draining daemon ---------------------

FAKE_DAEMON = '''\
import os, signal, socket, sys, time
rt_dir, hold = sys.argv[1], float(sys.argv[2])
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(16)
srv.settimeout(0.05)
stopping = []
signal.signal(signal.SIGTERM, lambda *a: stopping.append(1))


def mark(name, text="1"):
    with open(os.path.join(rt_dir, name), "w") as f:
        f.write(text)


mark("daemon.port", str(srv.getsockname()[1]))
mark("daemon.pid", str(os.getpid()))
mark("ready")
while not stopping:
    try:
        conn, _ = srv.accept()
    except socket.timeout:
        continue
    try:
        conn.recv(4096)
        conn.sendall(b"HTTP/1.0 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok")
    finally:
        conn.close()
srv.close()             # the accept loop is over and the socket is released ...
mark("draining")
time.sleep(hold)        # ... and the daemon is still finishing a request
mark("finished")
'''


@contextlib.contextmanager
def _fake_daemon(tmp: Path, rt: Path, hold: float):
    script = tmp / "fake_daemon.py"
    if not script.exists():
        script.write_text(FAKE_DAEMON, encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(script), str(rt), str(hold), "mind_api.src"],  # a daemon's command line names it
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (rt / "ready").exists():
            assert proc.poll() is None, "fake daemon died at startup"
            assert time.monotonic() < deadline, "fake daemon never became ready"
            time.sleep(0.02)
        yield proc
    finally:
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait()


def _exit_status(proc: subprocess.Popen):
    try:
        return proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return None


def _rt_harness(rt: Path, body: str, project_root: Path = PROJECT_ROOT) -> str:
    return (
        "set -uo pipefail\n"
        f'export PROJECT_ROOT="{_b(project_root)}"\n'
        f'export RT_DIR="{_b(rt)}"\n'
        'mkdir -p "$RT_DIR"\n'
        f'source "{_b(RUNTIME_SH)}"\n'
        + body
    )


def _diag(r, rt: Path) -> str:
    log = rt / "spawn.log"
    return (f"rc={r.returncode}\n--stdout--\n{r.stdout}\n--stderr--\n{r.stderr}\n"
            f"--spawn.log--\n{log.read_text(errors='replace') if log.exists() else '<none>'}")


KILL_BODY = ('rc=0; rt_daemon_kill || rc=$?\n'
             'echo "rt_daemon_kill_rc=$rc"\n'
             'cat "$RT_SPAWN_LOG" 2>/dev/null || true\n')


def _run_rt_daemon_kill(hold: float, drain: str | None):
    with scratch_dir("drain-rtkill-") as tmp:
        rt = tmp / "rt"
        rt.mkdir()
        env_extra = {} if drain is None else {"MIND_API_DRAIN_SECONDS": drain}
        with _fake_daemon(tmp, rt, hold) as proc:
            r, dt = _sh(_rt_harness(rt, KILL_BODY), env_extra, strict=False)
            status = _exit_status(proc)
        return {
            "r": r, "dt": dt, "status": status,
            "finished": (rt / "finished").exists(),
            "pidfile": (rt / "daemon.pid").exists(),
            "diag": _diag(r, rt),
        }


@posix_only
@pytest.mark.skipif(not Path("/usr/bin/curl").exists() and not any(
    (Path(d) / "curl").exists() for d in os.environ.get("PATH", "").split(os.pathsep)),
    reason="rt_daemon_kill probes the daemon with curl")
def test_rt_daemon_kill_lets_the_daemon_finish_its_request():
    out = _run_rt_daemon_kill(hold=2.0, drain="10")
    assert out["r"].returncode == 0, out["diag"]
    assert "rt_daemon_kill_rc=0" in out["r"].stdout, out["diag"]
    assert out["finished"], "the daemon was killed before it finished\n" + out["diag"]
    assert out["status"] == 0, f"expected a clean exit, got {out['status']}\n" + out["diag"]
    assert out["dt"] >= 1.8, out["dt"]
    assert "exited after a drain of ~" in out["r"].stdout, out["diag"]
    assert not out["pidfile"], "pid file left behind\n" + out["diag"]


@posix_only
def test_rt_daemon_kill_with_the_drain_off_cuts_the_request():
    """THE CONTROL for the test above: MIND_API_DRAIN_SECONDS=0 is the old behaviour. The
    same daemon, the same harness: it is force-killed mid-request."""
    out = _run_rt_daemon_kill(hold=2.0, drain="0")
    assert out["r"].returncode == 0, out["diag"]
    assert not out["finished"], "premise: with the drain off the request must be cut\n" + out["diag"]
    assert out["status"] == -signal.SIGKILL, f"expected SIGKILL, got {out['status']}\n" + out["diag"]
    assert "draining" not in out["r"].stdout, out["diag"]


@posix_only
def test_rt_daemon_kill_gives_up_at_the_bound():
    out = _run_rt_daemon_kill(hold=60.0, drain="1")
    assert out["r"].returncode == 0, out["diag"]
    assert not out["finished"], out["diag"]
    assert out["status"] == -signal.SIGKILL, f"expected SIGKILL, got {out['status']}\n" + out["diag"]
    assert "force-killing; requests it had not finished are cut" in out["r"].stdout, out["diag"]
    assert 2.9 <= out["dt"] <= 25.0, out["dt"]


# --- the same, through the real mind-api-start.sh --restart ---------------------

def _write_fake_interpreters(tmp: Path, rt: Path) -> Path:
    """python3 and py (the launcher prefers py where present) that start the fake daemon
    for `-m mind_api.src` and are the real interpreter for everything else."""
    bindir = tmp / "bin"
    bindir.mkdir()
    fake = tmp / "fake_daemon.py"
    for name, drop_dash3 in (("python3", False), ("py", True)):
        f = bindir / name
        f.write_text(
            "#!/bin/bash\n"
            + ('[ "${1:-}" = "-3" ] && shift\n' if drop_dash3 else "")
            + 'if [ "${1:-}" = "-m" ] && [ "${2:-}" = "mind_api.src" ]; then\n'
            f'  exec "{sys.executable}" "{fake}" "{rt}" 0\n'
            "fi\n"
            f'exec "{sys.executable}" "$@"\n',
            encoding="utf-8", newline="\n")
        f.chmod(0o755)
    noop = tmp / "noop-sweep.sh"
    noop.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8", newline="\n")
    noop.chmod(0o755)
    return bindir


def _launcher_env(tmp: Path, rt: Path, bindir: Path, drain: str | None) -> dict:
    env = {
        "PATH": f"{bindir}{os.pathsep}{hermetic_env().get('PATH', '')}",
        "RUNTIME_DIR": str(rt),
        "MIND_API_ORPHAN_SWEEP": str(tmp / "noop-sweep.sh"),
    }
    if drain is not None:
        env["MIND_API_DRAIN_SECONDS"] = drain
    return env


def _kill_replacement(rt: Path, old_pid: int):
    with contextlib.suppress(OSError, ValueError):
        pid = int((rt / "daemon.pid").read_text().strip())
        if pid != old_pid:
            os.kill(pid, signal.SIGKILL)


def _run_restart(hold: float, drain: str | None):
    with scratch_dir("drain-restart-") as tmp:
        rt = tmp / "rt"
        rt.mkdir()
        bindir = _write_fake_interpreters(tmp, rt)
        (tmp / "fake_daemon.py").write_text(FAKE_DAEMON, encoding="utf-8")
        with _fake_daemon(tmp, rt, hold) as proc:
            old_pid = proc.pid
            try:
                r, dt = _sh(f'"{_b(START_SH)}" --restart', _launcher_env(tmp, rt, bindir, drain),
                            strict=False, timeout=120)
                status = _exit_status(proc)
            finally:
                _kill_replacement(rt, old_pid)
        log_path = rt / "spawn.log"
        return {
            "r": r, "dt": dt, "status": status,
            "finished": (rt / "finished").exists(),
            "log": log_path.read_text(errors="replace") if log_path.exists() else "",
            "diag": _diag(r, rt),
        }


@posix_only
def test_restart_lets_the_daemon_finish_its_request_before_the_kill():
    # 4 s, not 2: the log-order check below needs the "draining" notice, which the wait
    # prints after 10 ticks, so the hold must outlast 10 ticks at a loaded machine's pace.
    out = _run_restart(hold=4.0, drain="10")
    assert out["r"].returncode == 0, out["diag"]
    assert out["finished"], "the daemon was killed before it finished\n" + out["diag"]
    assert out["status"] == 0, f"expected a clean exit, got {out['status']}\n" + out["diag"]
    assert out["dt"] >= 3.5, out["dt"]
    log = out["log"]
    for earlier, later in (
        ("sending SIGTERM", "graceful exit detected"),
        ("graceful exit detected", "draining in-flight requests"),
        ("draining in-flight requests", "exited after a drain of ~"),
        ("exited after a drain of ~", "spawning daemon with"),
    ):
        assert earlier in log and later in log, f"missing {earlier!r} or {later!r}\n" + out["diag"]
        assert log.index(earlier) < log.index(later), f"{earlier!r} not before {later!r}\n" + out["diag"]


@posix_only
def test_restart_with_the_drain_off_cuts_the_request():
    """THE CONTROL: same daemon, same script, MIND_API_DRAIN_SECONDS=0."""
    out = _run_restart(hold=2.0, drain="0")
    assert out["r"].returncode == 0, out["diag"]
    assert not out["finished"], "premise: with the drain off the request must be cut\n" + out["diag"]
    assert out["status"] == -signal.SIGKILL, f"expected SIGKILL, got {out['status']}\n" + out["diag"]
    assert "draining in-flight requests" not in out["log"], out["diag"]


@posix_only
def test_restart_gives_up_at_the_bound():
    out = _run_restart(hold=60.0, drain="1")
    assert out["r"].returncode == 0, out["diag"]
    assert not out["finished"], out["diag"]
    assert out["status"] == -signal.SIGKILL, f"expected SIGKILL, got {out['status']}\n" + out["diag"]
    assert "force-killing; requests it had not finished are cut" in out["log"], out["diag"]


# --- 4. callers that find the spawn lock held wait through the drain window -----

# The daemon "appears" at the 20th poll. The plain wait makes 6 (300 ms / 50 ms), so it cannot
# see it; the widened wait (drain=1: a 3 s window, 3300 ms) makes up to 66 and sees it at its
# 14th. Counted in polls, not seconds, for the reason given on the loser test below.
WAIT_BODY = '''\
RT_SPAWN_WAIT_MS=300
RT_SPAWN_POLL_MS=50
POLLS=0
rt_is_up() { POLLS=$((POLLS + 1)); [ "$POLLS" -ge 20 ]; }
plain=0; rt_wait_for_ready || plain=$?
wide=0; rt_wait_for_ready_through_drain || wide=$?
echo "plain=$plain wide=$wide wait_ms_after=$RT_SPAWN_WAIT_MS"
'''


def _run_wait_body(drain: str | None, repoint_root: Path | None = None):
    """repoint_root moves PROJECT_ROOT AFTER _runtime.sh is sourced: sourcing it runs
    _paths.sh, which resets PROJECT_ROOT, so an export in front of the source is lost."""
    with scratch_dir("drain-wait-") as tmp:
        env_extra = {} if drain is None else {"MIND_API_DRAIN_SECONDS": drain}
        body = WAIT_BODY if repoint_root is None else f'PROJECT_ROOT="{_b(repoint_root)}"\n' + WAIT_BODY
        return _sh(_rt_harness(tmp / "rt", body), env_extra, strict=False)


@posix_only
def test_wait_through_drain_outlasts_the_plain_wait_and_restores_it():
    r, _ = _run_wait_body("1")
    assert r.stdout.strip() == "plain=1 wide=0 wait_ms_after=300", (r.stdout, r.stderr)


@posix_only
def test_wait_through_drain_is_the_plain_wait_when_the_drain_is_off():
    r, _ = _run_wait_body("0")
    assert r.stdout.strip() == "plain=1 wide=1 wait_ms_after=300", (r.stdout, r.stderr)


@posix_only
def test_wait_through_drain_falls_back_to_the_plain_wait_without_the_helper():
    with scratch_dir("drain-nohelper-") as nowhere:
        r, _ = _run_wait_body("1", repoint_root=nowhere)
    assert r.stdout.strip() == "plain=1 wide=1 wait_ms_after=300", (r.stdout, r.stderr)
    # fail-open and quiet: the missing helper must not surface as an error (the one
    # `[_paths] WARN` line is _paths.sh's, from sourcing under a hermetic env)
    assert "_daemon_drain_wait" not in r.stderr and "No such file" not in r.stderr, r.stderr


LOSER_BODY = '''\
RT_SPAWN_WAIT_MS=300
RT_SPAWN_POLL_MS=50
POLLS=0
GAVE_UP=0
rt_warn() { :; }
rt_spawn() { echo "UNEXPECTED rt_spawn"; }
eval "_real_$(declare -f rt_acquire_spawn_lock)"
rt_acquire_spawn_lock() { _real_rt_acquire_spawn_lock "$@" && return 0; GAVE_UP=1; return 1; }
rt_is_up() { [ "$GAVE_UP" = 1 ] || return 1; POLLS=$((POLLS + 1)); [ "$POLLS" -ge 30 ]; }
echo "1:$(date +%s)" > "$RT_DIR/daemon.wrapper.lock"
@PENDING@
rc=0; rt_ensure_running || rc=$?
echo "rc=$rc polls=$POLLS"
'''


@posix_only
@pytest.mark.parametrize("stale_restart", [False, True], ids=["daemon-down", "stale-code-restart"])
def test_a_caller_that_finds_the_spawn_lock_held_waits_through_the_drain_window(stale_restart):
    """Another wrapper holds the spawn lock (it may be draining the old daemon). This one
    gives up on the lock, then waits for the daemon to publish: 6 polls (300 ms) plain, but
    86 polls (300 ms + the 4 s drain window) with the drain on. The daemon "appears" at the
    30th poll after the lock wait gave up, so only the widened wait sees it.

    Counted in polls, not seconds. Both waits are iteration counts, so machine load stretches
    them in wall-clock terms and a daemon published at a fixed time (2.8 s) landed inside
    the plain wait at load 18 on 20 CPUs: the control then returned 0 instead of 1."""
    pending = "export RT_STALENESS_RESTART_PENDING=1" if stale_restart else ""
    body = LOSER_BODY.replace("@PENDING@", pending)

    def run(drain: str):
        with scratch_dir("drain-loser-") as tmp:
            r, _ = _sh(_rt_harness(tmp / "rt", body), {"MIND_API_DRAIN_SECONDS": drain},
                       strict=False)
        assert "UNEXPECTED" not in r.stdout, r.stdout
        m = re.search(r"rc=(\d+) polls=(\d+)", r.stdout)
        assert m, (r.stdout, r.stderr)
        return int(m.group(1)), int(m.group(2))

    rc, polls = run("2")                   # window 4 s: 86 polls available
    assert rc == 0, (rc, polls)
    assert polls >= 30, (rc, polls)

    rc, polls = run("0")                   # CONTROL: the plain 6-poll wait
    assert rc == 1, (rc, polls)
    assert polls < 30, (rc, polls)


@posix_only
def test_the_launcher_waits_through_the_drain_window_when_the_lock_is_held():
    """mind-api-start.sh's own lock-loser wait is 10 s plus the drain window. The fake daemon
    publishes at 13.5 s: past the plain 2 s + 10 s, inside the widened 2 s + 13 s."""
    with scratch_dir("drain-launcher-loser-") as tmp:
        rt = tmp / "rt"
        rt.mkdir()
        bindir = _write_fake_interpreters(tmp, rt)
        (tmp / "fake_daemon.py").write_text(FAKE_DAEMON, encoding="utf-8")
        (rt / "daemon.wrapper.lock").write_text(f"1:{int(time.time())}\n")
        env = hermetic_env()
        env.update(_launcher_env(tmp, rt, bindir, "1"))      # window 3 s -> 13 s
        t0 = time.monotonic()
        launcher = subprocess.Popen(
            [GIT_BASH, _b(START_SH)], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            cwd=str(PROJECT_ROOT), env=env)
        daemon = None
        try:
            time.sleep(max(0.0, 13.5 - (time.monotonic() - t0)))
            daemon = subprocess.Popen(
                [sys.executable, str(tmp / "fake_daemon.py"), str(rt), "0"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            out, _ = launcher.communicate(timeout=60)
        finally:
            if launcher.poll() is None:
                launcher.kill()
                launcher.wait()
            if daemon is not None:
                daemon.kill()
                daemon.wait()
        log = (rt / "spawn.log").read_text(errors="replace") if (rt / "spawn.log").exists() else ""
        assert launcher.returncode == 0, f"{out}\n--spawn.log--\n{log}"
        assert "daemon ready via concurrent spawn" in log, log
