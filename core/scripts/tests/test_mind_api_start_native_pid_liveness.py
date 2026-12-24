"""test_mind_api_start_native_pid_liveness.py —  regression test.

A Windows box, 2026-11-22: the daemon was alive and answering /v1/admin/health, but a long hold on
the world store had wedged its write path. mind-api-start.sh (g-115-10019) declined the
"already running" verdict so the recycle path could recover it, and the recycle decision then asked
`kill -0 <pid>`. From Git Bash `kill -0` cannot see a NATIVE Windows pid, so the live daemon read
"dead and unresponsive": the launcher deleted daemon.pid, daemon.port, daemon.host and
daemon.parent.pid, signalled nothing, and the daemon kept running with no file naming it. Every
replacement spawn was refused because the old pid still owned the mirror sweep, and every
daemon-backed wrapper failed for about twelve minutes until someone republished the files by hand.

Two fixes, pinned separately below:

  (a) the stale branch is unreachable while the recorded port answers HTTP: a daemon that answers
      is alive whatever the pid check says, so it is recycled, never cleaned out from under;
  (b) _is_pid_alive asks the Windows process table (tasklist) when kill -0 cannot see the pid.

This harness is POSIX, so it MODELS Git Bash instead of running on it: a `kill` function loaded
through BASH_ENV answers "No such process" to `kill -0` for one chosen pid, and a `tasklist` stub
on PATH answers like the real one (a table row for a listed pid, an INFO line for any other, and
the "Invalid argument/option" error when MSYS_NO_PATHCONV=1 is not set, because without it Git Bash
rewrites the /FI switch into a path, guard-5681). The launcher runs against a tmp RUNTIME_DIR and a
python3 shim that fails `--version`, so it aborts at "no usable Python launcher" AFTER the clean and
kill decisions under test and BEFORE it could spawn a daemon. Nothing here touches the shared
daemon. The Windows leg itself (the real tasklist output) is not exercised by this file.
"""

from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
START_SH = CORE_SCRIPTS / "mind-api-start.sh"
THIS_HOST = socket.gethostname().strip().lower()

posix_only = pytest.mark.skipif(
    sys.platform == "win32",
    reason="models Git Bash on Windows with a BASH_ENV kill function and a tasklist stub on PATH",
)

_KILL_SHIM = """\
# Git Bash on Windows: `kill -0` cannot see a native pid. INVISIBLE_PID names the one it cannot see.
kill() {
    if [ "${1:-}" = "-0" ] && [ -n "${INVISIBLE_PID:-}" ]; then
        local p
        for p in "${@:2}"; do
            [ "$p" = "$INVISIBLE_PID" ] && return 1
        done
    fi
    builtin kill "$@"
}
"""

_TASKLIST_STUB = """\
#!/bin/sh
# tasklist as Git Bash sees it. Without MSYS_NO_PATHCONV=1 the /FI switch reaches it as a path.
if [ "${MSYS_NO_PATHCONV:-}" != "1" ] || [ "$1" != "/FI" ]; then
    echo "ERROR: Invalid argument/option - 'F:/'."
    exit 1
fi
if [ "${TASKLIST_MODE:-ok}" = "error" ]; then
    echo "ERROR: Access denied."
    exit 1
fi
want="${2#PID eq }"
if [ -n "${TASKLIST_LISTS_PID:-}" ] && [ "$want" = "$TASKLIST_LISTS_PID" ]; then
    printf 'Image Name                     PID Session Name        Session#    Mem Usage\n'
    printf '========================= ======== ================ =========== ============\n'
    printf 'python.exe                %8s Console                    1     45,000 K\n' "$want"
else
    echo "INFO: No tasks are running which match the specified criteria."
fi
"""


