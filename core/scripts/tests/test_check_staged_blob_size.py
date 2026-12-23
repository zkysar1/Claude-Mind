"""check-staged-blob-size.py: a commit may not ADD a file at or over the limit.

The gate is pre-commit Gate 18 (g-378-19263). Each case runs the script itself
against a throwaway repository, with the limits lowered through
MIND_MAX_BLOB_BYTES and MIND_NEW_BLOB_BYTES so no test writes 100 MiB. The
second half covers the new-file tier and the --list-worktree mode the commit
sweep calls before it stages.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "core" / "scripts" / "check-staged-blob-size.py"
LIMIT = 4096
_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR")


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in _REDIRECTS}
    env.update(extra)
    return env


def _git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check, env=_env())


def _write(repo, name, nbytes, fill=b"a"):
    p = repo / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(fill * nbytes)


def _run_gate(cwd, **extra):
    env = _env(MIND_MAX_BLOB_BYTES=str(LIMIT), **extra)
    return subprocess.run([sys.executable, str(GATE)], cwd=str(cwd), env=env, capture_output=True, text=True)


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "symbolic-ref", "HEAD", "refs/heads/main")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false"),
                       ("core.autocrlf", "false"), ("core.hooksPath", str(tmp_path / "no-hooks"))):
        _git(r, "config", key, value)
    (r / "seed.txt").write_text("seed\n")
    _git(r, "add", "seed.txt")
    _git(r, "commit", "-q", "-m", "seed")
    return r


def test_file_under_the_limit_passes(repo):
    _write(repo, "small.bin", LIMIT - 1)
    _git(repo, "add", "small.bin")
    r = _run_gate(repo)
    assert r.returncode == 0, r.stderr


def test_new_file_at_the_limit_is_refused(repo):
    _write(repo, "dir/big.bin", LIMIT)
    _git(repo, "add", "dir/big.bin")
    r = _run_gate(repo)
    assert r.returncode == 1
    assert "COMMIT REFUSED" in r.stderr and "dir/big.bin" in r.stderr


def test_file_grown_past_the_limit_is_refused(repo):
    _write(repo, "grow.bin", 10)
    _git(repo, "add", "grow.bin")
    _git(repo, "commit", "-q", "-m", "small")
    _write(repo, "grow.bin", LIMIT + 5)
    _git(repo, "add", "grow.bin")
    r = _run_gate(repo)
    assert r.returncode == 1 and "grow.bin" in r.stderr


def test_rename_of_a_blob_already_in_head_passes(repo):
    _write(repo, "old/big.bin", LIMIT + 1, b"b")
    _git(repo, "add", "old/big.bin")
    _git(repo, "commit", "-q", "-m", "big, committed before the gate existed")
    _git(repo, "mv", "old/big.bin", "new-big.bin")
    r = _run_gate(repo)
    assert r.returncode == 0, r.stderr


def test_concluding_a_merge_passes_the_incoming_blob_and_refuses_a_new_one(repo):
    _git(repo, "checkout", "-q", "-b", "other")
    _write(repo, "incoming.bin", LIMIT + 1, b"c")
    (repo / "seed.txt").write_text("other side\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "other")
    _git(repo, "checkout", "-q", "main")
    (repo / "seed.txt").write_text("our side\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ours")
    merge = _git(repo, "merge", "other", check=False)
    assert merge.returncode != 0, "the conflict is what leaves MERGE_HEAD in place"
    (repo / "seed.txt").write_text("resolved\n")
    _git(repo, "add", "seed.txt")
    r = _run_gate(repo)
    assert r.returncode == 0, r.stderr
    _write(repo, "fresh.bin", LIMIT + 1, b"d")
    _git(repo, "add", "fresh.bin")
    r = _run_gate(repo)
    assert r.returncode == 1
    assert "fresh.bin" in r.stderr and "incoming.bin" not in r.stderr


def test_deleting_an_oversized_file_passes(repo):
    _write(repo, "gone.bin", LIMIT + 1, b"e")
    _git(repo, "add", "gone.bin")
    _git(repo, "commit", "-q", "-m", "big")
    _git(repo, "rm", "-q", "gone.bin")
    r = _run_gate(repo)
    assert r.returncode == 0, r.stderr


def test_a_fault_of_its_own_lets_the_commit_through(tmp_path):
    r = _run_gate(tmp_path, GIT_DIR=str(tmp_path / "no-such-git-dir"))
    assert r.returncode == 0
    assert "not checked" in r.stderr


def test_default_limit_is_the_hundred_mib_github_refuses():
    spec = importlib.util.spec_from_file_location("check_staged_blob_size", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.DEFAULT_LIMIT == 100 * 1024 * 1024


def _install_hook(repo, tmp_path):
    """A pre-commit hook that runs the gate the way core/githooks/pre-commit does."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text('#!/bin/sh\nexec "%s" "%s"\n' % (Path(sys.executable).as_posix(), GATE.as_posix()), newline="\n")
    hook.chmod(0o755)
    _git(repo, "config", "core.hooksPath", str(hooks))


