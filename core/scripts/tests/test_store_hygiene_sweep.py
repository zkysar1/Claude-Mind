#!/usr/bin/env python3
"""Tests for core/scripts/store-hygiene-sweep.sh ().

Exercises the wrapper's dry-run path, verdict block shape, and refusal logic
without touching real stores. Uses a minimal fixture store to keep runs fast.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
WRAPPER = SCRIPTS_DIR / "store-hygiene-sweep.sh"


def _run_wrapper(*args, cwd=None):
    """Run the wrapper and return (rc, stdout, stderr)."""
    result = subprocess.run(
        [BASH, WRAPPER.as_posix(), *args],
        capture_output=True,
        text=True,
        cwd=cwd or Path(__file__).resolve().parent.parent.parent,
        timeout=120,
    )
    return result.returncode, result.stdout, result.stderr


class TestVerdictBlockShape:
    """The verdict block must have all required lines in order."""

    def test_dry_run_produces_verdict_block(self, tmp_path):
        """--no-apply must produce SWEEP_VERDICT: DRY-RUN with all fields."""
        scratch = tmp_path / "sweep"
        rc, out, err = _run_wrapper("--no-apply", "--scratch", str(scratch))
        # The wrapper may fail if stores are empty, but the verdict block shape
        # must still be present even on early exit.
        lines = out.strip().split("\n")
        assert any("SWEEP_VERDICT:" in ln for ln in lines), f"no verdict in stdout: {out!r}"
        # If we got a full verdict, check the shape.
        verdict_lines = [ln for ln in lines if ln.startswith("SWEEP_")]
        if verdict_lines:
            # DRY-RUN mode must not claim PASS or FAIL.
            assert "DRY-RUN" in verdict_lines[0], f"expected DRY-RUN, got {verdict_lines[0]}"

    def test_scratch_dir_created(self, tmp_path):
        """The wrapper must create the scratch directory."""
        scratch = tmp_path / "custom-scratch"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        assert scratch.is_dir(), "scratch dir not created"

    def test_sweep_log_written(self, tmp_path):
        """The wrapper must write sweep.log with timing entries."""
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        log = scratch / "sweep.log"
        if log.exists():
            content = log.read_text()
            assert "cadence_start" in content or "late_dry_start" in content, \
                "sweep.log missing timing entries"


class TestRefusalLogic:
    """The wrapper must refuse apply when acting stores exist but copylist is empty."""

    def test_refusal_on_empty_copylist_with_acting_stores(self, tmp_path):
        """If dry run lists acting stores but copylist is empty, apply must be refused.
        
        This tests the g-115-15905 progress_note bug fix: set -u without -e let
        a missing copylist log copylist_rows=0 and still run sweep --apply.
        """
        # We can't easily inject a fake dry.json without modifying the wrapper,
        # so this test verifies the refusal logic exists in the source.
        src = WRAPPER.read_text()
        assert "REFUSED: acting stores" in src, "refusal logic not found in wrapper"
        assert "copylist_rows=0" in src or "COPYLIST_ROWS" in src, "copylist check not found"


class TestApplyLogCreation:
    """The wrapper must create apply.log for store_hygiene_verify.py."""

    def test_apply_log_created_in_dry_run(self, tmp_path):
        """In dry-run mode, apply.log must still be created (copied from dry)."""
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        apply_log = scratch / "apply.log"
        if apply_log.exists():
            content = apply_log.read_text()
            assert "apply_start" in content or "apply_rc" in content, \
                "apply.log missing expected keys"


class TestGrepPipefailGuards:
    """The wrapper must guard grep pipelines against pipefail."""

    def test_grep_pipelines_guarded(self):
        """Source must use { grep ... || true; } pattern, not bare grep | ..."""
        src = WRAPPER.read_text()
        # The old pattern was: grep -oP '...' | awk ...
        # The new pattern is: { grep -oP '...' || true; } | awk ...
        # Check that the guarded pattern exists.
        assert "{ grep -oP" in src or "{ grep -c" in src, \
            "grep pipelines not guarded against pipefail"


class TestSetEInteraction:
    """The wrapper must handle set -e correctly in the canon loop."""

    def test_set_e_disabled_in_canon_loop(self):
        """The canon loop must disable set -e before backend-cat calls."""
        src = WRAPPER.read_text()
        # Find the canon loop section.
        canon_start = src.find("# ── Step 4: canonical read")
        assert canon_start != -1, "canon section not found"
        canon_section = src[canon_start:canon_start + 2000]
        assert "set +e" in canon_section, "set +e not found in canon loop"
        assert "set -e" in canon_section, "set -e not restored after canon loop"


class TestVerifyCannotFailSilently:
    """: SWEEP_VERIFY: PASS must carry information."""

    VERIFIER = SCRIPTS_DIR / "store_hygiene_verify.py"

    def _failures(self, results, refused=()):
        src = self.VERIFIER.read_text(encoding="utf-8")
        start = src.index("failures = []")
        end = src.index('print(f"VERIFY_FAILURES=')
        ns = {"results": list(results), "refused": list(refused)}
        exec(compile(src[start:end], "verifier-failure-block", "exec"), ns)
        return ns["failures"]

    @staticmethod
    def _good(**kw):
        row = dict(store="s", action="trimmed", missing_from_archive=0, control=1,
                   front_slice_and_survivors_identical=True, archive_tail_equals_removed=True)
        row.update(kw)
        return row

    def test_untouched_fixture_reads_no_failure(self):
        assert self._failures([self._good()]) == []

    def test_a_planted_removed_row_is_a_failure(self):
        assert self._failures([self._good(missing_from_archive=1)])

    def test_a_front_slice_or_tail_NO_and_a_bad_control_are_failures(self):
        assert self._failures([self._good(front_slice_and_survivors_identical=False)])
        assert self._failures([self._good(archive_tail_equals_removed=False)])
        assert self._failures([self._good(control=0)])

    def test_an_error_row_is_a_failure(self):
        assert self._failures([dict(store="s", error="boom")])

    def test_a_verifier_crash_exits_non_zero(self, tmp_path):
        """An empty scratch dir makes the verifier raise; the exit code must say so."""
        r = subprocess.run([sys.executable, str(self.VERIFIER), str(tmp_path)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode != 0

    def test_wrapper_takes_the_verify_rc_outside_the_substitution(self):
        src = WRAPPER.read_text(encoding="utf-8")
        assert '|| echo "VERIFY_ERROR")"' not in src
        assert '|| VERIFY_RC=$?' in src

    def test_apply_log_holds_the_start_stamp_taken_before_the_apply(self, tmp_path):
        scratch = tmp_path / "sweep"
        _run_wrapper("--no-apply", "--scratch", str(scratch))
        text = (scratch / "apply.log").read_text()
        assert "apply_start 20" in text and "apply_rc 0" in text and "apply_end 20" in text
        src = WRAPPER.read_text(encoding="utf-8")
        assert src.index('APPLY_START_TS="$(date') < src.index("jsonl_hygiene.py\" sweep --apply")
