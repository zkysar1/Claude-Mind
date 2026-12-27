""": a worker commit on a side branch must never read as carried.

The carrier table and git_ref_delivery answer questions about a ref that is
EXPECTED to exist; neither asks whether the unit's commits ever entered HEAD at
all. A commit made on a side branch (or a detached worktree HEAD) is in no
carrier, so the table says "carried", the push says "success", and the work
never arrives (measured: 81bff6d4f4, ~11 h on no remote ref while releases read
done).

side_commit_stranding() answers that question directly: it enumerates every
local branch ref and every worktree HEAD, and reports the commits reachable
from them but NOT from HEAD, filtered to commits made since the unit's claim.

Two outcomes the goal demands, both exercised here against a throwaway repo:
  1. A unit whose commit sits ONLY on a side branch is refused (rc 1), and the
     stranded commit is named.
  2. A unit whose commits are ALL in HEAD passes unchanged (rc 0).

Daemon-safe: pure git arithmetic in a tmp_path repo; no daemon_integration.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_worker_side_branch_check.py -q
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent      # core/scripts/
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))


def _load(modname: str, filename: str):
    spec = importlib.util.spec_from_file_location(modname, CORE_SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


we = _load("worker_execute", "worker_execute.py")

CLAIM_TIME = "2026-12-24T00:00:00Z"   # after every commit the helper makes


def _git(repo, *args, expect=0):
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=30)
    if expect is not None:
        assert proc.returncode == expect, f"git {' '.join(args)} -> {proc.returncode}: {proc.stderr}"
    return proc


def _init_repo(tmp_path):
    """A git repo on branch main with one commit, identity + commit-date pinned."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = dict(os.environ,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="2026-12-24T10:00:00Z",
               GIT_COMMITTER_DATE="2026-12-24T10:00:00Z")
    _git(repo, "init", "-b", "main")
    (repo / "a.txt").write_text("base\n")
    _git(repo, "add", "a.txt")
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"],
                   capture_output=True, text=True, timeout=30, env=env)
    return repo


def _commit_on(repo, branch, filename, message):
    """Branch off main, commit, return back to main. Leaves HEAD on main."""
    _git(repo, "checkout", "-b", branch)
    (repo / filename).write_text(f"{branch}\n")
    _git(repo, "add", filename)
    env = dict(os.environ,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="2026-12-24T10:00:00Z",
               GIT_COMMITTER_DATE="2026-12-24T10:00:00Z")
    subprocess.run(["git", "-C", str(repo), "commit", "-m", message],
                   capture_output=True, text=True, timeout=30, env=env)
    _git(repo, "checkout", "main")


def _commit_detached(repo, filename, message):
    """Commit on a detached HEAD (a worktree-style head that is not a branch):
    leaves HEAD detached at the new commit."""
    _git(repo, "checkout", "-b", "_tmp_side")
    (repo / filename).write_text(f"{message}\n")
    _git(repo, "add", filename)
    env = dict(os.environ,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="2026-12-24T10:00:00Z",
               GIT_COMMITTER_DATE="2026-12-24T10:00:00Z")
    subprocess.run(["git", "-C", str(repo), "commit", "-m", message],
                   capture_output=True, text=True, timeout=30, env=env)
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "--detach", sha)
    _git(repo, "branch", "-D", "_tmp_side")


def _linked_worktree_with_detached_commit(repo, tmp_path, filename, message):
    """A REAL linked worktree (a second checkout dir) whose HEAD is detached at a
    new commit -- the "separate worktree" case the goal names. Returns the worktree
    path. The commit is reachable from the worktree's HEAD but not from repo's HEAD."""
    wt = tmp_path / "linked-wt"
    # Detach the new branch commit first, then add the worktree at that commit so
    # the linked worktree starts detached there (git refuses a branch checked out
    # in two places).
    _git(repo, "checkout", "-b", "_wt_side")
    env = dict(os.environ,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="2026-12-24T10:00:00Z",
               GIT_COMMITTER_DATE="2026-12-24T10:00:00Z")
    (repo / filename).write_text(f"{message}\n")
    _git(repo, "add", filename)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", message],
                   capture_output=True, text=True, timeout=30, env=env)
    sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "main")
    _git(repo, "branch", "-D", "_wt_side")
    _git(repo, "worktree", "add", "--detach", str(wt), sha)
    return wt