def test_partial_commit_through_a_real_hook_reads_the_commit_index(repo, tmp_path):
    # iteration-commit.sh commits with "git commit -- <paths>". For that form git runs the hook
    # against a temporary index (GIT_INDEX_FILE) and the repository's own index does not hold the
    # new content yet, so a gate that read the wrong index would see nothing and pass.
    _write(repo, "grow.bin", 10)
    _write(repo, "ok.txt", 10)
    _git(repo, "add", "grow.bin", "ok.txt")
    _git(repo, "commit", "-q", "-m", "small")
    _install_hook(repo, tmp_path)
    env = _env(MIND_MAX_BLOB_BYTES=str(LIMIT))
    _write(repo, "grow.bin", LIMIT + 1, b"f")
    _write(repo, "ok.txt", 20)
    refused = subprocess.run(["git", "-C", str(repo), "commit", "-m", "big", "--", "grow.bin"], capture_output=True, text=True, env=env)
    assert refused.returncode != 0
    assert "COMMIT REFUSED" in refused.stderr + refused.stdout
    assert _git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "2", "the refused commit must not land"
    allowed = subprocess.run(["git", "-C", str(repo), "commit", "-m", "ok", "--", "ok.txt"], capture_output=True, text=True, env=env)
    assert allowed.returncode == 0, allowed.stderr
    assert _git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "3"


# --------------------------------------------------------------------------- #
# The new-file tier (MIND_NEW_BLOB_BYTES) and the --list-worktree mode
# --------------------------------------------------------------------------- #

NEW_LIMIT = 1024


