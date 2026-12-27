"""read_git_head_sha names the commit whether the branch has a ref file or only a line in packed-refs."""
from __future__ import annotations

import pytest

from mind_api.src import read_git_head_sha

SHA = "0f348b72047af1fcfa055b2afba74a17ad67b149"
OTHER = "e44acd0b0a63d2a7142484d0c1999785fbc8f079"
PACKED = f"# pack-refs with: peeled fully-peeled sorted\n{OTHER} refs/heads/main-old\n{SHA} refs/heads/main\n^{OTHER}\n"


def _git_dir(root, head="ref: refs/heads/main\n"):
    git = root / ".git"
    git.mkdir()
    (git / "HEAD").write_text(head, encoding="utf-8")
    return git


def test_ref_file(tmp_path):
    git = _git_dir(tmp_path)
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / "main").write_text(SHA + "\n", encoding="utf-8")
    (git / "packed-refs").write_text(PACKED.replace(SHA, OTHER), encoding="utf-8")
    assert read_git_head_sha(tmp_path) == SHA  # the ref file is newer than the packed line


def test_packed_ref_after_gc(tmp_path):
    (_git_dir(tmp_path) / "packed-refs").write_text(PACKED, encoding="utf-8")
    assert read_git_head_sha(tmp_path) == SHA


def test_packed_ref_of_a_worktree(tmp_path):
    common = tmp_path / "main" / ".git"
    gitdir = common / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (common / "packed-refs").write_text(PACKED, encoding="utf-8")
    (gitdir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    tree = tmp_path / "wt"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    assert read_git_head_sha(tree) == SHA


@pytest.mark.parametrize("packed", [None, f"{SHA} refs/heads/other\n"])
def test_unknown_branch_is_none(tmp_path, packed):
    git = _git_dir(tmp_path)
    if packed is not None:
        (git / "packed-refs").write_text(packed, encoding="utf-8")
    assert read_git_head_sha(tmp_path) is None


def test_detached_head(tmp_path):
    _git_dir(tmp_path, head=SHA + "\n")
    assert read_git_head_sha(tmp_path) == SHA
