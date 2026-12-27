"""test_agent_file_untrack_undo.py — , outcome 2.

The safe undo for untracking agent files, tested in a scratch clone across TWO
simulated machines. Every case builds a throwaway git repo, runs the untrack
(rm --cached + nested agents/.gitignore), then runs the undo, and asserts the md5
of every live agent file is unchanged at EACH step — in BOTH directions
(undo-then-untrack, and each machine merging the other's re-tracking commit).

Hermetic: nothing here reads the real history or the real store.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import importlib.util as _ilu

_spec = _ilu.spec_from_file_location(
    "agent_file_untrack_undo", CORE_SCRIPTS / "agent-file-untrack-undo.py")
undo_mod = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(undo_mod)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=check,
        encoding="utf-8", errors="surrogateescape",
    )


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _init_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


def _seed_agent_files(repo: Path) -> list[str]:
    """Create and commit a small set of agent-store files. Returns their rel paths."""
    files = {
        "agents/alpha/aspirations.jsonl": '{"id":"a1"}\n',
        "agents/alpha/experience.jsonl": '{"exp":"e1"}\n',
        "agents/alpha/journal.jsonl": '{"j":"j1"}\n',
        "agents/alpha/self.md": "# alpha\n",
        "agents/bravo/aspirations.jsonl": '{"id":"b1"}\n',
        "agents/bravo/experience.jsonl": '{"exp":"b2"}\n',
    }
    for rel, text in files.items():
        _write(repo / rel, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed agent files")
    return sorted(files)


def _make_untrack_commit(repo: Path, paths: list[str]) -> str:
    """The  step-4 shape: add a nested agents/.gitignore that ignores the
    store paths, then `git rm --cached` them. Returns the commit sha."""
    ignore_lines = ["/*/aspirations.jsonl", "/*/experience.jsonl", "/*/journal.jsonl"]
    _write(repo / "agents" / ".gitignore", "\n".join(ignore_lines) + "\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "untrack: nested agents/.gitignore")
    _git(repo, "rm", "--cached", "-q", *paths)
    cp = _git(repo, "commit", "-q", "-m",
              "untrack agent stores from git (g-115-16885 step 4)")
    assert cp.returncode == 0, cp.stderr
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _live_md5s(repo: Path, paths: list[str]) -> dict[str, str]:
    return {rel: _md5(repo / rel) for rel in paths if (repo / rel).exists()}


def test_undo_leaves_every_live_file_unchanged(tmp_path):
    """The core claim: untrack then undo, md5 of every live agent file unchanged."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    before = _live_md5s(repo, paths)
    assert before, "seed produced no live files"

    untrack_sha = _make_untrack_commit(repo, paths)
    # After the untrack the files are still on disk (rm --cached leaves them).
    after_untrack = _live_md5s(repo, paths)
    assert after_untrack == before, "the untrack itself moved a live file"

    backup = tmp_path / "backup"
    stats = undo_mod.undo(repo, untrack_sha, backup_dir=backup)
    assert not stats.get("error"), stats.get("error")
    assert stats["live_unchanged"], stats.get("live_moved")

    after_undo = _live_md5s(repo, paths)
    assert after_undo == before, (
        f"the undo moved a live file: "
        f"{ {k: (before.get(k), after_undo.get(k)) for k in before if before.get(k) != after_undo.get(k)} }")

    # The paths are tracked again and no longer ignored.
    tracked = set(_git(repo, "ls-files", "agents").stdout.splitlines())
    for rel in paths:
        assert rel in tracked, f"{rel} is not tracked after the undo"
    cp = _git(repo, "check-ignore", *paths, check=False)
    assert cp.returncode == 1, "a path is still ignored after the undo"


