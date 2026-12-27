"""clear_runtime_files() ownership-guard regression tests.

The guard is the correctness linchpin of the self-supersession census reaper
(__main__.py): a superseded/orphan daemon must clear its OWN stale files but
must NEVER delete the pid/port that now name the LIVE successor daemon — doing
so makes the live daemon invisible to every wrapper and triggers the
orphan-respawn cascade (g-115-764). These tests pin the four cases.
"""
from __future__ import annotations

import contextlib
import gc
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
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


def _dead_pid() -> int:
    """A pid that is_pid_alive() genuinely reports dead.

    On Windows, subprocess.Popen holds the child's process handle open until
    the object is finalized, and OpenProcess (hence os.kill(pid,0)) succeeds
    on a terminated-but-handle-held process. Drop the ref + gc so the handle
    closes, then poll until the OS releases the pid.
    """
    proc = subprocess.Popen([sys.executable, "-c", "raise SystemExit(0)"])
    proc.wait()
    pid = proc.pid
    # del + gc is the SINGLE mechanism that releases the Windows process
    # handle (Popen finalizer → _handle.Close()); do not add a redundant
    # proc.__exit__()/close() — with no pipes it only re-wait()s.
    del proc
    gc.collect()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and lifecycle.is_pid_alive(pid):
        time.sleep(0.02)
    assert not lifecycle.is_pid_alive(pid), "could not obtain a genuinely dead pid"
    return pid


def _files(pr):
    return lifecycle.pid_file(pr), lifecycle.port_file(pr)


def test_clear_removes_own_files(project_root):
    """Normal SIGTERM/stop path: the pid file names us → both files cleared."""
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), 54321)
    pid_p, port_p = _files(project_root)
    assert pid_p.exists() and port_p.exists()

    lifecycle.clear_runtime_files(project_root)

    assert not pid_p.exists()
    assert not port_p.exists()


def test_clear_removes_stale_dead_pid_files(project_root):
    """Pre-spawn cleanup: a crashed daemon left a dead-pid file → cleared."""
    lifecycle.write_pid_and_port_atomic(project_root, _dead_pid(), 54321)

    lifecycle.clear_runtime_files(project_root)

    pid_p, port_p = _files(project_root)
    assert not pid_p.exists()
    assert not port_p.exists()


def test_clear_preserves_foreign_live_pid_files(project_root):
    """THE linchpin: files naming a DIFFERENT live process are left intact.

    An orphan running clear_runtime_files() on its way out must not erase the
    successor daemon's pid/port. If this assertion ever flips, the orphan
    self-reap will black-hole the live daemon.
    """
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        # Spin until the child is actually scheduled/alive.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not lifecycle.is_pid_alive(live.pid):
            time.sleep(0.01)
        assert lifecycle.is_pid_alive(live.pid)
        assert live.pid != os.getpid()

        lifecycle.write_pid_and_port_atomic(project_root, live.pid, 54321)
        lifecycle.clear_runtime_files(project_root)

        pid_p, port_p = _files(project_root)
        assert pid_p.exists(), "orphan deleted the live successor's pid file"
        assert port_p.exists(), "orphan deleted the live successor's port file"
        assert lifecycle.read_pid(project_root) == live.pid
    finally:
        live.terminate()
        live.wait()


def test_clear_is_noop_when_absent(project_root):
    """No files present → no error (idempotent)."""
    lifecycle.clear_runtime_files(project_root)  # must not raise
    pid_p, port_p = _files(project_root)
    assert not pid_p.exists()
    assert not port_p.exists()


# --- : the finally clause must release the SOCKET before the FILES ---
#
# Defect (guard-6154, echo/cc-03 2026-09-06): Server.start()'s finally cleared
# the discovery files while the listening socket was still bound. serve_forever()
# returning does not mean the process is dying — it runs in a background thread,
# and server.stop() (the only server_close() caller) runs LATER in the main
# thread. Result: alive process + held port + no pid/port/parent.pid = the
# guard-5681 orphan, and on a pinned port one orphan wedges every later restart.

def _wait_published(project_root, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lifecycle.is_daemon_alive(project_root):
            return True
        time.sleep(0.01)
    return False


def test_finally_releases_listening_socket_before_clearing_files(project_root):
    """Normal exit: the port is genuinely re-bindable and the files are gone.

    Re-binding the exact port is the arbiter — an assertion that the files were
    removed says nothing about whether the socket was released, which is the
    half that manufactures the orphan.
    """
    import socket
    import threading
    from mind_api.src.server import Server

    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root), "daemon never published pid/port"
    port = lifecycle.read_port(project_root)

    srv._http.shutdown()          # make serve_forever() return -> finally runs
    t.join(timeout=5.0)
    assert not t.is_alive(), "server thread did not exit"

    pid_p, port_p = _files(project_root)
    assert not pid_p.exists() and not port_p.exists(), "files should be cleared"

    # THE POSITIVE CONTROL: the port must actually be free now.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))   # raises EADDRINUSE if still held
    finally:
        probe.close()


