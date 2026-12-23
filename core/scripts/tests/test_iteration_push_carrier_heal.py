""" -- a carrier refused by this clone's own side branch is merged back once and published.

Measured 2026-12-16 on one fleet Body: it pushed a second worktree's branch to its own carrier
(refs/workers/<agent>/<sid>), its main checkout never merged that branch, and from then on every
publish from the main checkout was refused as not a fast-forward until the Body was unstuck by hand.
iteration-push.sh --push-worker-ref now merges such a tip into HEAD once and pushes again. The tip
is already on the carrier, so the merge publishes nothing new.

What these tests pin, each on real throwaway repos (a bare origin and clones in tmp_path):
  - the heal: one merge commit, parents (old HEAD, the carrier tip), and the carrier ends on it;
  - the runs that never move HEAD do not merge: the close-time worker publish, the assistant seat
    publish, and the publish-only degrade under a tree lock held by a co-resident Body or by this
    session's own suite. Each is followed by a --push-worker-ref run on the SAME fixture that does
    heal, so none of them can pass on a fixture that could never heal (guard-4166);
  - every refusal leaves HEAD, the index and the carrier as they were and logs its reason: another
    writer's tip, a tip no local branch holds, a git operation in progress, a conflicting merge, a
    merge that changes a store path, and a merge git itself refuses (a staged change, a commit-msg
    hook), whose open merge is aborted;
  - a failure that is not a rejection (origin unreachable) never reaches the heal at all.

g-378-19060 -- the carrier tip can also be this clone's own earlier HEAD, left behind when the session
rewrote what it had published (measured 2026-12-17 on another fleet Body: a pull --rebase, its rebased
commits already on main, its stale tip one older store row away from HEAD). These tests pin:
  - the fold: one merge -s ours commit, parents (old HEAD, the pre-rewrite tip), HEAD's tree unchanged,
    the carrier ends on it, both when a real merge would bring back a store row HEAD has since dropped
    and when the store rows conflict;
  - a rewritten tip that still differs outside the store paths (a reset that dropped a code commit,
    a code file both sides changed) is refused with the path named, nothing moved;
  - the close-time worker publish never folds, and the unit-end push on the same fixture does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402
from test_iteration_push_tick_age_floor import (  # noqa: E402,F401  dead_daemon_hop is an autouse fixture
    PUSH_SH, _commit_file, _env, _git, _merges, _must, _out, _pair, _probe, _tip, dead_daemon_hop,
)

TREE_LOCK_SH = CORE_SCRIPTS / "tree-lock.sh"
AGENT = "fixtureagent"
HEAL = "--push-worker-ref: heal"   # the prefix of every line the heal logs
SID = "5e1f0c2a-7b3d-4e8f-9a6b-c0d1e2f3a4b5"
REF = f"refs/workers/{AGENT}/{SID}"
NOLOOP = "noloop - no loop runs here: 1 agent(s) configured, none RUNNING"


def _carrier(origin):
    r = _git(origin, "rev-parse", "--verify", "-q", REF)
    return r.stdout.strip() if r.returncode == 0 else ""


def _run(repo, mode, *extra, env_extra=None):
    # No MIND_AGENT: the agent rides --worker-ref-agent, and a fixture agent name sends _paths.sh
    # looking for its local-paths.conf in the live repo. MIND_SID stays: tree-lock held-by-me reads it.
    env = _env({"MIND_SID": SID, **(env_extra or {})})
    env.pop("ITERATION_PUSH_LOG_FILE", None)   # the persisted copy must land in the clone's own .git
    return subprocess.run(
        [BASH, str(PUSH_SH), "--repo", str(repo), mode, "--strict",
         "--worker-ref-agent", AGENT, "--worker-ref-sid", SID, "--fetch-interval-min", "0", *extra],
        capture_output=True, text=True, timeout=120, env=env)


def _push_ref(repo, env_extra=None):
    """worker-loop Phase 3.8, the unit-end call shape: the one run that may heal."""
    return _run(repo, "--push-worker-ref", env_extra=env_extra)


def _persisted_log(repo):
    p = repo / ".git" / "iteration-push.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _side_on_carrier(tmp_path, side_rel="core/side.txt", side_text="side unit\n",
                     main_rel="core/main.txt", main_text="main unit\n"):
    """The measured shape: a second worktree's branch pushed BY HAND to this session's own carrier,
    then a commit on the main checkout, which never merged that branch."""
    origin, a, _b = _pair(tmp_path)
    wt = tmp_path / "fx" / "side-worktree"
    _must(a, "worktree", "add", "-q", "-b", "side", str(wt), "HEAD")
    _commit_file(wt, side_rel, side_text, "side unit, made in a second worktree")
    side = _tip(wt)
    _must(wt, "push", "-q", "origin", f"side:{REF}")
    _commit_file(a, main_rel, main_text, "main unit, made in the main checkout")
    main_tip = _tip(a)
    assert _carrier(origin) == side
    return origin, a, wt, side, main_tip


def _assert_healed(origin, a, wt, side, main_tip, r):
    assert r.returncode == 0, _out(r)
    head = _tip(a)
    assert _carrier(origin) == head, "the carrier does not hold the healed HEAD\n" + _out(r)
    parents = _must(a, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    assert parents == [main_tip, side], f"the heal is not one merge of (old HEAD, carrier tip): {parents}"
    assert _tip(a, "refs/heads/side") == side and _tip(wt) == side, "the side branch or its worktree moved"
    line = f"heal: merged origin's {REF} tip {side[:12]} (local branch side) into main"
    assert r.stderr.count(line) == 1, "the heal line is missing or the heal ran twice\n" + r.stderr
    assert line in _persisted_log(a), "the heal line never reached the persisted log"


def _assert_untouched(origin, a, carrier, head, r):
    assert _tip(a) == head, "HEAD moved\n" + _out(r)
    assert _carrier(origin) == carrier, "origin's carrier moved\n" + _out(r)
    assert "heal: merged" not in r.stderr, _out(r)
    assert not (a / ".git" / "MERGE_HEAD").exists(), "a merge was left open"


def _tree_lock(repo, verb, sid):
    env = _env({"MIND_SID": sid})
    argv = [BASH, str(TREE_LOCK_SH), verb, "--project-root", str(repo)]
    if verb == "acquire":
        argv += ["--holder-pid", str(os.getpid()), "--reason", "test: a suite holds the tree"]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, f"tree-lock {verb} failed: {_out(r)}"
    # The lock file is untracked state, never something the integrate step should defer on.
    with open(repo / ".git" / "info" / "exclude", "a", encoding="utf-8") as fh:
        fh.write("mind_api/state/\n")


# --------------------------------------------------------------------------------------------------
# the heal
# --------------------------------------------------------------------------------------------------


def test_own_side_branch_on_the_carrier_is_merged_once_and_published(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    merges_before = int(_merges(a))

    r = _push_ref(a)

    _assert_healed(origin, a, wt, side, main_tip, r)
    assert int(_merges(a)) == merges_before + 1
    assert (a / "core" / "side.txt").read_text(encoding="utf-8") == "side unit\n"
    # The next unit's push is an ordinary fast-forward again.
    _commit_file(a, "core/next.txt", "next unit\n", "next unit")
    r2 = _push_ref(a)
    assert r2.returncode == 0 and _carrier(origin) == _tip(a), _out(r2)
    assert HEAL not in r2.stderr, _out(r2)


# --------------------------------------------------------------------------------------------------
# runs that never move HEAD: no merge, then the unit-end push on the same fixture heals
# --------------------------------------------------------------------------------------------------


def test_a_close_time_worker_publish_never_merges(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)

    r = _run(a, "--publish-worker")

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal not attempted" in r.stderr, _out(r)
    assert f"origin's tip {side[:12]} is local branch side, which main never merged" in r.stderr, _out(r)
    assert "WORKER-PUBLISH-FAILED" in r.stdout, _out(r)
    _assert_healed(origin, a, wt, side, main_tip, _push_ref(a))


def test_an_assistant_seat_publish_never_merges(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    probe_env, _calls = _probe(tmp_path, NOLOOP)

    r = _run(a, "--publish-assistant", env_extra=probe_env)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal not attempted" in r.stderr, _out(r)
    assert f"origin's tip {side[:12]} is local branch side, which main never merged" in r.stderr, _out(r)
    _assert_healed(origin, a, wt, side, main_tip, _push_ref(a))


def test_a_tree_lock_held_by_a_co_resident_body_never_merges(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    _tree_lock(a, "acquire", "peer-body-sid")

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "DEGRADING --push-worker-ref to PUBLISH-ONLY" in r.stderr and "heal not attempted" in r.stderr, _out(r)
    assert f"origin's tip {side[:12]} is local branch side, which main never merged" in r.stderr, _out(r)
    _tree_lock(a, "release", "peer-body-sid")
    _assert_healed(origin, a, wt, side, main_tip, _push_ref(a))


def test_this_sessions_own_suite_holding_the_tree_lock_never_merges(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    _tree_lock(a, "acquire", SID)

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "held by THIS session" in r.stderr and "heal not attempted" in r.stderr, _out(r)
    assert f"origin's tip {side[:12]} is local branch side, which main never merged" in r.stderr, _out(r)
    _tree_lock(a, "release", SID)
    _assert_healed(origin, a, wt, side, main_tip, _push_ref(a))


# --------------------------------------------------------------------------------------------------
# refusals: nothing moves, the reason is logged
# --------------------------------------------------------------------------------------------------


def test_another_writers_tip_is_not_merged(tmp_path):
    origin, a, b = _pair(tmp_path)
    _commit_file(b, "core/other.txt", "another writer\n", "another writer's unit")
    foreign = _tip(b)
    _must(b, "push", "-q", "origin", f"HEAD:{REF}")
    _commit_file(a, "core/main.txt", "main unit\n", "main unit")
    head = _tip(a)

    r = _push_ref(a)

    _assert_untouched(origin, a, foreign, head, r)
    assert f"heal skipped: origin's tip ({foreign[:12]}) is not a commit of this clone" in r.stderr, _out(r)


def test_a_tip_no_local_branch_holds_is_not_merged(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    _must(a, "worktree", "remove", "--force", str(wt))
    _must(a, "branch", "-q", "-D", "side")
    assert _git(a, "cat-file", "-e", f"{side}^{{commit}}").returncode == 0, "setup: the tip must stay local"

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert f"heal skipped: no local branch holds {side[:12]} and HEAD was never there" in r.stderr, _out(r)


def test_a_git_operation_in_progress_is_never_merged_over(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    merge_head = a / ".git" / "MERGE_HEAD"
    merge_head.write_text(main_tip + "\n", encoding="utf-8")   # an open merge some other hand started

    r = _push_ref(a)

    assert _tip(a) == main_tip and _carrier(origin) == side, _out(r)
    assert "heal: merged" not in r.stderr, _out(r)
    assert "heal skipped: a git operation is in progress (MERGE_HEAD)" in r.stderr, _out(r)
    assert merge_head.read_text(encoding="utf-8") == main_tip + "\n", "someone else's open merge was touched"


def test_a_conflicting_merge_is_not_attempted(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(
        tmp_path, side_rel="base.txt", side_text="side's base\n", main_rel="base.txt", main_text="main's base\n")

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert f"heal skipped: merging {side[:12]} (local branch side) into main conflicts" in r.stderr, _out(r)
    assert (a / "base.txt").read_text(encoding="utf-8") == "main's base\n"


def test_a_merge_that_changes_a_store_path_is_not_attempted(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(
        tmp_path, side_rel=f"agents/{AGENT}/notes.jsonl", side_text='{"row": 1}\n')

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal skipped: the merge would change a store path" in r.stderr, _out(r)


def test_a_store_file_renamed_out_of_agents_is_not_merged(tmp_path):
    """A rename reads as a store change: git diff's rename detection would list only the new name."""
    origin, a, _b = _pair(tmp_path)
    store = f"agents/{AGENT}/ledger.jsonl"
    _commit_file(a, store, '{"row": 1}\n', "a store file on main")
    wt = tmp_path / "fx" / "side-worktree"
    _must(a, "worktree", "add", "-q", "-b", "side", str(wt), "HEAD")
    (wt / "core").mkdir()   # git mv creates no leading directory
    _must(wt, "mv", store, "core/ledger.jsonl")
    _must(wt, "commit", "-q", "-m", "side unit moves a store file out of agents/")
    side = _tip(wt)
    _must(wt, "push", "-q", "origin", f"side:{REF}")
    _commit_file(a, "core/main.txt", "main unit\n", "main unit")
    main_tip = _tip(a)

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal skipped: the merge would change a store path" in r.stderr, _out(r)
    assert (a / store).exists(), "the store file left agents/"