def _load_gate():
    spec = importlib.util.spec_from_file_location("check_staged_blob_size", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_new_file_at_the_new_file_limit_is_refused(repo):
    _write(repo, "kit/listing.txt", NEW_LIMIT)
    _git(repo, "add", "kit/listing.txt")
    r = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert r.returncode == 1
    assert "COMMIT REFUSED" in r.stderr and "kit/listing.txt" in r.stderr and "NEW file" in r.stderr
    assert _run_gate(repo).returncode == 0, "at the default new-file limit a 1 KiB file is fine"


def test_new_file_under_the_new_file_limit_passes(repo):
    _write(repo, "kit/listing.txt", NEW_LIMIT - 1)
    _git(repo, "add", "kit/listing.txt")
    r = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert r.returncode == 0, r.stderr


def test_a_store_that_grows_in_place_is_left_to_the_hard_limit(repo):
    _write(repo, "store.jsonl", 10)
    _git(repo, "add", "store.jsonl")
    _git(repo, "commit", "-q", "-m", "small")
    _write(repo, "store.jsonl", NEW_LIMIT + 100)
    _git(repo, "add", "store.jsonl")
    r = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert r.returncode == 0, "a path HEAD already holds is not a new file: " + r.stderr
    _write(repo, "store.jsonl", LIMIT)
    _git(repo, "add", "store.jsonl")
    r = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert r.returncode == 1
    assert "store.jsonl" in r.stderr and "NEW file" not in r.stderr


def test_rename_of_a_mid_size_blob_already_in_head_passes(repo):
    _write(repo, "old/mid.bin", NEW_LIMIT + 1, b"m")
    _git(repo, "add", "old/mid.bin")
    _git(repo, "commit", "-q", "-m", "mid-size, in history before the tier existed")
    _git(repo, "mv", "old/mid.bin", "renamed-mid.bin")
    r = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert r.returncode == 0, r.stderr


def test_default_new_file_limit_is_fifty_mib():
    assert _load_gate().NEW_PATH_LIMIT == 50 * 1024 * 1024


def _list(repo, *entries):
    env = _env(MIND_MAX_BLOB_BYTES=str(LIMIT), MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    r = subprocess.run([sys.executable, str(GATE), "--list-worktree", "--repo", str(repo), "--", *entries],
                       env=env, capture_output=True, text=True)
    return r, sorted(line.split("\t") for line in r.stdout.splitlines())


def test_list_mode_finds_oversize_files_inside_a_new_directory(repo):
    _write(repo, "kit/readme.txt", 10)
    _write(repo, "kit/verify set/listing.txt", NEW_LIMIT + 1, b"l")
    _write(repo, "kit/verify set/huge.bin", LIMIT + 1, b"h")
    r, rows = _list(repo, "kit/")
    assert r.returncode == 0, r.stderr
    assert rows == sorted([[str(NEW_LIMIT + 1), "new", "kit/verify set/listing.txt"],
                           [str(LIMIT + 1), "hard", "kit/verify set/huge.bin"]])


def test_list_mode_names_exactly_what_the_gate_refuses(repo):
    _write(repo, "store.jsonl", 10)
    _write(repo, "old/mid.bin", NEW_LIMIT + 1, b"m")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _write(repo, "store.jsonl", NEW_LIMIT + 50)             # grows in place: allowed
    _git(repo, "mv", "old/mid.bin", "moved-mid.bin")        # an object HEAD holds, renamed: allowed
    _write(repo, "fresh/dump.txt", NEW_LIMIT + 2, b"d")     # a new file: refused
    _write(repo, "fresh/small.txt", 5)
    r, rows = _list(repo, "store.jsonl", "moved-mid.bin", "fresh/")
    assert r.returncode == 0, r.stderr
    assert rows == [[str(NEW_LIMIT + 2), "new", "fresh/dump.txt"]]
    _git(repo, "add", "-A")
    g = _run_gate(repo, MIND_NEW_BLOB_BYTES=str(NEW_LIMIT))
    assert g.returncode == 1
    assert "fresh/dump.txt" in g.stderr and "store.jsonl" not in g.stderr and "moved-mid.bin" not in g.stderr


def test_list_mode_reports_a_directory_left_with_nothing(repo):
    _write(repo, "only/big.bin", NEW_LIMIT + 1, b"o")
    _r, rows = _list(repo, "only/")
    assert rows == sorted([["0", "dir-empty", "only/"], [str(NEW_LIMIT + 1), "new", "only/big.bin"]])
    _write(repo, "only/small.txt", 3)
    _r, rows = _list(repo, "only/")
    assert rows == [[str(NEW_LIMIT + 1), "new", "only/big.bin"]]
    (repo / ".gitignore").write_text("only/small.txt\n")
    _r, rows = _list(repo, "only/")
    assert ["0", "dir-empty", "only/"] in rows, "an ignored sibling is not a file git add would stage"


def test_list_mode_skips_symlinks_and_missing_entries(repo):
    _write(repo, "real/big.bin", NEW_LIMIT + 1, b"r")
    try:
        os.symlink(str(repo / "real" / "big.bin"), str(repo / "link.bin"))
        os.symlink(str(repo / "real"), str(repo / "linkdir"))
    except OSError:
        pytest.skip("this box cannot create a symlink")
    r, rows = _list(repo, "link.bin", "linkdir", "gone.txt")
    assert r.returncode == 0 and rows == [], r.stderr


def test_list_mode_fault_prints_nothing_and_exits_zero(tmp_path):
    r, rows = _list(tmp_path / "no-such-repo", "x")
    assert r.returncode == 0 and rows == []
    assert "not listed" in r.stderr
