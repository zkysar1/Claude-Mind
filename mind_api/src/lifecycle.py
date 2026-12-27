"""Daemon lifecycle helpers: atomic PID/port files, liveness probe, free-port pick.

The "is the daemon ready" contract: BOTH `daemon.pid` AND `daemon.port` exist
AND the PID is alive AND a TCP connection to the port succeeds. The wrapper
side uses just file presence + the curl probe; the kill-by-PID recovery path
uses is_pid_alive.

Atomicity is via temp + os.replace, which is atomic on POSIX and on NTFS/Win32
since Windows Vista. This matters when one session bounces the daemon while
another's first call observes the port-file mid-write.
"""
from __future__ import annotations

import contextlib
import errno
import os
import re
import socket
import time
from pathlib import Path
from typing import Optional

from .agent_paths import assert_not_cruft


# --- File locations --------------------------------------------------------
# All under PROJECT_ROOT/mind_api/state/ — gitignored, per-repo. One daemon per
# repo (Decision 2 in the handoff). Different machines / repos get different
# dirs. Plan v1 step 2.4 (2026-05-19): relocated from PROJECT_ROOT/.runtime
# to PROJECT_ROOT/mind_api/state as part of the daemon/ consolidation. See the
# daemon-only-architecture.md tree node "Phase 2" section.

def checkout_deleted() -> bool:
    """True when the directory this process was started in, its checkout, has been deleted.

    It asks the process and not the path: a new worktree at the same path is another directory,
    and a daemon of the old one must not adopt it. Only a POSIX system can delete the directory
    of a running process. Any other error reads False, so an unreadable answer stops nothing.
    """
    try:
        os.getcwd()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


# The home this process serves, set by main(): an open descriptor on the directory, and its path.
_home: "Optional[tuple[int, Path]]" = None


def hold_home(project_root: Path) -> None:
    """Remember which directory this process serves, so that home_moved() can tell when it moves.

    The open descriptor stays on the directory itself, whatever its path becomes. Windows opens
    no directory this way, and does not rename one that is a running process's directory.
    """
    global _home
    try:
        _home = (os.open(project_root, os.O_RDONLY), project_root)
    except OSError:
        _home = None


def home_moved() -> bool:
    """True when the path of this process's home leads to another directory, or to none.

    The stores are absolute paths. After "mv mind my-mind" the daemon found nothing at them: it
    answered every question with an empty store, and put new lessons into a folder it made at the
    old path. Any other error reads False, so an unreadable answer stops nothing.
    """
    if _home is None:
        return False
    try:
        return not os.path.samestat(os.fstat(_home[0]), os.stat(_home[1]))
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False


def _from_git_bash(path: str) -> str:
    """/c/Users/me, as Git Bash names a folder on Windows, in the form that Windows knows: c:/Users/me."""
    return re.sub(r"^/([A-Za-z])(?=/)", r"\1:", path)


# The copies that this process has refused, by the (device, inode) of their directories.
_copies: "set[tuple[int, int]]" = set()


def home_copied(named: str, project_root: Path) -> bool:
    """True when `named`, the home that a request says it comes from, is a copy of this one: it has
    a daemon.port of its own, and that names this daemon.

    "cp -a" brings the file along, so a lesson written in the copy landed in the original, with
    rc 0. A git worktree is no copy: whoever gave it that file, as a link or by hand (guard-5702),
    wants this daemon. What cannot be read or means nothing here (another machine's path) is
    served as before.

    A copy that was refused stays refused: it starts a daemon of its own, which replaces that file
    while commands that had read it are still on their way here.
    """
    try:
        named = os.fsdecode(named.encode("latin-1"))  # http.server reads a header's bytes as latin-1
        home = Path(_from_git_bash(named) if os.name == "nt" else named)
        if home.samefile(project_root) or (home / ".git").is_file():  # a worktree's .git is a file
            return False
        st = home.stat()
        theirs, mine = home / "mind_api" / "state" / "daemon.port", port_file(project_root)
        try:
            if theirs.samefile(mine):
                return False
            if theirs.read_bytes().strip() == mine.read_bytes().strip():
                _copies.add((st.st_dev, st.st_ino))
        except FileNotFoundError:
            pass  # its own daemon is starting
        return (st.st_dev, st.st_ino) in _copies
    except (OSError, ValueError):
        return False


def runtime_dir(project_root: Path) -> Path:
    """Return the runtime state directory. Creates it if missing, unless this process's
    checkout was deleted or moved: the folder would bring the checkout's root back, and the
    next git worktree add at that path fails on it (rb-103423).

    Honors RUNTIME_DIR (B16): an absolute override points the daemon's
    runtime files (daemon.pid/port/parent.pid, logs) at an ISOLATED directory so
    a subprocess-spawning daemon-integration test never hijacks the live daemon's
    PROJECT_ROOT/mind_api/state — the daemon-storm failure mode where two daemons
    fight over daemon.port (2026-05-31). Unset (the production default) ->
    PROJECT_ROOT/mind_api/state, byte-identical to prior behavior, so the override
    is dormant for the live daemon. Same env contract as
    core/scripts/owncloud_sync.py and mind-api-start.sh's RT_DIR."""
    override = os.environ.get("RUNTIME_DIR")
    d = Path(override) if override else (project_root / "mind_api" / "state")
    if checkout_deleted() or home_moved():
        return d
    assert_not_cruft(d, "mkdir (runtime_dir)")
    d.mkdir(parents=True, exist_ok=True)
    return d


def pid_file(project_root: Path) -> Path:
    return runtime_dir(project_root) / "daemon.pid"


def port_file(project_root: Path) -> Path:
    return runtime_dir(project_root) / "daemon.port"