def test_runtime_files_retained_when_socket_release_fails(project_root):
    """THE NEW INVARIANT: if the socket cannot be confirmed released, the
    discovery files are KEPT so the process stays findable.

    An unreachable-but-findable daemon is recoverable — daemon-orphan-sweep.sh
    builds its keep-set from exactly these files. An unfindable one holding a
    pinned port is the total-work-stoppage class (guard-6154). If this
    assertion ever flips back to "cleared", the orphan factory is reopened.
    """
    import threading
    from mind_api.src.server import Server

    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root), "daemon never published pid/port"

    real_close = srv._http.server_close

    def _boom():
        raise OSError(9, "simulated close failure")

    srv._http.server_close = _boom
    try:
        srv._http.shutdown()      # serve_forever() returns -> finally runs
        t.join(timeout=5.0)
        assert not t.is_alive(), "server thread did not exit"

        pid_p, port_p = _files(project_root)
        assert pid_p.exists(), "pid file must be RETAINED when release is unconfirmed"
        assert port_p.exists(), "port file must be RETAINED when release is unconfirmed"
    finally:
        srv._http.server_close = real_close
        with contextlib.suppress(Exception):
            real_close()


# --- : a pid published by ANOTHER host is not ours to judge --------------
#
# Defect: on a state dir shared across hosts (a vessel mind-workspace on a network filesystem) the pid in
# daemon.pid can belong to a daemon on the PEER host. is_pid_alive() runs on THIS host and
# reads that daemon as dead, so every "stale -> clear" path deleted a live peer's files
# (spawn.log: "stale PID file ... cleaning up", 32 s after the peer started). daemon.host
# names the publishing host and its mtime is the heartbeat. Shell twin and the launcher
# gates: core/scripts/tests/test_daemon_foreign_host_hold.py.

PEER_HOST = "peer-host-g374159"


def _publish_as(project_root, host, age_seconds=0.0, pid=None):
    """The runtime files a daemon on `host` leaves, with its heartbeat `age_seconds` old.

    The pid is dead on THIS host unless given: that is exactly what the peer's live
    daemon looks like from here.
    """
    lifecycle.write_pid_and_port_atomic(
        project_root, _dead_pid() if pid is None else pid, 54321)
    marker = lifecycle.host_file(project_root)
    marker.write_text(host + "\n", encoding="utf-8")
    stamp = time.time() - age_seconds
    os.utime(marker, (stamp, stamp))
    return marker


def _all_four(pr):
    return (lifecycle.pid_file(pr), lifecycle.port_file(pr),
            lifecycle.parent_pid_file(pr), lifecycle.host_file(pr))


def test_publish_records_this_host(project_root):
    """The daemon names itself next to its pid: that is what a peer reads."""
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), 54321)

    assert lifecycle.host_file(project_root).read_text(encoding="utf-8").strip() \
        == socket.gethostname().strip().lower()
    assert lifecycle.read_host(project_root) == lifecycle.local_host_id(project_root)
    assert lifecycle.foreign_host_hold(project_root) is None   # our own marker holds nothing


def test_publish_writes_no_carriage_return(project_root):
    """Path.write_text writes CR LF on Windows, and _hook_eval.sh refuses a port with a CR on it ()."""
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), 54321, parent_pid=4242)

    assert lifecycle.port_file(project_root).read_bytes() == b"54321\n"
    for f in _all_four(project_root):
        assert b"\r" not in f.read_bytes(), f.name


def test_clear_preserves_a_live_peer_hosts_files(project_root):
    """THE REGRESSION: the peer's pid reads dead here, and its files must still survive."""
    _publish_as(project_root, PEER_HOST, age_seconds=5)

    assert lifecycle.foreign_host_hold(project_root) == PEER_HOST
    lifecycle.clear_runtime_files(project_root)

    pid_p, port_p = _files(project_root)
    assert pid_p.exists(), "a live peer host's pid file was deleted"
    assert port_p.exists(), "a live peer host's port file was deleted"
    assert lifecycle.host_file(project_root).exists()


def test_clear_still_removes_a_stale_same_host_pid_and_its_marker(project_root):
    """The other half of the outcome: a genuinely stale pid of THIS host is still cleaned."""
    lifecycle.write_pid_and_port_atomic(project_root, _dead_pid(), 54321)

    lifecycle.clear_runtime_files(project_root)

    for f in _all_four(project_root):
        assert not f.exists(), f"{f.name} survived a same-host stale clean"


