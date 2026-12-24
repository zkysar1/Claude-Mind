"""test_mind_api_restart_if_stale.py —  regression test.

A daemon-code commit fires the post-commit or post-merge hook, which detaches
`mind-api-start.sh --restart`. By the time that restart reaches its recycle, a wrapper's rt_spawn
can already have started a daemon on the new HEAD, and the unconditional --restart then killed that
daemon and started another: two cold starts for one commit (goal record: spawn.log of 2026-10-29,
commit 71819d8656). The pid re-reads of g-115-15654 cover a successor that is PUBLISHED while the
restart decides or drains (test_daemon_launcher_pid_moved.py); a daemon that is already on HEAD when
the restart begins was not covered, and only the 60 s floor, which this launcher alone writes,
bounded it.

`--restart-if-stale` is --restart that exits 0 when the live daemon's /v1/admin/health
git_head_sha already equals the on-disk HEAD (_runtime.sh rt_daemon_is_fresh). The two commit hooks
pass it; an operator's plain --restart stays unconditional.

Pinned, each against a stand-in daemon (a live process plus a health responder on a port):
  1. --restart-if-stale against a daemon already on HEAD signals nothing, cleans nothing, spawns nothing
  2. --restart-if-stale against a daemon on another sha still recycles it (the control: a skip that
     fired on a stale daemon would leave old code serving)
  3. --restart-if-stale against a daemon whose health reports no git_head_sha recycles it (unknown
     freshness recycles, as before)
  4. a plain --restart against a daemon already on HEAD still recycles it
  5. both commit hooks pass --restart-if-stale

Harness as in test_daemon_launcher_pid_moved.py: a python3 PATH shim whose --version fails stops the
launcher at its spawn step, so a missed skip can never start a real daemon.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
START_SH = CORE_SCRIPTS / "mind-api-start.sh"
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"
HOOKS_DIR = PROJECT_ROOT / "core" / "githooks"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="drives the POSIX kill path of the launcher with a python3 PATH shim",
)

# A live process standing in for a daemon, named as one in its command line: SIGTERM ends it at once.
_SLEEPER = r"""
import os, signal, time
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
print("ready", flush=True)
time.sleep(120)
"""


def _env(**overrides) -> dict:
    env = dict(os.environ)
    for k in ("RT_DIR", "RUNTIME_DIR", "RT_PID_FILE", "RT_PORT_FILE", "RT_SPAWN_LOG",
              "RT_PARENT_PID_FILE", "MIND_ALLOW_SHARED_DAEMON_FROM_TEST"):
        env.pop(k, None)
    env.update({k: str(v) for k, v in overrides.items()})
    return env


def _restart_env(tmp_path: Path) -> dict:
    """python3 --version fails (no spawn); the claim-liveness and rate gates are off."""
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    real = shutil.which("python3") or sys.executable
    (shim / "python3").write_text(
        f'#!/bin/sh\n[ "$1" = "--version" ] && exit 1\nexec "{real}" "$@"\n', encoding="utf-8")
    (shim / "python3").chmod(0o755)
    env = _env(RUNTIME_DIR=tmp_path, MIND_RESTART_FORCE_STALE_CLAIM=1, MIND_RESTART_FORCE_RATE=1)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    return env


class _Proc:
    def __enter__(self):
        self.proc = subprocess.Popen([sys.executable, "-c", _SLEEPER, "mind_api.src"],
                                     stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "ready"  # handler installed
        return self.proc

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()


class _Health:
    """Answers every GET with 200 and a health body. sha is the daemon's git_head_sha; None leaves
    the field out, as a daemon that predates it does."""

    def __init__(self, sha):
        self.sha = sha

    def __enter__(self):
        import http.server
        payload = {"ok": True}
        if self.sha is not None:
            payload["git_head_sha"] = self.sha
        body = json.dumps(payload).encode("utf-8")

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


def _on_disk_sha() -> str:
    """The on-disk HEAD as the launcher reads it (_runtime.sh rt_on_disk_sha); '' when unknown."""
    script = f'source "{RUNTIME_SH.as_posix()}" >/dev/null 2>&1; rt_on_disk_sha'
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60,
                         cwd=str(PROJECT_ROOT), env=_env())
    return out.stdout.strip()


def _publish(rt: Path, pid: int, port: int) -> None:
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "daemon.pid").write_text(f"{pid}\n", encoding="utf-8")
    (rt / "daemon.port").write_text(f"{port}\n", encoding="utf-8")


def _alive(proc: subprocess.Popen, seconds: float = 1.0) -> bool:
    try:
        proc.wait(timeout=seconds)
        return False
    except subprocess.TimeoutExpired:
        return True


def _launch(tmp_path: Path, flag: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(START_SH), flag], capture_output=True, text=True,
                          timeout=90, cwd=str(PROJECT_ROOT), env=_restart_env(tmp_path))


def _spawn_log(rt: Path) -> str:
    p = rt / "spawn.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _head_or_skip() -> str:
    sha = _on_disk_sha()
    if not sha:
        pytest.skip("rt_on_disk_sha is empty here (a packed HEAD ref): freshness cannot be modelled")
    return sha


def test_restart_if_stale_leaves_a_daemon_already_on_head(tmp_path):
    sha = _head_or_skip()
    with _Proc() as daemon, _Health(sha) as health:
        _publish(tmp_path, daemon.pid, health.port)

        proc = _launch(tmp_path, "--restart-if-stale")

        if _on_disk_sha() != sha:
            pytest.skip("HEAD moved while the launcher ran, so the stand-in daemon went stale")
        log = _spawn_log(tmp_path)
        assert proc.returncode == 0, f"stderr={proc.stderr[-500:]} log={log[-700:]}"
        assert "restart skipped (--restart-if-stale)" in log, log[-700:]
        assert "no usable Python launcher" not in proc.stderr, "the launcher reached its spawn step"
        assert _alive(daemon), "the daemon already on HEAD was signalled"
        assert (tmp_path / "daemon.pid").read_text(encoding="utf-8").strip() == str(daemon.pid)
        assert (tmp_path / "daemon.port").read_text(encoding="utf-8").strip() == str(health.port)


@pytest.mark.parametrize("flag, kind", [
    ("--restart-if-stale", "other-sha"),   # CONTROL: a skip on a stale daemon would keep old code
    ("--restart-if-stale", "no-sha"),      # unknown freshness recycles
    ("--restart", "on-head"),              # an operator's restart is unconditional
])
def test_launcher_still_recycles(tmp_path, flag, kind):
    if kind == "other-sha":
        sha = "0" * 40
    elif kind == "no-sha":
        sha = None  # the field is absent; an 'or' here would fall through to HEAD and hide the case
    else:
        sha = _head_or_skip()
    with _Proc() as daemon, _Health(sha) as health:
        _publish(tmp_path, daemon.pid, health.port)

        proc = _launch(tmp_path, flag)

        assert not _alive(daemon, 10.0), "the daemon was not recycled: harness cannot see a kill"
    assert "no usable Python launcher" in proc.stderr, f"did not reach the spawn step: {proc.stderr[-500:]}"
    assert "restart skipped" not in _spawn_log(tmp_path), _spawn_log(tmp_path)[-700:]
    for name in ("daemon.pid", "daemon.port"):
        assert not (tmp_path / name).exists(), f"{name} survived a recycle: harness cannot see a clean"


@pytest.mark.parametrize("hook", ["post-commit", "post-merge"])
def test_commit_hooks_pass_restart_if_stale(hook):
    lines = (HOOKS_DIR / hook).read_text(encoding="utf-8").splitlines()
    launches = [ln for ln in lines if 'mind-api-start.sh"' in ln and not ln.lstrip().startswith("#")]
    assert len(launches) == 1, launches
    assert "--restart-if-stale" in launches[0], launches[0]