def parent_pid_file(project_root: Path) -> Path:
    # Stores the py.exe launcher PID (Windows) or shell PID (POSIX) — the
    # PROCESS PARENT of the daemon at startup, as reported by os.getppid().
    # Read by kill paths so they can force-kill the parent without a
    # Win32 Get-CimInstance.ParentProcessId lookup (which silently no-ops
    # when the child has already exited — the root cause of 's
    # 17% kill-failure rate). The kill path still does a CommandLine
    # sanity check on the PID before Stop-Process to guard against PID
    # reuse.
    return runtime_dir(project_root) / "daemon.parent.pid"


def host_file(project_root: Path) -> Path:
    # : the HOST that published daemon.pid, written by that daemon. A pid only
    # means something on the host that owns it: on a state dir shared across hosts (a
    # vessel mind-workspace on a network filesystem) every `kill -0` / is_pid_alive on THIS host reads a
    # peer host's live daemon as dead. The file's MTIME is the daemon's heartbeat
    # (touch_host_marker), so one file says both whose pid it is and whether that host
    # is still serving. core/scripts/_daemon_host_hold.sh is the shell twin of
    # foreign_host_hold below.
    return runtime_dir(project_root) / "daemon.host"


def daemon_log(project_root: Path) -> Path:
    return runtime_dir(project_root) / "daemon.log"


def access_log(project_root: Path) -> Path:
    return runtime_dir(project_root) / "access.log"


def declaration_file(project_root: Path) -> Path:
    """The daemon's resolved-config declaration, PERSISTED outside any log cap.

    g-378-17874: the startup declaration (``[runtime] resolved STORAGE_BACKEND=...``)
    is printed to stderr, which lands in spawn.log — and spawn.log is capped by
    cap_log_file (10 MiB / last-2000-lines). fleet-config-parity's collector greps
    the log tail for that line, so a busy node whose log fills past the declaration
    reads `resolved-nolog` and files a FALSE drift goal (measured on a peer box
    2026-12-09: 95% of spawn.log was sync tripwire WARNs, ~12 lines/min). This
    file holds the same three keys as KEY=value lines, written atomically at every
    daemon start. cap_log_file NEVER touches it (it caps only the paths its callers
    pass: spawn.log, sessionstart logs), so the declaration survives every log
    truncation until the next restart.
    """
    return runtime_dir(project_root) / "daemon-declaration.env"


def write_declaration(project_root: Path, **fields: object) -> None:
    """Persist the resolved STORAGE_BACKEND/ENVIRONMENT_ID/MACHINE_ID declaration.

    Same never-raises posture as log_event: a declaration write must not be able
    to kill a daemon start. Atomic via _atomic_write_text so a concurrent reader
    (the parity collector over ssh) never sees a half-written file.
    """
    try:
        lines = ["# daemon-declaration.env — written by mind_api daemon start (g-378-17874)",
                 "DECLARED_AT=%s" % time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())]
        for k in ("STORAGE_BACKEND", "ENVIRONMENT_ID", "MACHINE_ID"):
            lines.append("%s=%s" % (k, fields.get(k, "<unset>")))
        _atomic_write_text(declaration_file(project_root), "\n".join(lines) + "\n")
    except Exception:  # noqa: BLE001 — never-raises contract, same as log_event
        pass


# --- Atomic writes ---------------------------------------------------------

def _atomic_write_text(target: Path, content: str) -> None:
    """Write `content` to `target` atomically via temp + os.replace.

    os.replace is atomic on POSIX and on NTFS since Vista. The temp file
    lives in the same directory so the rename stays within one filesystem.
    Written as bytes: Path.write_text writes CR LF on Windows, and
    _hook_eval.sh refuses a port with a CR on it (guard-1688, g-115-14502).
    """
    assert_not_cruft(target.parent, "mkdir (_atomic_write_text)")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(content.encode("utf-8"))
    os.replace(tmp, target)


def write_pid_and_port_atomic(project_root: Path, pid: int, port: int,
                              parent_pid: Optional[int] = None) -> None:
    """Write PID, PORT, host-marker, and (optionally) parent-PID files atomically.

    Order matters: write port FIRST, then parent_pid, then PID. is_daemon_alive()
    requires BOTH port + pid files to exist before reading PID — port-first
    means a partial publish (port written, PID not yet) is seen as "not alive"
    rather than "alive but at an unknown PID." The parent_pid file is written
    between port and PID so by the time PID is published (and is_daemon_alive
    starts returning True), parent_pid is also already on disk for the kill
    path to read.

    parent_pid==None or parent_pid<=0 is treated as "no parent to track" and
    the parent.pid file is removed (so a recycle path doesn't read a stale
    value from a prior daemon). Callers on Windows should pass os.getppid()
    (the py.exe launcher); callers running the daemon foreground in a
    debugger / pytest may pass None.

    g-374-1152 (Hole A): a file published by ANOTHER host whose daemon is still
    heartbeating is not ours to republish. Without this guard the start path's
    fall-through (a held foreign pid reads dead here, so is_daemon_alive is
    False and stale_pair_reason returns None) reaches this write and overwrites
    the live peer's pid/port/host files — the exact overwrite foreign_host_hold
    exists to prevent (same invariant clear_runtime_files guards on the exit
    path). A held pair is left byte-for-byte untouched.
    """
    if foreign_host_hold(project_root) is not None:
        return
    _atomic_write_text(port_file(project_root), f"{port}\n")
    if parent_pid is not None and parent_pid > 0:
        _atomic_write_text(parent_pid_file(project_root), f"{parent_pid}\n")
    else:
        with contextlib.suppress(FileNotFoundError):
            parent_pid_file(project_root).unlink()
    # : the host marker goes BEFORE the pid, like the parent pid: by the time the
    # pid is published (and is_daemon_alive starts returning True) the file saying whose
    # pid it is is already on disk, so no reader sees a pid without its owner.
    _atomic_write_text(host_file(project_root), f"{local_host_id(project_root)}\n")
    _atomic_write_text(pid_file(project_root), f"{pid}\n")


