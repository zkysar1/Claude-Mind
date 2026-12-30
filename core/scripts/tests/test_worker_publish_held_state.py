""" -- a worker close whose commits a git state holds is never a silent success.

The worker close's carrier publish (`iteration-push.sh --publish-worker`, g-115-16427) returned with
nothing published and nothing on stdout whenever HEAD was off main or a git operation was in
progress, so the close read as landed while its commits sat on no remote ref. Measured on two fleet
Bodies on 2026-12-17/18, each freed only by hand:
  - a `git pull --rebase` stopped on a conflict and left .git/rebase-merge behind; the Body went back
    to main and closed goals above it for seven hours, every publish skipped;
  - a Body committed its fix on a branch of its own and closed the goal; the publish skipped it.

What these tests pin, on real throwaway repos (a bare origin and clones in tmp_path), with git
building every state itself (a conflicted pull --rebase on both backends, merge, cherry-pick, revert
and am):
  - a branch publishes as it stands, with HEAD and main left where they were;
  - a rebase left behind under an attached HEAD is cleared with `git rebase --quit` and the commits
    are published, HEAD, the branch, the index and the working tree unchanged, and an autostash kept
    on the stash list;
  - every other state (a running rebase, a merge, cherry-pick, revert or am in progress, a detached
    HEAD) holds the commits, touches nothing, and says so once per HEAD: WORKER-PUBLISH-HELD with the
    state and its repair. After the named repair the next publish delivers the commits;
  - a running rebase counts the work on the branch it started from, and a detached HEAD the work on
    main, as held, and each names the repair that delivers that work;
  - a count that fails says WORKER-PUBLISH-FAILED instead of returning in silence;
  - nothing is said when nothing is held, an assistant seat still publishes main only, and a
    directory with no git publishes nothing and fails nothing.
Every "published nothing" assertion has a positive control on the same fixture (guard-4166).
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import (  # noqa: E402,F401  dead_daemon_hop is an autouse fixture
    PUSH_SH, _commit_file, _env, _git, _must, _out, _pair, _probe, _tip, dead_daemon_hop,
)

AGENT = "alpha"
SID = "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f"
REF = f"refs/workers/{AGENT}/{SID}"
HELD = "WORKER-PUBLISH-HELD"
NOLOOP = "noloop - no loop runs here: 1 agent(s) configured, none RUNNING"
SHARED = "core/scripts/shared.py"


def _carrier(origin):
    r = _git(origin, "rev-parse", "--verify", "-q", REF)
    return r.stdout.strip() if r.returncode == 0 else ""


def _publish(repo, *extra, mode="--publish-worker", env_extra=None):
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), mode, "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID, *extra],
        capture_output=True, text=True, timeout=120, env=_env(env_extra))


def _tree_digest(repo):
    h = hashlib.sha256()
    for p in sorted(repo.rglob("*")):
        rel = p.relative_to(repo)
        if rel.parts[0] == ".git" or not p.is_file():
            continue
        h.update(rel.as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def _state(repo):
    """What a repair must leave alone: HEAD, the branch it is on, the index and the working tree."""
    return {
        "head": _tip(repo),
        "branch": _git(repo, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip(),
        "index": _must(repo, "ls-files", "-s"),
        "tree": _tree_digest(repo),
    }


def _conflicting_pair(tmp_path):
    """a holds one unpublished code commit; a peer's commit to the same line is already on origin."""
    origin, a, b = _pair(tmp_path)
    _commit_file(a, SHARED, "base\n", "shared base")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(a, SHARED, "own fix\n", "fix: this Body's edit")
    own = _tip(a)
    _commit_file(b, SHARED, "peer edit\n", "peer edit of the same line")
    _must(b, "push", "-q", "origin", "main")
    _must(a, "fetch", "-q", "origin")
    return origin, a, b, own


def _stopped_rebase(a, *how):
    """A rebase of the current branch onto origin/main, stopped on the conflict: HEAD detached."""
    r = _git(a, *how)
    assert r.returncode != 0, "setup: the rebase did not stop on the conflict\n" + r.stdout + r.stderr
    assert _git(a, "symbolic-ref", "-q", "HEAD").returncode != 0, "setup: a running rebase detaches HEAD"


# --------------------------------------------------------------------------------------------------
# a branch publishes as it stands
# --------------------------------------------------------------------------------------------------


