"""Regression test for  — compact-restore-slots.sh argument guard.

The wrapper `compact-restore-slots.sh` used to forward EVERY argument to
`compact-restore-slots.py`, which reads no arguments at all. So a usage probe
(`compact-restore-slots.sh --help`) was silently ignored and became a REAL
restore or stale-skip — consuming (deleting) the compaction checkpoint.

The fix guards in the shell wrapper, before the python call:
  - no argument      -> unchanged: run the restore path as before
  - -h / --help      -> print usage, exit 0, WITHOUT touching the checkpoint
  - anything else    -> exit 2 naming the accepted forms, checkpoint untouched

The guard exits BEFORE `python3 compact-restore-slots.py`, so no argument path
can reach the restore at all. This test pins exactly that against a TEMPORARY
agent dir (never the live one): for every non-bare case the checkpoint and the
working-memory file must still exist afterwards with byte-identical content.

Why subprocess-of-the-wrapper rather than importing the .py: the defect is in
the shell wrapper's argument handling, and the guard's contract (exit codes +
checkpoint untouched) is only observable by invoking the wrapper. The existing
`test_compact_restore_*` tests pin the .py's restore/stale-skip behaviour
directly; this file pins the wrapper's argument discipline.

NOTE on isolation: `body_state_path()` is NAME-based and ignores
`MIND_AGENT_DIR`, but that is immaterial here — the non-bare cases exit before
any python runs, and the bare case runs against `MIND_AGENT_DIR=<tmp>` whose
name does not match a live agent dir, so `body_state_path` resolves to a
throwaway path with no checkpoint. The live checkpoint is never in scope.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(SCRIPT_DIR / "tests"))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

WRAPPER = SCRIPT_DIR / "compact-restore-slots.sh"

CHECKPOINT_NAME = "compact-checkpoint.yaml"
WM_NAME = "working-memory.yaml"
TEST_AGENT_NAME = "g11516491-test-agent"


def _snapshot(p: Path):
    """(exists, bytes) for a path — the before/after fingerprint."""
    if not p.exists():
        return (False, b"")
    return (True, p.read_bytes())


def _run_wrapper(env: dict, *args: str) -> subprocess.CompletedProcess:
    """Invoke the wrapper with `args` in the given env; never shell-interpolated."""
    return subprocess.run(
        [BASH, WRAPPER.as_posix(), *args],
        env=env,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
    )


def _base_env(tmp: Path) -> dict:
    """Minimal env for a wrapper call pointed at the temporary agent dir."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", str(tmp)),
        "MIND_AGENT_DIR": str(tmp),
        "MIND_AGENT": TEST_AGENT_NAME,
        "MIND_SESSION_ID": "g11516491-test-sid",
        "PYTHONPYCACHEPREFIX": str(PROJECT_ROOT / "core" / ".pycache"),
        "STORAGE_BACKEND": "local",
    }
    return env


def _place_checkpoint(env: dict, tmp: Path):
    """Create the checkpoint + a working-memory file under the temp agent dir.

    Returns (checkpoint_path, wm_path, ck_before, wm_before) for the
    unchanged-after assertions. Both files live at the agent-wide path
    (session/) because no per-session Body manifest exists for the temp agent.
    """
    sess = tmp / "session"
    sess.mkdir(parents=True, exist_ok=True)
    ck = sess / CHECKPOINT_NAME
    wm = sess / WM_NAME
    ck.write_text(
        "# g-115-16491 test checkpoint — must NEVER be consumed by this test\n"
        "all_slots:\n"
        "  counter: 1\n",
        encoding="utf-8",
    )
    wm.write_text(
        "# g-115-16491 test working memory — must NEVER be modified by this test\n"
        "counter: 1\n",
        encoding="utf-8",
    )
    return ck, wm, _snapshot(ck), _snapshot(wm)


def test_help_short_prints_usage_exit0_checkpoint_untouched() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = _base_env(tmp)
        ck, wm, ck_before, wm_before = _place_checkpoint(env, tmp)

        proc = _run_wrapper(env, "-h")

        assert proc.returncode == 0, f"-h must exit 0, got {proc.returncode}; stderr={proc.stderr!r}"
        assert "compact-restore-slots.sh" in proc.stdout, "usage must name the script"
        assert "Takes no arguments" in proc.stdout, "usage must state the accepted (bare) form"
        # Checkpoint + WM must be present and byte-identical — no restore ran.
        assert _snapshot(ck) == ck_before, "checkpoint must be untouched by -h"
        assert _snapshot(wm) == wm_before, "working memory must be untouched by -h"


def test_help_long_prints_usage_exit0_checkpoint_untouched() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = _base_env(tmp)
        ck, wm, ck_before, wm_before = _place_checkpoint(env, tmp)

        proc = _run_wrapper(env, "--help")

        assert proc.returncode == 0, f"--help must exit 0, got {proc.returncode}; stderr={proc.stderr!r}"
        assert "compact-restore-slots.sh" in proc.stdout, "usage must name the script"
        assert "Takes no arguments" in proc.stdout, "usage must state the accepted (bare) form"
        assert _snapshot(ck) == ck_before, "checkpoint must be untouched by --help"
        assert _snapshot(wm) == wm_before, "working memory must be untouched by --help"


def test_unknown_flag_exits2_checkpoint_untouched() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = _base_env(tmp)
        ck, wm, ck_before, wm_before = _place_checkpoint(env, tmp)

        proc = _run_wrapper(env, "--bogus")

        assert proc.returncode == 2, f"unknown flag must exit 2, got {proc.returncode}; stderr={proc.stderr!r}"
        combined = proc.stdout + proc.stderr
        assert "unknown argument" in combined, "diagnostic must name the rejected argument"
        assert "takes NO arguments" in combined, "diagnostic must state the accepted form"
        assert _snapshot(ck) == ck_before, "checkpoint must be untouched by a refused flag"
        assert _snapshot(wm) == wm_before, "working memory must be untouched by a refused flag"


def test_stray_positional_exits2_checkpoint_untouched() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env = _base_env(tmp)
        ck, wm, ck_before, wm_before = _place_checkpoint(env, tmp)

        proc = _run_wrapper(env, "extra")

        assert proc.returncode == 2, f"stray positional must exit 2, got {proc.returncode}; stderr={proc.stderr!r}"
        combined = proc.stdout + proc.stderr
        assert "unknown argument" in combined, "diagnostic must name the rejected argument"
        assert "takes NO arguments" in combined, "diagnostic must state the accepted form"
        assert _snapshot(ck) == ck_before, "checkpoint must be untouched by a refused positional"
        assert _snapshot(wm) == wm_before, "working memory must be untouched by a refused positional"


if __name__ == "__main__":
    test_help_short_prints_usage_exit0_checkpoint_untouched()
    test_help_long_prints_usage_exit0_checkpoint_untouched()
    test_unknown_flag_exits2_checkpoint_untouched()
    test_stray_positional_exits2_checkpoint_untouched()
    print("ALL PASS — g-115-16491 compact-restore-slots argument guard locked (4 cases: -h/--help exit 0, unknown flag + stray positional exit 2, checkpoint+WM untouched in all four)")