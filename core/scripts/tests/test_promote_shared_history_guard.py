"""test_promote_shared_history_guard.py: promote --pr refuses a clone whose history origin lacks.

After an upstream history rewrite, an existing clone still holds the old history. --pr cuts its
branch from the clone's HEAD (or re-uses the promote branch) and pushes it as a new branch, which
the remote accepts, so the old history would be uploaded again. Step 4 now fetches origin/main and
refuses unless every root commit of what it would push is one of origin/main's root commits.

Observables: the exit code and what reached the remote (the bare repo's branches and the gh shim's
capture), as in test_promote_confidentiality_gate.py.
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

from test_promote import (  # noqa: E402
    _GIT,
    _git,
    _gitcfg,
    _mk_gh_shim,
    _mk_target_with_remote,
    _mk_world,
    _no_platform_memo,  # noqa: F401  (autouse; imported so the fixture applies here too)
    _run_promote_pr,
    _setup_promote_source,
    requires_git,
)

BRANCH = "promote/v1.0.0"
REFUSAL = "holds history that origin/main does not"
_DATED = {"GIT_COMMITTER_DATE": "2020-01-01T00:00:00+0000", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00+0000"}


def _git_dated(repo: Path, *args: str) -> None:
    """A git call whose commits are dated before the source's, as _mk_target_with_remote dates its own."""
    subprocess.run([_GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True,
                   env={**os.environ, **_DATED})


def _rewrite_origin(tmp_path: Path, bare: Path, version: str = "0.0.1") -> None:
    """Replace origin's main with an unrelated root holding the same tree: a history rewrite, seen from an old clone."""
    new = tmp_path / "rewritten"
    (new / "mind_api" / "src").mkdir(parents=True)
    (new / "mind_api" / "src" / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    _git(new, "init", "-q")
    _gitcfg(new)
    _git(new, "add", "-A")
    _git_dated(new, "commit", "-q", "-m", "init (rewritten)")
    _git(new, "branch", "-M", "main")
    _git(new, "push", "-q", "--force", bare.as_posix(), "main:main")


def _assert_refused(r, bare: Path, cap: Path, why: str = REFUSAL) -> None:
    out = r.stdout + r.stderr
    assert r.returncode == 1, out[-3000:]
    assert why in out, out[-3000:]
    assert BRANCH not in _git(bare, "branch").stdout, "a refused promotion pushed its branch\n" + out[-2000:]
    assert not cap.exists() or "pr create" not in cap.read_text(encoding="utf-8"), "a refused promotion reached gh"


@requires_git
def test_a_clone_of_the_old_history_is_refused_before_anything_leaves(tmp_path):
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    _rewrite_origin(tmp_path, bare)
    shim, cap = _mk_gh_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    _assert_refused(r, bare, cap)


@requires_git
def test_a_clone_that_merged_the_rewritten_history_is_still_refused(tmp_path):
    """--allow-unrelated-histories gives HEAD a merge base with origin/main, and keeps the old root besides."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    _rewrite_origin(tmp_path, bare)
    _git(tgt, "fetch", "-q", "origin")
    _git_dated(tgt, "merge", "-q", "--allow-unrelated-histories", "--no-edit", "origin/main")
    shim, cap = _mk_gh_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    _assert_refused(r, bare, cap)


@requires_git
def test_a_left_over_promote_branch_on_the_old_history_is_refused(tmp_path):
    """HEAD matches the rewritten origin, but --pr re-uses an existing promote branch, so that branch is checked too."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    _git(tgt, "branch", BRANCH)  # left over from a promotion made on the old history
    _rewrite_origin(tmp_path, bare)
    _git(tgt, "fetch", "-q", "origin")
    _git(tgt, "reset", "-q", "--hard", "origin/main")
    shim, cap = _mk_gh_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    _assert_refused(r, bare, cap)


@requires_git
def test_an_origin_without_main_is_refused(tmp_path):
    """An origin holding no main (a new repo before its first push) proves nothing, so nothing is pushed into it."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, _bare = _mk_target_with_remote(tmp_path, "0.0.1")
    empty = tmp_path / "empty.git"
    subprocess.run([_GIT, "init", "--bare", "-q", str(empty)], capture_output=True, text=True, check=True)
    _git(tgt, "remote", "set-url", "origin", empty.as_posix())
    shim, cap = _mk_gh_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    _assert_refused(r, empty, cap, "could not fetch 'main' from origin")


@requires_git
def test_a_clone_that_shares_origin_history_passes_the_guard(tmp_path):
    """Control: the same run on an untouched clone passes the guard and pushes its branch."""
    src = _setup_promote_source(tmp_path, "1.0.0")
    world = _mk_world(tmp_path, "frontier")
    tgt, bare = _mk_target_with_remote(tmp_path, "0.0.1")
    shim, cap = _mk_gh_shim(tmp_path)
    r = _run_promote_pr(src, tgt, world, shim_dir=shim, gh_capture=cap)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert "every root commit is one of origin's" in out, out[-3000:]
    assert BRANCH in _git(bare, "branch").stdout, out[-2000:]