def test_a_fix_committed_on_a_branch_is_published_from_that_branch(tmp_path):
    """The second measured shape: the Body branched, committed its fix and closed the goal."""
    origin, a, _b = _pair(tmp_path)
    main_before = _tip(a, "refs/heads/main")
    _must(a, "switch", "-q", "-c", "fix/own-branch")
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: committed on a branch of its own")
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == before["head"], _out(r)
    assert "publishing on the carrier ref from branch fix/own-branch" in r.stderr, _out(r)
    assert _state(a) == before, "HEAD, the branch, the index or the working tree moved"
    assert _tip(a, "refs/heads/main") == main_before, "main moved"


def test_an_assistant_seat_still_publishes_main_only(tmp_path):
    """A person's branch is not published from an assistant seat; the worker change is the worker's."""
    origin, a, _b = _pair(tmp_path)
    probe_env, _calls = _probe(tmp_path, NOLOOP)
    _must(a, "switch", "-q", "-c", "fix/own-branch")
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: on a branch")

    r = _publish(a, mode="--publish-assistant", env_extra=probe_env)

    assert r.returncode == 0 and r.stdout == "" and _carrier(origin) == "", _out(r)
    assert "assistant-publish: HEAD is not on main (fix/own-branch) — nothing published" in r.stderr, _out(r)
    r = _publish(a)  # the same fixture, as a worker: it does publish
    assert r.returncode == 0 and _carrier(origin) == _tip(a), _out(r)


# --------------------------------------------------------------------------------------------------
# a rebase left behind under an attached HEAD is quit, and the commits are published
# --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("backend, state_dir", [
    (("pull", "--rebase", "origin", "main"), "rebase-merge"),
    (("rebase", "--apply", "origin/main"), "rebase-apply"),
])
def test_a_rebase_left_behind_under_main_is_quit_and_the_commits_published(tmp_path, backend, state_dir):
    """The first measured shape: the rebase stopped on a conflict, the Body went back to main and
    kept committing, and every close skipped its publish behind the leftover state."""
    origin, a, _b, own = _conflicting_pair(tmp_path)
    _stopped_rebase(a, *backend)
    assert (a / ".git" / state_dir).is_dir(), "setup: no leftover rebase state"
    _must(a, "checkout", "-q", "-f", "main")
    _commit_file(a, "core/scripts/next.py", "x = 1\n", "fix: the next unit, committed above the leftover rebase")
    before = _state(a)
    assert before["branch"] == "main"

    r = _publish(a)

    assert r.returncode == 0 and r.stdout == "", "a repaired publish surfaces nothing\n" + _out(r)
    assert (f"cleared the rebase left behind under main ({state_dir}) with git rebase --quit"
            in r.stderr), _out(r)
    for leftover in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        assert not (a / ".git" / leftover).exists(), f"{leftover} is still there\n" + _out(r)
    assert _state(a) == before, "the repair moved HEAD, the branch, the index or the working tree"
    assert _carrier(origin) == before["head"], _out(r)
    assert _git(origin, "merge-base", "--is-ancestor", own, REF).returncode == 0, "the first fix is not carried"


def test_a_dry_run_names_the_quit_and_changes_nothing(tmp_path):
    origin, a, _b, _own = _conflicting_pair(tmp_path)
    _stopped_rebase(a, "pull", "--rebase", "origin", "main")
    _must(a, "checkout", "-q", "-f", "main")
    before = _state(a)

    r = _publish(a, "--dry-run")

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert "would clear the rebase left behind under main (rebase-merge) with git rebase --quit" in r.stderr, _out(r)
    assert (a / ".git" / "rebase-merge").is_dir(), "a dry run quit the rebase"
    assert _state(a) == before and _carrier(origin) == "", _out(r)
    r = _publish(a)  # the same fixture, for real: it quits and publishes
    assert r.returncode == 0 and _carrier(origin) == before["head"], _out(r)


def test_a_rebase_left_behind_keeps_its_autostash_on_the_stash_list(tmp_path):
    origin, a, _b, _own = _conflicting_pair(tmp_path)
    (a / "base.txt").write_text("base\nan uncommitted line\n", encoding="utf-8", newline="\n")
    _stopped_rebase(a, "pull", "--rebase", "--autostash", "origin", "main")
    assert (a / ".git" / "rebase-merge" / "autostash").is_file(), "setup: no autostash recorded"
    _must(a, "checkout", "-q", "-f", "main")
    _commit_file(a, "core/scripts/next.py", "x = 1\n", "fix: the next unit")
    assert _must(a, "stash", "list") == ""
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert "its autostash is now on the stash list" in r.stderr, _out(r)
    assert len(_must(a, "stash", "list").splitlines()) == 1, "the autostash was lost"
    assert "an uncommitted line" in _must(a, "stash", "show", "-p", "stash@{0}")
    assert _state(a) == before
    assert _carrier(origin) == before["head"], _out(r)