# ---------------- outcome 1: side-branch commit is refused ----------------

def test_side_branch_commit_is_refused(tmp_path):
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work never merged")

    stranded, head = we.side_commit_stranding(repo=str(repo), since=CLAIM_TIME)

    assert stranded is not None, f"check must run, not fail: {head}"
    assert head == _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert len(stranded) == 1, f"exactly the one side commit is stranded: {stranded}"
    assert stranded[0].startswith("refs/heads/feature/side ")
    assert "side work never merged" in stranded[0]


def test_linked_worktree_detached_head_commit_is_refused(tmp_path):
    """A commit that sits only on a SEPARATE (linked) worktree's detached HEAD is
    refused: it is reachable from that worktree but not from this checkout's HEAD.
    This is the goal's 'separate worktree' case, exercised with a real second
    checkout dir, not a detached main HEAD (a detached main HEAD's commits are
    reachable from HEAD by definition and are not a stranding surface)."""
    repo = _init_repo(tmp_path)
    wt = _linked_worktree_with_detached_commit(
        repo, tmp_path, "detached.txt", "worktree-only work never merged")

    stranded, head = we.side_commit_stranding(repo=str(repo), since=CLAIM_TIME)

    assert stranded is not None, f"check must run, not fail: {head}"
    assert len(stranded) == 1, f"exactly the one worktree commit is stranded: {stranded}"
    assert "worktree-only work never merged" in stranded[0]
    assert stranded[0].split(" ")[0] == f"worktree:{wt}"
    assert we._main(["check-side-commits", "--repo", str(repo),
                     "--since", CLAIM_TIME]) == 1


def test_cli_refuses_side_branch_commit(tmp_path):
    """The verb the loop actually runs: rc 1 and the commit is named."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work never merged")

    rc = we._main(["check-side-commits", "--repo", str(repo), "--since", CLAIM_TIME])
    assert rc == 1


def test_pre_claim_side_commit_is_ignored(tmp_path):
    """A side-branch commit OLDER than the claim is not this unit's work: clean."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/old", "old.txt", "predates the claim")
    # Claim AFTER the side commit.
    later = "2026-12-24T23:00:00Z"

    stranded, head = we.side_commit_stranding(repo=str(repo), since=later)

    assert stranded is not None, f"check must run: {head}"
    assert stranded == [], f"a pre-claim side commit is not this unit's: {stranded}"
    assert we._main(["check-side-commits", "--repo", str(repo), "--since", later]) == 0


# ---------------- outcome 2: all commits in HEAD passes unchanged ----------------

def test_all_commits_in_head_passes(tmp_path):
    repo = _init_repo(tmp_path)
    # Two commits, both reachable from HEAD (on main).
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    env = dict(os.environ,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
               GIT_AUTHOR_DATE="2026-12-24T10:00:00Z",
               GIT_COMMITTER_DATE="2026-12-24T10:00:00Z")
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "second"],
                   capture_output=True, text=True, timeout=30, env=env)
    (repo / "c.txt").write_text("c\n")
    _git(repo, "add", "c.txt")
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "third"],
                   capture_output=True, text=True, timeout=30, env=env)

    stranded, head = we.side_commit_stranding(repo=str(repo), since=CLAIM_TIME)

    assert stranded is not None, f"check must run: {head}"
    assert stranded == [], f"no commit is stranded when all are in HEAD: {stranded}"
    assert we._main(["check-side-commits", "--repo", str(repo), "--since", CLAIM_TIME]) == 0


def test_clean_repo_has_no_local_refs(tmp_path):
    """A repo with only the default branch and no side refs is clean, not a failure."""
    repo = _init_repo(tmp_path)
    stranded, head = we.side_commit_stranding(repo=str(repo), since=CLAIM_TIME)
    assert stranded is not None, f"check must run: {head}"
    assert stranded == []


