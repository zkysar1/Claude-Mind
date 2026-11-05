"""post-commit and post-merge skip the daemon restart in a linked worktree ().

core.hooksPath=core/githooks is a RELATIVE path, and git-config(1) resolves it
"relative to the directory where the hooks are run": the root of whichever working
tree ran the command. So inside a linked worktree both hooks used to call
mind-api-start.sh --restart with ROOT = the worktree. Measured 2026-11-05
(rb-100824): a fast-forward in a scratch worktree started a second daemon rooted
there, which outlived the run as an orphan and held the folder.

Fixture: a git-init repo holding the SHIPPED hooks and predicate, copied rather
than re-typed (guard-920), and a stub mind-api-start.sh that appends the tree it
ran from and its arguments to a marker file outside every working tree. Nothing
reaches this box's daemon. The hooks are armed through the SHARED repo config,
the way install-git-hooks.sh arms a real checkout; a linked worktree inherits it.

Each case runs the worktree trigger first and then the same trigger in the main
checkout, which must still restart: a hook that never restarts cannot pass
(anti-vacuity, rb-245). The skip is asserted twice: by the line the hook prints
before it exits, and by the marker holding no line from the worktree.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _hermetic_env import hermetic_env, scratch_dir  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SHIPPED = ("core/githooks/post-commit", "core/githooks/post-merge",
           "core/scripts/mind-api-code-changed.sh")
SKIP_LINE = "linked worktree: daemon restart skipped"


def _git(cwd: Path, env: dict, *args: str) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True,
                          text=True, timeout=120, env=env)
    assert proc.returncode == 0, (args, proc.stdout[-400:], proc.stderr[-400:])
    return proc


def _build(tmp: Path):
    env = hermetic_env()
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "STORAGE_BACKEND": "local",
    })
    marker = tmp / "restart-marker.txt"
    main = tmp / "main"
    for rel in SHIPPED:
        dest = main / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dest)
        dest.chmod(0o755)
    stub = main / "core" / "scripts" / "mind-api-start.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s %s\\n" "$(git rev-parse --show-toplevel)" "$*" >> "'
        + marker.as_posix() + '"\n',
        encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    daemon = main / "mind_api" / "src" / "daemon_code.py"
    daemon.parent.mkdir(parents=True)
    daemon.write_text("VERSION = 1\n", encoding="utf-8")

    _git(main, env, "init", "-q")
    _git(main, env, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(main, env, "add", "-A")
    _git(main, env, "commit", "-q", "-m", "baseline")
    # A daemon-surface commit on a side branch, made before the hooks are armed,
    # gives each tree something to fast-forward to without firing a hook early.
    _git(main, env, "checkout", "-q", "-b", "feature")
    daemon.write_text("VERSION = 2\n", encoding="utf-8")
    _git(main, env, "commit", "-q", "-a", "-m", "change the daemon surface")
    _git(main, env, "checkout", "-q", "main")
    wt = tmp / "wt"
    _git(main, env, "worktree", "add", "-q", "-b", "wt", str(wt), "main")
    _git(main, env, "config", "core.hooksPath", "core/githooks")
    return env, main, wt, marker


def _trigger(trigger: str, tree: Path, env: dict) -> subprocess.CompletedProcess:
    if trigger == "commit":
        (tree / "mind_api" / "src" / "daemon_code.py").write_text(
            "VERSION = 3\n", encoding="utf-8")
        return _git(tree, env, "commit", "-q", "-a", "-m", "change the daemon surface")
    return _git(tree, env, "merge", "-q", "--ff-only", "feature")


def _restarts(marker: Path) -> list[str]:
    if not marker.exists():
        return []
    return [ln for ln in marker.read_text(encoding="utf-8").splitlines() if ln.strip()]


@pytest.mark.parametrize("trigger", ["commit", "merge"])
def test_hook_skips_the_restart_in_a_linked_worktree_but_not_in_the_main_checkout(trigger):
    with scratch_dir("githook-wt-skip-") as tmp:
        env, main, wt, marker = _build(tmp)

        in_worktree = _trigger(trigger, wt, env)
        assert SKIP_LINE in in_worktree.stderr, (
            f"post-{trigger} in a linked worktree did not take the skip branch: "
            f"{in_worktree.stderr[-400:]!r}")

        in_main = _trigger(trigger, main, env)
        assert SKIP_LINE not in in_main.stderr, (
            f"post-{trigger} skipped in the MAIN checkout, whose daemon it must restart")

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not _restarts(marker):
            time.sleep(0.2)
        time.sleep(1.0)  # let a stray detached launcher from the worktree land too
        lines = _restarts(marker)
        assert lines, (f"post-{trigger} never reached the launcher from the main "
                       "checkout, so the skip above proves nothing (anti-vacuity)")
        for line in lines:
            tree, _, args = line.partition(" ")
            assert "--restart" in args, line
            assert os.path.samefile(tree, main), (
                f"post-{trigger} restarted a daemon rooted in {tree}, not the main checkout")
