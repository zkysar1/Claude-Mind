"""iteration-commit.sh's stale-lock clear finds the lock in a linked worktree.

In a linked worktree `.git` is a FILE (a `gitdir:` pointer), and the worktree's
index.lock lives under the main repo's `.git/worktrees/<name>/`. The clear's
first test looked for `$REPO/.git/index.lock`, which never exists there, so a
dead lock in a worktree was never cleared and every commit from it kept failing
(left open after Ayoai-Mind PR 72). The judgement itself (_git_index_lock.py)
already resolves the git dir with `rev-parse --absolute-git-dir`; only the
shell's existence test was wrong.

The function is exercised as PRODUCTION BYTES: it is cut out of
iteration-commit.sh at test time and run in bash, never re-implemented.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPT_DIR = Path(__file__).resolve().parent.parent
ITERATION_COMMIT = SCRIPT_DIR / "iteration-commit.sh"


def _function_src() -> str:
    lines = ITERATION_COMMIT.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("clear_stale_git_lock_if_dead() {"))
    end = next(j for j in range(start, len(lines)) if lines[j] == "}")
    return "\n".join(lines[start:end + 1])


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path):
    main = tmp_path / "main"
    _git(tmp_path, "init", "-q", "-b", "main", str(main))
    _git(main, "config", "user.email", "fixture@example.invalid")
    _git(main, "config", "user.name", "fixture")
    (main / "a.txt").write_text("a")
    _git(main, "add", "a.txt")
    _git(main, "commit", "-q", "-m", "base")
    wt = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", "-b", "side", str(wt))
    assert (wt / ".git").is_file(), "fixture must be a linked worktree"
    return main, wt


def _stale_lock(repo: Path) -> Path:
    gitdir = Path(_git(repo, "rev-parse", "--absolute-git-dir"))
    lock = gitdir / "index.lock"
    lock.write_text("")
    then = time.time() - 3 * 3600
    os.utime(lock, (then, then))
    return lock


def _run_clear(repo: Path, tmp_path: Path):
    # The function finds _git_index_lock.py beside ${BASH_SOURCE[0]}: run it from a
    # temp dir holding a link to the real one, so the judgement is production's too.
    here = tmp_path / "scripts"
    here.mkdir(exist_ok=True)
    link = here / "_git_index_lock.py"
    if not link.exists():
        link.symlink_to(SCRIPT_DIR / "_git_index_lock.py")
    src = here / "clear.sh"
    src.write_text(f"""
SCRIPT_NAME=iteration-commit.sh
PYLAUNCH=python3
REPO={str(repo)!r}
{_function_src()}
clear_stale_git_lock_if_dead
""", encoding="utf-8")
    return subprocess.run([BASH, "-c", f"source {src.as_posix()!r}"],
                          capture_output=True, text=True, timeout=60)


def test_dead_lock_in_a_linked_worktree_is_cleared(repos, tmp_path):
    _, wt = repos
    lock = _stale_lock(wt)
    assert "worktrees" in str(lock)
    p = _run_clear(wt, tmp_path)
    assert p.returncode == 0, p.stderr
    assert not lock.exists(), p.stderr


def test_dead_lock_in_the_main_checkout_is_still_cleared(repos, tmp_path):
    main, _ = repos
    lock = _stale_lock(main)
    p = _run_clear(main, tmp_path)
    assert p.returncode == 0, p.stderr
    assert not lock.exists(), p.stderr


def test_no_lock_in_a_worktree_is_a_quiet_no(repos, tmp_path):
    _, wt = repos
    p = _run_clear(wt, tmp_path)
    assert p.returncode == 1
    assert "NOT cleared" not in p.stderr