# ---------------- could-not-check is loud, not an all-clear ----------------

def test_non_repo_is_could_not_check(tmp_path):
    """A git failure reports (None, why) so the caller says 'could not check'."""
    bogus = tmp_path / "not-a-repo"
    bogus.mkdir()
    stranded, why = we.side_commit_stranding(repo=str(bogus), since=CLAIM_TIME)
    assert stranded is None, "a non-repo must be could-not-check, never all-clear"
    assert "HEAD" in why or "git" in why.lower()
    assert we._main(["check-side-commits", "--repo", str(bogus), "--since", CLAIM_TIME]) == 3


def test_carry_check_flags_side_commit(tmp_path, monkeypatch):
    """carry_check folds the side-commit check in: a stranded commit raises its rc.

    Only the OTHER two verbs are stubbed (check-outputs, check-capture-carrier);
    the side-commit half runs for real against the tmp repo via PROJECT_ROOT, so
    this asserts the actual detection, not a mocked one.
    """
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work never merged")
    monkeypatch.setattr(we, "PROJECT_ROOT", repo)
    monkeypatch.setattr(we, "_tree_lock_check", lambda run=None: {"rc": 0, "state": "free"})
    monkeypatch.setattr(we, "_goal_claimed_at", lambda g: CLAIM_TIME)

    def fake_main(argv):
        # Stub the two verbs carry_check also runs; leave the side-commit path real.
        if argv and argv[0] == "check-outputs":
            return 0
        if argv and argv[0] == "check-capture-carrier":
            return 0
        return we._main(argv)

    # goal="" -> _goal_claimed_at stub returns CLAIM_TIME -> the side
    # commit (2026-12-24T10:00:00Z) is AFTER the claim window start, so it strands.
    # main is passed EXPLICITLY: carry_check's `main` default binds at call time,
    # so patching we._main alone would not reach it.
    rc = we.carry_check(["local-git-commit"], goal="g-306-879", main=fake_main)
    assert rc == 1, f"carry_check must refuse a stranded side commit, got rc={rc}"


# ---------------- only what this clone alone holds, and only this unit's ----------------

GOAL = "g-306-879"
WHO = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")


def _ask(monkeypatch, capsys, repo, claimed=CLAIM_TIME):
    """carry_check as the worker loop calls it: (its rc, its side-commits entry, what it said on stderr)."""
    monkeypatch.setattr(we, "PROJECT_ROOT", repo)
    monkeypatch.setattr(we, "_goal_claimed_at", lambda g: claimed)
    rc = we.carry_check(["local-git-commit"], goal=GOAL, main=lambda argv: 0, lock=lambda: {"rc": 0})
    said = capsys.readouterr()
    return rc, json.loads(said.out.strip().splitlines()[-1])["side-commits"], said.err


def test_a_pushed_branch_is_not_stranded(tmp_path, monkeypatch, capsys):
    """The advice is "or push them, then re-check": a pull request's branch waits on the remote, not only here."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work never merged")
    assert _ask(monkeypatch, capsys, repo)[0] == 1
    _git(tmp_path, "init", "--bare", "remote.git")
    _git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    _git(repo, "push", "origin", "feature/side")
    assert _ask(monkeypatch, capsys, repo) == (0, {"rc": 0, "detail": []}, "")


def test_a_picked_commit_is_not_stranded(tmp_path, monkeypatch, capsys):
    """The advice names cherry-pick too, and a picked commit has another id than the one on the branch. A merge of main
    into the branch adds nothing of its own."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work, picked later")
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    _git(repo, *WHO, "commit", "-m", "main goes on")
    _git(repo, "checkout", "feature/side")
    _git(repo, *WHO, "merge", "--no-ff", "-m", "main into the branch", "main")
    _git(repo, "checkout", "main")
    assert _ask(monkeypatch, capsys, repo)[0] == 1
    _git(repo, *WHO, "cherry-pick", "feature/side~1")
    assert _ask(monkeypatch, capsys, repo)[0] == 0


