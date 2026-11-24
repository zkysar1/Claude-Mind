"""run-invisible-suites.sh --list and run-scoped-suite.py agree on which test files pytest cannot see.

The runner's .py half is a bash-ERE port of run-scoped-suite.py's _TOP_LEVEL_TEST, and its comment
records that the two were compared once, by hand, over every test file (2026-09-27). g-115-14513
changed how the runner applies that predicate: one grep -L for the whole directory instead of one
grep per file, which took 104 s per enumeration on a Windows box against 1.4 s after. This pins the
agreement over the real tests directory instead of leaving it to that one comparison. It only reads
files; no suite runs.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _bash_helpers import BASH  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
RUNNER = TESTS_DIR / "run-invisible-suites.sh"
MODULE_PATH = TESTS_DIR.parent / "run-scoped-suite.py"


def _top_level_test():
    spec = importlib.util.spec_from_file_location("run_scoped_suite", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._TOP_LEVEL_TEST


def test_list_names_exactly_the_py_files_the_python_predicate_finds_no_test_in():
    # stdin=DEVNULL: a grep handed no file operand reads stdin, and a capture timeout cannot stop a
    # hung Git Bash child on Windows (guard-4375), so a regression there must fail, not hang.
    proc = subprocess.run([BASH, RUNNER.as_posix(), "--list"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=600)
    assert proc.returncode == 0, proc.stderr[-800:]
    lines = proc.stdout.splitlines()
    assert lines and lines[-1].startswith("── "), proc.stdout[-400:]
    listed = {line for line in lines[:-1] if line.endswith(".py")}
    pattern = _top_level_test()
    expected = set()
    for path in TESTS_DIR.glob("test_*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not pattern.search(text):
            expected.add(path.name)
    assert expected, "positive control: the tests directory holds at least one main()-style file"
    assert listed == expected, {"runner only": sorted(listed - expected),
                                "python only": sorted(expected - listed)}
