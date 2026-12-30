"""A worker checkout on a side branch: it keeps taking main, and it goes back to main.

Two defects of the framework checkout on worker machines (measured 2026-12-25 to 2026-12-27):

  g-378-20158  On a branch origin does not have, iteration-push.sh ended before the worker's
               integrate of origin/main and before its carrier push. One machine stood 21 hours
               without main, 77 runs in a row.
  g-378-20138  Nothing ever put a worker's checkout back on main. Five of eleven worker machines
               stood on a side branch, the oldest for five days.

Every test builds a bare origin and a clone, runs the real script against the clone and reads git
afterwards. The claim probe is replaced through ITERATION_PUSH_CLAIM_PROBE, the script's own test
door, so no test reads a live agent directory. The "stays" tests differ from the first "goes back"
test in one condition each, so that test is their positive control.

Hermetic: file paths under tmp_path only.
"""
from __future__ import annotations

import os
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

PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"
AGENT = "testagent"
SID = "11111111-2222-3333-4444-555555555555"
CARRIER = f"refs/workers/{AGENT}/{SID}"
SIDE = "fix/side"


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
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)


def _must(repo: Path, *args: str) -> str:
    r = _git(repo, *args)
    assert r.returncode == 0, f"git {' '.join(args)} failed: {r.stderr}"
    return r.stdout.strip()


def _commit(repo: Path, rel: str, content: str, msg: str) -> str:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    _must(repo, "add", rel)
    _must(repo, "commit", "-q", "-m", msg, "--", rel)
    return _tip(repo)


def _tip(repo: Path, ref: str = "HEAD") -> str:
    return _must(repo, "rev-parse", ref)


def _branch(repo: Path) -> str:
    return _must(repo, "rev-parse", "--abbrev-ref", "HEAD")


def _has(repo: Path, commit: str, ref: str = "HEAD") -> bool:
    return _git(repo, "merge-base", "--is-ancestor", commit, ref).returncode == 0


@pytest.fixture
def box(tmp_path):
    """Origin with main, and a clone on SIDE, a branch origin does not have. SIDE is main plus one
    commit of this agent's bookkeeping, so nothing on it is waiting to land."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    _must(work, "config", "user.email", "t@example.com")
    _must(work, "config", "user.name", "t")
    _commit(work, "core/code.txt", "one\n", "base")
    _must(work, "push", "-q", "-u", "origin", "main")
    _must(work, "checkout", "-q", "-b", SIDE)
    _commit(work, f"agents/{AGENT}/notes.md", "note\n", "bookkeeping")
    return work


def _advance_main(work: Path, rel: str = "core/new.txt", content: str = "new\n") -> str:
    """Another machine lands a commit on origin's main; this clone has not fetched it."""
    other = work.parent / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(work.parent / "origin.git"), str(other)],
                       check=True, capture_output=True)
        _must(other, "config", "user.email", "o@example.com")
        _must(other, "config", "user.name", "o")
    sha = _commit(other, rel, content, f"main: {rel}")
    _must(other, "push", "-q", "origin", "main")
    return sha


def _run(work: Path, *flags: str, claim: str = f"none {AGENT} nothing-held", worker: bool = True,
         **env_extra: str) -> str:
    """One run of the script. `claim` is what the claim probe answers. Returns its whole output."""
    probe = work.parent / "probe.sh"
    probe.write_text(f"echo '{claim}'\n", encoding="utf-8", newline="\n")
    env = {k: v for k, v in os.environ.items() if k not in ("BODY_ROLE", "MIND_AGENT", "MIND_SID")}
    env.update(STORAGE_BACKEND="local", MIND_AGENT=AGENT, MIND_SID=SID,
               ITERATION_PUSH_CLAIM_PROBE=str(probe), **env_extra)
    if worker:
        env["BODY_ROLE"] = "worker"
    r = subprocess.run([BASH, str(PUSH_SH), "--repo", str(work), *flags, "--fetch-interval-min", "0"],
                       capture_output=True, text=True, timeout=180, env=env)
    assert r.returncode == 0, f"rc={r.returncode}: {r.stderr}"
    return r.stdout + r.stderr