def test_a_staged_change_makes_git_refuse_and_stays_staged(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    (a / "core" / "staged.txt").write_text("staged, not committed\n", encoding="utf-8")
    _must(a, "add", "core/staged.txt")

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal failed: git merge said:" in r.stderr, _out(r)
    assert _must(a, "diff", "--cached", "--name-only") == "core/staged.txt", "the staged change was lost"


def test_a_merge_a_commit_msg_hook_refuses_is_aborted(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    hooks = tmp_path / "refusing-hooks"
    hooks.mkdir()
    hook = hooks / "commit-msg"
    hook.write_text("#!/bin/sh\necho 'commit-msg: refused by test' >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    _must(a, "config", "core.hooksPath", str(hooks))

    r = _push_ref(a)

    _assert_untouched(origin, a, side, main_tip, r)
    assert "heal failed: git merge said:" in r.stderr, _out(r)
    assert not (a / "core" / "side.txt").exists(), "the aborted merge left the side branch's file behind"
    assert _must(a, "status", "--porcelain", "--untracked-files=no") == "", "the abort left the tree dirty"


def test_a_failure_that_is_not_a_rejection_never_reaches_the_heal(tmp_path):
    origin, a, wt, side, main_tip = _side_on_carrier(tmp_path)
    _must(a, "remote", "set-url", "origin", str(tmp_path / "no-such-origin.git"))

    r = _push_ref(a)

    assert _tip(a) == main_tip, _out(r)
    assert "push FAILED for " + REF in r.stderr, _out(r)
    assert HEAL not in r.stderr, _out(r)


# --------------------------------------------------------------------------------------------------
# : the carrier holds this clone's own earlier HEAD, rewritten since (rebase or reset)
# --------------------------------------------------------------------------------------------------

STORE = f"agents/{AGENT}/notes.jsonl"   # a neutral store file: experience.jsonl has a reconcile of its own
ROWS = '{"id": "r1"}\n{"id": "r2"}\n'


def _rewritten_carrier(tmp_path, rewrite):
    """This session publishes a unit and a store churn commit to its own carrier, then rewrites them.
    rewrite="rebase": another writer lands on main and the session runs git pull --rebase (the
    measured shape). rewrite="reset": the session drops both commits with git reset --hard.
    Returns (origin, a, old): old is the carrier's tip, an earlier HEAD of a that no branch holds."""
    origin, a, b = _pair(tmp_path)
    _commit_file(a, STORE, ROWS, "a store file on main")
    _must(a, "push", "-q", "origin", "main")
    _commit_file(a, "core/unit.txt", "the unit\n", "this session's unit")
    _commit_file(a, STORE, ROWS + '{"id": "r3", "v": "old"}\n', "store churn")
    old = _tip(a)
    _must(a, "push", "-q", "origin", f"HEAD:{REF}")
    if rewrite == "rebase":
        _must(b, "pull", "-q", "origin", "main")
        _commit_file(b, "core/other.txt", "another writer\n", "another writer lands on main")
        _must(b, "push", "-q", "origin", "main")
        _must(a, "pull", "-q", "--rebase", "origin", "main")
    else:
        _must(a, "reset", "-q", "--hard", "HEAD~2")
    assert _git(a, "merge-base", "--is-ancestor", old, "HEAD").returncode == 1, "setup: the rewrite kept the old tip"
    assert not _must(a, "for-each-ref", "--contains", old, "refs/heads/"), "setup: a branch still holds the old tip"
    assert old in _must(a, "reflog", "show", "--format=%H", "HEAD").split(), "setup: HEAD was never at the old tip"
    assert _carrier(origin) == old
    return origin, a, old


def _fold_line(old):
    return (f"heal: folded origin's {REF} tip {old[:12]} (this clone's own earlier HEAD, rewritten since)"
            " into main with merge -s ours")


def _assert_folded(origin, a, old, head, r):
    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == _tip(a), "the carrier does not hold the folded HEAD\n" + _out(r)
    parents = _must(a, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    assert parents == [head, old], f"the fold is not one merge of (old HEAD, the pre-rewrite tip): {parents}"
    assert _tip(a, "HEAD^{tree}") == _tip(a, f"{head}^{{tree}}"), "the fold changed HEAD's tree\n" + _out(r)
    assert r.stderr.count(_fold_line(old)) == 1, "the fold line is missing or the fold ran twice\n" + r.stderr
    assert _fold_line(old) in _persisted_log(a), "the fold line never reached the persisted log"
    # The next unit's push is an ordinary fast-forward again.
    _commit_file(a, "core/next.txt", "next unit\n", "next unit")
    r2 = _push_ref(a)
    assert r2.returncode == 0 and _carrier(origin) == _tip(a), _out(r2)
    assert HEAL not in r2.stderr, _out(r2)


def test_own_pre_rebase_tip_is_folded_without_bringing_back_a_dropped_store_row(tmp_path):
    origin, a, old = _rewritten_carrier(tmp_path, "rebase")
    _commit_file(a, STORE, ROWS, "store churn: r3 has left this store")   # a real merge would put r3 back
    head = _tip(a)
    assert _git(a, "merge-tree", "--write-tree", "HEAD", old).returncode == 0, "setup: this case merges clean"

    r = _push_ref(a)

    _assert_folded(origin, a, old, head, r)
    assert (a / STORE).read_text(encoding="utf-8") == ROWS, "the fold put an older store row back"
    assert (a / "core" / "other.txt").exists() and (a / "core" / "unit.txt").exists()


def test_own_pre_rebase_tip_whose_store_rows_conflict_is_folded(tmp_path):
    origin, a, old = _rewritten_carrier(tmp_path, "rebase")
    newer = ROWS + '{"id": "r3", "v": "new"}\n'
    _commit_file(a, STORE, newer, "store churn: r3 rewritten")
    head = _tip(a)
    assert _git(a, "merge-tree", "--write-tree", "HEAD", old).returncode == 1, "setup: this case conflicts"

    r = _push_ref(a)

    _assert_folded(origin, a, old, head, r)
    assert (a / STORE).read_text(encoding="utf-8") == newer, "the fold did not keep HEAD's store rows"


def test_a_reset_that_dropped_a_code_commit_is_not_folded(tmp_path):
    origin, a, old = _rewritten_carrier(tmp_path, "reset")
    _commit_file(a, "core/next.txt", "a different unit\n", "a different unit after the reset")
    head = _tip(a)

    r = _push_ref(a)

    _assert_untouched(origin, a, old, head, r)
    assert "heal: folded" not in r.stderr, _out(r)
    assert (f"heal skipped: origin's tip {old[:12]} is this clone's own earlier HEAD, rewritten since, and merging"
            " it would still change 1 path(s), such as core/unit.txt, outside the store paths") in r.stderr, _out(r)
    assert "worker-own-merge.sh start merges it for real" in r.stderr, _out(r)
    assert not (a / "core" / "unit.txt").exists(), "the dropped unit came back"


def test_a_rewritten_tip_whose_code_conflicts_is_not_folded(tmp_path):
    origin, a, old = _rewritten_carrier(tmp_path, "reset")
    _commit_file(a, "core/unit.txt", "the unit, written again\n", "the unit written again after the reset")
    head = _tip(a)
    assert _git(a, "merge-tree", "--write-tree", "HEAD", old).returncode == 1, "setup: this case conflicts"

    r = _push_ref(a)

    _assert_untouched(origin, a, old, head, r)
    assert "heal: folded" not in r.stderr, _out(r)
    assert "such as core/unit.txt, outside the store paths" in r.stderr, _out(r)
    assert (a / "core" / "unit.txt").read_text(encoding="utf-8") == "the unit, written again\n"


def test_a_close_time_worker_publish_never_folds(tmp_path):
    origin, a, old = _rewritten_carrier(tmp_path, "rebase")
    _commit_file(a, STORE, ROWS, "store churn: r3 has left this store")
    head = _tip(a)

    r = _run(a, "--publish-worker")

    _assert_untouched(origin, a, old, head, r)
    assert "heal: folded" not in r.stderr, _out(r)
    assert (f"heal not attempted: origin's tip {old[:12]} is this clone's own earlier HEAD, which main has"
            " rewritten since (a rebase or a reset)") in r.stderr, _out(r)
    assert "WORKER-PUBLISH-FAILED" in r.stdout, _out(r)
    _assert_folded(origin, a, old, head, _push_ref(a))


# --------------------------------------------------------------------------------------------------
# a fold must not drop a store row that only the rewritten tip carried (research finding 2026-12-17)
# --------------------------------------------------------------------------------------------------

LOST = '{"id": "r3", "v": "only on the old tip"}\n'
NOTES = f"agents/{AGENT}/notes.md"   # a store file that is not a row store: lines cannot be unioned


def _reset_dropped_store_row(tmp_path, rel=STORE, before=ROWS, added=LOST):
    """This session publishes a store-only commit that adds a row, drops it with git reset --hard,
    and commits another store row. No version of rel on HEAD's side ever held the added row, so a
    fold that keeps HEAD's tree records it as merged and loses it. Returns (origin, a, old, head)."""
    origin, a, _b = _pair(tmp_path)
    _commit_file(a, rel, before, "a store file on main")
    _must(a, "push", "-q", "origin", "main")
    _commit_file(a, rel, before + added, "a store row this session published")
    old = _tip(a)
    _must(a, "push", "-q", "origin", f"HEAD:{REF}")
    _must(a, "reset", "-q", "--hard", "HEAD~1")
    _commit_file(a, f"agents/{AGENT}/other.jsonl", '{"id": "o1"}\n', "another store row after the reset")
    head = _tip(a)
    assert _git(a, "merge-base", "--is-ancestor", old, "HEAD").returncode == 1, "setup: the reset kept the old tip"
    assert not _must(a, "for-each-ref", "--contains", old, "refs/heads/"), "setup: a branch still holds the old tip"
    assert old in _must(a, "reflog", "show", "--format=%H", "HEAD").split(), "setup: HEAD was never at the old tip"
    assert _carrier(origin) == old
    return origin, a, old, head


def test_a_fold_keeps_a_store_row_only_the_rewritten_tip_carried(tmp_path):
    origin, a, old, head = _reset_dropped_store_row(tmp_path)

    r = _push_ref(a)

    assert r.returncode == 0, _out(r)
    assert _carrier(origin) == _tip(a), "the carrier does not hold the healed HEAD\n" + _out(r)
    parents = _must(a, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
    assert parents == [head, old], f"the heal is not one merge of (old HEAD, the pre-rewrite tip): {parents}"
    assert (a / STORE).read_text(encoding="utf-8") == ROWS + LOST, "the row only the old tip carried was lost"
    assert _must(a, "show", f"HEAD:{STORE}") + "\n" == ROWS + LOST, "the kept row is not in the merge commit"
    assert (a / "agents" / AGENT / "other.jsonl").exists(), "HEAD's own store row was lost"
    line = (f"heal: folded origin's {REF} tip {old[:12]} (this clone's own earlier HEAD, rewritten since)"
            f" into main, keeping its tree and adding back 1 store row(s) only that tip carried: {STORE}")
    assert r.stderr.count(line) == 1, "the fold line is missing or the fold ran twice\n" + r.stderr
    assert _must(a, "status", "--porcelain", "--untracked-files=no") == "", "the heal left the tree dirty"
    # The next unit's push is an ordinary fast-forward again.
    _commit_file(a, "core/next.txt", "next unit\n", "next unit")
    r2 = _push_ref(a)
    assert r2.returncode == 0 and _carrier(origin) == _tip(a), _out(r2)
    assert HEAL not in r2.stderr, _out(r2)


def test_a_rewritten_tip_with_lines_lost_from_a_non_row_store_file_is_not_folded(tmp_path):
    origin, a, old, head = _reset_dropped_store_row(tmp_path, rel=NOTES, before="# notes\n",
                                                    added="a line only the old tip carried\n")

    r = _push_ref(a)

    _assert_untouched(origin, a, old, head, r)
    assert "heal: folded" not in r.stderr, _out(r)
    assert (f"heal skipped: origin's tip {old[:12]} is this clone's own earlier HEAD, rewritten since, and it"
            f" carries lines no version of {NOTES} on {'main'}'s side ever held") in r.stderr, _out(r)
    assert "worker-own-merge.sh start merges it for real" in r.stderr, _out(r)


def test_a_fold_that_adds_rows_back_and_a_commit_msg_hook_refuses_is_aborted(tmp_path):
    origin, a, old, head = _reset_dropped_store_row(tmp_path)
    hooks = tmp_path / "refusing-hooks"
    hooks.mkdir()
    hook = hooks / "commit-msg"
    hook.write_text("#!/bin/sh\necho 'commit-msg: refused by test' >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    _must(a, "config", "core.hooksPath", str(hooks))

    r = _push_ref(a)

    _assert_untouched(origin, a, old, head, r)
    assert "heal failed: git commit said:" in r.stderr and "refused by test" in r.stderr, _out(r)
    assert (a / STORE).read_text(encoding="utf-8") == ROWS, "the aborted fold left the added row behind"
    assert _must(a, "status", "--porcelain", "--untracked-files=no") == "", "the abort left the tree dirty"
