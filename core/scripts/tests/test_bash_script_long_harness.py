"""run_bash_text runs a script longer than a Windows `bash -c` argument can carry ().

On Windows the MSYS runtime cuts an argument from a native parent at 8,186 characters
(guard-6212). A long generated harness passed with `bash -c` therefore runs only its
first part, with rc 0 when the cut falls between lines. run_bash_text writes the
script to a file instead, and the tests that run long harnesses go through it.

The first test fails on Windows if the helper ever passes the text as an argument
again. Elsewhere it passes either way, because only the Windows runtime cuts.

Run:
  py -3 -m pytest core/scripts/tests/test_bash_script_long_harness.py -q
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402

WINDOWS_ARG_CAP = 8186


def _long_script(n_bytes):
    """Filler lines, then a block whose output proves the whole text ran."""
    lines, size = [], 0
    while size < n_bytes:
        line = ": " + "x" * 70
        lines.append(line)
        size += len(line) + 1
    lines += ["if true; then", '  echo "END $#:$1:$2"', "fi"]
    return "\n".join(lines) + "\n"


def test_a_script_three_times_the_windows_argument_cap_runs_to_its_last_line():
    text = _long_script(3 * WINDOWS_ARG_CAP)
    assert len(text) > 3 * WINDOWS_ARG_CAP
    p = run_bash_text(text, "one", "two words", capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == "END 2:one:two words"


def test_the_file_holds_the_source_byte_for_byte():
    # Read through the script's own file: Git Bash ignores a CR in what it runs, so
    # only the file's bytes show whether a text-mode write added one on Windows.
    source = 'cat "$0"\n'
    p = run_bash_text(source, capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stdout == source.encode("utf-8")


def test_the_script_file_is_gone_after_the_run():
    p = run_bash_text('printf %s "$0"\n', capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert p.stdout.endswith(".sh"), p.stdout
    assert not Path(p.stdout).exists(), p.stdout
