""" -- an orphaned daemon is ADOPTED, not left to wedge the box.

THE INCIDENT. 2026-11-23 00:12:49Z: two launchers recycled one box's daemon at once and
the late one deleted the pid and port files of the daemon the other had just published.
That daemon kept serving, reachable by nothing, and the spawn guard refused every start
beside it: 282 `start-refused unreferenced-daemon-alive` records over 1h44m. The box was
a reducer. It could not renew its runner claim, its lease stood it down at 01:02:50, and
its worker fleet idled 4h17m. The refusal is right (a second daemon would erase the
orphan's pointer files for good), but it repaired nothing.

THE FIX. When find_unreferenced_daemon_pids names exactly ONE same-root daemon with the
same launch environment, older than the startup window, listening on exactly one port
that answers HTTP, the starting process republishes THAT daemon's files instead of
refusing. Nothing is killed (guard-7162, guard-1144); every other case still refuses.

Pinned here:
  1. lifecycle.adoptable_orphan, every guard, driven through its seams (pure);
  2. the /proc seams against a live child, with a closed-port positive control;
  3. __main__._unreferenced_outcome end to end against a live orphan-shaped child in a
     temp root: adopted when every guard holds; refused, files left absent, when the
     launch environment differs; None when nothing is orphaned.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))

from mind_api.src import lifecycle  # noqa: E402

needs_proc = pytest.mark.skipif(
    not (sys.platform.startswith("linux") and os.path.isdir("/proc/self/fd")),
    reason="reads /proc (environ, stat, fd, net/tcp)",
)

# ───────────────────────── 1. the decision (pure) ─────────────────────────

ENV = {"PATH": "/usr/bin"}  # none of the compared keys set, on either side


def _decide(pids=(4242,), mine=ENV, theirs=ENV, age=600.0, ports=(19004,), answers=True):
    envs = {"self": mine, 4242: theirs, 4343: theirs}
    return lifecycle.adoptable_orphan(
        list(pids),
        environ_of=envs.get,
        age_of=lambda pid: age,
        ports_of=lambda pid: None if ports is None else list(ports),
        answers=lambda port: answers,
        min_age=60,
    )


def test_adopts_the_single_orphan_when_every_guard_holds():
    assert _decide() == ((4242, 19004), "adoptable")


def test_two_orphans_are_left_to_the_sweep():
    adopt, why = _decide(pids=(4242, 4343))
    assert adopt is None and "2 unreferenced" in why


def test_a_different_launch_environment_is_not_adopted():
    """A test daemon (RUNTIME_DIR, STORAGE_BACKEND=local, ...) adopted as the shared one
    would route the box's agents onto it -- the split-brain guard-1144 names."""
    for key in lifecycle.ORPHAN_ADOPT_ENV_KEYS:
        adopt, why = _decide(theirs={**ENV, key: "x"})
        assert adopt is None and key in why, key
        adopt, why = _decide(mine={**ENV, key: "x"})
        assert adopt is None and key in why, key


def test_an_unreadable_environment_is_not_adopted():
    for mine, theirs in ((ENV, None), (None, ENV)):
        adopt, why = _decide(mine=mine, theirs=theirs)
        assert adopt is None and "unreadable" in why


def test_a_daemon_inside_its_startup_window_is_not_adopted():
    adopt, why = _decide(age=5.0)
    assert adopt is None and "too young" in why
    assert _decide(age=None)[0] is None


def test_zero_or_several_listening_ports_are_not_adopted():
    for ports in ((), (19004, 19005), None):
        adopt, why = _decide(ports=ports)
        assert adopt is None and "exactly one" in why, ports


def test_a_port_with_no_http_answer_is_not_adopted():
    adopt, why = _decide(answers=False)
    assert adopt is None and "nothing answers" in why


# ───────────────────────── 2. the /proc seams, live ─────────────────────────