# : another host's daemon counts as LIVE while daemon.host is younger than this.
# The daemon touches it every __main__._SUPERSEDE_CHECK_SECONDS (10 s); 120 s tolerates a
# dozen missed ticks plus NFS attribute-cache lag. core/scripts/_daemon_host_hold.sh
# carries the same number as _DHH_HOLD_SECONDS; test_daemon_foreign_host_hold pins the pair.
HOST_HOLD_SECONDS = 120


# A WSL guest answers to the nodename of the Windows host it runs on. daemon.host tells the two
# apart (local_host_id), but only where they can share a directory: a Windows drive mounted into
# the guest, /mnt/c/... or /mnt/d/...
_WINDOWS_DRIVE_MOUNT = re.compile(r"^/mnt/[a-z]/", re.IGNORECASE)


def _is_wsl_guest() -> bool:
    """True inside a WSL guest: its kernel release names Microsoft ("microsoft-standard-WSL2",
    "Microsoft" on WSL1). os.uname does not exist on native Windows."""
    uname = getattr(os, "uname", None)
    return uname is not None and "microsoft" in uname().release.lower()


def _on_windows_drive(path: "str | Path") -> bool:
    """True for a path on a Windows drive mounted into a WSL guest. The path is tested as given, like
    _dhh_windows_drive_path in core/scripts/_daemon_host_hold.sh, which test_daemon_foreign_host_hold pins to this."""
    return _WINDOWS_DRIVE_MOUNT.match(str(path).replace("\\", "/")) is not None


def local_host_id(project_root: Path) -> str:
    """This host as daemon.host records it: the kernel nodename, lowercased.

    A WSL guest has its Windows host's nodename but its own pid table and its own loopback: a native
    daemon's pid names nothing in the guest and its port refuses, so a launcher run in the guest read
    a live native daemon as dead and removed its files (measured 2026-12-02). The guest therefore
    counts as ANOTHER host, "<nodename>+wsl" ("+" is never part of a hostname), wherever the runtime
    dir is on a Windows drive: the one place a native process can be working in the same directory. A
    guest whose state is on its own filesystem is alone there and keeps the bare name, so a box that
    lives wholly in WSL is unchanged. _daemon_host_hold.sh computes the same string for the launchers.
    """
    name = socket.gethostname().strip().lower()
    if _is_wsl_guest() and _on_windows_drive(runtime_dir(project_root)):
        return name + "+wsl"
    return name


def read_host(project_root: Path) -> Optional[str]:
    """The host named in daemon.host, or None (absent, empty or unreadable)."""
    try:
        text = host_file(project_root).read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def foreign_host_hold(project_root: Path, now: Optional[float] = None) -> Optional[str]:
    """The OTHER host whose daemon still holds these runtime files, else None.

    daemon.host names the host that published daemon.pid and its mtime is that daemon's
    heartbeat. Held = another host AND refreshed within HOST_HOLD_SECONDS. No marker
    (every daemon that predates it), an empty one, or one naming this host is None:
    behaviour unchanged. A foreign marker whose heartbeat has lapsed is None too (that
    daemon is gone), though its pid is still not ours to probe or signal, which is the
    extra `stale` state the shell twin gives the launchers.
    """
    recorded = read_host(project_root)
    if recorded is None or recorded == local_host_id(project_root):
        return None
    try:
        age = (time.time() if now is None else now) - host_file(project_root).stat().st_mtime
    except OSError:
        return None
    return recorded if age < HOST_HOLD_SECONDS else None


def touch_host_marker(project_root: Path) -> None:
    """Heartbeat: refresh daemon.host while daemon.pid still names this process.

    Called from the daemon main loop. The pid check keeps a superseded daemon from
    refreshing its successor's marker. Best effort: a failed touch only ages the
    heartbeat, and a lapsed heartbeat degrades to the pre-marker behaviour.
    """
    if read_pid(project_root) != os.getpid():
        return
    with contextlib.suppress(OSError):
        os.utime(host_file(project_root), None)


def clear_runtime_files(project_root: Path) -> None:
    """Remove the PID + port files — but ONLY when they are not owned by a
    DIFFERENT live daemon.

    CRITICAL — do not remove this ownership guard. A superseded/orphan daemon
    runs this on its way out (server.py serve_forever() finally clause). With
    an unconditional delete it would erase the pid/port that now name the LIVE
    successor daemon, making the live daemon invisible to every wrapper and
    triggering exactly the orphan-respawn cascade this guards against
    (g-115-764). Absent files, or a stale file whose pid is dead, are still
    cleared (the normal pre-spawn / SIGTERM cleanup). Only a file naming a
    different, still-alive process is left untouched. Same liveness invariant
    as the __main__.py self-supersession check: yield to a LIVE successor only.

    The read_pid()->unlink() window is a check-act TOCTOU in isolation, but
    every real caller is causally serialized so it is unreachable: self-
    supersession writes the successor's pid BEFORE the orphan begins exiting;
    mind-api-start.sh confirms the predecessor dead before respawn; concurrent
    spawns serialize on _spawn_lock. Do NOT add locking here — it would guard
    an interleaving the orchestration already prevents.
    """
    # : files published by ANOTHER host whose daemon is still heartbeating are not
    # ours to clear. is_pid_alive below runs on THIS host and would read that daemon as dead.
    if foreign_host_hold(project_root) is not None:
        return
    owner = read_pid(project_root)
    if owner is not None and owner != os.getpid() and published_pid_lives(project_root, owner):
        return
    for f in (pid_file(project_root), port_file(project_root),
              parent_pid_file(project_root), host_file(project_root)):
        with contextlib.suppress(FileNotFoundError):
            f.unlink()


# --- Liveness probes -------------------------------------------------------