def test_clear_takes_over_once_the_peers_heartbeat_has_lapsed(project_root):
    """Instance replacement: a terminated peer leaves files forever, they must not be held forever."""
    _publish_as(project_root, PEER_HOST, age_seconds=lifecycle.HOST_HOLD_SECONDS + 60)

    assert lifecycle.foreign_host_hold(project_root) is None
    lifecycle.clear_runtime_files(project_root)

    for f in _all_four(project_root):
        assert not f.exists(), f"{f.name} of a lapsed peer was held"


def test_hold_window_boundary(project_root):
    """Held strictly inside HOST_HOLD_SECONDS, released at it. `now` pins the clock."""
    marker = _publish_as(project_root, PEER_HOST)
    t0 = marker.stat().st_mtime

    assert lifecycle.foreign_host_hold(project_root, now=t0 + lifecycle.HOST_HOLD_SECONDS - 1) == PEER_HOST
    assert lifecycle.foreign_host_hold(project_root, now=t0 + lifecycle.HOST_HOLD_SECONDS) is None


def test_daemon_without_a_marker_keeps_the_old_behaviour(project_root):
    """Every daemon that predates the marker: a dead pid is stale, exactly as before."""
    lifecycle.write_pid_and_port_atomic(project_root, _dead_pid(), 54321)
    lifecycle.host_file(project_root).unlink()

    assert lifecycle.read_host(project_root) is None
    assert lifecycle.foreign_host_hold(project_root) is None
    lifecycle.clear_runtime_files(project_root)

    pid_p, port_p = _files(project_root)
    assert not pid_p.exists() and not port_p.exists()


def test_an_empty_marker_is_not_a_hold(project_root):
    """An empty or blank marker names nobody: do not hold on a file that says nothing."""
    marker = _publish_as(project_root, PEER_HOST)
    marker.write_text("  \n", encoding="utf-8")

    assert lifecycle.read_host(project_root) is None
    assert lifecycle.foreign_host_hold(project_root) is None


def test_host_comparison_ignores_case(project_root):
    """Windows hostnames are case-insensitive and the shell twin lowercases both sides."""
    marker = _publish_as(project_root, PEER_HOST)
    marker.write_text(lifecycle.local_host_id(project_root).upper() + "\n", encoding="utf-8")

    assert lifecycle.foreign_host_hold(project_root) is None


def test_heartbeat_refreshes_only_while_the_pid_file_names_this_process(project_root):
    """touch_host_marker keeps a live daemon visible and never refreshes a successor's marker."""
    marker = _publish_as(project_root, lifecycle.local_host_id(project_root), age_seconds=500, pid=os.getpid())
    lifecycle.touch_host_marker(project_root)
    assert time.time() - marker.stat().st_mtime < 30, "owner's heartbeat did not refresh the marker"

    other = os.getpid() + 1          # any pid that is not this process
    _publish_as(project_root, lifecycle.local_host_id(project_root), age_seconds=500, pid=other)
    before = marker.stat().st_mtime
    lifecycle.touch_host_marker(project_root)
    assert marker.stat().st_mtime == before, "a superseded daemon refreshed its successor's marker"


def test_real_server_publishes_the_marker_and_clears_it_on_exit(project_root):
    """End to end through Server.start(): publish writes daemon.host, the finally clause removes it."""
    import threading
    from mind_api.src.server import Server

    srv = Server(project_root=project_root, port=0)
    t = threading.Thread(target=srv.start, daemon=True)
    t.start()
    assert _wait_published(project_root), "daemon never published pid/port"
    assert lifecycle.read_host(project_root) == lifecycle.local_host_id(project_root)

    srv._http.shutdown()
    t.join(timeout=5.0)
    assert not t.is_alive(), "server thread did not exit"
    assert not lifecycle.host_file(project_root).exists(), "marker outlived its daemon"


# ─────────── 2026-12-02: a WSL guest is another host ───────────
#
# Defect: a WSL guest answers to its Windows host's nodename but has its own pid table and its own
# loopback. A launcher run in the guest (a bare `bash` from a native tool resolves to it) read a live
# native daemon's pid as dead and removed its pid and port files: the daemon kept serving, invisible to
# every wrapper. For a guest whose runtime dir is on a Windows drive, daemon.host now carries
# "<nodename>+wsl", so the foreign-host hold above covers the pair. Shell twin and the launcher gates:
# core/scripts/tests/test_daemon_foreign_host_hold.py.

NATIVE_NAME = socket.gethostname().strip().lower()
WSL2_KERNEL = "6.6.87.2-microsoft-standard-WSL2"