def _launcher_env(tmp_path: Path, *, hide_pid=None, tasklist: bool = False, lists_pid=None,
                  tasklist_mode: str = "ok") -> dict:
    """Env for one launcher run against an isolated runtime dir.

    hide_pid   `kill -0 <pid>` answers "No such process" for it (a native Windows pid seen from Git Bash)
    tasklist   put the tasklist stub on PATH; lists_pid is the one pid it reports, tasklist_mode
               "error" makes it fail the way a refused call does
    """
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    real = shutil.which("python3") or sys.executable
    (shim / "python3").write_text(
        f'#!/bin/sh\n[ "$1" = "--version" ] && exit 1\nexec "{real}" "$@"\n', encoding="utf-8")
    (shim / "python3").chmod(0o755)
    if tasklist:
        (shim / "tasklist").write_text(_TASKLIST_STUB, encoding="utf-8")
        (shim / "tasklist").chmod(0o755)
    (shim / "kill-shim.sh").write_text(_KILL_SHIM, encoding="utf-8")

    env = dict(os.environ)
    for k in ("RT_DIR", "RT_PID_FILE", "RT_PORT_FILE", "RT_SPAWN_LOG", "INVISIBLE_PID",
              "TASKLIST_LISTS_PID", "TASKLIST_MODE", "MSYS_NO_PATHCONV", "MIND_ALLOW_SHARED_DAEMON_FROM_TEST"):
        env.pop(k, None)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    env["RUNTIME_DIR"] = str(tmp_path)
    env["BASH_ENV"] = str(shim / "kill-shim.sh")
    if hide_pid is not None:
        env["INVISIBLE_PID"] = str(hide_pid)
    if lists_pid is not None:
        env["TASKLIST_LISTS_PID"] = str(lists_pid)
    env["TASKLIST_MODE"] = tasklist_mode
    return env


def _run_launcher(tmp_path: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(START_SH)], capture_output=True, text=True, timeout=90,
                          cwd=str(PROJECT_ROOT), env=env)


def _spawn_log(tmp_path: Path) -> str:
    return (tmp_path / "spawn.log").read_text(encoding="utf-8")


def _publish(tmp_path: Path, pid: int, port: int, *, port_file: bool = True) -> None:
    """The runtime files a daemon on THIS host leaves, heartbeat fresh."""
    (tmp_path / "daemon.pid").write_text(f"{pid}\n", encoding="utf-8")
    if port_file:
        (tmp_path / "daemon.port").write_text(f"{port}\n", encoding="utf-8")
    (tmp_path / "daemon.host").write_text(THIS_HOST + "\n", encoding="utf-8")


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _wait_dead(proc: subprocess.Popen, seconds: float = 5.0) -> bool:
    try:
        proc.wait(timeout=seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


class _Daemon:
    """A live local process standing in for the daemon: its pid goes in daemon.pid, its command line names it."""

    def __enter__(self):
        self.proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "mind_api.src"])
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, 0)
                break
            except OSError:
                time.sleep(0.01)
        return self.proc

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


class _Responder:
    """A local HTTP listener on the published port. The launcher's health probe is a curl on
    127.0.0.1:<port>, so this is what makes the recorded daemon ANSWER; `wedged` adds the verdict the
    daemon reports when its write path is stuck (g-115-10019), which the launcher reads from the same
    response."""

    def __init__(self, wedged: bool):
        self.wedged = wedged

    def __enter__(self):
        body = (b'{"status": "ok", "write_path_wedged": true, "write_path": {"verdict": "wedged"}}'
                if self.wedged else b'{"status": "ok", "write_path_wedged": false}')

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


# ── (a) a daemon that answers is alive, whatever the pid check says ─────────

@posix_only
def test_wedged_daemon_with_a_pid_kill0_cannot_see_is_recycled_not_orphaned(tmp_path):
    """THE 2026-11-22 SEQUENCE. Recorded pid alive, port answering, write path wedged, kill -0 false,
    and NO tasklist, so only the answering port can tell the launcher the daemon is alive. Before the
    fix it logged "stale PID file ... dead and unresponsive", deleted the pid and port files, and
    signalled nothing: a running daemon that nothing could find."""
    with _Daemon() as daemon, _Responder(wedged=True) as listener:
        _publish(tmp_path, daemon.pid, listener.port)
        proc = _run_launcher(tmp_path, _launcher_env(tmp_path, hide_pid=daemon.pid))
        recycled = _wait_dead(daemon, 5.0)
        still_alive = daemon.poll() is None
    log = _spawn_log(tmp_path)

    # the precondition really was the incident's: the launcher saw a responsive daemon with a wedged write path
    assert "RESPONSIVE BUT ITS WRITE PATH IS WEDGED" in log, log[-800:]
    files_gone = [n for n in ("daemon.pid", "daemon.port") if not (tmp_path / n).exists()]
    # outcome 1: never left running with its files deleted
    assert not (still_alive and files_gone), (
        f"a live daemon (pid {daemon.pid}) was left running with {files_gone} deleted. spawn.log: {log[-800:]}")
    # check 1: the stale branch is not reachable for a pid whose port answered
    assert "dead and unresponsive" not in log, log[-800:]
    assert recycled, f"the wedged daemon was neither recycled nor kept findable. stderr={proc.stderr[:400]}"
    assert "answers HTTP" in log, log[-800:]