def is_pid_alive(pid: int) -> bool:
    """Return True if `pid` is a live process on this machine.

    POSIX: signal 0 (no-op) raises ESRCH if no such process, EPERM if it
    exists but we don't own it. EPERM still means "alive."

    Windows: os.kill(pid, 0) is NOT a liveness probe. Signal 0 is CTRL_C_EVENT,
    so os.kill routes through GenerateConsoleCtrlEvent, which raises
    OSError(errno 9 / winerror 6 ERROR_INVALID_HANDLE) whenever the *calling*
    process has no console. The daemon is always spawned detached (`disown` /
    DETACHED_PROCESS) and is therefore console-less — so os.kill(pid, 0) reports
    every live process as DEAD. That false-negative silently defeated BOTH
    orphan-prevention mechanisms that gate on this function — the runtime
    self-supersession reaper (__main__.py) and the spawn-time "already running"
    refusal (is_daemon_alive) — so superseded daemons never self-exited and piled
    up (32 alive on 2026-05-28; g-115-764 lineage). Probe via OpenProcess instead
    (console-independent). Verified by a console-less-caller probe: os.kill(live,
    0) -> errno 9/winerror 6, OpenProcess(live) -> alive. The ctypes OpenProcess
    path (no subprocess) is the primary Windows probe rather than the os.kill+WMI
    shape of core/scripts/background-jobs.py pid_alive, because in the
    console-less daemon os.kill ALWAYS fails — an os.kill-first design would spawn
    a PowerShell/WMI subprocess on every supersession poll. WMI is kept only as a
    fallback for OpenProcess failures (e.g. cross-elevation access-denied).
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError as e:
        if e.errno == errno.ESRCH:
            return False
        if e.errno == errno.EPERM:
            return True  # exists, not ours
        return False
    return True


def _win_pid_alive(pid: int) -> bool:
    """Console-independent Windows liveness probe (see is_pid_alive rationale).

    Primary: OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) + GetExitCodeProcess
    — pure ctypes, no subprocess, no console dependency. A handle that opens AND
    whose exit code is STILL_ACTIVE (259) means alive; a readable non-259 exit
    code means the process has exited. If OpenProcess fails (process gone OR
    access-denied — indistinguishable from the return value alone), defer to the
    authoritative WMI fallback. Fail-open direction matches the original "safer
    to under-report dead than claim a stale PID" intent.
    """
    try:
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # Process gone, or unopenable (access-denied). WMI answers either way.
            return _win_pid_alive_wmi(pid)
        try:
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True  # handle opened but exit code unreadable -> assume alive
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return _win_pid_alive_wmi(pid)


def _win_pid_alive_wmi(pid: int) -> bool:
    """WMI Win32_Process liveness fallback. Mirrors core/scripts/background-jobs.py
    _win_pid_exists — duplicated rather than imported because mind_api/src
    (Layer 1) must not import from core/scripts (see core/BOUNDARY.md). Returns
    False on any query failure (under-report rather than claim a stale PID)."""
    import subprocess
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"if (Get-CimInstance Win32_Process -Filter 'ProcessId={pid}') "
             f"{{ 'ALIVE' }} else {{ 'DEAD' }}"],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0 and "ALIVE" in result.stdout
    except Exception:
        return False


def is_daemon_alive(project_root: Path) -> bool:
    """Return True iff both PID + port files exist AND the PID is alive."""
    pid_p = pid_file(project_root)
    port_p = port_file(project_root)
    if not pid_p.exists() or not port_p.exists():
        return False
    try:
        pid = int(pid_p.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return False
    return is_pid_alive(pid)


def stale_pair_reason(project_root: Path) -> Optional[str]:
    """Why the published pair provably names no live daemon for THIS start, else None.

    g-115-12404. `is_daemon_alive` asks only whether the recorded pid exists here,
    and a pid is just a number. On a vessel the state dir is on the shared network
    filesystem and outlives the instance, so a vessel that ends without a graceful
    stop leaves its pair behind. Under the PID-namespace seal (arm-pidns-exec: the
    seal's init is pid 1 and the unit's command its first child) every daemon runs
    as pid 2, so the pid 2 a dead daemon recorded is the very process now asking:
    it read itself as the live daemon and refused every start (measured on
    fileworld-smoke and arc-agi-3 on DEV, and on a production env 13 boots in a row).

      foreign-host-lapsed  daemon.host names another host whose heartbeat has
                           lapsed (the g-374-159 `stale` state). Its pid comes from
                           another host's pid space, never ours to probe (guard-7625).
      own-pid              the recorded pid is this process, which has not
                           published yet.
      other-program        the recorded pid is a program of this host that is no
                           daemon of this home, and no daemon of this home answers on
                           the published port. Another home's can have the port by
                           now, or a web server. A machine that keeps its name leaves this at a
                           power cut or a reboot, and refusing on it refused every
                           start. With several homes on one machine it is easily
                           the daemon of another one: they start together.

    A HELD foreign marker returns None BEFORE the pid is compared: a second host
    whose start happens to run at the same pid must not take a live peer's files
    (g-374-1152 owns that case: the held pair's files are not republished either,
    see write_pid_and_port_atomic). Everything else returns None too, and the caller
    keeps its pid-only answer. What program has the pid is never proof by itself:
    each sealed unit runs in its own PID namespace, so a pid read in one unit names
    nothing about a daemon in another. But such a daemon answers on its port and gives that
    pid as its own, or it wants a token that isn't known here (401). Another home's daemon
    refuses (421), but only after it has looked at the token, and only where it can see this
    home's folder. One with a token of its own, or a sealed one with the same number, is
    therefore taken for this home's, and the start is refused as beside a daemon that lives.
    """
    pid = read_pid(project_root)
    if pid is None:
        return None
    recorded = read_host(project_root)
    if recorded is not None and recorded != local_host_id(project_root):
        return "foreign-host-lapsed" if foreign_host_hold(project_root) is None else None
    if pid == os.getpid():
        return "own-pid"
    if pid_is_another_program(pid, project_root):
        status, daemon = published_health(project_root, timeout=3.0)
        if daemon != pid and status != 401:
            return "other-program"
    return None


def owns_published_pair(project_root: Path) -> bool:
    """True iff the runtime files name THIS process, not some other daemon's pair.

    g-115-16131: is_daemon_alive answers "is ANY daemon published here?" — it
    reads whichever pid sits on the root. A caller that must know whether the
    files are ITS OWN (a post-start readiness gate, a sweep-start decision)
    needs this: daemon.pid == os.getpid() AND daemon.host not held by another
    live host (a pid number matching on another host is a collision, not ours —
    the g-374-159 foreign-host invariant the gate inherits). Deliberately no
    liveness check: a pair naming us with a dead pid is still OUR pair to fix.
    """
    if read_pid(project_root) != os.getpid():
        return False
    return foreign_host_hold(project_root) is None


def log_event(project_root: Path, event: str, version: str, **extra: object) -> str:
    """Append one JSON lifecycle record to daemon.log and return the line.

    Single writer for the daemon.log record SHAPE. `server.py::_log_lifecycle`
    delegates here for started/stopped; `__main__.py` uses it for the spawn-time
    REFUSAL records, which until g-115-10336 went to stderr only -- i.e. into the
    spawn log, not daemon.log. That asymmetry is why a reader auditing daemon.log
    saw started events with no matching decision record explaining the gaps.

    Never raises: a lifecycle record must not be able to kill a daemon start.
    """
    import json as _json
    import time as _time

    line = _json.dumps({
        "ts": _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime()),
        "event": event,
        "version": version,
        **extra,
    }, ensure_ascii=False)
    try:
        with daemon_log(project_root).open("a", encoding="utf-8") as f:  # raw-append-guard-exempt: the daemon's runtime dir
            f.write(line + "\n")
    except OSError:
        pass
    return line


def find_unreferenced_daemon_pids(project_root: Path) -> list:
    """Live `mind_api.src` processes serving THIS project root that the published
    daemon pair does NOT name.

    The census is box-wide but the keep-set names only this root's pair, so the
    candidates are scoped to daemons whose working directory IS this root
    (`scope_pids_to_root`, g-369-417). Without that scope, on a box that runs one
    daemon per workspace (a sidecar: one for the env, one per character) whichever
    daemon starts second counted the first as unreferenced and refused to start.

    `is_daemon_alive` answers "is the REGISTERED daemon alive?" -- it reads
    daemon.pid. It cannot answer "is ANY daemon alive?", so whenever daemon.pid is
    missing, stale or unparsable beside a genuinely live daemon it returns False,
    the caller proceeds to `clear_runtime_files()`, and that live daemon becomes
    UNREFERENCED: still listening, still burning CPU, reachable by nothing. That
    is the measured g-115-10336 signature (a 17.8h orphan at 24% CPU / 4h17m CPU
    time; a later one at 3.7 GB RSS that OOM-killed a close mid-verify) and the
    guard-6980 one (ten orphans over 18h holding ~4.25 GB).

    Census via `ps -ww -eo pid=,args=` with the match done in PYTHON, deliberately NOT
    via `pgrep -f`. `-ww` lifts the width cap: without it ps cuts each line at
    $COLUMNS, which a Python parent that imported readline (pytest 9 does at startup)
    hands every child as 80, and the module token ends the argv (g-115-16124). The
    `pgrep -f` reasons:
      * guard-1238 direction 1 (PHANTOM-ALIVE): a `pgrep -f mind_api.src` self-
        matches whenever the pattern is in the probing command line. Here the
        matching happens in-process and `os.getpid()` is dropped explicitly.
      * guard-1238 direction 2 (PHANTOM-DEAD): omitting `-f` matches comm only
        (`python3`), so a module-path pattern returns a confident zero. `args=`
        is the full argv surface, so the pattern and the surface agree by
        construction.
      * The shipped sweeps key on `pgrep -f 'python.* -m mind_api\\.src'`, which
        requires the argv to begin with `python`; a `py -3 -m mind_api.src` launch
        does not match it. Matching on the module token alone has no such gap.

    Returns a sorted list of ints. Empty on any probe failure -- the caller must
    not refuse a start because `ps` was unavailable (fail-open; guard-1562).
    """
    import subprocess  # local: keeps the import off the module-load hot path

    keep = {os.getpid()}
    for reader in (read_pid, read_parent_pid):
        with contextlib.suppress(Exception):
            v = reader(project_root)
            if v:
                keep.add(int(v))

    try:
        out = subprocess.run(
            ["ps", "-ww", "-eo", "pid=,args="],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:  # noqa: BLE001 -- no ps (Windows), timeout, permissions
        return []

    return scope_pids_to_root(parse_ps_for_daemon_pids(out, keep), project_root, pid_cwd)


def scope_pids_to_root(pids, project_root: Path, cwd_of) -> list:
    """Keep only the candidates whose working directory IS `project_root` ().

    Both spawners `cd` into the project root before `-m mind_api.src`, and the
    sidecar unit sets WorkingDirectory to its workspace, so a daemon's cwd names
    the root it serves. A same-root daemon whose daemon.pid is missing or stale
    (the g-115-10336 signature) is still kept, so the start is still refused.

    `cwd_of(pid)` returns the kernel's cwd path, or None when it cannot be read.
    An unreadable cwd is NOT counted: over-matching here refuses a start, which is
    an outage; under-matching is the orphan leak the guard already tolerated. So
    on a platform with no /proc this census finds nothing (fail-open), as it
    already did where `ps` is missing. A cwd reading '<path> (deleted)' never
    equals a live root, so a removed-worktree orphan is left to the orphan sweep.
    """
    root = os.path.realpath(str(project_root))
    return [pid for pid in pids if cwd_of(pid) == root]


def pid_cwd(pid: int) -> Optional[str]:
    """The working directory of `pid` as the kernel reports it, or None when it is
    unreadable (no /proc on this platform, the process exited, or permission)."""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def pid_is_another_program(pid: int, project_root: Path) -> bool:
    """True when `pid` is a process of this host and no daemon of this home: its command
    line names none, it has no command line (a kernel thread, or a process that has ended),
    or it works in another folder (a daemon works in its home, see scope_pids_to_root).
    What cannot be read counts as this home's daemon, and so does each one on Windows. The
    shell twin is _dhh_other_program in core/scripts/_daemon_host_hold.sh."""
    if os.name == "nt":
        return False
    try:
        line = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:  # no /proc on macOS, where ps cuts the line unless told not to
        import subprocess  # local: keeps the import off the module-load hot path
        try:
            line = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)],
                                  capture_output=True, text=True, timeout=10).stdout
        except Exception:  # noqa: BLE001 -- no ps, timeout: not known
            line = ""
        if not line.strip():
            return False
    if "mind_api.src" not in line:
        return True
    try:
        return not os.path.samefile(f"/proc/{pid}/cwd", project_root)
    except OSError:
        return False


# --- Orphan adoption () ------------------------------------------
# find_unreferenced_daemon_pids names a same-root daemon that still serves but that no
# daemon.pid points at. Refusing to start beside it stops the leak, but nothing repairs
# it: every wrapper call on the box then fails until someone runs the orphan sweep by
# hand. Measured 2026-11-23: one such orphan refused 282 starts over 1h44m, the box's
# reducer could not renew its runner claim, its lease stood it down, and its worker
# fleet idled 4h17m. Adoption republishes the pointer files for the daemon that is
# already serving: nothing is killed (guard-7162, guard-1144), and adoptable_orphan
# admits only the case where the orphan is unambiguously this root's shared daemon.
ORPHAN_ADOPT_MIN_AGE_SECONDS = 60
# The launch-environment keys that decide which store and runtime dir a daemon serves.
# A test daemon sets them (RUNTIME_DIR, STORAGE_BACKEND=local, ...); adopting one as the
# shared daemon would route the box's agents onto it (the split-brain guard-1144 names).
ORPHAN_ADOPT_ENV_KEYS = ("RUNTIME_DIR", "STORAGE_BACKEND", "MIND_WORLD",
                         "MIND_ALLOW_TMP_OWNCLOUD_PUT", "PYTEST_CURRENT_TEST")


def pid_environ(pid) -> Optional[dict]:
    """The environment `pid` was exec'd with (`pid` may be "self"), or None when /proc
    cannot be read. putenv calls made later inside the process do not show here, so two
    launches are compared on what their launchers handed them."""
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    env = {}
    for item in raw.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep:
            env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


def pid_age_seconds(pid: int) -> Optional[float]:
    """Seconds since `pid` started, or None when /proc cannot be read.

    starttime (/proc/<pid>/stat field 22) counts ticks from the HOST's boot, and so
    does /proc/stat's btime. /proc/uptime does NOT in a container whose /proc is
    virtualized (lxcfs reports the container's uptime): measured on one, uptime minus
    starttime gave -8079 s for a child started 0.3 s earlier, while btime gave 0.75 s."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        start_ticks = int(stat[stat.rindex(")") + 2:].split()[19])  # field 22, starttime
        btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return time.time() - (btime + start_ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def pid_listen_ports(pid: int) -> Optional[list]:
    """The TCP ports `pid` is LISTENING on, sorted: its socket inodes matched against
    /proc/net/tcp and tcp6. None when its fds cannot be read."""
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return None
    inodes = set()
    for fd in fds:
        with contextlib.suppress(OSError):
            link = os.readlink(f"/proc/{pid}/fd/{fd}")
            if link.startswith("socket:["):
                inodes.add(link[len("socket:["):-1])
    ports = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        with contextlib.suppress(OSError):
            for row in Path(table).read_text().splitlines()[1:]:
                f = row.split()
                if len(f) > 9 and f[3] == "0A" and f[9] in inodes:  # 0A = LISTEN
                    ports.add(int(f[1].rsplit(":", 1)[1], 16))
    return sorted(ports)


def port_answers_http(port: int, timeout: float = 3.0) -> bool:
    """True when something answers HTTP on 127.0.0.1:`port`. Any status counts, as in
    mind-api-start.sh's _health_probe: a 401 from a token-guarded daemon IS an answer.
    Proxies are bypassed so a proxy env var cannot answer for the port."""
    import http.client
    import urllib.error
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(f"http://127.0.0.1:{port}/v1/admin/health", timeout=timeout).close()
        return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError, http.client.HTTPException):
        return False


