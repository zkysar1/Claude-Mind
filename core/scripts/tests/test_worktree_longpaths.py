"""Every git worktree the framework makes or deletes passes core.longpaths=true.

A repo path that fits under a shallow checkout can pass 260 characters under a
temp dir. Windows git then fails the checkout with 'Filename too long' and fails
the delete the same way, leaving the directory behind (g-115-13665, g-115-14345).
The long-path tests prove that on Windows and pass either way elsewhere, so the
source sweep is what holds the line on every other platform.
"""
import importlib.util
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
FLAG = "core.longpaths=true"
# Commits through the index from anywhere, and is too long under any directory.
LONG = "/".join(["d" * 40] * 6) + "/" + "f" * 20 + ".md"
_PY_CALL = re.compile(r'"worktree",\s*"(?:add|remove)"')
_SH_CALL = re.compile(r"^[ \t]*(?:if\s+)?(?:git\b|git_args=\().*\bworktree (?:add|remove)\b", re.M)
# The flag sits on the same call, at most one wrapped line before the subcommand.
_WINDOW = 80


def _load_triage():
    spec = importlib.util.spec_from_file_location("scoped_triage_longpaths",
                                                  SCRIPTS / "_scoped_triage.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


TRIAGE = _load_triage()


def _git(cwd, *args, **kw):
    r = subprocess.run(["git", "-c", FLAG, *args], cwd=cwd, capture_output=True, text=True, **kw)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _take_down(repo, parent, wt):
    """What a failing test would otherwise leave in the temp dir."""
    subprocess.run(["git", "-c", FLAG, "worktree", "remove", "--force", str(wt)], cwd=repo,
                   capture_output=True)
    TRIAGE._rmtree_long(parent)


@pytest.fixture
def repo(tmp_path):
    """One tracked file too long for a worktree under a temp dir. It goes in through
    the index, so this fixture never has to write it."""
    root = tmp_path / "r"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    blob = _git(root, "hash-object", "-w", "--stdin", input="x\n")
    _git(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},{LONG}")
    _git(root, "commit", "-q", "-m", "a long path")
    return root


def _assert_gone(repo, tree):
    leaked = tree.parent.exists()
    if leaked:
        _take_down(repo, tree.parent, tree)
    assert not leaked, "the base copy outlived remove_base_tree"


def test_the_triage_copy_of_a_long_path_repo_leaves_nothing_behind(repo):
    tree = TRIAGE.build_base_tree(repo, "HEAD", None)
    assert len(str(tree / LONG)) > 260, "this test no longer proves anything on Windows"
    TRIAGE.remove_base_tree(repo, tree)
    _assert_gone(repo, tree)


def test_a_long_path_copy_goes_even_when_git_cannot_remove_it(repo, monkeypatch):
    tree = TRIAGE.build_base_tree(repo, "HEAD", None)
    real = TRIAGE._git

    def stuck(root, *args, **kw):
        if "remove" in args:
            raise subprocess.TimeoutExpired("git", 1)
        return real(root, *args, **kw)

    monkeypatch.setattr(TRIAGE, "_git", stuck)
    TRIAGE.remove_base_tree(repo, tree)
    _assert_gone(repo, tree)


def test_teardown_removes_a_worktree_holding_a_long_path(repo):
    parent = Path(tempfile.mkdtemp(prefix="longpath-wt-"))
    wt = parent / "t"
    _git(repo, "worktree", "add", "--detach", "--quiet", str(wt), "HEAD")
    r = subprocess.run([BASH, (SCRIPTS / "worktree-teardown.sh").as_posix(), wt.as_posix(),
                        "--owner", repo.as_posix(), "--force"], capture_output=True, text=True)
    leaked = wt.exists()
    _take_down(repo, parent, wt)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"
    assert not leaked


def _sites():
    """(script, line, what stands before the subcommand) for each real worktree add or
    remove in core/scripts. A shell line must start with git, so a message that quotes
    the command is not a call."""
    for path in sorted(SCRIPTS.glob("*.py")) + sorted(SCRIPTS.glob("*.sh")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in (_PY_CALL if path.suffix == ".py" else _SH_CALL).finditer(text):
            yield path.name, text.count("\n", 0, m.start()) + 1, text[max(m.start() - _WINDOW, 0):m.end()]


def test_every_worktree_add_and_remove_passes_longpaths():
    sites = list(_sites())
    known = {"_scoped_triage.py", "check_replay_across_states.py", "deployment-shaped-run.py",
             "framework_pull.py", "promote-to-upstream.sh", "worktree-teardown.sh"}
    assert known <= {name for name, _, _ in sites}, "the sweep stopped finding the known callers"
    bare = [f"{name}:{line}" for name, line, before in sites if FLAG not in before]
    assert not bare, f"pass -c {FLAG}: {bare}"
