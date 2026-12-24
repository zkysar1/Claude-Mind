"""graded-run-precheck.sh refuses every graded launch whose lever 2 is not armed.

The case for an explicit off (0/false/no/off) ended in `: ;;` behind a comment that said it
falls through to the refusal below. A shell `case` does not fall through, so without --strict
the gate printed nothing and returned 0: a graded run with the lever switched off was let go.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
GATE = TESTS.parent / "graded-run-precheck.sh"
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402


def _run(value, *args):
    env = {k: v for k, v in os.environ.items() if k != "PEARL_ENCODE_STEPS"}
    if value is not None:
        env["PEARL_ENCODE_STEPS"] = value
    return subprocess.run([BASH, GATE.as_posix(), *args], env=env, text=True,
                          encoding="utf-8", capture_output=True, timeout=60)


@pytest.mark.parametrize("strict", [(), ("--strict",)], ids=["plain", "strict"])
@pytest.mark.parametrize("value", ["0", "false", "no", "off", " OFF "])
def test_a_lever_switched_off_is_refused_with_and_without_strict(value, strict):
    r = _run(value, "--graded", "--env", "env-a", *strict)
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert "REFUSED (env env-a)" in r.stderr and "switched off" in r.stderr


@pytest.mark.parametrize("value", [None, "", "maybe"], ids=["unset", "empty", "malformed"])
def test_an_unset_or_malformed_lever_is_refused(value):
    r = _run(value, "--graded")
    assert r.returncode == 1 and "REFUSED" in r.stderr, (r.returncode, r.stderr)


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_an_armed_lever_passes(value):
    r = _run(value, "--graded", "--strict")
    assert r.returncode == 0 and "armed" in r.stdout, (r.returncode, r.stderr)


def test_a_run_that_is_not_graded_is_never_refused():
    assert _run("0", "--env", "env-a").returncode == 0