def published_pid_lives(project_root: Path, pid: int, timeout: float = 2.0) -> bool:
    """True when `pid`, the published one, is alive here, or a daemon of this home answers on
    the published port and names it as its own. A pid that is not alive here can be in another
    PID namespace of this host: under the seal (arm-pidns-exec) the store daemon has one of its
    own, and a successor that an agent's command started has a pid of the agent's. They share
    the loopback."""
    return is_pid_alive(pid) or published_health(project_root, timeout)[1] == pid


def published_health(project_root: Path, timeout: float = 2.0):
    """(HTTP status, the pid that it gives as its own) of what answers on the published port; None
    for what isn't known. Asked in the name of this home, a daemon of another one refuses (421); one
    that wants a token gets this daemon's. The port can be any program's by now: nobody is followed
    to another address, with that token, and `timeout` is for all that is said there together. Over a
    plain socket, for http.client reads the first lines of an answer for as long as they come."""
    import json as _json
    port = read_port(project_root)
    if not port:
        return None, None
    asks = [b"GET /v1/admin/health HTTP/1.0", b"Host: 127.0.0.1:%d" % port,
            b"X-Mind-Home: " + os.fsencode(project_root)]  # its bytes, as _rt.py sends them
    token = os.environ.get("MIND_API_TOKEN", "").strip()
    if token:
        asks.append(b"Authorization: Bearer " + token.encode("utf-8"))
    said, until = b"", time.monotonic() + timeout
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=timeout) as line:
        line.sendall(b"\r\n".join(asks) + b"\r\n\r\n")
        while len(said) < 1 << 20 and time.monotonic() < until:
            line.settimeout(max(0.01, until - time.monotonic()))
            more = line.recv(1 << 16)
            if not more:
                break
            said += more
    head, _, body = said.partition(b"\r\n\r\n")  # what it said until then counts
    status = re.match(rb"HTTP/\d\.\d (\d{3})\b", head)
    if status is None:
        return None, None
    try:
        return int(status[1]), _json.loads(body).get("pid") if status[1] == b"200" else None
    except (ValueError, AttributeError):  # it answers, and is no daemon
        return int(status[1]), None


