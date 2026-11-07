"""cleanup-stale-bindings.sh keeps a session dir whose activity probe FAILED ().

The incident (g-115-13630): on 2026-10-29 the sweep moved a live assistant session's dir aside
(5,240 files, the newest 12 s old). Signal 1 was `[ -n "$(find "$_SD" -type f -mmin -1440
2>/dev/null)" ] && continue`: a `find` that failed printed nothing, exactly as an idle dir's find
does, and the line discarded its exit status, so the failure read as "no activity" (g-115-13630).
For an assistant or reader session signal 1 is the only signal (the script's OBSERVER-MODE NOTE,
g-115-13630), so that empty output alone released the move. Empty output means idle only when
find exited 0.

Every test runs the real script in the sandbox of
test_cleanup_stale_bindings_quarantine_g115_12044.py with a `find` shim first on PATH. The shim fails
ONLY the per-session activity probe (`-type f -mmin -1440`) and runs the real find for every other
call; in pass-through mode it fails nothing, and that run is the control that gives a "kept" its
meaning (the same sandbox, the same shim, the dir is moved).
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import SID, _files, box  # noqa: E402,F401


def _shim(root: Path, rc, out=None):
    """A `find` that exits `rc` for the activity probe only, with empty stdout unless `out` is given
    (then it prints that one path first); rc None = pass-through.

    Every other call execs the real `find`, at the path bash itself resolved when the shim was
    written, so it runs exactly the find the script would without the shim, on any platform. Never
    look `find` up on PATH again inside the shim: a BASH_ENV hook that prepends a dir runs before the
    shim's first line, so "drop the first PATH entry" dropped that dir instead of the shim's own and
    the shim re-ran itself until killed (2026-11-03: one orphaned copy held a CPU core for 8 h).
    Written as bytes: a CRLF shebang does not run under Windows bash.
    """
    d = root / "findshim"
    d.mkdir()
    real = subprocess.run([BASH, "-c", "type -P find"], capture_output=True, text=True, check=True).stdout.strip()
    say = f"echo {out}; " if out else ""
    fail = "" if rc is None else f'case " $* " in *" -type f -mmin -1440 "*) {say}exit {rc};; esac\n'
    f = d / "find"
    f.write_bytes(f'#!/usr/bin/env bash\n{fail}exec "{real}" "$@"\n'.encode("utf-8"))
    f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


def _shim_bash() -> tuple[str, list[str]]:
    """The bash to run the sweep under, and the dirs to list right after the shim on PATH.

    On Windows BASH is Git's bin\\bash.exe launcher, which puts /mingw64/bin and /usr/bin AHEAD of the
    caller's PATH, so a `find` shim is never reached: measured 2026-11-05, `type -a find` under it named
    only /usr/bin/find with the shim dir first on PATH, and every failure case below failed because the
    real find answered. The raw usr\\bin\\bash.exe keeps the caller's order; its own gap (rb-1472: no
    coreutils when usr\\bin is missing from PATH) is closed by listing usr\\bin right after the shim.
    """
    if sys.platform != "win32":
        return BASH, []
    b = Path(BASH)
    raw = b if b.parent.parent.name.lower() == "usr" else b.parent.parent / "usr" / "bin" / "bash.exe"
    return (str(raw), [str(raw.parent)]) if raw.exists() else (BASH, [])


def _sweep(root: Path, shim: Path) -> subprocess.CompletedProcess:
    bash, after_shim = _shim_bash()
    env = dict(os.environ, PATH=os.pathsep.join([shim.as_posix(), *after_shim, os.environ["PATH"]]))
    return subprocess.run([bash, str(root / "core" / "scripts" / "cleanup-stale-bindings.sh")],
                          cwd=root, capture_output=True, text=True, timeout=120, env=env)


def test_control_with_a_passthrough_find_the_idle_dir_is_still_moved_aside(box):
    sd = box / "agents" / "alpha" / "sessions" / SID
    r = _sweep(box, _shim(box, None))
    assert r.returncode == 0, r.stderr
    assert not sd.exists(), "with a working find the idle dir must still be moved: the control is broken"
    assert (box / "core" / "logs" / "stale-sessions" / f"alpha.{SID}").is_dir()


@pytest.mark.parametrize("rc", [1, 2, 127])
def test_a_failed_activity_probe_keeps_the_dir_and_says_why(box, rc):
    sd = box / "agents" / "alpha" / "sessions" / SID
    before = _files(sd)
    r = _sweep(box, _shim(box, rc))
    assert r.returncode == 0, r.stderr
    assert sd.is_dir(), f"find exited {rc} with empty output and the sweep read it as 'no activity'"
    assert _files(sd) == before, "the sweep changed a file in a dir it should have left alone"
    assert not (box / "core" / "logs" / "stale-sessions" / f"alpha.{SID}").exists()
    log = (box / "core" / "logs" / "stale-session-sweep.log").read_text(encoding="utf-8")
    assert f"agents/alpha/sessions/{SID}: its activity probe (find) exited {rc}" in log, log


def test_a_failed_probe_that_still_listed_a_file_keeps_the_dir_without_a_log_line(box):
    """Output is activity whatever find's status (a real find exits 1 on an unreadable subdir and still
    lists the readable files), so the dir stays and the log does not claim idle is unproven."""
    sd = box / "agents" / "alpha" / "sessions" / SID
    before = _files(sd)
    r = _sweep(box, _shim(box, 1, out="./live.txt"))
    assert r.returncode == 0, r.stderr
    assert sd.is_dir() and _files(sd) == before, "a probe that listed a file proved activity: the dir must stay"
    assert not (box / "core" / "logs" / "stale-sessions" / f"alpha.{SID}").exists()
    log = box / "core" / "logs" / "stale-session-sweep.log"
    assert "its activity probe" not in (log.read_text(encoding="utf-8") if log.exists() else ""), \
        "a probe that listed a file proved activity: the log must not say idle is unproven"
