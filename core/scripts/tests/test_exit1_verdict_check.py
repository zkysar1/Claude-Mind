#!/usr/bin/env python3
"""
Tests for exit1-verdict-check.py (g-306-741).

Verification outcome 2: A check at commit time or in the scoped test tier catches
a planted script that documents exit 1 as a block and passes one that documents 3.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# Path to the check script
CHECK_SCRIPT = Path(__file__).parent.parent / "exit1-verdict-check.py"


def run_check(*args, expect_rc=0):
    """Run the check script and return (rc, stdout, stderr)."""
    result = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), *args],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[3],  # Repo root
    )
    if expect_rc is not None:
        assert result.returncode == expect_rc, (
            f"Expected rc={expect_rc}, got {result.returncode}\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
    return result.returncode, result.stdout, result.stderr


def create_planted_script(content: str, filename: str = "planted_test.py") -> Path:
    """Create a temporary Python script with the given content in session scratch."""
    # Use session scratch dir (not /tmp, which is blocked by hook)
    scratch_dir = Path(__file__).parent.parent.parent / "agents" / "alpha" / "temp" / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = scratch_dir / filename
    tmp_file.write_text(content, encoding="utf-8")
    return tmp_file


class TestExit1VerdictCheck:
    """Test the exit1-verdict-check.py script."""

    def test_catches_planted_exit1_as_block(self):
        """Check catches a script documenting exit 1 as block (verdict)."""
        planted = create_planted_script(
            '''"""Test script documenting exit 1 as a block verdict."""
import sys
# This script documents exit 1 = refuse/block
# exit 1: block the operation
def main():
    if some_condition():
        print("Refusing: condition met")
        sys.exit(1)  # exit 1 = refuse
'''
        )
        try:
            rc, stdout, stderr = run_check("--file", str(planted), expect_rc=1)
            assert "planted_test.py" in stdout
            assert "block" in stdout.lower() or "refuse" in stdout.lower()
        finally:
            planted.unlink()

    def test_passes_planted_exit3_verdict(self):
        """Check passes a script documenting exit 3 as verdict (not exit 1)."""
        planted = create_planted_script(
            '''"""Test script documenting exit 3 as a verdict."""
import sys
# This script uses exit 3 for verdicts, not exit 1
# exit 3: conflict detected
def main():
    if conflict():
        print("Conflict detected")
        sys.exit(3)  # exit 3 = conflict (verdict)
'''
        )
        try:
            rc, stdout, stderr = run_check("--file", str(planted), expect_rc=0)
            assert "No scripts found" in stdout
        finally:
            planted.unlink()

    def test_passes_exit1_as_error(self):
        """Check passes a script where exit 1 means error, not verdict."""
        planted = create_planted_script(
            '''"""Test script where exit 1 means error/crash."""
import sys
# This script uses exit 1 for errors only
def main():
    try:
        risky_operation()
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)  # exit 1 = error (not verdict)
'''
        )
        try:
            rc, stdout, stderr = run_check("--file", str(planted), expect_rc=0)
            assert "No scripts found" in stdout
        finally:
            planted.unlink()

    def test_exception_marker_suppresses_hit(self):
        """Check skips files with # exit1-verdict-exception marker."""
        planted = create_planted_script(
            '''"""Test script with exception marker."""
# exit1-verdict-exception: exit 1 is used for verdict but also error paths
import sys
# exit 1: block (but this file has exception marker)
def main():
    if block_condition():
        sys.exit(1)
'''
        )
        try:
            rc, stdout, stderr = run_check("--file", str(planted), expect_rc=0)
            assert "No scripts found" in stdout
        finally:
            planted.unlink()

    def test_json_output_format(self):
        """Check --json flag produces valid JSON output."""
        planted = create_planted_script(
            '''"""Test script for JSON output."""
# exit 1 = refuse
import sys
def main():
    sys.exit(1)
'''
        )
        try:
            rc, stdout, stderr = run_check("--file", str(planted), "--json", expect_rc=1)
            data = json.loads(stdout)
            assert isinstance(data, list)
            assert len(data) > 0
            assert "file" in data[0]
            assert "context" in data[0]
        finally:
            planted.unlink()

    def test_missing_file_error(self):
        """Check exits 2 when file not found."""
        rc, stdout, stderr = run_check("--file", "/nonexistent/file.py", expect_rc=2)
        assert "not found" in stderr.lower()

    def test_real_scripts_scan(self):
        """Check scans real core/scripts and finds expected hits."""
        # This test verifies the check works on the actual codebase
        rc, stdout, stderr = run_check(expect_rc=None)
        # Should exit 0 or 1 depending on whether hits are found
        assert rc in (0, 1)
        if rc == 1:
            # If hits found, output should list them
            assert "Found" in stdout or "ADVISORY" in stdout


