"""run-invisible-suites.sh refuses an unknown argument before it runs anything ().

Its modes each match $1 on their own (--resolve-only, --files, --list), and an
argument none of them knew fell through to the FULL run, so `--help` started every
invisible suite.

Hermetic: MIND_AGENT is removed and MIND_AGENTS_ROOT points at an empty directory,
so no agent binding resolves. A run that got past the argument check would then SKIP
the dispatch loudly with exit 0 instead of running suites. That makes exit 0 the
signature of the old fall-through, and keeps this file from ever dispatching a suite.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

RUNNER = Path(__file__).resolve().parent / "run-invisible-suites.sh"


def _run(args, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "MIND_AGENT"}
    env["MIND_AGENTS_ROOT"] = str(tmp_path)
    return subprocess.run([BASH, str(RUNNER), *args], capture_output=True, text=True,
                          timeout=120, env=env)


@pytest.mark.parametrize("arg", ["--help", "--no-such-flag", "-l"])
def test_an_unknown_first_argument_is_refused_before_anything_runs(arg, tmp_path):
    proc = _run([arg], tmp_path)
    assert proc.returncode == 2, (proc.returncode, proc.stdout[-400:], proc.stderr[-400:])
    assert f"unknown argument: {arg}" in proc.stderr
    assert "invisible-suites:" not in proc.stdout, proc.stdout[-400:]   # no skip, no tally


def test_resolve_only_still_answers(tmp_path):
    """POSITIVE CONTROL: a check that refused every argument would pass the test above."""
    proc = _run(["--resolve-only"], tmp_path)
    assert proc.returncode == 0, (proc.stdout[-400:], proc.stderr[-400:])
    assert proc.stdout.startswith("agent= resolution=none"), proc.stdout