# --- back to main ---------------------------------------------------------------------------------

def test_goes_back_to_main_with_the_same_commit_and_the_same_files(box):
    before = _tip(box)
    (box / f"agents/{AGENT}/notes.md").write_text("edited, not committed\n", encoding="utf-8")
    (box / f"agents/{AGENT}/staged.md").write_text("staged\n", encoding="utf-8")
    _must(box, "add", f"agents/{AGENT}/staged.md")
    status = _must(box, "status", "--porcelain")

    out = _run(box, "--no-push")

    assert _branch(box) == "main", out
    assert _tip(box) == before
    assert _tip(box, SIDE) == before, "the side branch must keep its tip"
    assert _must(box, "status", "--porcelain") == status, "an uncommitted store file or the index changed"
    assert f"back on main at {_tip(box)[:7]}" in out


def test_the_same_run_brings_main_in(box):
    landed = _advance_main(box)
    out = _run(box, "--no-push")
    assert _branch(box) == "main", out
    assert _has(box, landed) and (box / "core/new.txt").exists()
    assert _has(box, _tip(box, SIDE)), "the bookkeeping commit was left behind"
    assert "integrated 1 origin commit(s) into main" in out, "the rest of the run still names the old branch"


def test_the_carrier_push_mode_goes_back_too_and_publishes_from_main(box):
    out = _run(box, "--push-worker-ref", worker=False)
    assert _branch(box) == "main", out
    assert _must(box, "ls-remote", "origin", CARRIER).split()[0] == _tip(box)


def test_a_change_that_landed_in_another_form_does_not_hold_the_branch(box):
    """The pull request's own commit never reaches main when it lands squashed. Its content does."""
    own = _commit(box, "core/fix.txt", "fix\n", "the pull request's commit")
    _advance_main(box, "core/fix.txt", "fix\n")
    first = _run(box, "--no-push")    # merges main; until then main lacks the change
    assert _branch(box) == SIDE and "main does not have that change yet" in first
    assert not _has(box, own, "origin/main"), "the fixture must land it in another form"
    out = _run(box, "--no-push")
    assert _branch(box) == "main", out


def test_the_old_tip_of_main_is_kept_when_it_has_bookkeeping_of_its_own(box):
    _must(box, "checkout", "-q", "main")
    old_main = _commit(box, f"agents/{AGENT}/earlier.md", "earlier\n", "bookkeeping on main")
    _must(box, "checkout", "-q", SIDE)
    side = _tip(box)
    out = _run(box, "--no-push")
    assert _branch(box) == "main" and _tip(box) == side, out
    assert _tip(box, f"main-before-{old_main[:12]}") == old_main
    assert f"kept as main-before-{old_main[:12]}" in out


def test_the_old_tip_is_kept_when_only_a_deleted_origin_branch_held_it(box):
    """This clone still has its record of that branch, so asking "does origin hold it" would say yes."""
    _must(box, "checkout", "-q", "main")
    old_main = _commit(box, "core/tried.txt", "tried\n", "pushed to a branch only")
    _must(box, "push", "-q", "origin", "HEAD:refs/heads/tried")
    _must(box, "fetch", "-q", "origin")
    _must(box, "push", "-q", _must(box, "remote", "get-url", "origin").strip(), "--delete", "tried")   # by address:
    # the record stays
    assert _tip(box, "refs/remotes/origin/tried") == old_main
    _must(box, "checkout", "-q", SIDE)
    out = _run(box, "--no-push")
    assert _branch(box) == "main", out
    assert _tip(box, f"main-before-{old_main[:12]}") == old_main


