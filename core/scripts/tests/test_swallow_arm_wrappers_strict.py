""" -- ten wrappers still discarded an unknown flag with a bare `-*) shift;;` arm.

The class (g-115-4501 / g-115-4504): an unrecognised flag vanished and the NEXT argument slid into a positional
slot, so `guardrails-increment.sh <id> --apply <field>` incremented the wrong field at rc=0. The 14 siblings the
goal names were converted earlier; these ten were not. Each now refuses an unknown flag and a surplus positional
with exit 2 (never merely non-zero: the daemon transport also exits non-zero, guard-4475), and `-h|--help`
stays a successful no-op (guard-2680). The non-refused paths are pinned beside the refused ones, because a
refusal-only suite cannot see a false positive.

Every call here dies in argument parsing, before any daemon call, so none of them touches a store.
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv

# name -> number of positionals it takes (None: takes named flags and no positional ceiling is asserted)
POSITIONAL = {
    "pattern-signatures-update": 1,
    "journal-merge": 1,
    "journal-update": 1,
    "spark-questions-retire": 1,
    "pattern-signatures-set-status": 2,
    "guardrails-increment": 2,
    "reasoning-bank-increment": 2,
}
ALL = list(POSITIONAL) + ["meta-read", "utilization-stats", "spark-questions-increment"]


def _run(name, *args):
    return subprocess.run([BASH, str(SCRIPTS / f"{name}.sh"), *args], cwd=str(ROOT), capture_output=True,
                          text=True, timeout=60, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("name", ALL)
def test_an_unknown_flag_is_refused_with_exit_2(name):
    r = _run(name, "--no-such-flag")
    assert r.returncode == 2, (name, r.returncode, r.stderr)
    assert "unknown option '--no-such-flag'" in r.stderr and "refusing" in r.stderr
    assert "Accepted flags:" in r.stderr, "the refusal must name what IS accepted"


@pytest.mark.parametrize("name", ALL)
def test_help_is_still_a_successful_no_op(name):
    for flag in ("--help", "-h"):
        r = _run(name, flag)
        assert r.returncode == 0, (name, flag, r.returncode, r.stderr)
        assert f"Usage: {name}.sh" in r.stdout


@pytest.mark.parametrize("name,n", sorted(POSITIONAL.items()))
def test_a_surplus_positional_is_refused_with_exit_2(name, n):
    r = _run(name, *["x"] * (n + 1))
    assert r.returncode == 2, (name, r.returncode, r.stderr)
    assert "unexpected extra argument" in r.stderr


@pytest.mark.parametrize("name", sorted(POSITIONAL))
def test_a_flag_hiding_a_positional_is_refused_not_slid_into_its_slot(name):
    """The measured shape: the flag vanishes and the NEXT token fills a slot."""
    r = _run(name, "--apply", "rec-1")
    assert r.returncode == 2, (name, r.returncode, r.stderr)


@pytest.mark.parametrize("name", sorted(POSITIONAL))
def test_no_arguments_still_prints_usage_and_exits_1_not_2(name):
    """POSITIVE CONTROL: the missing-argument path is unchanged by the refusal."""
    r = _run(name)
    assert r.returncode == 1, (name, r.returncode, r.stderr)


def test_meta_read_accepted_flags_are_not_refused():
    r = _run("meta-read", "--field", "a.b", "--json")
    assert r.returncode == 1, "valid flags and no file reach the usage check, not the refusal"
    assert "unknown option" not in r.stderr


def test_utilization_stats_limit_is_not_refused():
    r = _run("utilization-stats", "--limit", "3")
    assert r.returncode == 1 and "unknown option" not in r.stderr


def test_spark_questions_increment_no_arguments_still_exits_1():
    r = _run("spark-questions-increment")
    assert r.returncode == 1 and "rec_id is required" in r.stderr
