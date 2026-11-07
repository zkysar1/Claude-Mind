"""worktree-teardown.sh must not delete through a directory junction ().

On Windows `git worktree remove` deletes what a junction inside the worktree points
at: measured with Git for Windows 2.45.1, rc=0 and the target left empty. A junction
that git ignores does not even need --force. So a worktree whose node_modules links
into the main checkout empties the main checkout when it is removed.

These tests build a real junction, because nothing else behaves like one. They run
on Windows only: POSIX git removes a symlink without following it.
"""
import os
import subprocess

import pytest

from _bash_helpers import BASH
from test_worktree_teardown_owner import (  # noqa: F401  (foreign is a shared fixture)
    TEARDOWN, add_worktree, foreign, git, run_teardown,
)

windows_only = pytest.mark.skipif(os.name != "nt", reason="a junction is a Windows link")


def _junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   capture_output=True, text=True, check=True)
    assert (link / "keep.txt").exists(), "the junction must reach its target, or this proves nothing"


@pytest.fixture()
def target(tmp_path):
    """The directory a junction points at, standing in for a main checkout's node_modules."""
    t = tmp_path / "sacrificial"
    (t / "sub").mkdir(parents=True)
    (t / "keep.txt").write_text("k\n", encoding="utf-8")
    (t / "sub" / "deep.txt").write_text("d\n", encoding="utf-8")
    return t


def _entries(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


WHOLE = ["keep.txt", "sub", "sub/deep.txt"]


@windows_only
@pytest.mark.parametrize("name", ["node_modules", "a link with spaces", "pkg/nested"])
def test_a_junction_keeps_its_target_and_the_worktree_goes(foreign, tmp_path, target, name):  # noqa: F811
    wt = add_worktree(foreign, tmp_path)
    (wt / name).parent.mkdir(exist_ok=True)
    _junction(wt / name, target)

    proc = run_teardown(wt)

    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    assert _entries(target) == WHOLE, "the teardown deleted through the junction"
    assert not wt.exists()
    assert wt.as_posix() not in git("worktree", "list", cwd=foreign)


@windows_only
def test_a_link_that_will_not_go_stops_the_teardown_before_git_runs(foreign, tmp_path, target):  # noqa: F811
    """A stub `cmd` that does nothing and exits 0: a cmd.exe exit code says nothing about the link."""
    wt = add_worktree(foreign, tmp_path)
    _junction(wt / "node_modules", target)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "cmd").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"])

    proc = subprocess.run([BASH, TEARDOWN.as_posix(), wt.as_posix(), "--force"],
                          capture_output=True, text=True, env=env)

    assert proc.returncode == 1, f"{proc.stdout}\n{proc.stderr}"
    assert "could not remove link" in proc.stderr
    assert _entries(target) == WHOLE
    assert (wt / "f.txt").exists(), "the worktree stays when its link could not be taken out"


def test_a_worktree_with_no_link_is_removed_as_before(foreign, tmp_path):  # noqa: F811
    wt = add_worktree(foreign, tmp_path)
    proc = run_teardown(wt)
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    assert "removing link" not in proc.stdout
    assert not wt.exists()
