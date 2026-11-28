"""test_worker_own_merge.py — coverage for worker-own-merge.sh ().

Black-box subprocess tests against HERMETIC tmp git repos (bare origin + clone).
Never touches the real repo's remotes, never hits the network (file:// clones).

Scenarios:
  1. Clean merge (no conflicts)   → exit 0, OWN-MERGE CLEAN
  2. Framework-only conflicts     → exit 2 RESOLVE, then continue → exit 0 DONE
  3. Shared-store conflict (agents/**)  → exit 1 REFUSED
  4. Abort cancels an in-progress merge → exit 0, no MERGE_HEAD
  5. Continue with conflict markers still present → exit 1 REFUSED
  6. Missing worker context → exit 1 REFUSED
  7. Start while merge in progress → exit 1 REFUSED
  8. Carrier not ancestor of HEAD → exit 1 REFUSED
  9. Continue ignores markdown "=======" in non-conflict file
 10. OWN_MERGE_PATHS written at RESOLVE and removed after DONE/abort
 11. Scoped tests INCONCLUSIVE → continue logs the runner's counts and commits
 12. origin/main unchanged after every operation

Guards exercised:
  - guard-1023: merge, never rebase (verified: no 'rebase' in any test stdout/stderr)
  - guard-5768: carrier ref resolved via ls-remote (the script does this internally)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402

OWN_MERGE_SH = CORE_SCRIPTS / "worker-own-merge.sh"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=60,
    )


def _must(repo: Path, *args: str) -> str:
    r = _git(repo, *args)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _commit_file(repo: Path, rel: str, content: str, msg: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", msg, "--", rel)


def _tip(repo: Path, ref: str = "HEAD") -> str:
    return _must(repo, "rev-parse", ref)


def _setup_repos(tmp_path: Path):
    """Create bare origin + worker clone with a base commit on main."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(origin)],
        capture_output=True, text=True, check=True,
    )
    worker = tmp_path / "worker"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(worker)],
        capture_output=True, text=True, check=True,
    )
    _must(worker, "config", "user.name", "test-worker")
    _must(worker, "config", "user.email", "worker@test.local")

    # Seed commit so main exists on origin.
    _commit_file(worker, "base.txt", "base\n", "base commit")
    _must(worker, "push", "-q", "-u", "origin", "main")

    return origin, worker


def _run_own_merge(
    repo: Path,
    subcmd: str,
    *,
    agent: str = "test-agent",
    sid: str = "sid-001",
    env_extra: dict | None = None,
    script: Path = OWN_MERGE_SH,
    args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """Run worker-own-merge.sh with the given subcommand."""
    env = {
        **os.environ,
        "MIND_AGENT": agent,
        "MIND_SID": sid,
        "WORKER_OWN_MERGE_REPO": str(repo),
        # Disable tree-lock (no tree-lock.sh in tmp repos).
        "WORKER_OWN_MERGE_TIMEOUT_S": "30",
        # Override STORAGE_BACKEND to avoid daemon dependency.
        "STORAGE_BACKEND": "local",
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [BASH, str(script), subcmd, *args],
        capture_output=True, text=True, timeout=120,
        env=env,
    )


def _push_carrier(repo: Path, origin: Path, agent: str = "test-agent",
                  sid: str = "sid-001") -> None:
    """Push the worker's HEAD to its carrier ref on origin."""
    wref = f"refs/workers/{agent}/{sid}"
    _must(repo, "push", str(origin), f"HEAD:{wref}")


def _origin_main_sha(origin: Path) -> str:
    """Return the SHA of refs/heads/main on the bare origin."""
    r = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "refs/heads/main"],
        capture_output=True, text=True, timeout=10,
    )
    assert r.returncode == 0, f"could not resolve origin main: {r.stderr}"
    return r.stdout.strip()


def _gitdir(repo: Path) -> Path:
    d = Path(_must(repo, "rev-parse", "--git-dir"))
    if not d.is_absolute():
        d = repo / d
    return d