# Shaped like an orphaned daemon: the census matches an argv ending in -m mind_api.src,
# and scopes by cwd. The script sits in the temp root and runs by a RELATIVE name, so
# the argv stays short and no `ps` width can cut the marker off its end.
_SERVER = (
    "import http.server as h\n"
    "s = h.HTTPServer(('127.0.0.1', 0), h.BaseHTTPRequestHandler)\n"
    "print(s.server_address[1], flush=True)\n"
    "s.serve_forever()\n"
)


class _Orphan:
    def __init__(self, root: Path, env: dict):
        self.root, self.env = root, env

    def __enter__(self):
        (self.root / "o.py").write_text(_SERVER, encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "o.py", "-m", "mind_api.src"],
            cwd=str(self.root), env=self.env, stdout=subprocess.PIPE, text=True,
        )
        self.port = int(self.proc.stdout.readline())
        return self

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)


@needs_proc
def test_proc_seams_read_a_live_child(tmp_path):
    with _Orphan(tmp_path, dict(os.environ, ORPHAN_ADOPT_MARKER="m1")) as o:
        assert lifecycle.pid_listen_ports(o.proc.pid) == [o.port]
        assert lifecycle.pid_environ(o.proc.pid).get("ORPHAN_ADOPT_MARKER") == "m1"
        age = lifecycle.pid_age_seconds(o.proc.pid)
        assert age is not None and 0 <= age < 60, age
        assert lifecycle.port_answers_http(o.port)  # a 501 is an answer
    # POSITIVE CONTROL: the probe CAN say no, so the True above is a reading.
    assert not lifecycle.port_answers_http(o.port)
    assert lifecycle.pid_listen_ports(o.proc.pid) is None  # the process is gone


# ───────────────────────── 3. the __main__ wiring ─────────────────────────

def _exec_env() -> dict:
    """This process's EXEC environment, the one pid_environ("self") reads. An orphan
    launched with it matches this start on every compared key (pytest sets
    PYTEST_CURRENT_TEST later, in os.environ only)."""
    env = lifecycle.pid_environ("self")
    assert env is not None
    return env


def _events(root: Path) -> list:
    p = lifecycle.daemon_log(root)
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


@pytest.fixture
def wiring(tmp_path, monkeypatch):
    from mind_api.src import __main__ as daemon_main
    monkeypatch.delenv("RUNTIME_DIR", raising=False)  # runtime files under tmp_path
    monkeypatch.setattr(lifecycle, "ORPHAN_ADOPT_MIN_AGE_SECONDS", 0)
    return daemon_main


@needs_proc
def test_main_adopts_a_live_orphan_and_publishes_its_files(tmp_path, wiring):
    with _Orphan(tmp_path, _exec_env()) as o:
        assert lifecycle.find_unreferenced_daemon_pids(tmp_path) == [o.proc.pid]
        assert wiring._unreferenced_outcome(tmp_path) == 0
        assert lifecycle.read_pid(tmp_path) == o.proc.pid
        assert lifecycle.read_port(tmp_path) == o.port
        assert lifecycle.find_unreferenced_daemon_pids(tmp_path) == []
        assert o.proc.poll() is None, "adoption killed the orphan"
    assert [e["event"] for e in _events(tmp_path)] == ["orphan-adopted"]


@needs_proc
def test_main_refuses_beside_an_orphan_with_another_launch_environment(tmp_path, wiring):
    env = dict(_exec_env(), RUNTIME_DIR=str(tmp_path / "a-test-daemons-runtime"))
    with _Orphan(tmp_path, env) as o:
        assert wiring._unreferenced_outcome(tmp_path) == 2
        assert lifecycle.read_pid(tmp_path) is None and lifecycle.read_port(tmp_path) is None
        assert o.proc.poll() is None
    (rec,) = _events(tmp_path)
    assert rec["event"] == "start-refused" and rec["reason"] == "unreferenced-daemon-alive"
    assert "RUNTIME_DIR" in rec["adopt_skip"]


def test_main_has_nothing_to_decide_without_an_orphan(tmp_path, wiring):
    assert wiring._unreferenced_outcome(tmp_path) is None
    assert _events(tmp_path) == []