def _be_native(monkeypatch):
    monkeypatch.delattr(os, "uname", raising=False)


def _be_a_wsl_guest(monkeypatch, kernel=WSL2_KERNEL, on_windows_drive=True):
    """A tmp dir cannot be a /mnt/c path off WSL, so the drive test is stubbed; its pattern is pinned
    against the shell twin in test_daemon_foreign_host_hold.py."""
    monkeypatch.setattr(os, "uname", lambda: types.SimpleNamespace(release=kernel), raising=False)
    monkeypatch.setattr(lifecycle, "_on_windows_drive", lambda path: on_windows_drive)


@pytest.mark.parametrize("kernel,on_drive,expected", [
    (WSL2_KERNEL, True, NATIVE_NAME + "+wsl"),          # a WSL2 guest on a Windows drive
    ("4.4.0-19041-Microsoft", True, NATIVE_NAME + "+wsl"),  # a WSL1 guest prints a capital M
    (WSL2_KERNEL, False, NATIVE_NAME),                  # its own filesystem: alone there, name unchanged
    ("6.8.0-137-generic", True, NATIVE_NAME),           # a kernel that does not name Microsoft is no guest
    (None, True, NATIVE_NAME),                          # native Windows has no os.uname at all
], ids=["wsl2-on-drive", "wsl1-on-drive", "wsl-own-filesystem", "linux-not-a-guest", "native"])
def test_only_a_wsl_guest_on_a_windows_drive_is_qualified(project_root, monkeypatch, kernel, on_drive, expected):
    if kernel is None:
        _be_native(monkeypatch)
    else:
        _be_a_wsl_guest(monkeypatch, kernel=kernel, on_windows_drive=on_drive)
    assert lifecycle.local_host_id(project_root) == expected


def test_a_wsl_guest_leaves_a_live_native_daemons_files_alone(project_root, monkeypatch):
    """THE 2026-12 LOSS. A native daemon's marker names the bare nodename. From the guest its pid is dead
    and its port refuses, which is what clear_runtime_files used to act on."""
    _publish_as(project_root, NATIVE_NAME, age_seconds=5)
    _be_a_wsl_guest(monkeypatch)

    assert lifecycle.foreign_host_hold(project_root) == NATIVE_NAME
    lifecycle.clear_runtime_files(project_root)

    for f in (lifecycle.pid_file(project_root), lifecycle.port_file(project_root), lifecycle.host_file(project_root)):
        assert f.exists(), f"{f.name} of a live native daemon was removed from the guest"


def test_a_native_launcher_leaves_a_wsl_guests_files_alone(project_root, monkeypatch):
    """The other direction: a guest's daemon is as invisible to a native launcher as a native one is to the guest."""
    _publish_as(project_root, NATIVE_NAME + "+wsl", age_seconds=5)
    _be_native(monkeypatch)

    assert lifecycle.foreign_host_hold(project_root) == NATIVE_NAME + "+wsl"
    lifecycle.clear_runtime_files(project_root)

    for f in (lifecycle.pid_file(project_root), lifecycle.port_file(project_root), lifecycle.host_file(project_root)):
        assert f.exists(), f"{f.name} of a live guest daemon was removed from the native side"


def test_a_wsl_guest_still_owns_its_own_files(project_root, monkeypatch):
    """No self-lockout: a guest daemon publishes the qualified name and holds nothing against itself."""
    _be_a_wsl_guest(monkeypatch)
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), 54321)

    assert lifecycle.read_host(project_root) == NATIVE_NAME + "+wsl"
    assert lifecycle.foreign_host_hold(project_root) is None
    lifecycle.clear_runtime_files(project_root)
    assert not lifecycle.pid_file(project_root).exists(), "the guest's own pid file was held against it"


# ─────────── : a pair that no daemon will ever clear ───────────
#
# Defect: a vessel that ends without a graceful stop leaves its pair on the shared
# filesystem, and is_daemon_alive() reads it as LIVE whenever its pid merely exists here.
# Under the vessel's PID-namespace seal every daemon runs as pid 2, so the recorded pid is
# the very start that reads it, and mind-api@ refused every boot (fileworld-smoke and
# arc-agi-3 on DEV, a production env 13 boots in a row). stale_pair_reason() is the start
# guard's proof that a pair names no live daemon.

LAPSED = lifecycle.HOST_HOLD_SECONDS + 60


def test_stale_pair_own_pid_is_the_sealed_vessel_shape(project_root, monkeypatch):
    """The measured shape: daemon.pid 2 from this host, and this start is itself pid 2."""
    lifecycle.write_pid_and_port_atomic(project_root, 2, 46581)
    monkeypatch.setattr(lifecycle.os, "getpid", lambda: 2)

    assert lifecycle.stale_pair_reason(project_root) == "own-pid"