def _advance_main_on_origin(origin: Path, tmp_path: Path, file_rel: str,
                            content: str, msg: str) -> None:
    """Make a commit on origin/main by cloning, committing, and pushing."""
    import tempfile
    # A fresh (empty) clone dir per call: removing the previous clone fails on Windows, where git's
    # object files are read-only (PermissionError, WinError 5).
    scratch = Path(tempfile.mkdtemp(prefix="scratch-clone-", dir=tmp_path))
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(scratch)],
        capture_output=True, text=True, check=True,
    )
    _must(scratch, "config", "user.name", "test-main-author")
    _must(scratch, "config", "user.email", "main@test.local")
    _commit_file(scratch, file_rel, content, msg)
    _must(scratch, "push", "-q", "origin", "main")


# --------------------------------------------------------------------------- #
# 1. Clean merge (no conflicts) → exit 0, OWN-MERGE CLEAN
# --------------------------------------------------------------------------- #
def test_clean_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Worker commits on a framework file.
    _commit_file(worker, "core/scripts/example.sh", "#!/bin/bash\necho worker\n",
                 "worker: add example.sh")
    # Push worker's carrier ref.
    _push_carrier(worker, origin)

    # Advance origin/main on a DIFFERENT file (no conflict).
    _advance_main_on_origin(origin, tmp_path, "core/scripts/other.sh",
                            "#!/bin/bash\necho main\n", "main: add other.sh")

    main_before = _origin_main_sha(origin)

    # Worker is now behind origin/main but no conflict.
    r = _run_own_merge(worker, "start")
    assert r.returncode == 0, f"expected clean merge (rc=0), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE CLEAN" in r.stderr

    # Verify: worker HEAD is a merge commit with both parents.
    parents = _must(worker, "log", "--format=%P", "-1").split()
    assert len(parents) == 2, f"expected merge commit with 2 parents, got {parents}"

    # Verify: no rebase (guard-1023).
    assert "rebase" not in r.stderr.lower()
    assert "rebase" not in r.stdout.lower()

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 2. Framework-only conflicts → exit 2 RESOLVE, then continue → exit 0 DONE
# --------------------------------------------------------------------------- #
def test_framework_conflict_resolve_continue(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same framework file.
    _commit_file(worker, "core/scripts/shared.sh", "#!/bin/bash\necho worker-version\n",
                 "worker: edit shared.sh")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/scripts/shared.sh",
                            "#!/bin/bash\necho main-version\n", "main: edit shared.sh")

    main_before = _origin_main_sha(origin)

    # Start → should get RESOLVE (exit 2).
    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE RESOLVE" in r.stderr
    assert "core/scripts/shared.sh" in r.stderr

    # Verify: MERGE_HEAD exists.
    gd = _gitdir(worker)
    assert (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should exist after RESOLVE"

    # Verify: OWN_MERGE_PATHS written with the conflicted path.
    omp = gd / "OWN_MERGE_PATHS"
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"
    omp_content = omp.read_text(encoding="utf-8")
    assert "core/scripts/shared.sh" in omp_content

    # Resolve the conflict manually: pick worker's version.
    conflict_file = worker / "core/scripts/shared.sh"
    conflict_file.write_text("#!/bin/bash\necho merged-version\n",
                             encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/shared.sh")

    # Continue → should succeed (exit 0).
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "OWN-MERGE DONE" in r2.stderr

    # MERGE_HEAD should be gone.
    assert not (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should be gone after DONE"

    # OWN_MERGE_PATHS should be removed after DONE.
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after DONE"

    # Verify: no rebase (guard-1023).
    for r_check in (r, r2):
        assert "rebase" not in r_check.stderr.lower()
        assert "rebase" not in r_check.stdout.lower()

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 3. Shared-store conflict (agents/**) → exit 1 REFUSED
# --------------------------------------------------------------------------- #
def test_shared_store_conflict_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same agents/** file.
    _commit_file(worker, "agents/alpha/aspirations.jsonl",
                 '{"id":"asp-1","status":"active"}\n',
                 "worker: edit aspirations")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "agents/alpha/aspirations.jsonl",
                            '{"id":"asp-1","status":"completed"}\n',
                            "main: edit aspirations")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "OWN-MERGE REFUSED" in r.stderr
    assert "shared-store" in r.stderr.lower()

    # Verify: merge was aborted (no MERGE_HEAD).
    gd = _gitdir(worker)
    assert not (gd / "MERGE_HEAD").exists(), "merge should have been aborted"

    # Verify: origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 3b. Dirty-tree overlap: refused, with the blocking files and the remedy named ()
# --------------------------------------------------------------------------- #
def test_dirty_tree_overlap_names_the_blocking_files_and_the_remedy(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/overlap.sh", "#!/bin/bash\necho one\n", "worker: add overlap.sh")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/overlap.sh", "#!/bin/bash\necho upstream\n", "main: change overlap.sh")

    # An UNCOMMITTED local edit to the same file: git refuses the merge itself, with no unmerged paths.
    (worker / "core/scripts/overlap.sh").write_text("#!/bin/bash\necho local\n", encoding="utf-8", newline="\n")

    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "dirty-tree overlap" in r.stderr, r.stderr
    assert "core/scripts/overlap.sh" in r.stderr, r.stderr
    assert "git commit -m" in r.stderr and "Remedy" in r.stderr, r.stderr
    assert not (_gitdir(worker) / "MERGE_HEAD").exists()
    # The local edit is untouched: the refusal commits and stashes nothing.
    assert "echo local" in (worker / "core/scripts/overlap.sh").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 4. Abort cancels an in-progress merge
# --------------------------------------------------------------------------- #
def test_abort_cancels_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict so start leaves a merge in progress.
    _commit_file(worker, ".claude/rules/test-rule.md",
                 "# Worker version\n", "worker: add rule")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, ".claude/rules/test-rule.md",
                            "# Main version\n", "main: add rule")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"

    gd = _gitdir(worker)
    assert (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should exist before abort"

    # OWN_MERGE_PATHS should exist after RESOLVE.
    omp = gd / "OWN_MERGE_PATHS"
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"

    # Abort.
    r2 = _run_own_merge(worker, "abort")
    assert r2.returncode == 0, f"expected clean abort (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "merge aborted" in r2.stderr.lower()

    # MERGE_HEAD gone.
    assert not (gd / "MERGE_HEAD").exists(), "MERGE_HEAD should be gone after abort"

    # OWN_MERGE_PATHS removed after abort.
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after abort"

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 5. Continue with conflict markers still present → exit 1 REFUSED
# --------------------------------------------------------------------------- #
def test_continue_with_markers_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict.
    _commit_file(worker, "core/config/test.yaml",
                 "key: worker-value\n", "worker: add test.yaml")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/config/test.yaml",
                            "key: main-value\n", "main: add test.yaml")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2)\nstderr: {r.stderr}"

    # "Resolve" by staging the file WITH conflict markers still in it.
    conflict_file = worker / "core/config/test.yaml"
    conflict_file.write_text(
        "<<<<<<< HEAD\nkey: worker-value\n=======\nkey: main-value\n>>>>>>> origin/main\n",
        encoding="utf-8", newline="\n",
    )
    _must(worker, "add", "core/config/test.yaml")

    # Continue should refuse because of the markers.
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 1, f"expected REFUSED (rc=1) due to markers, got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "conflict markers" in r2.stderr.lower()

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# Additional: missing worker context → exit 1
# --------------------------------------------------------------------------- #
def test_missing_worker_context_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    r = _run_own_merge(worker, "start", agent="", sid="")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "not a worker body context" in r.stderr.lower()


# --------------------------------------------------------------------------- #
# Additional: start while merge already in progress → exit 1
# --------------------------------------------------------------------------- #
def test_start_while_merge_in_progress_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Create a framework conflict and start (leaves merge in progress).
    _commit_file(worker, "core/scripts/dup.sh", "#!/bin/bash\necho worker\n",
                 "worker: dup.sh")
    _push_carrier(worker, origin)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/dup.sh",
                            "#!/bin/bash\necho main\n", "main: dup.sh")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2  # RESOLVE

    # Second start should be refused.
    r2 = _run_own_merge(worker, "start")
    assert r2.returncode == 1, f"expected REFUSED (rc=1), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "merge is already in progress" in r2.stderr.lower()

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 8. Carrier not ancestor of HEAD → exit 1 REFUSED
# --------------------------------------------------------------------------- #
def test_carrier_not_ancestor_refused(tmp_path):
    origin, worker = _setup_repos(tmp_path)

    # Worker commits a framework file.
    _commit_file(worker, "core/scripts/c.sh", "#!/bin/bash\necho v1\n",
                 "worker: c.sh")
    _push_carrier(worker, origin)

    # Now RESET the worker HEAD back BEHIND the carrier ref.
    _must(worker, "reset", "--hard", "HEAD~1")

    # Advance origin/main so there's something to merge.
    _advance_main_on_origin(origin, tmp_path, "core/scripts/d.sh",
                            "#!/bin/bash\necho main\n", "main: d.sh")

    main_before = _origin_main_sha(origin)

    # Start should refuse because carrier is NOT an ancestor of HEAD.
    r = _run_own_merge(worker, "start")
    assert r.returncode == 1, f"expected REFUSED (rc=1), got rc={r.returncode}\nstderr: {r.stderr}"
    assert "not an ancestor" in r.stderr.lower()

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 9. Continue ignores markdown "=======" in non-conflict file
# --------------------------------------------------------------------------- #
def test_continue_ignores_markdown_separator(tmp_path):
    """A resolved file containing a bare '=======' (markdown heading underline)
    must NOT be treated as a conflict marker. Only '^<{7} ' and '^>{7} ' are
    real markers (git writes a label after these)."""
    origin, worker = _setup_repos(tmp_path)

    # Both sides edit the same framework file to create a conflict.
    _commit_file(worker, "core/config/doc.md",
                 "# Title\nworker content\n",
                 "worker: doc.md")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/config/doc.md",
                            "# Title\nmain content\n",
                            "main: doc.md")

    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"

    # Resolve: write content that includes a bare '=======' line (markdown).
    resolved = worker / "core/config/doc.md"
    resolved.write_text(
        "# Title\n=======\nMerged content with a heading underline\n",
        encoding="utf-8", newline="\n",
    )
    _must(worker, "add", "core/config/doc.md")

    # Continue should succeed — the bare '=======' is NOT a conflict marker.
    r2 = _run_own_merge(worker, "continue")
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "OWN-MERGE DONE" in r2.stderr

    # origin/main unchanged.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 10. OWN_MERGE_PATHS lifecycle: written at RESOLVE, removed after DONE/abort
# --------------------------------------------------------------------------- #
def test_own_merge_paths_lifecycle(tmp_path):
    """OWN_MERGE_PATHS is written at RESOLVE, contains the conflicted paths,
    and is cleaned up after both DONE and abort."""
    origin, worker = _setup_repos(tmp_path)

    # Create conflicts on two framework files.
    _commit_file(worker, "core/scripts/a.sh", "#!/bin/bash\necho wa\n",
                 "worker: a.sh")
    _commit_file(worker, "core/config/b.yaml", "key: wv\n",
                 "worker: b.yaml")
    _push_carrier(worker, origin)

    _advance_main_on_origin(origin, tmp_path, "core/scripts/a.sh",
                            "#!/bin/bash\necho ma\n", "main: a.sh")
    _advance_main_on_origin(origin, tmp_path, "core/config/b.yaml",
                            "key: mv\n", "main: b.yaml")

    main_before = _origin_main_sha(origin)

    # Start → RESOLVE
    r = _run_own_merge(worker, "start")
    assert r.returncode == 2

    gd = _gitdir(worker)
    omp = gd / "OWN_MERGE_PATHS"

    # OWN_MERGE_PATHS written with both conflict paths.
    assert omp.exists(), "OWN_MERGE_PATHS should exist after RESOLVE"
    paths_content = omp.read_text(encoding="utf-8")
    assert "core/scripts/a.sh" in paths_content
    assert "core/config/b.yaml" in paths_content

    # Abort clears OWN_MERGE_PATHS.
    r2 = _run_own_merge(worker, "abort")
    assert r2.returncode == 0
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after abort"

    # Start again, resolve, continue, verify DONE clears it.
    r3 = _run_own_merge(worker, "start")
    assert r3.returncode == 2
    assert omp.exists(), "OWN_MERGE_PATHS should exist after second RESOLVE"

    # Resolve both files.
    (worker / "core/scripts/a.sh").write_text(
        "#!/bin/bash\necho merged-a\n", encoding="utf-8", newline="\n")
    (worker / "core/config/b.yaml").write_text(
        "key: merged\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/a.sh", "core/config/b.yaml")

    r4 = _run_own_merge(worker, "continue")
    assert r4.returncode == 0, f"expected DONE (rc=0), got rc={r4.returncode}\nstderr: {r4.stderr}"
    assert "OWN-MERGE DONE" in r4.stderr
    assert not omp.exists(), "OWN_MERGE_PATHS should be removed after DONE"

    # origin/main unchanged throughout.
    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 11. Scoped tests INCONCLUSIVE → continue logs the runner's counts and commits
# --------------------------------------------------------------------------- #
def test_continue_commits_when_scoped_tests_inconclusive(tmp_path):
    """rc=2 from the scoped runner logs its summary counts and still commits.

    That branch runs only when REPO is PROJECT_ROOT, which the tests above
    never satisfy, so run a COPY of the script beside a stub runner that prints
    the real runner's VERDICT and summary lines. The first version grepped for
    'selected_count=', matched nothing, and set -e + pipefail killed the script
    with rc=1 on exactly this path. The stub's VERDICT reason carries its own
    'selected: 1', so a first-match parse would log the wrong count.
    """
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/shared.sh", "#!/bin/bash\necho w\n",
                 "worker: edit shared.sh")
    _push_carrier(worker, origin)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/shared.sh",
                            "#!/bin/bash\necho m\n", "main: edit shared.sh")
    main_before = _origin_main_sha(origin)

    r = _run_own_merge(worker, "start")
    assert r.returncode == 2, f"expected RESOLVE (rc=2), got rc={r.returncode}\nstderr: {r.stderr}"
    (worker / "core/scripts/shared.sh").write_text(
        "#!/bin/bash\necho merged\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/shared.sh")

    # No _paths.sh or tree-lock.sh beside the copy: PROJECT_ROOT comes from
    # the env and the lock is skipped.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script_copy = scripts / "worker-own-merge.sh"
    script_copy.write_text(OWN_MERGE_SH.read_text(encoding="utf-8"),
                           encoding="utf-8", newline="\n")
    stub = scripts / "run-scoped-suite.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$@\" > \"$STUB_ARGS_LOG\"\n"
        "echo 'VERDICT: PASS_WITH_GAPS — 2 test file(s) selected: 1 pytest-collected and green'\n"
        "echo '  changed: 1 file(s)  selected: 2 of 812 (0.2% of corpus)'\n"
        "exit 2\n",
        encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    args_log = tmp_path / "runner-args.txt"

    r2 = _run_own_merge(worker, "continue", script=script_copy, env_extra={
        "PROJECT_ROOT": str(worker), "STUB_ARGS_LOG": str(args_log)})
    assert r2.returncode == 0, f"expected DONE (rc=0), got rc={r2.returncode}\nstderr: {r2.stderr}"
    assert "selected=2, changed=1" in r2.stderr
    assert "OWN-MERGE DONE" in r2.stderr
    # The runner was called in the shape it accepts (--changed FILE).
    assert args_log.read_text(encoding="utf-8").split() == [
        "--changed", "core/scripts/shared.sh"]

    assert _origin_main_sha(origin) == main_before


# --------------------------------------------------------------------------- #
# 13-18. clear-leftovers (): an EARLIER unit's uncommitted leftovers
# block the integrate on a worker's own checkout, which only that Body can
# clear. Each path is archived and verified, then restored to HEAD.
# --------------------------------------------------------------------------- #
def _clear(repo: Path, archive_root: Path, *paths: str, **kw) -> subprocess.CompletedProcess:
    env_extra = {"WORKER_OWN_MERGE_ARCHIVE_ROOT": str(archive_root), **kw.pop("env_extra", {})}
    return _run_own_merge(repo, "clear-leftovers", args=paths, env_extra=env_extra, **kw)


def _archives(archive_root: Path) -> list[Path]:
    return sorted(archive_root.glob("checkout-leftovers-*")) if archive_root.exists() else []


def _sha_lines_ok(adir: Path) -> bool:
    import hashlib
    lines = (adir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert lines, "SHA256SUMS is empty"
    for ln in lines:
        digest, name = ln.split(maxsplit=1)
        if hashlib.sha256((adir / name.lstrip("*")).read_bytes()).hexdigest() != digest:
            return False
    return True


def test_clear_leftovers_archives_restores_and_unblocks_the_merge(tmp_path):
    """The incident shape: a fix another Body already landed, redone locally and never
    committed, plus a staged test edit, block every integrate."""
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/tree.py", "v1\n", "tree v1")
    _commit_file(worker, "core/scripts/tests/test_walk.py", "def test_a(): pass\ndef test_b(): pass\n", "walk tests")
    _must(worker, "push", "-q", "origin", "main")
    _advance_main_on_origin(origin, tmp_path, "core/scripts/tree.py", "v2-landed\n", "the landed fix")
    _must(worker, "fetch", "-q", "origin")
    (worker / "core/scripts/tree.py").write_text("v1-local-duplicate\n", encoding="utf-8", newline="\n")
    (worker / "core/scripts/tests/test_walk.py").write_text("def test_a(): pass\n", encoding="utf-8", newline="\n")
    _must(worker, "add", "core/scripts/tests/test_walk.py")

    blocked = _git(worker, "merge", "--no-edit", "origin/main")
    assert blocked.returncode != 0 and "would be overwritten" in (blocked.stdout + blocked.stderr)

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/tree.py", "core/scripts/tests/test_walk.py")
    assert r.returncode == 0, r.stderr
    assert "OWN-MERGE CLEARED 2 leftover path(s)" in r.stderr

    [adir] = _archives(archive_root)
    for name in (".archive-marker", "RECEIPT.md", "SHA256SUMS", "PATHS.tsv"):
        assert (adir / name).is_file(), name
    assert (adir / "core__scripts__tree.py.worktree").read_text(encoding="utf-8") == "v1-local-duplicate\n"
    assert (adir / "core__scripts__tests__test_walk.py.index").read_text(encoding="utf-8") == "def test_a(): pass\n"
    assert "-def test_b(): pass" in (adir / "core__scripts__tests__test_walk.py.headdiff").read_text(encoding="utf-8")
    assert _sha_lines_ok(adir)
    receipt = (adir / "RECEIPT.md").read_text(encoding="utf-8")
    assert "status: archived, verified, restored to HEAD" in receipt
    assert "core/scripts/tree.py\t1\t1" in receipt

    assert _must(worker, "status", "--porcelain") == ""
    assert (worker / "core/scripts/tree.py").read_text(encoding="utf-8") == "v1\n"
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode == 0
    assert (worker / "core/scripts/tree.py").read_text(encoding="utf-8") == "v2-landed\n"
    assert (worker / "core/scripts/tests/test_walk.py").read_text(encoding="utf-8").count("def test_") == 2


def test_clear_leftovers_removes_an_untracked_file_that_origin_now_adds(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _advance_main_on_origin(origin, tmp_path, "core/scripts/new_tool.py", "landed\n", "add new_tool")
    _must(worker, "fetch", "-q", "origin")
    (worker / "core/scripts").mkdir(parents=True, exist_ok=True)
    (worker / "core/scripts/new_tool.py").write_text("local draft\n", encoding="utf-8", newline="\n")
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode != 0

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/new_tool.py")
    assert r.returncode == 0, r.stderr
    [adir] = _archives(archive_root)
    assert (adir / "core__scripts__new_tool.py.worktree").read_text(encoding="utf-8") == "local draft\n"
    assert not (adir / "core__scripts__new_tool.py.index").exists()
    assert not (adir / "core__scripts__new_tool.py.headdiff").exists()
    assert _sha_lines_ok(adir)
    assert not (worker / "core/scripts/new_tool.py").exists()
    assert _git(worker, "merge", "--no-edit", "origin/main").returncode == 0


def test_clear_leftovers_refuses_a_shared_store_path_and_touches_nothing(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "agents/test-agent/state.jsonl", "{}\n", "state")
    _commit_file(worker, "core/scripts/x.py", "x\n", "x")
    (worker / "agents/test-agent/state.jsonl").write_text('{"a": 1}\n', encoding="utf-8", newline="\n")
    (worker / "core/scripts/x.py").write_text("x-local\n", encoding="utf-8", newline="\n")

    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "core/scripts/x.py", "agents/test-agent/state.jsonl")
    assert r.returncode == 1
    assert "REFUSED — nothing cleared" in r.stderr and "shared store" in r.stderr
    assert (worker / "core/scripts/x.py").read_text(encoding="utf-8") == "x-local\n"
    assert (worker / "agents/test-agent/state.jsonl").read_text(encoding="utf-8") == '{"a": 1}\n'
    assert _archives(archive_root) == []


@pytest.mark.parametrize("bad", ["../outside.txt", "/etc/hostname", "core/../../x", "core/scripts"])
def test_clear_leftovers_refuses_a_path_outside_the_checkout_or_a_directory(tmp_path, bad):
    origin, worker = _setup_repos(tmp_path)
    _commit_file(worker, "core/scripts/x.py", "x\n", "x")
    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, bad)
    assert r.returncode == 1 and "REFUSED — nothing cleared" in r.stderr
    assert _archives(archive_root) == []


def test_clear_leftovers_on_a_clean_path_is_a_no_op(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    archive_root = tmp_path / "agent-temp"
    r = _clear(worker, archive_root, "base.txt")
    assert r.returncode == 0 and "OWN-MERGE NOTHING-TO-CLEAR" in r.stderr
    assert _archives(archive_root) == []


def test_clear_leftovers_refuses_outside_a_worker_or_during_a_merge(tmp_path):
    origin, worker = _setup_repos(tmp_path)
    (worker / "base.txt").write_text("dirty\n", encoding="utf-8", newline="\n")
    archive_root = tmp_path / "agent-temp"

    r = _clear(worker, archive_root, "base.txt", sid="")
    assert r.returncode == 1 and "not a worker Body context" in r.stderr
    r = _clear(worker, archive_root, "base.txt")
    assert r.returncode == 0 and "OWN-MERGE CLEARED 1 leftover path(s)" in r.stderr, r.stderr

    (worker / "base.txt").write_text("dirty again\n", encoding="utf-8", newline="\n")
    (_gitdir(worker) / "MERGE_HEAD").write_text(_tip(worker) + "\n", encoding="utf-8")
    r = _clear(worker, tmp_path / "agent-temp-2", "base.txt")
    assert r.returncode == 1 and "merge or rebase is in progress" in r.stderr
    assert (worker / "base.txt").read_text(encoding="utf-8") == "dirty again\n"
    assert _archives(tmp_path / "agent-temp-2") == []
