"""test_iteration_push_worker_main_integrate.py — : a worker
checkout on a feature branch that also exists on origin keeps receiving main's
commits, not just its own branch's.

THE GAP THIS TEST CLOSES. iteration-push.sh derived UPSTREAM=origin/$BRANCH, so
a checkout left on a feature branch fetched and merged THAT branch every
iteration and never main. The box stopped taking main without an error
(a fleet box sat on fix/g-115-13454-promote-lane-refusal-suppression from
12-07, 1492 behind on 12-09 with no drift goal). The fix: for --no-push and
--push-worker-ref modes, when the current branch is not main, also fetch
origin/main and set UPSTREAM=origin/main so the integrate block merges main's
commits into the feature branch.

THE POSITIVE CONTROL IS THE POINT (g-115-4236). The test builds a REAL git
repository with a REAL local remote and REAL commits, creates a feature branch
that exists on origin, advances main with a new commit, runs iteration-push.sh
--no-push against the feature-branch checkout, and asserts main's commit
arrives in the checkout's tree.

Hermetic: a bare origin plus a clone under tmp_path, file:// only.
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

PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"


@pytest.fixture(autouse=True)
def dead_daemon_hop(tmp_path_factory, monkeypatch):
    """: stop the script from writing the LIVE working memory."""
    rt_dir = tmp_path_factory.mktemp("no-daemon")
    (rt_dir / "daemon.port").write_text("1", encoding="utf-8")
    for name in ("RT_PORT_FILE", "RT_PID_FILE", "RT_PARENT_PID_FILE", "RT_SPAWN_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RT_DIR", str(rt_dir))
    monkeypatch.setenv("RUNTIME_DIR", str(rt_dir))
    monkeypatch.setenv("RT_NO_AUTOSPAWN", "1")
    return rt_dir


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


@pytest.fixture
def feature_branch_checkout(tmp_path):
    """A bare origin with main, plus a clone on a feature branch that exists
    on origin. The feature branch is behind main (main has a new commit the
    feature branch does not)."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"

    # Create bare origin with main
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   capture_output=True, check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)],
                   capture_output=True, check=True)
    _must(work, "config", "user.email", "t@example.com")
    _must(work, "config", "user.name", "t")

    # Base commit on main
    _commit_file(work, "base.txt", "base\n", "base commit")
    _must(work, "push", "-q", "-u", "origin", "main")

    # Create a feature branch that exists on origin
    _must(work, "checkout", "-b", "fix/test-feature")
    _commit_file(work, "feature.txt", "feature work\n", "feature commit")
    _must(work, "push", "-q", "-u", "origin", "fix/test-feature")

    # Now advance main with a new commit (simulating another machine pushing to main)
    _must(work, "checkout", "main")
    _commit_file(work, "main-advance.txt", "main advanced\n", "main advance")
    _must(work, "push", "-q", "origin", "main")

    # Switch back to the feature branch — this is the "worker checkout left on
    # a feature branch" state. The feature branch has diverged from main:
    # it has 1 commit main doesn't (the feature commit), and main has 1 commit
    # the feature branch doesn't (the main advance).
    _must(work, "checkout", "fix/test-feature")

    # Verify the divergence: feature branch is 1 ahead, 1 behind main
    ahead = _must(work, "rev-list", "--count", "main..fix/test-feature")
    assert ahead == "1"  # feature branch has 1 commit main doesn't
    behind_main = _must(work, "rev-list", "--count", "fix/test-feature..main")
    assert behind_main == "1"  # main has 1 commit the feature branch doesn't

    return {"origin": origin, "work": work}


