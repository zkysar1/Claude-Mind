"""test_fleet_reconcile_preflight_evidence.py — `fleet-reconcile-preflight.sh --evidence`.

The reconcile-fleet-fork skill used to have the model run 3-4 git calls per
conflicted file (three-way base diffs, the attribution log, the provenance
probe). `--evidence` prints every unmerged path's evidence in one read-only
call; choosing each resolution stays with the model.

Every test drives the REAL script against a REAL repository: an upstream repo,
a clone of it, divergent commits on both sides and a real `git merge` paused on
conflicts. The fixture lives in pytest's tmp_path (guard-1276: never under a
gitignored dir of the live checkout) and is built from fresh commits, never
from history (guard-1833).

  1. Evidence for every conflicted path: status, anchor flag, is_test, both
     commit lists with files_touched (the bulk commit is visible), diffstats,
     and upstream_has_path false for a test upstream deleted.
  2. READ-ONLY: the index and every file of the working tree and .git are
     byte-identical before and after, and the index is not rewritten.
  3. Staged paths drop out; a merge with every path staged reports 0, rc 0.
  4. No merge in progress: exit 3 with an error object, never an empty list.
  5. Not a repository, or no such path: exit 1.
  6. A git failure on the provenance probe reads "unknown", not false, and is
     named in errors; a failure reading the unmerged entries exits 1.
  7. The plain preflight lists what is incoming (Phase 0).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPT = Path(__file__).resolve().parents[1] / "fleet-reconcile-preflight.sh"
REAL_GIT = shutil.which("git")
ANCHOR = ".claude/settings.local.json"
TEST_PATH = "core/scripts/tests/test_shared.py"
BULK_FILES = 6

pytestmark = pytest.mark.skipif(REAL_GIT is None, reason="git not installed")


def _env(extra_path=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    if extra_path:
        env["PATH"] = f"{extra_path}{os.pathsep}{env['PATH']}"
    return env


def _git(repo, *args, check=True):
    return subprocess.run([REAL_GIT, "-C", str(repo), *args], env=_env(),
                          capture_output=True, text=True, check=check)


def _write(repo, rel, text):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _commit(repo, msg):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def paused_merge(tmp_path):
    """A clone whose `git merge origin/main` stopped on three conflicts."""
    up = tmp_path / "upstream"
    _git(tmp_path, "init", "-q", "-b", "main", str(up))
    _write(up, "a.txt", "one\ntwo\nthree\n")
    _write(up, ANCHOR, '{"v": 0}\n')
    _write(up, TEST_PATH, "def test_x():\n    assert True\n")
    for i in range(BULK_FILES):
        _write(up, f"bulk/f{i}.txt", "x\n")
    _commit(up, "base")
    local = tmp_path / "local"
    _git(tmp_path, "clone", "-q", str(up), str(local))

    _write(up, "a.txt", "one\nTWO-upstream\nthree\n")
    _write(up, ANCHOR, '{"v": "upstream"}\n')
    _write(up, "new_upstream.txt", "n\n")
    _commit(up, "upstream change")
    (up / TEST_PATH).unlink()
    _commit(up, "upstream drops the shared test")

    _write(local, "a.txt", "one\nTWO-local\nthree\n")
    for i in range(BULK_FILES):
        _write(local, f"bulk/f{i}.txt", "y\n")
    _commit(local, "bulk over-inclusion commit")
    _write(local, ANCHOR, '{"v": "local"}\n')
    _write(local, TEST_PATH, "def test_x():\n    assert 1\n")
    _commit(local, "local edits")

    _git(local, "fetch", "-q", "origin")
    merge = _git(local, "merge", "origin/main", check=False)
    assert merge.returncode != 0, merge.stdout + merge.stderr
    return local


def _run(repo, *args, extra_path=None):
    p = subprocess.run([BASH, SCRIPT.as_posix(), "--repo", str(repo), *args],
                       env=_env(extra_path), capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def _snapshot(repo):
    files = {}
    for p in sorted(Path(repo).rglob("*")):
        if p.is_file():
            files[str(p.relative_to(repo))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files, (Path(repo) / ".git" / "index").stat().st_mtime_ns


def test_evidence_for_every_conflicted_path(paused_merge):
    rc, out, err = _run(paused_merge, "--evidence")
    assert rc == 0, err
    doc = json.loads(out)
    assert doc["merge_in_progress"] is True and doc["errors"] == []
    assert doc["merge_head_is_origin"] is True
    by_path = {c["path"]: c for c in doc["conflicts"]}
    assert sorted(by_path) == sorted([ANCHOR, "a.txt", TEST_PATH])
    assert doc["unresolved_count"] == 3

    a = by_path["a.txt"]
    assert (a["status"], a["anchor"], a["is_test"], a["upstream_has_path"]) == (
        "UU", False, False, True)
    assert [c["subject"] for c in a["local_commits"]] == ["bulk over-inclusion commit"]
    assert a["local_commits"][0]["files_touched"] == BULK_FILES + 1
    assert a["local_commits_total"] == 1
    assert [c["subject"] for c in a["upstream_commits"]] == ["upstream change"]
    assert a["upstream_commits"][0]["files_touched"] == 3
    assert a["local_diffstat"] == {"added": 1, "deleted": 1, "binary": False, "changed": True}
    assert a["upstream_diffstat"]["changed"] is True

    assert by_path[ANCHOR]["anchor"] is True

    t = by_path[TEST_PATH]
    assert (t["status"], t["is_test"], t["upstream_has_path"]) == ("UD", True, False)
    assert t["upstream_diffstat"]["deleted"] == 2


def test_evidence_is_read_only(paused_merge):
    # A stat-dirty tracked file is what tempts an index refresh (`git status`
    # rewrites the index here; measured when this test was written).
    os.utime(paused_merge / "bulk" / "f0.txt", ns=(1, 1))
    before = _snapshot(paused_merge)
    for _ in range(2):
        rc, _out, err = _run(paused_merge, "--evidence")
        assert rc == 0, err
    assert _snapshot(paused_merge) == before


def test_staged_paths_drop_out_and_all_staged_reads_zero(paused_merge):
    _git(paused_merge, "checkout", "--theirs", "--", ANCHOR)
    _git(paused_merge, "add", "--", ANCHOR)
    rc, out, _err = _run(paused_merge, "--evidence")
    assert rc == 0
    assert sorted(c["path"] for c in json.loads(out)["conflicts"]) == sorted(
        ["a.txt", TEST_PATH])

    _git(paused_merge, "add", "--", "a.txt")
    _git(paused_merge, "rm", "-q", "--", TEST_PATH)
    rc, out, err = _run(paused_merge, "--evidence")
    doc = json.loads(out)
    assert rc == 0 and doc["merge_in_progress"] is True
    assert doc["unresolved_count"] == 0 and doc["conflicts"] == []
    assert "already resolved" in err


def test_no_merge_in_progress_exits_3_not_empty_list(paused_merge):
    _git(paused_merge, "merge", "--abort")
    rc, out, err = _run(paused_merge, "--evidence")
    doc = json.loads(out)
    assert rc == 3
    assert doc["merge_in_progress"] is False and "conflicts" not in doc
    assert "no merge in progress" in doc["error"] and "no merge in progress" in err


def test_not_a_repository_exits_1(tmp_path):
    bare_dir = tmp_path / "plain"
    bare_dir.mkdir()
    rc, out, err = _run(bare_dir, "--evidence")
    assert rc == 1
    assert "cannot read the repository" in json.loads(out)["error"]
    assert "conflicts" not in out and err.strip()
    rc, out, _err = _run(tmp_path / "missing", "--evidence")
    assert rc == 1 and "cannot enter the repo path" in json.loads(out)["error"]


def _failing_git(tmp_path, subcommand):
    bindir = tmp_path / f"bin-{subcommand}"
    bindir.mkdir()
    shim = bindir / "git"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        f'for a in "$@"; do [ "$a" = "{subcommand}" ] && '
        '{ echo "fatal: injected failure" >&2; exit 128; }; done\n'
        f'exec "{REAL_GIT}" "$@"\n')
    shim.chmod(0o755)
    return bindir


def test_provenance_failure_reads_unknown_not_false(paused_merge, tmp_path):
    rc, out, err = _run(paused_merge, "--evidence",
                        extra_path=_failing_git(tmp_path, "ls-tree"))
    assert rc == 0, err
    doc = json.loads(out)
    assert {c["upstream_has_path"] for c in doc["conflicts"]} == {"unknown"}
    assert {e["field"] for e in doc["errors"]} == {"upstream_has_path"}
    assert len(doc["errors"]) == 3


def test_unreadable_unmerged_entries_exit_1(paused_merge, tmp_path):
    rc, out, _err = _run(paused_merge, "--evidence",
                         extra_path=_failing_git(tmp_path, "ls-files"))
    assert rc == 1
    assert "cannot read the paused merge" in json.loads(out)["error"]
    assert "conflicts" not in out


def test_plain_preflight_lists_incoming(paused_merge):
    _git(paused_merge, "merge", "--abort")
    rc, out, err = _run(paused_merge, "--no-fetch")
    assert rc == 0, err
    doc = json.loads(out)
    assert doc["behind"] == 2
    assert [c["subject"] for c in doc["incoming"]] == [
        "upstream drops the shared test", "upstream change"]
    assert doc["conflict_preview"]["files"]


def test_unknown_arg_is_usage_error(tmp_path):
    rc, _out, _err = _run(tmp_path, "--bogus")
    assert rc == 2
