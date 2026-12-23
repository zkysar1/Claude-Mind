"""stranded-claim-sweep.sh raises its own DID NOT COMPLETE line (, LLM-reduction item 432).

The orchestrator used to type a capture-and-test harness around this call at Phase -0.5c.1 on every
iteration: print the merged output, then a loud line when the sweep exited non-zero OR printed nothing,
because the .py prints its whole result on every exit path and silence means it did not finish. The
harness now lives in the wrapper. These tests run a copy of the real wrapper beside stub `_paths.sh`,
`_platform.sh` and `stranded-claim-sweep.py` files, so nothing touches a store, a daemon or the network.

The exit code is the sweep's own: the old skill call always ended with exit 0 (its trailing echo); the
wrapper adds only the line, so a silent rc-0 run still exits 0 with the line printed.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
WRAPPER = REPO / "core" / "scripts" / "stranded-claim-sweep.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations" / "SKILL.md"
ALARM = "[stranded-claim-sweep] DID NOT COMPLETE"


def _run(tmp_path: Path, stub_py: str, args=(), paths_extra: str = ""):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "stranded-claim-sweep.sh").write_bytes(WRAPPER.read_bytes())
    (scripts / "_paths.sh").write_text(
        f'PROJECT_ROOT="{tmp_path.as_posix()}"\nCORE_ROOT="{(tmp_path / "core").as_posix()}"\n{paths_extra}',
        encoding="utf-8")
    (scripts / "_platform.sh").write_text("export STUB_PLATFORM_SOURCED=1\n", encoding="utf-8")
    (scripts / "stranded-claim-sweep.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "Path('argv.txt').write_text(' '.join(sys.argv[1:]) + '|' + os.getcwd()"
        " + '|' + os.environ.get('STUB_PLATFORM_SOURCED', ''))\n" + stub_py,
        encoding="utf-8")
    r = subprocess.run([BASH, str(scripts / "stranded-claim-sweep.sh"), *args],
                       capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=str(REPO))
    argv = tmp_path / "argv.txt"
    return r, (argv.read_text(encoding="utf-8") if argv.exists() else None)


def test_clean_run_passes_through_with_no_line(tmp_path):
    r, argv = _run(tmp_path, 'print(\'{"scanned": 0}\')\n', args=("--apply",))
    assert r.returncode == 0
    assert r.stdout == '{"scanned": 0}\n'
    assert ALARM not in r.stdout + r.stderr
    # Args pass through, the cwd is PROJECT_ROOT and _platform.sh was sourced first.
    got_args, got_cwd, platform = argv.split("|")
    assert (got_args, platform) == ("--apply", "1")
    assert Path(got_cwd).resolve() == tmp_path.resolve()


def test_silent_rc0_run_prints_the_line_and_still_exits_0(tmp_path):
    r, argv = _run(tmp_path, "")
    assert argv is not None, "the stub never ran"
    assert r.returncode == 0
    assert ALARM + " (rc=0, bytes=0)" in r.stdout
    assert "this is NOT scanned=0" in r.stdout


def test_nonzero_rc_keeps_output_and_rc_and_prints_the_line(tmp_path):
    r, _ = _run(tmp_path, "print('partial')\nsys.exit(3)\n")
    assert r.returncode == 3
    lines = r.stdout.splitlines()
    assert lines[0] == "partial"
    assert lines[1].startswith(ALARM + " (rc=3, bytes=7)")


def test_stderr_counts_as_output_on_the_one_stream(tmp_path):
    r, _ = _run(tmp_path, "print('warn only', file=sys.stderr)\n")
    assert r.returncode == 0
    assert r.stdout == "warn only\n"
    assert r.stderr == ""
    assert ALARM not in r.stdout


def test_setup_failure_raises_the_line_before_the_sweep_runs(tmp_path):
    # A _paths.sh that dies under set -e never reaches the sweep: the old skill harness caught this
    # (its capture covered the whole wrapper), and the EXIT trap keeps it caught.
    r, argv = _run(tmp_path, "print('never')\n", paths_extra="false\n")
    assert argv is None
    assert r.returncode == 1
    assert ALARM + " (rc=1, bytes=0)" in r.stdout


def test_wrapper_shape_and_skill_call():
    text = WRAPPER.read_text(encoding="utf-8")
    for needle in ('source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"', 'cd "$PROJECT_ROOT"',
                   'source "$CORE_ROOT/scripts/_platform.sh"', "set -euo pipefail", "trap "):
        assert needle in text, needle
    assert "exec python3" not in text  # an exec would skip the line
    skill = SKILL.read_text(encoding="utf-8")
    section = skill.split("# Phase -0.5c.1: Stranded-Claim Sweep")[1].split("# Phase -0.5c.2:")[0]
    assert re.search(r"^Bash: bash core/scripts/stranded-claim-sweep\.sh --apply\s*$", section, re.M)
    assert "out=$(" not in section and ALARM not in section  # the harness is not typed in the skill