def test_worker_mode_integrates_main_into_feature_branch(feature_branch_checkout):
    """POSITIVE CONTROL: a worker checkout on a feature branch that is behind
    main receives main's commits when iteration-push.sh --no-push runs."""
    work = feature_branch_checkout["work"]

    # Record the tip before
    tip_before = _tip(work)

    # Run iteration-push.sh --no-push against the feature-branch checkout
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"
    env["MIND_AGENT"] = "testagent"
    env["MIND_SID"] = "testsid-g378-17867"
    env["BODY_ROLE"] = "worker"
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(work), "--no-push",
         "--fetch-interval-min", "0"],
        capture_output=True, text=True, timeout=120, env=env,
    )

    # The script should succeed (fail-soft)
    assert r.returncode == 0, f"iteration-push.sh failed: {r.stderr}"

    # The tip should have changed — main's commit was merged in
    tip_after = _tip(work)
    assert tip_before != tip_after, (
        f"tip did not change: {tip_before} == {tip_after}. "
        f"stdout: {r.stdout}\nstderr: {r.stderr}"
    )

    # The file from main's advance commit should now be in the feature branch
    main_advance_file = work / "main-advance.txt"
    assert main_advance_file.exists(), (
        f"main-advance.txt not found in feature branch after integrate. "
        f"stdout: {r.stdout}\nstderr: {r.stderr}"
    )
    assert main_advance_file.read_text() == "main advanced\n"

    # The log should mention worker-mode integration
    assert "worker-mode" in r.stderr or "worker-mode" in r.stdout, (
        f"log does not mention worker-mode. stdout: {r.stdout}\nstderr: {r.stderr}"
    )


def test_worker_mode_on_main_is_unchanged(feature_branch_checkout):
    """CONTROL: when the checkout is on main, behavior is unchanged — no
    worker-mode main-integration, just the normal integrate."""
    work = feature_branch_checkout["work"]

    # Switch to main
    _must(work, "checkout", "main")

    # The feature branch is already 1 ahead of main (from the fixture).
    # Verify that.
    ahead = _must(work, "rev-list", "--count", "main..origin/fix/test-feature")
    assert ahead == "1"

    # Run iteration-push.sh --no-push on main
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(work), "--no-push",
         "--fetch-interval-min", "0"],
        capture_output=True, text=True, timeout=120, env=env,
    )

    # Should succeed
    assert r.returncode == 0, f"iteration-push.sh failed: {r.stderr}"

    # The log should NOT mention worker-mode main-integration (we're on main)
    combined = r.stdout + r.stderr
    assert "worker-mode: integrating origin/main" not in combined, (
        f"worker-mode log appeared on main checkout. stdout: {r.stdout}\nstderr: {r.stderr}"
    )


def test_worker_mode_warns_when_feature_branch_is_ahead(feature_branch_checkout):
    """When the feature branch is ahead of main (local work exists), the log
    warns but does not block."""
    work = feature_branch_checkout["work"]

    # Make the feature branch ahead of main by adding a local commit
    _must(work, "checkout", "fix/test-feature")
    _commit_file(work, "local-work.txt", "local work\n", "local work commit")
    # Do NOT push — this is local-only work

    # Run iteration-push.sh --no-push as a worker body
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"
    env["BODY_ROLE"] = "worker"
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(work), "--no-push",
         "--fetch-interval-min", "0"],
        capture_output=True, text=True, timeout=120, env=env,
    )

    # Should succeed
    assert r.returncode == 0, f"iteration-push.sh failed: {r.stderr}"

    # The log should warn about local work
    combined = r.stdout + r.stderr
    assert "local work exists" in combined or "commit(s) ahead of origin/main" in combined, (
        f"log does not warn about local work. stdout: {r.stdout}\nstderr: {r.stderr}"
    )

def test_a_non_worker_on_a_feature_branch_merges_its_own_branch_not_main(feature_branch_checkout):
    """An assistant box (or the --ff-only sync tick) also runs --no-push. It is no
    worker: it must keep merging origin/<feature>, where other boxes push to the same
    branch, and must not fill the feature branch with main's history (research repo
    mind-code-findings.md, entry 2026-12-14 early morning ET, finding 1)."""
    work = feature_branch_checkout["work"]
    # Another box pushed to origin/fix/test-feature; this clone does not have it yet.
    _commit_file(work, "other-box.txt", "other box\n", "other box's commit")
    _must(work, "push", "-q", "origin", "fix/test-feature")
    _must(work, "reset", "-q", "--hard", "HEAD~1")

    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"
    env.pop("BODY_ROLE", None)
    r = subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(work), "--no-push",
         "--fetch-interval-min", "0"],
        capture_output=True, text=True, timeout=120, env=env,
    )
    assert r.returncode == 0, f"iteration-push.sh failed: {r.stderr}"
    assert (work / "other-box.txt").exists(), (
        f"origin/fix/test-feature's commit was not merged. stdout: {r.stdout}\nstderr: {r.stderr}")
    assert not (work / "main-advance.txt").exists(), (
        f"main was merged into a non-worker's feature branch. stdout: {r.stdout}\nstderr: {r.stderr}")
