"""A merge that untracks agent files keeps this checkout's copies ().

git pull deletes from disk a tracked file that the incoming side stopped tracking and
ignores. core/githooks/post-merge, and post-commit after a merge commit, call
core/scripts/untrack-restore-after-merge.sh, which writes it back from the pre-merge
commit. git runs the hook of the MERGED tree, so the fixture arms a no-op hook first and
ships the real one in the same pull as the untrack.

The hooks and scripts are copied from this checkout, never re-typed (guard-920).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _hermetic_env import hermetic_env, scratch_dir  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SHIPPED = ("core/githooks/post-commit", "core/githooks/post-merge",
           "core/scripts/untrack-restore-after-merge.sh",
           "core/scripts/_git_untrack.sh")
AGENT_FILES = ("agents/a/journal.jsonl", "agents/a/experience/exp-1.md")
NOOP_HOOK = "#!/usr/bin/env bash\nexit 0\n"


def _env() -> dict:
    env = hermetic_env()
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "STORAGE_BACKEND": "local",
    })
    return env


def _git(cwd: Path, env: dict, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                          text=True, timeout=120, env=env)
    if check:
        assert proc.returncode == 0, (args, proc.stdout[-400:], proc.stderr[-400:])
    return proc


def _put(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _commit(root: Path, env: dict, message: str) -> None:
    _git(root, env, "add", "-A")
    _git(root, env, "commit", "-q", "-m", message)


def _build(tmp: Path, env: dict, *, ship_restore: bool = True):
    """upstream: agent files tracked, then untracked and ignored. box: cloned before that."""
    up = tmp / "up"
    up.mkdir()
    _git(up, env, "init", "-q")
    _git(up, env, "symbolic-ref", "HEAD", "refs/heads/main")
    for rel in ("core/githooks/post-commit", "core/githooks/post-merge"):
        _put(up, rel, NOOP_HOOK).chmod(0o755)
    for rel in AGENT_FILES:
        _put(up, rel, f"live record {rel}\n")
    _put(up, "code.txt", "one\n")
    _commit(up, env, "baseline")
    box = tmp / "box"
    _git(tmp, env, "clone", "-q", str(up), str(box))
    _git(box, env, "config", "core.hooksPath", "core/githooks")
    if ship_restore:
        for rel in SHIPPED:
            (up / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, up / rel)
            (up / rel).chmod(0o755)
        _commit(up, env, "ship the restore hooks")
    _put(up, "agents/.gitignore", "/*/journal.jsonl\n/*/experience/\n")
    _git(up, env, "rm", "-q", "--cached", *AGENT_FILES)
    _git(up, env, "add", "agents/.gitignore")
    _git(up, env, "commit", "-q", "-m", "untrack agent files")
    return up, box


def _assert_kept(box: Path, env: dict) -> None:
    for rel in AGENT_FILES:
        assert (box / rel).is_file(), rel
        assert (box / rel).read_text(encoding="utf-8") == f"live record {rel}\n", rel
    assert _git(box, env, "ls-files", "agents").stdout.split() == ["agents/.gitignore"]
    assert _git(box, env, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("shape", ["fast-forward", "merge-commit"])
def test_a_pull_keeps_the_untracked_files(shape):
    with scratch_dir("untrack-restore-") as tmp:
        env = _env()
        up, box = _build(tmp, env)
        if shape == "merge-commit":
            _put(box, "local.txt", "box work\n")
            _commit(box, env, "box work")
        out = _git(box, env, "pull", "-q", "--no-rebase", "--no-edit")
        _assert_kept(box, env)
        assert "put back 2 of 2" in out.stdout + out.stderr


def test_without_the_restore_the_pull_deletes_them():
    """The control that proves this fixture reproduces the loss at all."""
    with scratch_dir("untrack-restore-") as tmp:
        env = _env()
        up, box = _build(tmp, env, ship_restore=False)
        _git(box, env, "pull", "-q", "--no-rebase", "--no-edit")
        assert [rel for rel in AGENT_FILES if (box / rel).exists()] == []


def test_a_conflicted_merge_finished_by_commit_keeps_them():
    with scratch_dir("untrack-restore-") as tmp:
        env = _env()
        up, box = _build(tmp, env)
        _put(up, "code.txt", "upstream\n")
        _commit(up, env, "upstream edit")
        _put(box, "code.txt", "box\n")
        _commit(box, env, "box edit")
        pull = _git(box, env, "pull", "--no-rebase", "--no-edit", check=False)
        assert pull.returncode != 0 and (box / ".git" / "MERGE_HEAD").is_file()
        assert not (box / AGENT_FILES[0]).exists()
        _put(box, "code.txt", "resolved\n")
        _git(box, env, "add", "code.txt")
        _git(box, env, "commit", "-q", "--no-edit")
        _assert_kept(box, env)


def test_a_file_upstream_deleted_and_nothing_ignores_stays_deleted():
    with scratch_dir("untrack-restore-") as tmp:
        env = _env()
        up, box = _build(tmp, env)
        _git(up, env, "rm", "-q", "code.txt")
        _git(up, env, "commit", "-q", "-m", "remove code")
        _git(box, env, "pull", "-q", "--no-rebase", "--no-edit")
        assert not (box / "code.txt").exists()
        _assert_kept(box, env)
