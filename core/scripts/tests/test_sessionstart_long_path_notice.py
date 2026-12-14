"""test_sessionstart_long_path_notice.py -- Step 2.72 of sessionstart-orchestrator.sh ().

On a Windows box with long-path support off, Python cannot open a file whose path is over 260
characters, and the temp cited set lost 120 knowledge-tree nodes that way with no error. Step 2.72
reads the setting through Git Bash's registry view and prints one line while it is off. These tests
run the step's own text against a stand-in registry key, so each state is proved on any platform.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from _bash_helpers import BASH

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
ORCH = CORE_SCRIPTS / "sessionstart-orchestrator.sh"


def _step_text() -> str:
    text = ORCH.read_text(encoding="utf-8")
    start = text.index('\n_lp_key="') + 1
    end = text.index("_ss_mark 2.72", start)
    return text[start:end]


def _run(tmp_path: Path, value: bytes | None, key_exists: bool = True):
    key = tmp_path / "FileSystem"
    if key_exists:
        key.mkdir()
        if value is not None:
            (key / "LongPathsEnabled").write_bytes(value)
    driver = tmp_path / "driver.sh"
    driver.write_text(f'_lp_key="{key.as_posix()}"\n{_step_text()}\n', encoding="utf-8")
    return subprocess.run([BASH, driver.as_posix()], capture_output=True, text=True, timeout=60)


def test_off_prints_one_line_naming_the_fix(tmp_path):
    r = _run(tmp_path, b"\x00\x00\x00\x00")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) == 1 and lines[0].startswith("[long-paths]"), r.stdout
    assert "-Name LongPathsEnabled -Value 1" in lines[0], lines[0]


def test_a_missing_value_reads_as_off(tmp_path):
    r = _run(tmp_path, None)
    assert r.stdout.startswith("[long-paths]"), r.stdout


def test_on_prints_nothing(tmp_path):
    r = _run(tmp_path, b"\x01\x00\x00\x00")
    assert r.returncode == 0 and r.stdout == "", r.stdout


def test_no_registry_view_prints_nothing(tmp_path):
    """Linux, WSL and macOS have no /proc/registry, so the step says nothing there."""
    r = _run(tmp_path, None, key_exists=False)
    assert r.returncode == 0 and r.stdout == "", r.stdout


def test_the_step_sits_in_the_chain_before_the_detached_tail():
    text = ORCH.read_text(encoding="utf-8")
    assert (text.index("_ss_mark 2.71") < text.index("_ss_mark 2.72")
            < text.index("_ss_mark 2.76") < text.index("Start the detached tail"))
