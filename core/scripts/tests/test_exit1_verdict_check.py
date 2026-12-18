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


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