def test_a_merge_made_on_the_side_counts(tmp_path, monkeypatch, capsys):
    """git cherry lists no merge, and how its conflicts were settled may be the unit's work."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work")
    _git(repo, "checkout", "-b", "feature/merged", "main")
    _git(repo, *WHO, "merge", "--no-ff", "-m", "settled by hand", "feature/side")
    _git(repo, "checkout", "main")
    _git(repo, *WHO, "merge", "--no-ff", "-m", "the same without the settling", "feature/side")
    rc, side, _ = _ask(monkeypatch, capsys, repo)
    assert rc == 1 and [d.split()[0] for d in side["detail"]] == ["refs/heads/feature/merged"]


@pytest.mark.parametrize("message,rc", [
    ("fix(g-306-880): another session's work in its own worktree", 0),
    ("fix(g-306-8791): a longer id is another goal", 0),
    (f"fix(g-306-880): done together with {GOAL}", 1),
    (f"fix({GOAL}): this unit's own", 1),
    ("a commit that names no goal", 1),
])
def test_a_commit_that_names_only_another_goal_holds_nothing(tmp_path, monkeypatch, capsys, message, rc):
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", message)
    assert _ask(monkeypatch, capsys, repo)[0] == rc
    assert we._main(["check-side-commits", "--repo", str(repo), "--goal", GOAL]) == rc


def test_without_a_claim_time_the_goal_is_not_held(tmp_path, monkeypatch, capsys):
    """An old branch looks like this unit's work then, and "commit it onto HEAD" would bring it into the worker's line."""
    repo = _init_repo(tmp_path)
    _commit_on(repo, "old/idea", "old.txt", "an idea from last month")
    rc, side, err = _ask(monkeypatch, capsys, repo, claimed=None)
    assert rc == side["rc"] == 3 and "claim time is not known" in side["detail"][0]
    assert side["detail"][1].startswith("refs/heads/old/idea ") and err == ""
    assert we._main(["check-side-commits", "--repo", str(repo), "--goal", GOAL]) == 3
    assert "claim time" in capsys.readouterr().out


MINE = {"id": GOAL, "claimed_at": "2026-12-24T10:00:00", "claimed_by_sid": "me"}
OTHER = {"id": GOAL, "claimed_at": "2026-12-20T10:00:00", "claimed_by_sid": "another"}


@pytest.mark.parametrize("records,at", [
    ([MINE], MINE["claimed_at"]),
    ([{"id": GOAL, "status": "superseded", "claimed_at": None}, MINE], MINE["claimed_at"]),   # moved to the other queue
    ([{"id": GOAL, "status": "pending"}, OTHER], OTHER["claimed_at"]),                 # both queues hold the id
    ([OTHER, MINE], MINE["claimed_at"]),
    ([OTHER, dict(OTHER, claimed_by_sid="a third")], None),
    ([{"id": GOAL, "claimed_at": "not a date"}], None),
    ([], None),
])
def test_the_claim_time_is_the_claimed_records(monkeypatch, records, at):
    monkeypatch.setenv("MIND_SID", "me")
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(records), ""))
    assert we._goal_claimed_at(GOAL) == at


def test_a_branch_checked_out_in_a_worktree_is_named_once(tmp_path):
    repo = _init_repo(tmp_path)
    _commit_on(repo, "feature/side", "side.txt", "side work")
    _git(repo, "worktree", "add", str(tmp_path / "other"), "feature/side")
    stranded, _ = we.side_commit_stranding(repo=repo, since=CLAIM_TIME)
    assert len(stranded) == 1 and stranded[0].startswith("refs/heads/feature/side ")


def test_the_worker_loop_names_its_goal():
    """Without --goal the call has no claim time, so the check could never hold a goal."""
    skill = (CORE_SCRIPTS.parent.parent / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
    assert "worker_execute.py carry-check --goal <goal-id> <class>" in skill


if __name__ == "__main__":
    sys.exit(__import__("pytest").main([__file__, "-q"]))