def test_stale_pair_pid2_left_by_another_host(project_root):
    """What the NEXT instance finds: pid 2 published by a host whose heartbeat lapsed."""
    _publish_as(project_root, PEER_HOST, age_seconds=LAPSED, pid=2)

    assert lifecycle.stale_pair_reason(project_root) == "foreign-host-lapsed"


def test_stale_pair_never_probes_a_lapsed_peers_pid(project_root):
    """The peer's pid names a process alive HERE, and the pair is still stale."""
    _publish_as(project_root, PEER_HOST, age_seconds=LAPSED, pid=os.getpid())

    assert lifecycle.is_daemon_alive(project_root), "precondition: the pid exists on this host"
    assert lifecycle.stale_pair_reason(project_root) == "foreign-host-lapsed"


def test_stale_pair_leaves_a_held_peer_alone_even_at_its_own_pid(project_root):
    """The held check runs BEFORE the pid comparison: two hosts can both start at pid 2."""
    _publish_as(project_root, PEER_HOST, age_seconds=5, pid=os.getpid())

    assert lifecycle.stale_pair_reason(project_root) is None


def test_stale_pair_own_pid_from_before_the_marker(project_root):
    """A pair published before daemon.host existed is still provably not a live daemon."""
    lifecycle.write_pid_and_port_atomic(project_root, os.getpid(), 54321)
    lifecycle.host_file(project_root).unlink()

    assert lifecycle.stale_pair_reason(project_root) == "own-pid"


def test_stale_pair_positive_control_another_live_process_of_this_host(project_root, tmp_path_factory, monkeypatch):
    """A pair naming another live daemon of this home is not provably stale: the refusal stands, also
    while it doesn't answer, when the home is reached by way of a link, and where nobody can tell its folder."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "mind_api.src"], cwd=project_root)
    try:
        lifecycle.write_pid_and_port_atomic(project_root, child.pid, 54321)
        assert lifecycle.is_daemon_alive(project_root)
        assert lifecycle.stale_pair_reason(project_root) is None
        if os.name != "nt":
            link = tmp_path_factory.mktemp("by") / "link"
            link.symlink_to(project_root)
            assert lifecycle.stale_pair_reason(link) is None
        def unreadable(*_paths):
            raise PermissionError
        monkeypatch.setattr(lifecycle.os.path, "samefile", unreadable)
        assert lifecycle.stale_pair_reason(project_root) is None
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the folder of a program is read from /proc")
@pytest.mark.parametrize("marker", ["this-host", "none"])
@pytest.mark.parametrize("answers, stale", [(None, True), ("this-homes-daemon", False), ("it-wants-a-token", False),
                                            ("another-homes-daemon", True), ("a-daemon-with-another-number", True), ("a-web-server", True)])
@pytest.mark.parametrize("whose", ["any-program", "another-homes-daemon", "ended-daemon"])
def test_stale_pair_whose_number_another_program_has_now(project_root, tmp_path_factory, marker, answers, stale, whose):
    """After a reboot the machine has its old name, and the number can be any program's: that pair is stale. Homes
    on one machine start together, so it is easily the daemon of another one. Seen from a sealed unit, the number of
    a live daemon in another unit is some program of its own too. That daemon answers on its port, and the refusal
    stands. But the port can be somebody else's by now as well: that program doesn't answer for this home."""
    name = [] if whose == "any-program" else ["mind_api.src"]
    program = subprocess.Popen([sys.executable, "-c", "import time; print(flush=True); time.sleep(60)", *name],
                               cwd=tmp_path_factory.mktemp("neighbour") if whose == "another-homes-daemon" else project_root,
                               stdout=subprocess.PIPE)
    program.stdout.readline()  # before it runs, its command line can read empty
    if whose == "ended-daemon":  # and nobody has waited for it: it still has its number
        program.kill()
        os.waitid(os.P_PID, program.pid, os.WEXITED | os.WNOWAIT)
    said = {"this-homes-daemon": (200, b'{"ok": true, "pid": %d}' % program.pid), "it-wants-a-token": (401, b"{}"), "another-homes-daemon": (421, b"{}"),
            "a-daemon-with-another-number": (200, b'{"ok": true, "pid": 1}'), "a-web-server": (200, b"<p>The ferry leaves at noon.</p>")}

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            status, body = said[answers] if self.headers["X-Mind-Home"] == str(project_root) else (500, b"")
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
    if answers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    else:
        server.server_close()
    try:
        lifecycle.write_pid_and_port_atomic(project_root, program.pid, server.server_port)
        if marker == "none":
            lifecycle.host_file(project_root).unlink()
        assert lifecycle.is_daemon_alive(project_root), "precondition: the number exists here"
        assert lifecycle.stale_pair_reason(project_root) == ("other-program" if stale else None)
    finally:
        program.kill()
        program.communicate()
        if answers:
            server.shutdown()
            server.server_close()


@pytest.mark.parametrize("does", ["it streams for ever", "its first lines never end", "it sends on to another address"])
def test_what_has_the_old_port_by_now_gets_no_hold_of_the_start(project_root, monkeypatch, does):
    """The question whether this home's daemon answers there carries the home's token. It is asked before every start
    over an old pair: it has to come to an end, and may not follow anybody."""
    monkeypatch.setenv("MIND_API_TOKEN", "of-this-home")
    seen, over = [], threading.Event()

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.path)
            if does == "it streams for ever":
                self.send_response(200)
                self.end_headers()
                with contextlib.suppress(OSError):
                    while not over.wait(0.001):
                        self.wfile.write(b"The ferry leaves at noon.\n")
            elif does == "its first lines never end":
                with contextlib.suppress(OSError):
                    self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                    while not over.wait(0.001):
                        self.wfile.write(b"X-Ferry: at noon\r\n")
            else:
                self.send_response(302 if self.path == "/v1/admin/health" else 200)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/elsewhere")
                self.end_headers()

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        lifecycle.write_pid_and_port_atomic(project_root, _dead_pid(), server.server_port)
        said = []
        asking = threading.Thread(target=lambda: said.append(lifecycle.published_health(project_root)), daemon=True)
        asking.start()
        asking.join(20)
        assert said == [(302, None) if does == "it sends on to another address" else (200, None)], (said, seen)
        assert seen == ["/v1/admin/health"], seen
    finally:
        over.set()
        server.shutdown()
        server.server_close()


def test_the_answer_on_the_old_port_is_read_to_its_end_and_not_without_end(project_root):
    """It can come in pieces. And what has the port by now can send as fast as it likes: that isn't all kept."""
    sent = []

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            said = [b'{"ok": true, ', b'"pid": ', b"4321}"] if len(sent) == 0 else [b" " * (1 << 16)] * 1024
            sent.append(0)
            self.send_response(200)
            self.end_headers()
            with contextlib.suppress(OSError):
                for piece in said:
                    self.wfile.write(piece)
                    self.wfile.flush()
                    sent[-1] += len(piece)
                    if len(said) == 3:
                        time.sleep(0.1)

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    server.daemon_threads = False  # so that server_close waits for the answers to end
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        lifecycle.write_pid_and_port_atomic(project_root, _dead_pid(), server.server_port)
        assert lifecycle.published_health(project_root) == (200, 4321)
        assert lifecycle.published_health(project_root, timeout=60) == (200, None)  # so that only the size can end it
    finally:
        server.shutdown()
        server.server_close()
    assert sent[1] < 1 << 25, f"{sent[1] >> 20} of 64 MiB went out"


