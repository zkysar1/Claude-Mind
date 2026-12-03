"""A POSIX-only call in a skipif predicate voids the whole chunk on Windows.

REGRESSION GUARD for the 2026-09-22 void run (g-115-10621, guard-7328).

`@pytest.mark.skipif(os.geteuid() != 0, ...)` looks like it scopes one test.
It does not: a skipif PREDICATE IS EVALUATED AT MODULE SCOPE, so on a box
without `os.geteuid` the bare call raises AttributeError during COLLECTION,
pytest reports rc=2 / Interrupted for the ENTIRE CHUNK, and every remaining
file in that chunk never runs. One line in test_owncloud_endpoint_flip.py
took 772 of 1545 files with it and the run emitted `VERDICT: INVALID` after
1h53m.

Correct form -- hasattr FIRST, so the short-circuit keeps the second operand
from ever being evaluated:

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, ...)

This test lives IN the suite deliberately: the population it guards is the
suite, and a file that breaks the rule is found wherever it sits, regardless
of which chunk dies. Distinct from guard-6825, which silently zeroes ONE
file's tests and reports GREEN -- this failure is loud but arrives hours late.

Widened 2026-11-30: the same voiding came from a `parametrize` list holding `signal.SIGHUP`, which the
skipif-only scan never read. A Windows full run lost chunk 02 (nothing collected, 17 minutes in, after 7 hours
of chunks 00 and 01). Every decorator argument is evaluated at import, so the checker now reads every decorator
and every module-level or class-level statement, not only skipif.
"""
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CHECKER = REPO / "core" / "scripts" / "check-skipif-portability.py"


def _run(*targets):
    return subprocess.run(
        [sys.executable, str(CHECKER), *map(str, targets)],
        capture_output=True, text=True, cwd=str(REPO),
    )


def _declared_testpaths():
    """The roots pytest.ini declares: what the full suite collects, so what a collection error can void."""
    text = (REPO / "pytest.ini").read_text(encoding="utf-8")
    return re.search(r"(?ms)^testpaths\s*=\s*\n(.*?)^\S", text).group(1).split()


def test_live_tree_has_no_unguarded_posix_only_name_at_import():
    """The real suite must be clean. A red here names the offending file."""
    proc = _run()   # no argument: every testpath pytest.ini declares
    assert proc.returncode == 0, (
        "unguarded POSIX-only name evaluated at import -- this voids the "
        "whole chunk on Windows (guard-7328):\n" + proc.stdout + proc.stderr
    )
    assert "PASS" in proc.stdout
    for testpath in _declared_testpaths():
        assert testpath in proc.stdout, "POSITIVE CONTROL: %s was scanned" % testpath


def test_checker_catches_the_defect(tmp_path):
    """Positive control (guard-1311): the pre-fix shape MUST go red.

    Without this, a checker that silently matched nothing would pass forever
    and the guard would be indistinguishable from no guard at all.
    """
    (tmp_path / "test_fixture.py").write_text(
        "import os\nimport pytest\n\n"
        '@pytest.mark.skipif(os.geteuid() != 0, reason="pre-fix shape")\n'
        "def test_x():\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 1, "checker failed to flag the defect: " + proc.stdout
    assert "FAIL" in proc.stdout


def test_checker_catches_multiline_decorator(tmp_path):
    """The defect spanning lines -- what a single-line grep would miss."""
    (tmp_path / "test_fixture.py").write_text(
        "import os\nimport pytest\n\n"
        "@pytest.mark.skipif(\n"
        "    os.geteuid() != 0,\n"
        '    reason="spans lines",\n'
        ")\n"
        "def test_x():\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 1, "multi-line decorator not flagged: " + proc.stdout


def test_checker_catches_a_posix_only_signal_in_parametrize(tmp_path):
    """The 2026-11-30 shape, copied literally (guard-920): a skipif above does not stop the parametrize list below it,

    because every decorator argument is evaluated at import and Windows has no SIGHUP.
    """
    (tmp_path / "test_fixture.py").write_text(
        "import signal\nimport sys\nimport pytest\n\n"
        '@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")\n'
        '@pytest.mark.parametrize("sig,rc", [(signal.SIGTERM, 143), (signal.SIGHUP, 143), (signal.SIGINT, 130)])\n'
        "def test_x(sig, rc):\n    assert sig\n",
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 1, "parametrize with signal.SIGHUP not flagged: " + proc.stdout
    assert "signal.SIGHUP" in proc.stdout
    assert "signal.SIGTERM" not in proc.stdout, "the portable names are not what is flagged"


def test_checker_catches_a_posix_only_signal_in_a_module_constant(tmp_path):
    """A constant built at module scope runs at import exactly like a decorator argument."""
    (tmp_path / "test_fixture.py").write_text(
        "import signal\n\nSIGNALS = (signal.SIGTERM, signal.SIGALRM)\n\n"
        "def test_x():\n    assert SIGNALS\n",
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 1, "module-level constant with signal.SIGALRM not flagged: " + proc.stdout
    assert "signal.SIGALRM" in proc.stdout


def test_checker_accepts_the_portable_signal_forms(tmp_path):
    """Negative control: each form below runs on Windows, so none may be flagged.

    A name resolved inside the test, a use inside a body, a hasattr guard, a platform branch, and prose that
    only mentions the name (the checker reads the AST, so a docstring is not code).
    """
    (tmp_path / "test_fixture.py").write_text(
        '"""Prose that says signal.SIGHUP is not code."""\n'
        "import signal\nimport sys\nimport pytest\n\n"
        '@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])\n'
        "def test_resolved_inside(name):\n    assert getattr(signal, name, None) is None or name\n\n"
        "def test_in_a_body():\n    assert signal.SIGHUP\n\n"
        "HUP = signal.SIGHUP if hasattr(signal, \"SIGHUP\") else None\n\n"
        'if sys.platform != "win32":\n    POSIX_HUP = signal.SIGHUP\n',
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 0, "a portable form was wrongly flagged: " + proc.stdout


def test_checker_accepts_the_hasattr_guard(tmp_path):
    """Negative control: the sanctioned form must NOT be flagged.

    Pins that the hasattr guard is what flips the verdict -- otherwise the
    checker could be failing for some unrelated reason.
    """
    (tmp_path / "test_fixture.py").write_text(
        "import os\nimport pytest\n\n"
        "@pytest.mark.skipif(not hasattr(os, \"geteuid\") or os.geteuid() != 0,\n"
        '                    reason="fixed shape")\n'
        "def test_x():\n    assert True\n",
        encoding="utf-8",
    )
    proc = _run(tmp_path)
    assert proc.returncode == 0, "hasattr-guarded form wrongly flagged: " + proc.stdout


def test_absent_directory_skips_rather_than_fails(tmp_path):
    """A missing target is not a regression -- must not go permanently red."""
    proc = _run(tmp_path / "does-not-exist")
    assert proc.returncode == 0
    assert "SKIP" in proc.stdout