def adoptable_orphan(pids, *, environ_of=pid_environ, age_of=pid_age_seconds,
                     ports_of=pid_listen_ports, answers=port_answers_http,
                     min_age=None):
    """((pid, port), "adoptable") when this start may ADOPT the orphan instead of
    refusing beside it, else (None, <why not>).

    `pids` is what find_unreferenced_daemon_pids returned: live daemons serving this
    root that no published pair names. Every guard fails toward the refusal:
      * exactly ONE candidate: several orphans are the sweep's job, not a guess;
      * the same launch environment on ORPHAN_ADOPT_ENV_KEYS, read from both
        processes' exec environments;
      * older than ORPHAN_ADOPT_MIN_AGE_SECONDS: a daemon in its startup window has
        not published yet and is no orphan;
      * exactly one LISTEN port, and something answers HTTP on it.
    The seams are keyword arguments so the tests can drive every branch.
    """
    if min_age is None:
        min_age = ORPHAN_ADOPT_MIN_AGE_SECONDS
    if len(pids) != 1:
        return None, f"{len(pids)} unreferenced daemons; only a single one is adopted"
    pid = pids[0]
    mine, theirs = environ_of("self"), environ_of(pid)
    if mine is None or theirs is None:
        return None, "launch environment unreadable"
    for key in ORPHAN_ADOPT_ENV_KEYS:
        if mine.get(key) != theirs.get(key):
            return None, f"launch environment differs on {key}"
    age = age_of(pid)
    if age is None or age < min_age:
        shown = None if age is None else int(age)
        return None, f"too young to be an orphan (age {shown}s, minimum {min_age}s)"
    ports = ports_of(pid)
    if not ports or len(ports) != 1:
        return None, f"listening ports {ports}; exactly one is required"
    if not answers(ports[0]):
        return None, f"nothing answers HTTP on port {ports[0]}"
    return (pid, ports[0]), "adoptable"