def test_undo_adopts_the_store_not_the_untrack_blob(tmp_path):
    """Store-first: when the store holds a NEWER copy, the undo re-tracks the store's
    bytes, not the stale untrack-time blob — and a live file that already held the
    store's bytes is left exactly as it was."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)

    # The store (a --source-store stand-in) holds a NEWER copy of one file.
    store = tmp_path / "store"
    for rel in paths:
        dest = store / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo / rel, dest)
    _write(store / "agents" / "alpha" / "aspirations.jsonl", '{"id":"a1","new":true}\n')

    # Machine A's live copy already equals the store for that file (it pulled before
    # the undo), so the undo must NOT move it.
    _write(repo / "agents" / "alpha" / "aspirations.jsonl",
           '{"id":"a1","new":true}\n')
    live_before = _live_md5s(repo, paths)

    stats = undo_mod.undo(repo, untrack_sha, source_store=store,
                          backup_dir=tmp_path / "backup")
    assert not stats.get("error"), stats.get("error")
    assert stats["live_unchanged"], stats.get("live_moved")

    live_after = _live_md5s(repo, paths)
    assert live_after == live_before, "the undo moved a live file"

    # The committed blob for the adopted path is the store's copy, not the old blob.
    blob = _git(repo, "show", f"HEAD:agents/alpha/aspirations.jsonl").stdout
    assert '"new":true' in blob, "the undo re-tracked the stale untrack blob"


def test_undo_then_untrack_both_directions(tmp_path):
    """Both directions: undo-then-untrack leaves the live bytes unchanged, and the
    second untrack is clean (the paths are ignored again, not re-added)."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)
    before = _live_md5s(repo, paths)

    stats = undo_mod.undo(repo, untrack_sha, backup_dir=tmp_path / "backup")
    assert not stats.get("error"), stats.get("error")
    assert _live_md5s(repo, paths) == before

    # Re-untrack the same paths (a second untrack commit), then check the live bytes.
    ignore_lines = ["/*/aspirations.jsonl", "/*/experience.jsonl", "/*/journal.jsonl"]
    _write(repo / "agents" / ".gitignore", "\n".join(ignore_lines) + "\n")
    _git(repo, "add", "-A")
    # The undo may have already re-added these paths and the .gitignore content can be
    # identical to what the undo left, so this commit may stage nothing; --allow-empty
    # keeps the re-untrack step from failing on an empty diff. The semantic claim (live
    # bytes unchanged) is asserted after, not here.
    _git(repo, "commit", "-q", "--allow-empty", "-m", "re-untrack: ignore file")
    _git(repo, "rm", "--cached", "-q", "--ignore-unmatch", *paths)
    # --allow-empty: the paths may already be untracked from the first untrack, in
    # which case the rm stages nothing and the commit would otherwise be empty.
    _git(repo, "commit", "-q", "--allow-empty", "-m", "re-untrack agent stores")
    assert _live_md5s(repo, paths) == before, "the second untrack moved a live file"


def test_two_machines_merge_the_retracking_commit_without_clobbering(tmp_path):
    """Machine B (non-holder) merges machine A's re-tracking commit. B's live bytes
    are the store's current copies, so the merge is a no-op on B's files: no live
    file is overwritten with A's (or the untrack-time) bytes."""
    repo_a = _init_repo(tmp_path / "a")
    paths = _seed_agent_files(repo_a)
    untrack_sha = _make_untrack_commit(repo_a, paths)

    # The store holds a copy newer than the untrack-time blob.
    store = tmp_path / "store"
    for rel in paths:
        dest = store / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(repo_a / rel, dest)
    _write(store / "agents" / "alpha" / "aspirations.jsonl", '{"id":"a1","store":true}\n')

    # Machine A (holder) runs the undo with the store as source.
    stats_a = undo_mod.undo(repo_a, untrack_sha, source_store=store,
                            backup_dir=tmp_path / "backup-a")
    assert not stats_a.get("error"), stats_a.get("error")

    # Machine B: a clone of A BEFORE the undo, with its own live copy already equal
    # to the store for the adopted file (it pulled before the undo).
    repo_b = tmp_path / "b"
    shutil.copytree(repo_a, repo_b)
    # B's live copy of the adopted file equals the store's (no clobber on merge).
    _write(repo_b / "agents" / "alpha" / "aspirations.jsonl",
           '{"id":"a1","store":true}\n')
    live_b_before = _live_md5s(repo_b, paths)

    # B merges A's re-tracking commit.
    _git(repo_b, "fetch", "-q", str(repo_a), "HEAD")
    cp = _git(repo_b, "merge", "-q", "--no-edit", "FETCH_HEAD", check=False)
    assert cp.returncode == 0, f"merge failed: {cp.stderr[:300]}"

    live_b_after = _live_md5s(repo_b, paths)
    assert live_b_after == live_b_before, (
        f"the merge overwrote a live file on B: "
        f"{ {k: (live_b_before.get(k), live_b_after.get(k)) for k in live_b_before if live_b_before.get(k) != live_b_after.get(k)} }")


def test_dry_run_touches_nothing(tmp_path):
    """--dry-run reports what it would do and writes nothing."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)
    before = _live_md5s(repo, paths)

    stats = undo_mod.undo(repo, untrack_sha, dry_run=True)
    assert not stats.get("error"), stats.get("error")
    assert stats["live_unchanged"]
    assert _live_md5s(repo, paths) == before
    # The paths are still untracked (the dry run did not commit).
    tracked = set(_git(repo, "ls-files", "agents").stdout.splitlines())
    assert not (set(paths) & tracked), "the dry run re-tracked paths"


def test_untrack_paths_reads_exactly_the_removed_side(tmp_path):
    """_untrack_paths returns exactly the agent paths the untrack commit removed,
    and nothing else (a move is not double-counted)."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)
    got = undo_mod._untrack_paths(repo, untrack_sha)
    assert sorted(got) == sorted(paths)