# --------------------------------------------------------------------------------------------------
# every other state holds the commits, touches nothing and says so once
# --------------------------------------------------------------------------------------------------


def _merge_open(a, b):
    _git(a, "merge", "--no-edit", "origin/main")
    return ["merge", "--abort"]


def _cherry_pick_open(a, b):
    _git(a, "cherry-pick", "origin/main")
    return ["cherry-pick", "--abort"]


def _revert_open(a, b):
    _commit_file(a, SHARED, "own fix, refined\n", "fix: refine the own fix")
    _git(a, "revert", "--no-edit", "HEAD~1")
    return ["revert", "--abort"]


def _am_open(a, b):
    patch = _git(b, "format-patch", "-1", "--stdout", "HEAD").stdout
    subprocess.run(["git", "-C", str(a), "am"], input=patch, capture_output=True, text=True, timeout=60)
    return ["am", "--quit"]


@pytest.mark.parametrize("make, marker, state, n, repair_names", [
    (_merge_open, "MERGE_HEAD", "merge", 1, "git merge --abort"),
    (_cherry_pick_open, "CHERRY_PICK_HEAD", "cherry-pick", 1, "git cherry-pick --abort"),
    (_revert_open, "REVERT_HEAD", "revert", 2, "git revert --abort"),
    (_am_open, "rebase-apply/applying", "am", 1, "git am --quit"),
])
def test_an_operation_in_progress_holds_the_commits_and_names_the_repair(
        tmp_path, make, marker, state, n, repair_names):
    origin, a, b, _own = _conflicting_pair(tmp_path)
    repair = make(a, b)
    assert (a / ".git" / marker).exists(), f"setup: git left no {marker}"
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith(f"{HELD} n={n} state={state} repair="), _out(r)
    assert repair_names in r.stdout and r.stdout.count("\n") == 1, _out(r)
    assert "git rebase --quit" not in r.stderr, "a quit was tried on a state it does not clear\n" + _out(r)
    assert _carrier(origin) == "", "held commits were pushed"
    assert (a / ".git" / marker).exists(), f"the publish cleared {marker}"
    assert _state(a) == before, "a held publish moved HEAD, the branch, the index or the working tree"
    again = _publish(a)
    assert again.returncode == 1 and again.stdout == "", "the same hold was said twice\n" + _out(again)
    # The named repair, then the next close delivers the commits.
    _must(a, *repair)
    r = _publish(a)
    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == _tip(a), _out(r)


# The script runs the quit: the gate refuses a bare one, and the deny list one with the override in front.
QUIT_REPAIR = "repair=bash core/scripts/worker-own-merge.sh start, which clears the rebase"


@pytest.mark.parametrize("backend, state_dir", [
    (("pull", "--rebase", "origin", "main"), "rebase-merge"),
    (("rebase", "--apply", "origin/main"), "rebase-apply"),
])
def test_a_running_rebase_holds_the_work_it_left_on_main(tmp_path, backend, state_dir):
    """HEAD sits at origin's tip while the rebase waits, so a count from HEAD alone finds nothing:
    the work is on main, which the rebase has not moved."""
    origin, a, _b, own = _conflicting_pair(tmp_path)
    _stopped_rebase(a, *backend)
    assert _git(a, "rev-list", "--count", "HEAD", "--not", "--remotes=origin").stdout.strip() == "0", \
        "setup: HEAD alone holds nothing unpublished here"
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith(f"{HELD} n=1 state=rebase {QUIT_REPAIR}"), _out(r)
    assert "then git switch -f main, which still holds" in r.stdout, _out(r)
    assert (a / ".git" / state_dir).is_dir(), "a running rebase was quit"
    assert _state(a) == before
    assert _carrier(origin) == ""
    _must(a, "rebase", "--quit")
    _must(a, "switch", "-q", "-f", "main")
    r = _publish(a)
    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == _tip(a) == own, _out(r)


