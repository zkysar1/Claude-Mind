"""board-post.sh answers --help with its usage instead of refusing it (2026-11-21).

Measured 2026-11-21 on the worker Bodies: 43 of 51 `board-post.sh --help` calls since 11-14 were
refused as an unknown argument, and each refusal was followed by a read of the script's source.
Pinned: -h and --help print the usage on stdout and exit 0 without reading stdin or posting, also
after other flags; the usage names every flag the parse loop accepts, so a new flag cannot be left
out of it; and an unknown flag is still refused.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

REAL = SCRIPT_DIR.parent / "board-post.sh"


def _run(tmp_path, *argv):
    """The real script, copied alone into a tmp tree: no write guard, no runtime, no daemon."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy(REAL, scripts / "board-post.sh")
    return subprocess.run([BASH, str(scripts / "board-post.sh"), *argv], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60, cwd=str(tmp_path))


def _parsed_flags():
    """The flags the parse loop accepts, read from its case labels."""
    text = REAL.read_text(encoding="utf-8")
    start = text.index("# --- Parse args")
    end = start + re.search(r"^done$", text[start:], re.M).start()
    return sorted(set(re.findall(r"^\s*(--[a-z][a-z-]*)\)", text[start:end], re.M)))


@pytest.mark.parametrize("argv", [["--help"], ["-h"], ["--channel", "x", "--help"]],
                         ids=["long", "short", "after-other-flags"])
def test_help_prints_the_usage_and_posts_nothing(tmp_path, argv):
    proc = _run(tmp_path, *argv)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("Usage: "), proc.stdout
    assert "read from STDIN" in proc.stdout
    assert proc.stderr == "", proc.stderr


def test_the_usage_names_every_flag_the_parser_accepts(tmp_path):
    flags = _parsed_flags()
    assert len(flags) >= 7, f"control: the case labels were not read: {flags}"
    usage = _run(tmp_path, "--help").stdout
    missing = [f for f in flags if f not in usage]
    assert not missing, f"flags the parser accepts but --help does not name: {missing}"


def test_an_unknown_flag_is_still_refused(tmp_path):
    proc = _run(tmp_path, "--message", "hi")
    assert proc.returncode == 1
    assert "unknown argument '--message'" in proc.stderr
    assert proc.stdout == ""