def test_stale_pair_without_a_pair(project_root):
    assert lifecycle.stale_pair_reason(project_root) is None


def _daemon_log_events(rt: Path) -> list:
    log = rt / "daemon.log"
    if not log.exists():
        return []
    events = []
    for line in log.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(ValueError):
            events.append(json.loads(line))
    return events


def _published_daemon_alive(repo) -> bool:
    """True when THIS box publishes a live daemon pair for `repo` ().

    Reads daemon.pid/port from the default runtime dir and probes the pid with
    `lifecycle.is_daemon_alive`, whose Windows path (ctypes OpenProcess, WMI
    fallback) works on every platform. `find_unreferenced_daemon_pids` cannot
    answer this question on native Windows: `ps -ww -eo pid=,args=` exits 1 there
    (measured 2026-12-03, desktop-host) and the census is fail-open (guard-1562),
    so its [] was read as "no daemon serves this root" beside a live one and this
    test FAILED instead of skipping. The autouse `_ambient_runtime_dir_unset`
    fixture has already removed RUNTIME_DIR by the time a test body runs, so this
    reads the box's default runtime dir, not the test's private one.
    """
    return lifecycle.is_daemon_alive(Path(repo))


@pytest.mark.daemon_integration
def test_start_guard_starts_over_a_stale_pair_and_still_refuses_a_live_daemon(tmp_path, monkeypatch):
    """End to end through `python -m mind_api.src` in a private RUNTIME_DIR.

    1. The pair a terminated peer left (its pid names a process alive HERE) no longer
       refuses the start: the daemon logs stale-pair-ignored, then started.
    2. Positive control, same test: a second start beside that LIVE daemon still refuses.
    """
    repo = Path(lifecycle.__file__).resolve().parents[2]
    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    # Skip when this box publishes a live daemon for the repo root: the start's
    # unreferenced-daemon census refuses before the stale-pair branch is reached.
    # The published-pair probe works on native Windows, where the census cannot
    # (: the test failed there beside a live daemon because the census
    # was blind); the census stays in the condition for a root whose daemon.pid is
    # missing or stale beside a live daemon, which the pair probe cannot see.
    if _published_daemon_alive(repo) or lifecycle.find_unreferenced_daemon_pids(repo):
        pytest.skip("a live daemon serves this repo root on this box, so the start's "
                    "unreferenced-daemon census refuses before the stale-pair branch is reached")
    _publish_as(repo, PEER_HOST, age_seconds=LAPSED, pid=os.getpid())   # lands in rt

    env = dict(os.environ)
    env["RUNTIME_DIR"] = str(rt)
    env["STORAGE_BACKEND"] = "local"          # guard-955
    for name in ("WORLD_PATH", "META_PATH"):
        d = tmp_path / name.lower()
        d.mkdir()
        env[name] = str(d)
    cmd = [sys.executable, "-m", "mind_api.src", "--port", "0"]
    err_path = tmp_path / "first.stderr"
    with open(err_path, "w", encoding="utf-8") as err:
        first = subprocess.Popen(cmd, cwd=repo, env=env, stdout=subprocess.DEVNULL, stderr=err)
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and first.poll() is None:
            if any(e.get("event") == "started" for e in _daemon_log_events(rt)):
                break
            time.sleep(0.2)
        events = _daemon_log_events(rt)
        names = [e.get("event") for e in events]
        assert "started" in names, (f"the start never published; daemon.log events: {names}; "
                                    f"stderr tail: {err_path.read_text(encoding='utf-8')[-2000:]}")
        assert "start-refused" not in names, f"a stale pair still refused the start: {events}"
        ignored = [e for e in events if e.get("event") == "stale-pair-ignored"]
        assert ignored and ignored[0].get("reason") == "foreign-host-lapsed", events

        second = subprocess.run(cmd, cwd=repo, env=env, capture_output=True,
                                text=True, timeout=90)
        assert second.returncode == 2, second.stderr[-2000:]
        refused = [e for e in _daemon_log_events(rt) if e.get("event") == "start-refused"]
        assert refused and refused[-1].get("reason") == "already-running", refused
    finally:
        first.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            first.wait(timeout=15)
        if first.poll() is None:
            first.kill()
            first.wait()