# ── Wiring pin (, verification outcome 3) ─────────────────────────
# The scanner is only useful if a commit actually runs it. core/githooks/pre-commit
# carries the advisory slot that invokes it over staged core/scripts/*.py. This test
# goes RED when that slot is removed from the hook (deleting the slot in a scratch
# copy makes it fail; restoring it makes it green) — the outcome-3 evidence. It is a
# wiring pin, NOT a _gate pin: the slot is advisory (`|| true`), so it is deliberately
# not in test_precommit_gate_coverage.py's _gate argv table.
import re

REPO = Path(__file__).resolve().parents[3]
PRECOMMIT_HOOK = REPO / "core" / "githooks" / "pre-commit"

# The exact invocation the slot makes. Pinned as a literal so a rewiring (renamed
# script, changed flag, moved to a _gate that would BLOCK) fails here.
EXIT1_SLOT_INVOCATION = '$PY "$REPO/core/scripts/exit1-verdict-check.py" --file "$REPO/$_e1f"'


def test_precommit_hook_wires_exit1_verdict_advisory():
    """The pre-commit hook invokes exit1-verdict-check.py over staged core/scripts/*.py."""
    assert PRECOMMIT_HOOK.is_file(), f"hook missing: {PRECOMMIT_HOOK}"
    hook_text = PRECOMMIT_HOOK.read_text(encoding="utf-8")

    # (a) The scanner is invoked.
    assert "exit1-verdict-check.py" in hook_text, (
        "the pre-commit hook no longer references exit1-verdict-check.py — the "
        "advisory slot (g-378-18999) was removed"
    )

    # (b) The exact invocation shape is present.
    assert EXIT1_SLOT_INVOCATION in hook_text, (
        f"the exit1 advisory invocation changed or was removed; expected: {EXIT1_SLOT_INVOCATION}"
    )

    # (c) The slot is scoped to staged core/scripts/*.py and starts no python when
    #     none is staged (outcome 2): the scanner call sits inside a staged-scope
    #     conditional, not at the top level of the hook.
    assert re.search(r"^if git diff --cached.*core/scripts/.*\.py", hook_text, re.M), (
        "the exit1 advisory is not gated on a staged core/scripts/*.py conditional"
    )

    # (d) The slot is ADVISORY, never blocking: its scanner call carries `|| true`,
    #     so a hit (scanner rc 1) does not abort the hook and block the commit.
    assert re.search(
        r"exit1-verdict-check\.py.*\|\|\s*true", hook_text
    ), "the exit1 advisory is not non-blocking (missing `|| true`); it must never block a commit"


def _slot_block() -> str:
    """The exit1 advisory block of the hook, from its comment to the closing `fi`."""
    text = PRECOMMIT_HOOK.read_text(encoding="utf-8")
    start = text.index("# ADVISORY: exit-1-as-verdict scan")
    return text[start:text.index("\nfi\n", start) + len("\nfi\n")]


def test_precommit_advisory_prints_one_line_per_hit_and_nothing_when_clean(tmp_path):
    """Runs the slot itself: one line naming an exit-1 script, silence for an exit-3 one, and
    one line per file when the scanner cannot run. Reading the hook's text alone passed while a
    clean script still printed a message and a hit printed six lines (g-378-18999)."""
    import os
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _bash_helpers import BASH

    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    scanner = scripts / "exit1-verdict-check.py"
    scanner.write_text(CHECK_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    (scripts / "blocks.py").write_text('"""Gate. exit 1 = block the write."""\n', encoding="utf-8")
    (scripts / "exits3.py").write_text('"""Gate. exit 3 = block the write."""\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    subprocess.run(["git", "-C", str(tmp_path), "add", "core/scripts/blocks.py", "core/scripts/exits3.py"],
                   check=True, env=env)
    script = (f'REPO="{tmp_path.as_posix()}"\n_py() {{ "{Path(sys.executable).as_posix()}" "$@"; }}\n'
              f'PY=_py\ncd "$REPO"\n{_slot_block()}')

    def run_slot():
        cp = subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=env, timeout=120)
        assert cp.returncode == 0, cp.stderr
        return [ln for ln in (cp.stdout + cp.stderr).splitlines() if ln.strip()]

    lines = run_slot()
    assert len(lines) == 1 and "core/scripts/blocks.py documents exit 1" in lines[0], lines
    scanner.unlink()
    lines = run_slot()
    assert len(lines) == 2 and all("did not run on core/scripts/" in ln for ln in lines), lines


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