def test_a_running_rebase_from_a_branch_holds_the_work_left_on_that_branch(tmp_path):
    """The rebase records the branch it started from (head-name); main holds none of the work."""
    origin, a, b = _pair(tmp_path)
    _commit_file(a, SHARED, "base\n", "shared base")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _must(a, "switch", "-q", "-c", "fix/own-branch")
    _commit_file(a, SHARED, "own fix\n", "fix: this Body's edit, on a branch")
    own = _tip(a)
    _commit_file(b, SHARED, "peer edit\n", "peer edit of the same line")
    _must(b, "push", "-q", "origin", "main")
    _stopped_rebase(a, "pull", "--rebase", "origin", "main")
    assert _git(a, "rev-list", "--count", "HEAD", "refs/heads/main", "--not", "--remotes=origin").stdout.strip() \
        == "0", "setup: neither HEAD nor main holds anything unpublished here"
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith(f"{HELD} n=1 state=rebase {QUIT_REPAIR}"), _out(r)
    assert "then git switch -f fix/own-branch, which still holds" in r.stdout, _out(r)
    assert _state(a) == before and _carrier(origin) == "", _out(r)
    _must(a, "rebase", "--quit")
    _must(a, "switch", "-q", "-f", "fix/own-branch")
    r = _publish(a)
    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert _carrier(origin) == _tip(a) == own, _out(r)


def test_a_detached_head_holds_its_commits_until_it_is_on_a_branch(tmp_path):
    origin, a, _b = _pair(tmp_path)
    _must(a, "checkout", "-q", "--detach")
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: committed on a detached HEAD")
    before = _state(a)

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith(f"{HELD} n=1 state=detached repair=git switch -c <name>"), _out(r)
    assert _carrier(origin) == "" and _state(a) == before, _out(r)
    _must(a, "switch", "-q", "-c", "keep")
    r = _publish(a)
    assert r.returncode == 0 and _carrier(origin) == before["head"], _out(r)


def test_a_detached_head_away_from_the_work_still_says_the_work_is_held(tmp_path):
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: on main")
    _must(a, "checkout", "-q", "--detach", "origin/main")

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith(
        f"{HELD} n=1 state=detached repair=git switch main, which holds the commits"), _out(r)
    _must(a, "switch", "-q", "main")
    r = _publish(a)
    assert r.returncode == 0 and _carrier(origin) == _tip(a), _out(r)


def test_nothing_is_said_when_nothing_is_held(tmp_path):
    """agents/ bookkeeping reaches the reducer through the stores, so it never holds a close."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "agents/alpha/journal.jsonl", "{}\n", "chore(alpha): churn")
    merge_head = a / ".git" / "MERGE_HEAD"
    merge_head.write_text(_tip(a) + "\n", encoding="utf-8")

    r = _publish(a)

    assert r.returncode == 0 and r.stdout == "" and _carrier(origin) == "", _out(r)
    merge_head.unlink()
    _commit_file(a, "core/scripts/fix.py", "x = 1\n", "fix: a code commit")
    merge_head.write_text(_tip(a) + "\n", encoding="utf-8")
    r = _publish(a)
    assert r.returncode == 1 and r.stdout.startswith(f"{HELD} n=1 state=merge"), _out(r)


def test_a_count_that_fails_is_said_not_swallowed(tmp_path):
    """The sibling silent branch (rb-100337): a failed count published nothing and said nothing."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, "core/scripts/one.py", "x = 1\n", "fix: one")
    first = _tip(a)
    _commit_file(a, "core/scripts/two.py", "x = 2\n", "fix: two")
    control = _publish(a, "--dry-run")  # the same fixture counts and would publish
    assert control.returncode == 0 and control.stdout == "", _out(control)
    assert "publishing on the carrier ref" in control.stderr, _out(control)
    loose = a / ".git" / "objects" / first[:2] / first[2:]
    assert loose.is_file(), "setup: the first commit is not a loose object"
    loose.unlink()  # the walk from HEAD now meets a commit it cannot read

    r = _publish(a)

    assert r.returncode == 1, _out(r)
    assert r.stdout.startswith("WORKER-PUBLISH-FAILED n=unknown: the unpublished commits could not be counted"), \
        _out(r)
    assert r.stdout.count("\n") == 1 and "could not count the unpublished commits" in r.stderr, _out(r)
    assert _carrier(origin) == "", _out(r)


def test_a_directory_with_no_git_publishes_nothing_and_fails_nothing(tmp_path):
    """A Mind used without git never reaches the publish: the script stops at its first check."""
    plain = tmp_path / "no-git"
    plain.mkdir()

    r = _publish(plain, env_extra={"GIT_CEILING_DIRECTORIES": str(tmp_path)})

    assert r.returncode == 0 and r.stdout == "", _out(r)
    assert "not a git repo" in r.stderr, _out(r)
    assert list(plain.iterdir()) == [], "the publish wrote into a directory with no git"
