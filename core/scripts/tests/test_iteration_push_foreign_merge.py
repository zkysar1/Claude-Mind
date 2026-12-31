"""test_iteration_push_foreign_merge.py — iteration-push never aborts a merge it did not start ().

Before: _ip_merge_conflicted() was true whenever .git/MERGE_HEAD existed, so an integrate that met ANOTHER session's open
merge (a worker's own-merge resolve window) logged a conflict and ran `git merge --abort`, destroying that merge.
Now: a MERGE_HEAD present before this run's merge step starts is left alone and the integrate is skipped with a logged reason;
a conflict this run started is still aborted.

Hermetic: a bare origin plus two clones under tmp_path, file:// only.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push import (  # noqa: E402,F401
    PUSH_SH, _clone_pair, _commit_file, _default_flags, _must, _tip, dead_daemon_hop,
)


def _run(repo: Path, log_file: Path):
    env = dict(os.environ)
    env["ITERATION_PUSH_LOG_FILE"] = str(log_file)
    proc = subprocess.run([BASH, str(PUSH_SH), "--repo", str(repo), *_default_flags("--no-push")],
                          capture_output=True, text=True, env=env, timeout=180)
    text = proc.stdout + proc.stderr
    if log_file.exists():
        text += log_file.read_text(encoding="utf-8")
    return proc, text


def test_a_merge_another_session_left_open_is_not_aborted(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "x.txt", "x1\n", "base x")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    # Another session on A's checkout opens a merge and leaves it uncommitted (its resolve window).
    _must(a, "checkout", "-q", "-b", "side")
    _commit_file(a, "side.txt", "s\n", "side work")
    _must(a, "checkout", "-q", "main")
    _commit_file(a, "main-only.txt", "m\n", "A: main work")
    _must(a, "merge", "--no-commit", "--no-ff", "side")
    merge_head = a / ".git" / "MERGE_HEAD"
    assert merge_head.exists(), "setup: the foreign merge is not open"
    before = merge_head.read_text()
    # Upstream moves, so this run has something to integrate.
    _commit_file(b, "b.txt", "b\n", "B: upstream work")
    _must(b, "push", "-q", "origin", "main")

    proc, text = _run(a, tmp_path / "push.log")

    assert merge_head.exists(), f"the other session's merge was destroyed:\n{text}"
    assert merge_head.read_text() == before, "MERGE_HEAD changed under the other session"
    assert "foreign merge open" in text, f"the skip was not logged with its reason:\n{text}"
    assert "aborted cleanly" not in text, f"a merge was aborted:\n{text}"
    assert not (a / "b.txt").exists(), "upstream work was integrated into a tree with another session's merge open"


def test_a_conflict_this_run_started_is_still_aborted(tmp_path):
    origin, a, b = _clone_pair(tmp_path)
    _commit_file(a, "c.txt", "c1\n", "base c")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(b, "c.txt", "c1\nfrom-b\n", "B: c")
    _must(b, "push", "-q", "origin", "main")
    _commit_file(a, "c.txt", "c1\nfrom-a\n", "A: c")
    tip = _tip(a)

    proc, text = _run(a, tmp_path / "push.log")

    assert "foreign merge open" not in text, f"a conflict this run started was read as foreign:\n{text}"
    assert "CONFLICT" in text, f"the conflict was not reported (positive control):\n{text}"
    assert not (a / ".git" / "MERGE_HEAD").exists(), "a conflict state was left behind"
    assert _tip(a) == tip, "the local tip moved on a conflicting integrate"