# ── : the two pid-from-a-shared-pid-file holes ────────────────────

def test_a_held_foreign_pair_is_not_overwritten_by_a_publish(tmp_path, monkeypatch):
    """Hole A (publish write, lifecycle.write_pid_and_port_atomic): a peer's live
    daemon publishes a pid from its own pid space. That pid reads dead on this host,
    so the start guard's `alive` check is False and `stale_pair_reason` returns None
    for a HELD foreign marker (it is not ours to judge) — the guard falls through to
    bind and `write_pid_and_port_atomic`, which OVERWRITES the peer's pid/port/host
    files with this start's. The publish write is the last link of that fall-through
    and the one place the overwrite is certain: while daemon.host names a host whose
    heartbeat is fresh, it must leave the held peer's files alone.

    Pre-fix this fails: the write republishes the peer's files under this host's
    pid/port/host — exactly the overwrite the hold is meant to prevent.
    """
    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(rt))

    # The peer publishes ITS pid (dead here) and a fresh heartbeat.
    _publish_as(rt, PEER_HOST, age_seconds=5)
    peer_pid = lifecycle.read_pid(rt)
    assert lifecycle.foreign_host_hold(rt) == PEER_HOST
    assert not lifecycle.is_pid_alive(peer_pid), "the peer's pid must read dead on this host"

    # The start guard's fall-through reaches the publish write. Over a HELD foreign
    # pair it must not republish: the peer's files are not this host's to overwrite.
    lifecycle.write_pid_and_port_atomic(rt, os.getpid(), 12345)

    assert lifecycle.read_pid(rt) == peer_pid, (
        "the held peer's pid file was overwritten by the publish")
    assert lifecycle.read_host(rt) == PEER_HOST, (
        "the held peer's host marker was overwritten by the publish")
    assert lifecycle.read_port(rt) == 54321, (
        "the held peer's port file was overwritten by the publish")