def parse_ps_for_daemon_pids(ps_output: str, keep) -> list:
    """Pure parse half of `find_unreferenced_daemon_pids` -- the matching rule.

    Split out so the rule can be pinned against FIXED `ps` text: the live call
    above can only ever assert against whatever happens to be running on the box,
    and an always-empty matcher passes that assertion identically to a working one
    (the guard-1715 / rb-245 shape -- a zero from an empty population reads the
    same as a clean scan). The regression test drives this function with a fixture
    containing a self-match line, a `py -3` launch and a bare mention, none of
    which can be produced on demand from a live process table.
    """
    keep = set(keep or ())
    found = []
    for raw in ps_output.splitlines():
        line = raw.strip()
        if not line:
            continue
        head, _, args = line.partition(" ")
        # Only an actual module launch counts. A `grep mind_api.src`, an editor
        # holding the file open, or the census command itself all NAME the module
        # without being a daemon -- matching those is guard-1238's PHANTOM-ALIVE
        # direction, and here it would refuse every legitimate start.
        # The token must END the argument -- end-of-string or a following space.
        # A bare substring test matches `-m mind_api.srcfoo` too (measured: it
        # returned that pid), and because this census REFUSES a start, one
        # false positive refuses EVERY start on the box. Severity is inverted
        # from the usual matcher: over-matching here is an outage, under-matching
        # is the orphan leak we already had.
        marker = " -m mind_api.src"
        idx = args.find(marker)
        if idx < 0:
            continue
        tail = args[idx + len(marker):]
        if tail and not tail[0].isspace():
            continue
        try:
            pid = int(head)
        except ValueError:
            continue
        if pid in keep:
            continue
        found.append(pid)
    return sorted(found)


def read_port(project_root: Path) -> Optional[int]:
    """Read the port file. Returns None if missing or unparsable."""
    p = port_file(project_root)
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def read_pid(project_root: Path) -> Optional[int]:
    p = pid_file(project_root)
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def read_parent_pid(project_root: Path) -> Optional[int]:
    """Read the daemon's launcher (py.exe) PID written at spawn.

    Used by kill paths to force-kill the parent without a Win32 lookup that
    silently fails when the child has exited. None when the file is absent
    (older daemon, daemon spawned without a launcher, foreground/debugger
    run) — kill paths treat None as "skip parent kill, child kill alone is
    safe."
    """
    p = parent_pid_file(project_root)
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


# --- Pointer self-heal -------------------------------------------------------

# A repair needs this many consecutive idle-loop passes (__main__._SUPERSEDE_CHECK_SECONDS
# apart) to find the set damaged, and two repairs are at least this many seconds apart. Two
# passes keep a repair clear of a wrapper's recycle, which removes the files and respawns
# inside a second, and of this daemon's own orderly exit, where the server thread removes the
# files and the next pass finds it dead and leaves before a second one runs. The cooldown stops
# a deleter that fires every few seconds from being raced: at most one repair a minute.
POINTER_CONFIRM_PASSES = 2
POINTER_REPAIR_COOLDOWN_SECONDS = 60.0


