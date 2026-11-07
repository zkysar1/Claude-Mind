"""A hook's call to cleanup-stale-bindings.sh sweeps at most once per interval on a box ().

The sweep spawns a find per session dir, and both hooks ran it in full, so every turn end of every
session paid for it while nothing it acts on can come due in under an hour. On a Windows desktop with
four sessions open one spawn took 0.6-1.7 s, the Stop hook's median turn end ran 13-36 s, and the Stop
hook's 60 s timeout still cut 2 of its last 27 runs.

A caller opts in with CLEANUP_STALE_GATED. An ungated call (a person, a test) always sweeps, which is
what every other test of this script relies on. A stamp the gate cannot use must sweep: the failure
that matters is a sweep that silently stops running, not one extra sweep.

Sandbox and swept session: test_cleanup_stale_bindings_quarantine_g115_12044.py.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import SID, box  # noqa: E402,F401

EVERY_S = 900


def _stamp(root: Path) -> Path:
    return root / "core" / "logs" / "stale-session-sweep.stamp"


def _write_stamp(root: Path, text: str) -> None:
    """Bytes, as bash writes them: text mode on Windows would add a CR and make every stamp unusable,
    which is the sweep-anyway branch, so a test of the other branch would pass or fail on the CR."""
    _stamp(root).parent.mkdir(parents=True, exist_ok=True)
    _stamp(root).write_bytes(text.encode("ascii"))


def _sweep(root: Path, gated: bool = True, posix: bool = False, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith("CLEANUP_STALE_")}
    if gated:
        e["CLEANUP_STALE_GATED"] = "1"
    e.update(env)
    script = root / "core" / "scripts" / "cleanup-stale-bindings.sh"
    return subprocess.run([BASH, script.as_posix() if posix else str(script)],
                          cwd=root, capture_output=True, text=True, timeout=120, env=e)


def _swept(root: Path) -> bool:
    return not (root / "agents" / "alpha" / "sessions" / SID).exists()


def test_a_gated_call_with_no_stamp_sweeps_and_stamps(box):
    (box / "core" / "logs").mkdir(parents=True)
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert _swept(box)
    assert abs(int(_stamp(box).read_text(encoding="utf-8")) - time.time()) < 120


@pytest.mark.parametrize("posix", [True, False], ids=["hook-path", "native-path"])
def test_a_gated_call_inside_the_interval_changes_nothing(box, posix):
    """A hook passes forward slashes; a Windows caller can pass backslashes, and the gate must find
    its stamp from either, because a stamp it cannot find sweeps every time and looks healthy."""
    stamped = str(int(time.time()) - 60)
    _write_stamp(box, stamped + "\n")
    r = _sweep(box, posix=posix)
    assert r.returncode == 0, r.stderr
    assert not _swept(box), "the sweep ran inside its interval"
    assert _stamp(box).read_text(encoding="utf-8").strip() == stamped


def test_a_gated_call_past_the_interval_sweeps_and_restamps(box):
    stamped = int(time.time()) - EVERY_S - 5
    _write_stamp(box, f"{stamped}\n")
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert _swept(box), "a due sweep did not run"
    assert int(_stamp(box).read_text(encoding="utf-8")) > stamped


def test_an_ungated_call_ignores_a_fresh_stamp(box):
    _write_stamp(box, f"{int(time.time())}\n")
    r = _sweep(box, gated=False)
    assert r.returncode == 0, r.stderr
    assert _swept(box), "a person's sweep must not depend on the hooks' cadence"


@pytest.mark.parametrize("text", ["", "\n", "not-a-number\n", "12x\n", "-5\n", "0999\n"],
                         ids=["empty", "blank", "words", "trailing-junk", "negative", "octal-looking"])
def test_a_stamp_the_gate_cannot_use_sweeps(box, text):
    _write_stamp(box, text)
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert _swept(box), f"stamp {text!r} silently stopped the sweep"
    assert abs(int(_stamp(box).read_text(encoding="utf-8")) - time.time()) < 120, "the bad stamp stayed"


def test_a_stamp_from_the_future_sweeps(box):
    """A clock set back must not hold the sweep off until the clock catches up."""
    _write_stamp(box, f"{int(time.time()) + 3600}\n")
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert _swept(box)


def test_a_bash_without_the_clock_sweeps(box):
    """EPOCHSECONDS arrived in bash 5. An older shell reads it empty, and that must sweep, not skip."""
    script = box / "core" / "scripts" / "cleanup-stale-bindings.sh"
    text = script.read_bytes()
    assert text.count(b"${EPOCHSECONDS:-}") == 1
    script.write_bytes(text.replace(b"${EPOCHSECONDS:-}", b""))
    _write_stamp(box, f"{int(time.time())}\n")
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert _swept(box)


def test_a_stamp_that_cannot_be_written_still_sweeps(box):
    (box / "core" / "logs").write_bytes(b"a file where the logs dir goes\n")
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert (box / "agents" / "alpha" / "sessions").exists()
    assert "command not found" not in r.stderr


def _trace(root: Path, gated: bool) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith("CLEANUP_STALE_")}
    if gated:
        e["CLEANUP_STALE_GATED"] = "1"
    script = root / "core" / "scripts" / "cleanup-stale-bindings.sh"
    return subprocess.run([BASH, "-x", script.as_posix()], cwd=root, capture_output=True,
                          text=True, timeout=120, env=e)


def _spawn_lines(stderr: str) -> list[str]:
    """Trace lines that are not a builtin or an assignment. xtrace prints every simple command, one
    `+` deeper inside a command substitution, and a substitution forks even when it runs a builtin."""
    builtin = re.compile(r"^\+ ('\['|\[|read|printf|exit|set|case|IFS=|[A-Za-z_][A-Za-z_0-9]*=)")
    return [ln for ln in stderr.splitlines() if ln.startswith("+") and not builtin.match(ln)]


def test_the_skip_spends_no_spawn(box):
    """The gate exists to save spawns, so a skip that spends one has undone itself."""
    _write_stamp(box, f"{int(time.time()) - 60}\n")
    r = _trace(box, gated=True)
    assert r.returncode == 0, r.stderr
    assert not _swept(box)
    assert _spawn_lines(r.stderr) == []


def test_the_trace_sees_a_real_sweeps_spawns(box):
    """Negative control for the test above: the same reading of a real sweep's trace finds spawns."""
    r = _trace(box, gated=False)
    assert any("dirname" in ln for ln in _spawn_lines(r.stderr)), r.stderr[:2000]


def test_the_stamp_goes_down_before_the_sweep_starts():
    """Sessions ending together skip rather than pile up, which holds only if the stamp comes first.
    A static read: the write's stderr is discarded, so a trace cannot see it, and racing two real
    sweeps would test the scheduler."""
    text = (TESTS.parent / "cleanup-stale-bindings.sh").read_text(encoding="utf-8")
    gate = text[text.index('if [ -n "${CLEANUP_STALE_GATED:-}" ]; then'):]
    assert '> "$_STAMP"' in gate[:gate.index("\nfi\n")]
