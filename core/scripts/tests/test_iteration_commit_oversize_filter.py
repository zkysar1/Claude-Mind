"""test_iteration_commit_oversize_filter.py: the commit sweep leaves an oversize file out ().

On 2026-12-18 a routine iteration commit carried a 124 MiB listing into history.
Porcelain showed the new directory that held it as ONE entry, "git add -A" staged
the directory whole, and nothing on the commit path looked at size. The size gate
(check-staged-blob-size.py, pre-commit Gate 18) now refuses such a commit, but a
refusal leaves the index staged and a staged index strands the box (guard-6555).
So the sweep asks the gate's own script BEFORE it stages and leaves the file out
by name, and the rest of the commit lands.

Each case runs the real script against a throwaway repository with both limits
lowered, so no test writes megabytes.

THE CONTROL IS LOAD-BEARING: test_without_the_gate_script_the_sweep_commits_the
file runs the same repository with the gate script absent and the file DOES get
committed, so the "left out" assertions above it cannot pass by accident; and
test_the_real_gate_would_have_refused shows the hook refusing the very commit
the filter kept clear of it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
GATE = CORE_SCRIPTS / "check-staged-blob-size.py"

PROJECT_TMP = SCRIPT_DIR / "_tmp_iteration_commit_oversize_test"
HARD = 8192
NEW = 2048
LIMITS = {"MIND_MAX_BLOB_BYTES": str(HARD), "MIND_NEW_BLOB_BYTES": str(NEW)}
KIT = "agents/alpha/experience/exp-kit/verify"

sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH  # noqa: E402


def _to_bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _git(repo: Path, *args, check=True, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(["git", *args], cwd=repo, check=check, timeout=30, capture_output=True, text=True, env=full_env)


def _setup_repo(tmpdir: Path) -> Path:
    repo = tmpdir / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for key, value in (("user.email", "test@test.com"), ("user.name", "test"), ("commit.gpgsign", "false"),
                       ("core.autocrlf", "false"), ("core.hooksPath", str(tmpdir / "no-hooks"))):
        _git(repo, "config", key, value)
    (repo / "agents").mkdir()
    for a in ("alpha", "zeta"):
        d = repo / "agents" / a
        d.mkdir()
        (d / "self.md").write_text(f"# {a}\n")
        (d / "session").mkdir()
    core_scripts = repo / "core" / "scripts"
    core_scripts.mkdir(parents=True)
    (core_scripts / ".gitkeep").write_text("")
    (core_scripts / "store.jsonl").write_text("{}\n")
    (repo / ".gitignore").write_text("__pycache__/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _shim(tmpdir: Path, with_gate: bool = True) -> Path:
    """iteration-commit.sh with what it reads beside itself, and a null team-state reader."""
    shim_dir = tmpdir / "scripts"
    shim_dir.mkdir()
    names = ["iteration-commit.sh", "_python_launcher.sh"] + (["check-staged-blob-size.py"] if with_gate else [])
    for name in names:
        target = shim_dir / name
        target.write_bytes((CORE_SCRIPTS / name).read_bytes())
        target.chmod(0o755)
    ts = shim_dir / "team-state-read.sh"
    ts.write_text("#!/usr/bin/env bash\n# null shim\necho null\nexit 0\n")
    ts.chmod(0o755)
    return shim_dir / "iteration-commit.sh"


def _run_commit(shim: Path, repo: Path, *extra):
    # --outcome deep is required: a routine outcome commits nothing by design, so every
    # assertion below would pass without the script reaching the filter.
    args = [shim, "--goal-id", "g-378-19263", "--title", "test commit", "--outcome", "deep", "--repo", repo, *extra]
    env = dict(os.environ, MIND_AGENT="alpha", **LIMITS)
    return subprocess.run([BASH] + [_to_bash_path(a) for a in args], env=env, capture_output=True, text=True, timeout=120)


def _write(repo: Path, rel: str, nbytes: int, fill: bytes = b"x") -> Path:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(fill * nbytes)
    return p


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _head_files(repo: Path) -> list:
    return [f for f in _git(repo, "show", "--name-only", "--format=", "HEAD").stdout.splitlines() if f]


def _status(repo: Path) -> list:
    return [ln for ln in _git(repo, "status", "--porcelain", "--untracked-files=all").stdout.splitlines() if ln]


def _json(r) -> dict:
    return json.loads([ln for ln in r.stdout.splitlines() if ln.strip()][-1])


def _case():
    PROJECT_TMP.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=PROJECT_TMP)


def test_oversize_file_inside_a_new_directory_is_left_out_and_the_rest_commits():
    """THE INCIDENT SHAPE: one "?? <dir>/" entry, an oversize listing among small files."""
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, KIT + "/a.txt", 10)
        _write(repo, KIT + "/b.txt", 10)
        big = _write(repo, KIT + "/stray-pre.txt", NEW + 1)
        before = _head(repo)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head(repo) != before, "the rest of the commit must land: " + r.stderr
        files = _head_files(repo)
        assert KIT + "/a.txt" in files and KIT + "/b.txt" in files
        assert KIT + "/stray-pre.txt" not in files
        assert big.exists() and big.stat().st_size == NEW + 1, "the file itself is never touched"
        assert "left out (oversize, new): %s/stray-pre.txt (%d bytes)" % (KIT, NEW + 1) in r.stderr
        assert _json(r)["oversize_skipped"] == [KIT + "/stray-pre.txt"]
        assert _status(repo) == ["?? %s/stray-pre.txt" % KIT], "left untracked, and nothing left staged"


def test_oversize_file_that_is_its_own_entry_is_left_out():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, "core/scripts/small.txt", 10)
        _write(repo, "core/scripts/dump.bin", HARD + 1)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head_files(repo) == ["core/scripts/small.txt"]
        assert "left out (oversize, hard): core/scripts/dump.bin" in r.stderr
        assert _status(repo) == ["?? core/scripts/dump.bin"]


def test_only_an_oversize_file_changed_commits_nothing_and_leaves_the_index_clean():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, "core/scripts/dump.bin", NEW + 1)
        before = _head(repo)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head(repo) == before
        assert "nothing to commit" in r.stderr
        assert _git(repo, "diff", "--cached", "--name-only").stdout.strip() == "", "a staged index strands the box"


def test_a_new_directory_holding_only_an_oversize_file_does_not_abort_the_commit():
    """A pathspec commit aborts on a pathspec that matches no file git knows, so the
    emptied directory entry has to leave the list with its file."""
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, "agents/alpha/dumps/only.bin", NEW + 1)
        _write(repo, "core/scripts/small.txt", 10)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head_files(repo) == ["core/scripts/small.txt"]
        assert _status(repo) == ["?? agents/alpha/dumps/only.bin"]


def test_tracked_file_grown_past_the_hard_limit_is_left_out_and_stays_modified():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, "core/scripts/store.jsonl", HARD + 1)
        _write(repo, "core/scripts/small.txt", 10)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head_files(repo) == ["core/scripts/small.txt"]
        assert "left out (oversize, hard): core/scripts/store.jsonl" in r.stderr
        assert _status(repo) == [" M core/scripts/store.jsonl"], "modified in the working tree, not staged"


def test_a_store_that_grows_in_place_between_the_limits_still_commits():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, "core/scripts/store.jsonl", NEW + 100)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert _head_files(repo) == ["core/scripts/store.jsonl"]
        assert "left out" not in r.stderr
        assert _json(r)["oversize_skipped"] == []


def test_dry_run_names_the_file_it_would_leave_out():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _write(repo, KIT + "/a.txt", 10)
        _write(repo, KIT + "/stray-pre.txt", NEW + 1)
        before = _head(repo)

        r = _run_commit(shim, repo, "--dry-run")

        assert r.returncode == 0, r.stderr
        assert _head(repo) == before
        assert "left out as too large for git" in r.stdout
        assert "%s/stray-pre.txt (%d bytes, new)" % (KIT, NEW + 1) in r.stdout


def test_private_index_commit_also_leaves_the_file_out():
    """A new shebang'd core/scripts/*.sh without its exec bit sends the commit through the
    private index, whose "git add -A -f" would force-add anything under a directory entry."""
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        tool = repo / "core" / "scripts" / "new-tool.sh"
        tool.write_text("#!/usr/bin/env bash\necho tool\n")
        tool.chmod(0o644)
        _write(repo, KIT + "/a.txt", 10)
        _write(repo, KIT + "/stray-pre.txt", NEW + 1)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert "private index" in r.stderr, "this case must take the private-index path: " + r.stderr
        files = _head_files(repo)
        assert "core/scripts/new-tool.sh" in files and KIT + "/a.txt" in files
        assert KIT + "/stray-pre.txt" not in files
        # The script's own mode line for new-tool.sh may also show here (committed 100755 from a 0644 file).
        assert "?? %s/stray-pre.txt" % KIT in _status(repo), "left untracked, not staged"


def _install_gate_hook(repo: Path, tmp: Path) -> None:
    hooks = tmp / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text('#!/bin/sh\nexec "%s" "%s"\n' % (Path(sys.executable).as_posix(), GATE.as_posix()), newline="\n")
    hook.chmod(0o755)
    _git(repo, "config", "core.hooksPath", str(hooks))


def test_the_real_gate_would_have_refused_and_the_filter_kept_the_commit_clear_of_it():
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp)
        _install_gate_hook(repo, tmp)
        _write(repo, KIT + "/a.txt", 10)
        _write(repo, KIT + "/stray-pre.txt", NEW + 1)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, "the filter and the gate must agree: " + r.stderr
        assert KIT + "/a.txt" in _head_files(repo)
        # The control: the same hook refuses the file when it is staged by hand.
        _git(repo, "add", "-A")
        refused = _git(repo, "commit", "-m", "by hand", check=False, env=LIMITS)
        assert refused.returncode != 0
        assert "COMMIT REFUSED" in refused.stderr + refused.stdout


def test_without_the_gate_script_the_sweep_commits_the_file():
    """Fail-open, and the negative control for every "left out" assertion in this file."""
    with _case() as td:
        tmp = Path(td)
        repo, shim = _setup_repo(tmp), _shim(tmp, with_gate=False)
        _write(repo, KIT + "/a.txt", 10)
        _write(repo, KIT + "/stray-pre.txt", NEW + 1)

        r = _run_commit(shim, repo)

        assert r.returncode == 0, r.stderr
        assert KIT + "/stray-pre.txt" in _head_files(repo)
        assert "left out" not in r.stderr
