"""cleanup-stale-bindings.sh's per-session activity probe stops at the FIRST recent file.

Signal 1 asks whether ANY file in a session dir changed in the last 24 h. Until 2026-11-05 the probe
was `find "$_SD" -type f -mmin -1440`, which lists every recent file and walks every dir to do so.
Measured that day on a Windows fleet box: this one line took 94 s of the sweep's 106 s (a
159,301-file session scratch alone took 75 s), so session-save-id, and with it every SessionStart,
ran past the 95 s hook timeout on every start for three days, and nothing after it in the
SessionStart chain ran. `-print -quit` stops at the first recent file; the keep/move decision does
not change.

The probe's cost cannot be seen from outside the script, so these tests count what it PRINTS: a
`find` shim runs the real find for the activity probe and records its output. A session dir holding
several recent files must yield exactly one line. The control runs the same sweep on a copy of the
script with `-print -quit` removed and must see every recent file, so the count is not vacuous.

Sandbox and sweep: test_cleanup_stale_bindings_quarantine_g115_12044.py's `box` and
test_cleanup_stale_bindings_find_failure_g115_13630.py's `_sweep`.
"""
from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_find_failure_g115_13630 import _sweep  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import SID, box  # noqa: E402,F401

PROBE = b"-type f -mmin -1440 -print -quit"
RECENT = ("notes.md", "scratch/a.txt", "scratch/b.txt", "scratch/deep/c.txt")


def _recording_shim(root: Path, record: Path) -> Path:
    """A `find` that runs the real find for the activity probe, appends what it printed to `record`,
    then prints it and exits with its status. Every other call execs the real find.

    The real find's path is resolved once, when the shim is written; looking it up on PATH inside
    the shim can re-run the shim itself (the note on _shim in the g115_13630 test). Written as
    bytes: a CRLF shebang does not run under Windows bash.
    """
    d = root / "findshim"
    d.mkdir()
    real = subprocess.run([BASH, "-c", "type -P find"], capture_output=True, text=True, check=True).stdout.strip()
    body = (
        "#!/usr/bin/env bash\n"
        'case " $* " in *" -type f -mmin -1440 "*)\n'
        f'  out="$("{real}" "$@")"; rc=$?\n'
        f'  printf "%s\\n" "$out" >> "{record.as_posix()}"\n'
        '  [ -n "$out" ] && printf "%s\\n" "$out"\n'
        "  exit $rc;;\n"
        "esac\n"
        f'exec "{real}" "$@"\n'
    )
    f = d / "find"
    f.write_bytes(body.encode("utf-8"))
    f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return d


def _make_active(sd: Path) -> None:
    """Write RECENT under the idle fixture dir: their mtimes fall inside the 24 h window."""
    for rel in RECENT:
        p = sd / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("fresh\n", encoding="utf-8")


def _probe_lines(record: Path) -> list[str]:
    assert record.is_file(), "the shim never saw the activity probe, so no count below would mean anything"
    return [line for line in record.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_the_activity_probe_stops_at_the_first_recent_file(box):
    sd = box / "agents" / "alpha" / "sessions" / SID
    _make_active(sd)
    record = box / "probe-output.txt"
    r = _sweep(box, _recording_shim(box, record))
    assert r.returncode == 0, r.stderr
    assert sd.is_dir(), "a dir holding recent files is active: the sweep must keep it"
    lines = _probe_lines(record)
    assert len(lines) == 1, f"the probe listed {len(lines)} files; it must stop at the first: {lines}"


def test_control_without_quit_the_probe_lists_every_recent_file(box):
    script = box / "core" / "scripts" / "cleanup-stale-bindings.sh"
    text = script.read_bytes()
    assert text.count(PROBE) == 1, "the activity probe line changed: update PROBE and this control"
    script.write_bytes(text.replace(PROBE, b"-type f -mmin -1440"))
    sd = box / "agents" / "alpha" / "sessions" / SID
    _make_active(sd)
    record = box / "probe-output.txt"
    r = _sweep(box, _recording_shim(box, record))
    assert r.returncode == 0, r.stderr
    assert sd.is_dir(), "the control dir is active too: the sweep must keep it"
    lines = _probe_lines(record)
    assert len(lines) == len(RECENT), f"control expected all {len(RECENT)} recent files, got {lines}"