class PointerWatch:
    """The daemon's watch over its own pointer files: daemon.pid, daemon.port,
    daemon.parent.pid and daemon.host.

    A wrapper finds a running daemon only through that set. A daemon that keeps serving after
    the set is gone is invisible: every wrapper reports it unreachable, a replacement spawn is
    refused against it (guard-7940), and recovery waits for an orphan adoption that cannot run
    where the process census is blind (find_unreferenced_daemon_pids runs ps -ww -eo and reads
    /proc/<pid>/cwd; on native Windows ps exits 1 on -w and the cwd is unreadable, measured
    2026-12-03). That cost a live daemon its files three times in the 42 h to 2026-12-02 on one
    box, and no deleter logged itself for any of them. The shell deleters
    (mind-api-start.sh _clean_runtime_files, _runtime.sh rt_daemon_kill) are unguarded by
    design, so the repair belongs to the one process that
    knows it is alive.

    tick() is called once per idle-loop pass. It returns None when it repaired nothing, and a
    record (what was damaged, what the state dir looked like, what was written) when a repair
    was made or failed. It writes nothing, and returns None, whenever the files are not this
    process's to rewrite:

      * daemon.host names ANOTHER host: its record, held or lapsed, is never ours (guard-7625);
      * daemon.pid names a DIFFERENT process, live or dead: a successor owns the pair and the
        self-supersession check in __main__ decides what becomes of this daemon;
      * the last repair is inside its cooldown.

    Damaged = daemon.pid absent or unreadable, daemon.port not this daemon's port, daemon.host
    absent, or (when the launcher pid is known) daemon.parent.pid not that pid.
    """

    def __init__(self, project_root: Path, pid: int, port: int,
                 parent_pid: Optional[int] = None, *,
                 confirm_passes: int = POINTER_CONFIRM_PASSES,
                 cooldown_seconds: float = POINTER_REPAIR_COOLDOWN_SECONDS,
                 clock=time.monotonic) -> None:
        self.project_root = project_root
        self.pid = pid
        self.port = port
        self.parent_pid = parent_pid if parent_pid is not None and parent_pid > 0 else None
        self.confirm_passes = confirm_passes
        self.cooldown_seconds = cooldown_seconds
        self.repairs = 0
        self._clock = clock
        self._started = clock()
        self._damaged_passes = 0
        self._last_repair: Optional[float] = None

    def damaged(self) -> Optional[list]:
        """The pointer files that no longer describe this daemon: [] when the set is whole,
        None when the files are not this process's to rewrite."""
        host = read_host(self.project_root)
        if host is not None and host != local_host_id(self.project_root):
            return None
        owner = read_pid(self.project_root)
        if owner is not None and owner != self.pid:
            return None
        names = []
        if owner is None:
            names.append("pid")
        if read_port(self.project_root) != self.port:
            names.append("port")
        if self.parent_pid is not None and read_parent_pid(self.project_root) != self.parent_pid:
            names.append("parent-pid")
        if host is None:
            names.append("host")
        return names

    def tick(self) -> Optional[dict]:
        names = self.damaged()
        if not names:
            self._damaged_passes = 0
            return None
        self._damaged_passes += 1
        now = self._clock()
        if self._damaged_passes < self.confirm_passes:
            return None
        if self._last_repair is not None and now - self._last_repair < self.cooldown_seconds:
            return None
        self._last_repair = now
        record = {"damaged": names, "damaged_passes": self._damaged_passes,
                  "uptime_s": round(now - self._started, 1), **self._evidence()}
        try:
            write_pid_and_port_atomic(self.project_root, self.pid, self.port,
                                      parent_pid=self.parent_pid)
        except OSError as e:
            record.update(outcome="write-failed", error=f"{type(e).__name__}: {e}")
            return record
        self._damaged_passes = 0
        self.repairs += 1
        record.update(outcome="republished", repairs=self.repairs)
        return record

    def _evidence(self) -> dict:
        """What the state dir looks like at detection. No deleter of the 2026-12 losses logged
        itself, so the next loss is read from here: how long ago each pointer file was last
        written (daemon.host is touched only while daemon.pid names this process, so its age
        dates the loss), whether the launcher a wrapper's kill path would have taken is still
        alive, and the last lines the wrappers wrote to spawn.log. Best effort: it never
        raises, so it cannot stand between the daemon and its repair."""
        evidence: dict = {}
        try:
            root = self.project_root
            now = time.time()
            ages = {}
            for name, path in (("pid", pid_file(root)), ("port", port_file(root)),
                               ("parent-pid", parent_pid_file(root)), ("host", host_file(root))):
                try:
                    ages[name] = round(now - path.stat().st_mtime, 1)
                except OSError:
                    ages[name] = None
            evidence["file_age_s"] = ages
            if self.parent_pid is not None:
                evidence["launcher_alive"] = is_pid_alive(self.parent_pid)
            with contextlib.suppress(OSError):
                with (runtime_dir(root) / "spawn.log").open("rb") as f:
                    f.seek(0, os.SEEK_END)
                    f.seek(max(0, f.tell() - 4096))
                    tail = f.read().decode("utf-8", errors="replace").replace("\x00", "")
                evidence["spawn_log_tail"] = [ln.strip()[:160] for ln in tail.splitlines()
                                              if ln.strip()][-5:]
        except Exception as e:  # noqa: BLE001 -- evidence is best effort
            evidence["evidence_error"] = f"{type(e).__name__}: {e}"
        return evidence


# --- Port selection --------------------------------------------------------

def pick_free_port() -> int:
    """Bind to 127.0.0.1:0 and read back the OS-assigned port.

    Closing the socket releases the port; the daemon's server will rebind it
    immediately. There is a microscopic race where another process snatches
    the port between close and rebind. Acceptable for a dev tool — the
    daemon would surface OSError and exit, the wrapper logs and falls back.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()