def test_no_extra_branch_is_made_when_main_has_nothing_of_its_own(box):
    _run(box, "--no-push")
    assert _branch(box) == "main"
    assert _must(box, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() == [SIDE, "main"]


def test_commits_of_main_that_origin_holds_do_not_hold_the_branch(box):
    """Local main took main's news after the side branch was cut. All of it comes back by the merge."""
    landed = _advance_main(box)
    _must(box, "checkout", "-q", "main")
    _must(box, "pull", "-q", "--ff-only", "origin", "main")
    assert _tip(box) == landed
    _must(box, "checkout", "-q", SIDE)
    out = _run(box, "--no-push")
    assert _branch(box) == "main" and _has(box, landed), out
    assert "main-before-" not in out


# --- it stays, each for one reason ----------------------------------------------------------------

@pytest.mark.parametrize("claim", [f"held {AGENT} g-1-1", f"unknown {AGENT} why", "noloop - why", "",
                                   "none - no-agent", "none otheragent x"])
def test_stays_unless_the_probe_says_this_worker_holds_no_goal(box, claim):
    out = _run(box, "--no-push", claim=claim)
    assert _branch(box) == SIDE, out
    assert "only a worker that holds no goal goes back to main" in out


def test_stays_while_its_change_is_not_on_main_even_when_origin_has_the_branch(box):
    _commit(box, "core/fix.txt", "fix\n", "an open pull request")
    _must(box, "push", "-q", "origin", SIDE)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "main does not have that change yet" in out


@pytest.mark.parametrize("staged", [False, True])
def test_stays_while_an_edit_outside_agents_is_not_committed(box, staged):
    rel = "core/half-done.txt" if staged else "core/code.txt"
    (box / rel).write_text("half done\n", encoding="utf-8")
    if staged:
        _must(box, "add", rel)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "files outside agents/ have uncommitted edits" in out


def test_stays_when_main_holds_unpublished_work_of_its_own(box):
    _must(box, "checkout", "-q", "main")
    fix = _commit(box, "core/fix.txt", "fix\n", "a fix nobody has published")
    _must(box, "checkout", "-q", SIDE)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert _tip(box, "main") == fix, "main must still hold the unpublished fix"
    assert "local main holds 1 commit(s) outside agents/" in out


def test_stays_during_a_git_operation(box):
    (box / ".git/CHERRY_PICK_HEAD").write_text(_tip(box) + "\n", encoding="utf-8")
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "a git operation is in progress (CHERRY_PICK_HEAD)" in out


def test_stays_between_two_steps_of_a_longer_cherry_pick(box):
    """There git keeps only .git/sequencer, and the next --continue goes on wherever HEAD stands."""
    (box / ".git/sequencer").mkdir()
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "a git operation is in progress (sequencer)" in out


def test_stays_when_another_worktree_stands_on_main(box):
    other = box.parent / "linked"
    _must(box, "worktree", "add", "-q", str(other), "main")
    main = _tip(box, "main")
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert _tip(box, "main") == main and _must(other, "status", "--porcelain") == ""
    assert "another worktree stands on main" in out


def test_stays_when_the_two_lines_cannot_be_compared(box):
    _must(box, "checkout", "-q", "--orphan", "unrelated")
    _must(box, "commit", "-q", "-m", "another history")
    _must(box, "push", "-q", "-f", "origin", "unrelated:main")
    _must(box, "checkout", "-q", SIDE)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "cannot compare it with origin/main" in out


def test_stays_when_the_old_tip_of_main_cannot_be_kept(box):
    _must(box, "checkout", "-q", "main")
    old_main = _commit(box, f"agents/{AGENT}/earlier.md", "earlier\n", "bookkeeping on main")
    _must(box, "checkout", "-q", SIDE)
    _must(box, "branch", f"main-before-{old_main[:12]}/in-the-way")    # the name cannot be a file now
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE and _tip(box, "main") == old_main
    assert f"could not keep main's old tip as main-before-{old_main[:12]}" in out


def test_stays_when_git_refuses(box):
    (box / ".git/refs/heads/main.lock").write_text("", encoding="utf-8")
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert "git refused: " in out


def test_the_sync_tick_never_moves_a_checkout_to_main(box):
    """Run from a worker's own shell the tick sees BODY_ROLE=worker, and between units it hands its
    merge to the loop's integrate. The branch is still the loop's to leave."""
    _must(box, "push", "-q", "-u", "origin", SIDE)
    landed = _advance_main(box)
    out = _run(box, "--ff-only")
    assert "claim probe: none" in out and _has(box, landed), out
    assert _branch(box) == SIDE


def test_a_dry_run_only_says_it(box):
    _advance_main(box)
    _must(box, "fetch", "-q", "origin")
    before = _tip(box)
    out = _run(box, "--no-push", "--dry-run")
    assert _branch(box) == SIDE and _tip(box) == before
    assert "WOULD go back to main" in out


def test_the_opt_out_and_a_named_branch_leave_the_checkout_alone(box):
    _must(box, "push", "-q", "origin", SIDE)
    out = _run(box, "--no-push", ITERATION_PUSH_WORKER_MAIN_INTEGRATE="0")
    assert _branch(box) == SIDE and "worker-mode" not in out
    _must(box, "update-ref", "-d", f"refs/remotes/origin/{SIDE}")
    out = _run(box, "--no-push", ITERATION_PUSH_WORKER_MAIN_INTEGRATE="0")
    assert _branch(box) == SIDE and f"no origin/{SIDE} ref" in out
    out = _run(box, "--no-push", "--branch", SIDE)
    assert _branch(box) == SIDE and "back on main" not in out


def test_a_seat_that_is_no_worker_stays_on_its_branch(box):
    _must(box, "push", "-q", "-u", "origin", SIDE)
    out = _run(box, "--no-push", worker=False)
    assert _branch(box) == SIDE and "worker-mode" not in out


# --- a branch origin does not have ----------------------------------------------------------------

def _waiting_change(box: Path) -> str:
    """Give SIDE a change main lacks, so the run keeps the branch and only the integrate is tested."""
    return _commit(box, "core/fix.txt", "fix\n", "work of this worker")


def test_a_local_only_branch_still_takes_main(box):
    _waiting_change(box)
    landed = _advance_main(box)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE
    assert _has(box, landed), f"main's commit did not arrive: {out}"
    assert "fetch FAILED" not in out, "the run asked origin for a branch it does not have"


def test_a_local_only_branch_is_published_on_the_carrier_ref(box):
    own = _waiting_change(box)
    landed = _advance_main(box)
    out = _run(box, "--push-worker-ref", worker=False)
    tip = _must(box, "ls-remote", "origin", CARRIER).split()[0]
    assert tip == _tip(box), out
    assert _has(box, own, tip) and _has(box, landed, tip)
    assert _must(box, "ls-remote", "origin", f"refs/heads/{SIDE}") == "", "the branch itself was pushed"


def test_a_local_only_branch_that_conflicts_with_main_is_reported_not_skipped(box):
    """The shape one machine sat in: the first run that gets past the missing ref meets the conflict,
    and a conflict has a way out (the streak alarm, then worker-own-merge.sh)."""
    _commit(box, "core/code.txt", "theirs\n", "somebody's branch")
    _advance_main(box, "core/code.txt", "ours\n")
    out = _run(box, "--no-push")
    assert "MERGE CONFLICT with origin/main" in out
    assert (box / ".git/iteration-push-defer-streak").exists(), "the conflict was not counted"


@pytest.mark.parametrize("flags,worker", [(("--ff-only",), True), (("--ff-only",), False),
                                          (("--no-push",), False), ((), True)])
def test_every_other_caller_still_ends_at_a_branch_origin_does_not_have(box, flags, worker):
    _advance_main(box)
    before = _tip(box)
    out = _run(box, *flags, worker=worker)
    assert _branch(box) == SIDE and _tip(box) == before
    assert f"no origin/{SIDE} ref" in out and "skip" in out


def test_without_origin_main_the_run_says_so_and_ends(box):
    _must(box, "remote", "set-url", "origin", str(box.parent / "gone.git"))
    _must(box, "update-ref", "-d", "refs/remotes/origin/main")
    before = _tip(box)
    out = _run(box, "--no-push")
    assert _branch(box) == SIDE and _tip(box) == before
    assert f"neither origin/{SIDE} nor origin/main is known here" in out
