"""receipted-dir.sh is the shell face of temp_decisions.is_receipted_dir, the one
receipt predicate (g-115-12044). Exit 0 receipted, 1 not, 2 missing, unreadable
or misused: a missing dir must never read as "no receipt, delete it", which is
what encode-session's `ls "$S" | grep` keep step did with $S unset."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(SCRIPTS / "receipted-dir.sh"), *args],
                          capture_output=True, text=True, timeout=60)


def test_each_answer_has_its_own_exit_code(tmp_path):
    rcpt = tmp_path / "rcpt"
    rcpt.mkdir()
    (rcpt / "RECEIPT.cleanup-20261022.md").write_text("x", encoding="utf-8")
    marked = tmp_path / "marked"
    marked.mkdir()
    (marked / ".archive-marker").write_text("", encoding="utf-8")
    nested = tmp_path / "nested"
    (nested / "sub").mkdir(parents=True)
    (nested / "sub" / "RECEIPT.md").write_text("x", encoding="utf-8")
    assert _run(str(rcpt)).returncode == 0
    assert _run(str(marked)).returncode == 0, ".archive-marker is a receipt too"
    assert _run(str(nested)).returncode == 1, "only a TOP-level receipt counts"


def test_a_missing_dir_or_a_bad_call_is_2_never_1(tmp_path):
    r = _run(str(tmp_path / "missing"))
    assert r.returncode == 2 and "cannot read" in r.stderr, r.stderr
    assert _run().returncode == 2
    assert _run(str(tmp_path), str(tmp_path)).returncode == 2