def test_supersession_poll_does_not_exit_on_a_foreign_holders_pid(project_root):
    """Hole B (supersession poll, __main__.py): the idle poll exits this daemon when
    the pid file names a DIFFERENT, locally-alive process. When daemon.host names a
    foreign host that still holds the files, that pid belongs to the peer's pid
    space — a local process wearing the same number is a collision, not a
    successor. The poll must not exit while a foreign host holds the files.

    Pre-fix this fails: the poll's condition (owner != getpid and is_pid_alive(owner))
    has no foreign-host check, so a local sleeping child wearing the peer's pid
    number reads as a live successor and the daemon exits itself.
    """
    from mind_api.src.__main__ import superseded_by_live_pid

    # A local process the peer's pid number could collide with: alive on this host.
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert lifecycle.is_pid_alive(sleeper.pid)

        # The peer publishes ITS pid number; here it happens to name the sleeper.
        _publish_as(project_root, PEER_HOST, age_seconds=5, pid=sleeper.pid)
        assert lifecycle.foreign_host_hold(project_root) == PEER_HOST

        owner = lifecycle.read_pid(project_root)
        assert owner == sleeper.pid and owner != os.getpid()

        # The poll's exit decision, via the production function. A foreign host
        # holds the files, so this daemon keeps serving: no supersession.
        assert superseded_by_live_pid(project_root) is None, (
            "the supersession poll would exit a live daemon on a foreign holder's pid")
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=10)


def test_supersession_poll_still_exits_on_a_live_local_successor(project_root):
    """Positive control for Hole B's fix: a DIFFERENT, locally-alive process that is
    NOT a foreign holder still supersedes — the daemon exits. The foreign-host check
    must not disable the supersession poll on this host's own successor."""
    from mind_api.src.__main__ import superseded_by_live_pid

    # Publish this host's own pid (not a foreign holder) naming a live local process.
    successor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        lifecycle.write_pid_and_port_atomic(project_root, successor.pid, 54321)
        assert lifecycle.foreign_host_hold(project_root) is None
        assert lifecycle.is_pid_alive(successor.pid)

        # A same-host live successor still supersedes: the daemon exits.
        assert superseded_by_live_pid(project_root) == successor.pid
    finally:
        successor.terminate()
        successor.wait(timeout=10)


@pytest.mark.parametrize("who_answers, lives", [
    ("the successor", True), ("the successor, on another machine", False), ("a daemon with another number", False),
    ("another home's daemon", False), ("another program", False), ("nobody", False)])
def test_a_successor_in_another_pid_namespace_is_known_by_its_port(project_root, monkeypatch, who_answers, lives):
    """Under the PID-namespace seal the daemon and the agent's commands count their processes each for themselves. A
    successor that a command started has a number that names nothing here. The old daemon took it for a dead one: it
    served on beside it for good, and once it did stop, it deleted the successor's files, so that for a quarter of a
    minute no command found the daemon."""
    from mind_api.src.__main__ import superseded_by_live_pid
    home, pid, asked = project_root / "\u5bb6", _dead_pid(), set()
    says = {"a daemon with another number": (200, {"ok": True, "pid": pid + 1}), "another program": (200, ["hello"]),
            "another home's daemon": (421, {"error": "home_copied", "pid": pid})}.get(who_answers, (200, {"ok": True, "pid": pid}))

    class Daemon(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.add((self.path, self.headers["X-Mind-Home"].encode("latin-1"), self.headers["Authorization"]))
            self.send_response(says[0])
            self.end_headers()
            self.wfile.write(json.dumps(says[1]).encode())

        def log_message(self, *_args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Daemon)
    monkeypatch.setenv("MIND_API_TOKEN", "a-token")
    (home / "mind_api" / "state").mkdir(parents=True)
    lifecycle.write_pid_and_port_atomic(home, pid, server.server_port)
    held = "another machine" in who_answers
    if held:
        lifecycle.host_file(home).write_text(PEER_HOST + "\n")
    if who_answers == "nobody":
        server.server_close()
    else:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert superseded_by_live_pid(home) == (pid if lives else None)
        lifecycle.clear_runtime_files(home)
        assert lifecycle.read_pid(home) == (pid if lives or held else None)
    finally:
        if who_answers != "nobody":
            server.shutdown()
            server.server_close()
    assert asked == (set() if held or who_answers == "nobody" else {("/v1/admin/health", os.fsencode(home), "Bearer a-token")})


@pytest.mark.skipif(os.name != "nt", reason="only on Windows does Git Bash name a home /c/...")  # not beside its siblings: that file is skipped on Windows
def test_a_copy_that_git_bash_names_is_a_copy_on_windows(tmp_path):
    home, copy = tmp_path / "mind", tmp_path / "trial"
    for folder in (home, copy):
        (folder / "mind_api" / "state").mkdir(parents=True)
        (folder / "mind_api" / "state" / "daemon.port").write_text("8700")
    for folder, copied in ((copy, True), (home, False)):
        drive, rest = folder.as_posix().split(":", 1)
        assert lifecycle.home_copied(f"/{drive.lower()}{rest}", home) is copied