@posix_only
def test_control_healthy_daemon_with_a_pid_kill0_cannot_see_is_left_alone(tmp_path):
    """CONTROL for the test above: the same invisible pid on a daemon that is healthy AND writable is
    the g-115-1040 fast path. The answering port alone says it is running, so nothing is signalled
    and no file is touched. The fix must not turn every invisible pid into a recycle."""
    with _Daemon() as daemon, _Responder(wedged=False) as listener:
        _publish(tmp_path, daemon.pid, listener.port)
        before = {n: (tmp_path / n).read_bytes() for n in ("daemon.pid", "daemon.port", "daemon.host")}
        proc = _run_launcher(tmp_path, _launcher_env(tmp_path, hide_pid=daemon.pid))
        killed = _wait_dead(daemon, 1.0)

    assert proc.returncode == 0, f"stdout={proc.stdout[:300]} stderr={proc.stderr[:600]}"
    assert not killed, "a healthy daemon was signalled"
    for name, content in before.items():
        assert (tmp_path / name).read_bytes() == content, f"{name} was touched on the fast path"
    assert "daemon already running" in _spawn_log(tmp_path)


# ── (b) the Windows process table answers where kill -0 cannot ──────────────

@posix_only
def test_tasklist_listing_makes_an_invisible_pid_alive(tmp_path):
    """The port is silent and kill -0 is blind, so (a) cannot help: only the process table says the
    pid is alive. A listed pid is an unresponsive daemon and is recycled. Before the fix the same
    layout read "dead and unresponsive" and the live process lost its files."""
    with _Daemon() as daemon:
        _publish(tmp_path, daemon.pid, _free_port())
        proc = _run_launcher(
            tmp_path, _launcher_env(tmp_path, hide_pid=daemon.pid, tasklist=True, lists_pid=daemon.pid))
        recycled = _wait_dead(daemon, 5.0)
    log = _spawn_log(tmp_path)

    assert recycled, f"a pid the process table lists was not recycled. stderr={proc.stderr[:400]} log={log[-600:]}"
    assert "alive but not responding" in log, log[-800:]
    assert "dead and unresponsive" not in log, log[-800:]


@posix_only
def test_tasklist_listing_covers_the_pid_file_without_a_port_file(tmp_path):
    """The second consumer of _is_pid_alive: a pid file with no port file is an orphan to kill when its
    pid is alive. A native daemon in that state read as dead and lost its pid file the same way."""
    with _Daemon() as daemon:
        _publish(tmp_path, daemon.pid, 0, port_file=False)
        _run_launcher(
            tmp_path, _launcher_env(tmp_path, hide_pid=daemon.pid, tasklist=True, lists_pid=daemon.pid))
        recycled = _wait_dead(daemon, 5.0)
    assert recycled, "an orphan the process table lists was not killed"
    assert "alive but no port file" in _spawn_log(tmp_path)


@posix_only
@pytest.mark.parametrize("tasklist, mode", [
    (False, "ok"),       # no tasklist on PATH at all: every non-Windows box
    (True, "ok"),        # tasklist runs and does not list the pid
    (True, "error"),     # tasklist refuses: an error must not read as "alive"
], ids=["no-tasklist", "lists-nothing", "tasklist-errors"])
def test_control_a_dead_pid_with_a_silent_port_is_still_stale(tmp_path, tasklist, mode):
    """CONTROL for both fixes: a pid that is really gone, on a port nobody answers, keeps taking the
    stale path whether tasklist is absent, lists nothing or fails. Without this the fixes could
    be satisfied by reading every pid as alive."""
    dead = _dead_pid()
    _publish(tmp_path, dead, _free_port())
    proc = _run_launcher(tmp_path, _launcher_env(tmp_path, tasklist=tasklist, tasklist_mode=mode))
    log = _spawn_log(tmp_path)

    assert "stale PID file (PID=%d is dead and unresponsive)" % dead in log, f"stderr={proc.stderr[:400]} log={log[-600:]}"
    assert "alive but not responding" not in log and "answers HTTP" not in log, log[-800:]
    for name in ("daemon.pid", "daemon.port", "daemon.host"):
        assert not (tmp_path / name).exists(), f"{name} of a dead daemon was kept"