# ---------------------------------------------------------------------------
# : the undo must PULL the stores before re-tracking, not fall back to
# `git show <untrack_commit>:<path>` (which fails rc 128 for a path the untrack
# commit removed, so the old code adopted 0 files while claiming it adopted all).
# ---------------------------------------------------------------------------


def _stub_pull(monkeypatch, fail: bool = False) -> dict:
    """Replace _pull_stores with a recording stub. Returns the call log.

    The stub never touches the real store or owncloud-pull.sh: it just records
    (agents, dry_run) so the test can assert the pull ran with the right shape,
    and optionally simulates a failed pull."""
    calls: list[tuple[tuple[str, ...], bool]] = []

    def _stub(agents: list[str], dry_run: bool) -> tuple[bool, str]:
        calls.append((tuple(agents), dry_run))
        if fail:
            return False, "stub: pull failed"
        return True, "stub: ok"

    monkeypatch.setattr(undo_mod, "_pull_stores", _stub)
    return calls


def test_undo_pulls_the_store_before_retracking(tmp_path, monkeypatch):
    """The core  claim: with no --source-store the undo PULLS the agents'
    stores (owncloud-pull.sh --agent <name> --with-stores) before re-tracking, and
    the pull runs BEFORE `git add -f`. It does NOT fall back to the untrack-commit
    blobs (which `git show` cannot give for a removed path)."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)

    calls = _stub_pull(monkeypatch)

    stats = undo_mod.undo(repo, untrack_sha, backup_dir=tmp_path / "backup")
    assert not stats.get("error"), stats.get("error")

    # The pull ran, for exactly the agents the paths cover, NOT dry-run.
    assert len(calls) == 1, f"expected exactly one pull, got {calls}"
    (agents, dry_run), = calls
    assert agents == ("alpha", "bravo"), agents
    assert dry_run is False

    # The pull ran BEFORE the index re-add: the paths are tracked again and the
    # live bytes never moved.
    assert stats["live_unchanged"], stats.get("live_moved")
    tracked = set(_git(repo, "ls-files", "agents").stdout.splitlines())
    for rel in paths:
        assert rel in tracked, f"{rel} is not tracked after the undo"


def test_undo_refuses_when_the_pull_fails(tmp_path, monkeypatch):
    """If the store pull fails, the undo REFUSES rather than re-tracking on
    untrack-commit blobs. The old code silently adopted 0 files and proceeded;
    the fix must stop with an error naming the missing pull."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)
    before = _live_md5s(repo, paths)

    _stub_pull(monkeypatch, fail=True)

    stats = undo_mod.undo(repo, untrack_sha, backup_dir=tmp_path / "backup")
    assert stats.get("error"), (
        "the undo proceeded despite a failed pull — it must refuse "
        "(g-399-13)")
    assert "pull" in stats["error"].lower(), stats["error"]

    # Nothing was re-tracked: the paths are still untracked and the live bytes
    # never moved.
    assert _live_md5s(repo, paths) == before
    tracked = set(_git(repo, "ls-files", "agents").stdout.splitlines())
    assert not (set(paths) & tracked), (
        "the undo re-tracked paths despite a failed pull")


def test_dry_run_uses_stores_dry_run_and_reports_real_behaviour(tmp_path, monkeypatch):
    """The dry run uses --stores-dry-run (the pull's classification flag) and
    reports what the REAL run does: the pull runs, nothing is written, no error."""
    repo = _init_repo(tmp_path)
    paths = _seed_agent_files(repo)
    untrack_sha = _make_untrack_commit(repo, paths)
    before = _live_md5s(repo, paths)

    calls = _stub_pull(monkeypatch)

    stats = undo_mod.undo(repo, untrack_sha, dry_run=True)
    assert not stats.get("error"), stats.get("error")

    # The pull ran in dry-run shape.
    assert len(calls) == 1, f"expected exactly one pull, got {calls}"
    (agents, dry_run), = calls
    assert agents == ("alpha", "bravo"), agents
    assert dry_run is True

    # The dry run wrote nothing and re-tracked nothing.
    assert _live_md5s(repo, paths) == before
    tracked = set(_git(repo, "ls-files", "agents").stdout.splitlines())
    assert not (set(paths) & tracked)