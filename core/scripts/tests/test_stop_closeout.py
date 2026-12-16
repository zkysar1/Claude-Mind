"""Pins for stop-closeout.py (): the tidy-up a stop does by itself.

The script deletes without asking, so every test here is about what it must NOT
delete as much as what it does. Each deleting lane is run against a real git
repository in tmp_path (a bare origin plus a clone), never a mock of git: the
proofs the script relies on (ancestry, reflog age, worktree state, compare-and-
swap on a ref) are git's own answers, and a mocked git answers whatever the test
author believed.

"Idle" is driven through the lanes' now= parameter rather than by ageing files,
so a test that says a fresh branch is kept and one that says an idle branch is
deleted differ in exactly one input.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
MODULE_PATH = SCRIPTS_DIR / "stop-closeout.py"
GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(GIT is None, reason="git not on PATH")

HOURS = 3600
DAYS = 86400


def _load():
    spec = importlib.util.spec_from_file_location("stop_closeout", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def sc():
    return _load()


def g(repo, *args, ok=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    p = subprocess.run([GIT, "-C", str(repo), *args], capture_output=True, text=True, env=env)
    if ok:
        assert p.returncode == 0, "git %s failed: %s" % (" ".join(args), p.stderr)
    return p.stdout.strip()


def commit(repo, name, text="x\n", msg=None):
    (Path(repo) / name).write_text(text, encoding="utf-8")
    g(repo, "add", name)
    g(repo, "commit", "-q", "-m", msg or "add %s" % name)
    return g(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    subprocess.run([GIT, "init", "-q", "--bare", "-b", "main", str(origin)], check=True,
                   capture_output=True)
    subprocess.run([GIT, "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)
    g(work, "symbolic-ref", "HEAD", "refs/heads/main")
    g(work, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (work / ".gitignore").write_text("__pycache__/\n.env\n", encoding="utf-8")
    g(work, "add", ".gitignore")
    g(work, "commit", "-q", "-m", "one")
    g(work, "push", "-q", "-u", "origin", "main")
    g(work, "remote", "set-head", "origin", "main")
    return origin, work


def heads(repo):
    return set(g(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


def run_branches(sc, work, rows, **kw):
    cfg = dict(sc.DEFAULTS)
    cfg.update(kw.pop("cfg", {}))
    return sc.lane_branches(
        work, cfg, kw.pop("dry", False), sc.Budget(120),
        kw.pop("log", lambda e: rows.append(e) or True),
        open_goals=kw.pop("open_goals", (set(), "")),
        pr_refs=kw.pop("pr_refs", lambda: set()),
        now=kw.pop("now", time.time() + 48 * HOURS))


def run_worktrees(sc, work, rows, **kw):
    cfg = dict(sc.DEFAULTS)
    cfg.update(kw.pop("cfg", {}))

    def remove(path):
        return subprocess.run([GIT, "-C", str(work), "worktree", "remove", "--force", path],
                              capture_output=True).returncode == 0
    return sc.lane_worktrees(
        work, cfg, kw.pop("dry", False), kw.pop("budget", None) or sc.Budget(300),
        kw.pop("log", lambda e: rows.append(e) or True),
        remover=kw.pop("remover", remove), now=kw.pop("now", time.time() + 100 * HOURS))


# ── local branches ───────────────────────────────────────────────────────────

def test_merged_idle_local_branch_is_deleted_and_logged_with_its_restore_line(sc, repos):
    _, work = repos
    g(work, "branch", "feat/done")
    sha = g(work, "rev-parse", "feat/done")
    rows = []
    out = run_branches(sc, work, rows)
    assert out["local_deleted"] == ["feat/done"]
    assert "feat/done" not in heads(work)
    assert rows[0]["lane"] == "local-branch" and rows[0]["sha"] == sha
    assert rows[0]["restore"] == "git branch feat/done %s" % sha


def test_unmerged_local_branch_is_kept_however_old(sc, repos):
    _, work = repos
    g(work, "checkout", "-q", "-b", "feat/wip")
    commit(work, "wip.txt")
    g(work, "checkout", "-q", "main")
    rows = []
    out = run_branches(sc, work, rows, now=time.time() + 400 * DAYS)
    assert out["local_deleted"] == [] and rows == []
    assert "feat/wip" in heads(work) and out["left"] >= 1


def test_merged_branch_touched_inside_the_idle_window_is_kept(sc, repos):
    _, work = repos
    g(work, "branch", "feat/just-made")
    out = run_branches(sc, work, [], now=time.time())
    assert out["local_deleted"] == [] and "feat/just-made" in heads(work)


def test_branch_checked_out_in_a_worktree_is_kept(sc, repos, tmp_path):
    _, work = repos
    g(work, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "feat/in-use")
    out = run_branches(sc, work, [])
    assert out["local_deleted"] == [] and "feat/in-use" in heads(work)


def test_a_namespace_with_a_branch_checked_out_somewhere_is_left_whole(sc, repos, tmp_path):
    _, work = repos
    g(work, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "team/active")
    g(work, "branch", "team/landed")
    g(work, "branch", "other/landed")
    out = run_branches(sc, work, [])
    assert out["local_deleted"] == ["other/landed"]
    assert {"team/active", "team/landed"} <= heads(work)


def test_protected_prefix_and_default_branch_are_kept(sc, repos):
    _, work = repos
    for name in ("release/1.2", "recover/chain", "promote/v9", "backup/old"):
        g(work, "branch", name)
    out = run_branches(sc, work, [])
    assert out["local_deleted"] == []
    assert {"main", "release/1.2", "recover/chain", "promote/v9", "backup/old"} <= heads(work)


def test_branch_an_open_goal_names_is_kept_in_both_join_directions(sc, repos):
    _, work = repos
    g(work, "branch", "fix/g-115-9999-thing")
    g(work, "branch", "salvage/orphan-chain")
    out = run_branches(sc, work, [],
                       open_goals=({"g-115-9999"}, "keep salvage/orphan-chain until landed"))
    assert out["local_deleted"] == []
    assert {"fix/g-115-9999-thing", "salvage/orphan-chain"} <= heads(work)


def test_delete_is_compare_and_swap_a_branch_that_moved_is_left(sc, repos):
    _, work = repos
    g(work, "branch", "feat/moved")
    judged = g(work, "rev-parse", "feat/moved")
    g(work, "checkout", "-q", "feat/moved")
    commit(work, "new.txt")                      # the tip moves after it was judged
    g(work, "checkout", "-q", "main")
    assert sc.delete_local_branch(work, "feat/moved", judged, lambda e: True) is False
    assert "feat/moved" in heads(work)


def test_nothing_is_deleted_when_the_ledger_line_cannot_be_written(sc, repos):
    _, work = repos
    g(work, "branch", "feat/done")
    out = run_branches(sc, work, [], log=lambda e: False)
    assert out["local_deleted"] == [] and "feat/done" in heads(work)


def test_dry_run_names_the_branch_and_changes_nothing(sc, repos):
    _, work = repos
    g(work, "branch", "feat/done")
    rows = []
    out = run_branches(sc, work, rows, dry=True)
    assert out["local_deleted"] == ["feat/done"]
    assert "feat/done" in heads(work) and rows == []


def test_the_switch_and_the_cap_are_honoured(sc, repos):
    _, work = repos
    for n in range(3):
        g(work, "branch", "feat/done-%d" % n)
    assert run_branches(sc, work, [], cfg={"delete_local_merged": False})["local_deleted"] == []
    assert len(run_branches(sc, work, [], cfg={"max_local_branches": 2})["local_deleted"]) == 2
    assert len(heads(work) - {"main"}) == 1


def test_branch_a_detached_worktree_is_rebasing_is_kept(sc, repos, tmp_path):
    _, work = repos
    g(work, "branch", "rebasing-topic")
    g(work, "branch", "landed-topic")
    wt = add_wt(work, tmp_path)                  # git lists a worktree mid-rebase as detached
    state = Path(g(wt, "rev-parse", "--absolute-git-dir")) / "rebase-merge"
    state.mkdir()
    (state / "head-name").write_text("refs/heads/rebasing-topic\n", encoding="utf-8")
    out = run_branches(sc, work, [])
    assert out["local_deleted"] == ["landed-topic"] and "rebasing-topic" in heads(work)


def test_branch_checked_out_after_it_was_judged_is_kept(sc, repos, monkeypatch):
    _, work = repos
    g(work, "branch", "late")
    looks = []
    monkeypatch.setattr(sc, "_branches_in_use",
                        lambda repo, gitdirs: (looks.append(1), {"late"} if len(looks) > 1
                                               else set())[1])
    rows = []
    out = run_branches(sc, work, rows)
    assert len(looks) == 2 and out["local_deleted"] == [] and rows == []
    assert "late" in heads(work)
    monkeypatch.setattr(sc, "_branches_in_use", lambda repo, gitdirs: None)
    out = run_branches(sc, work, rows)
    assert out["local_deleted"] == [] and out["note"] == "worktrees unreadable, branches left"


# ── remote branches ──────────────────────────────────────────────────────────

def push_branch(work, name):
    g(work, "push", "-q", "origin", "main:refs/heads/%s" % name)
    g(work, "fetch", "-q", "origin")


def test_merged_idle_remote_branch_is_deleted_on_the_remote(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    sha = g(work, "rev-parse", "origin/old-feature")
    rows = []
    out = run_branches(sc, work, rows, now=time.time() + 30 * DAYS)
    assert out["remote_deleted"] == ["old-feature"]
    assert "old-feature" not in heads(origin)
    asked, told = rows[-2], rows[-1]             # the receipt first, then what happened
    assert asked["lane"] == "remote-branch" and asked["action"] == "delete"
    assert asked["restore"] == "git push origin %s:refs/heads/old-feature" % sha
    assert told["action"] == "result" and told["ok"] is True


def test_remote_branch_inside_the_idle_window_is_kept(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    out = run_branches(sc, work, [], now=time.time() + 2 * DAYS)
    assert out["remote_deleted"] == [] and "old-feature" in heads(origin)


def test_remote_branch_pushed_today_at_an_old_commit_is_kept(sc, repos):
    origin, work = repos
    old = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 40 * DAYS))
    (work / "old.txt").write_text("x", encoding="utf-8")
    g(work, "add", "old.txt")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_AUTHOR_DATE=old, GIT_COMMITTER_DATE=old)
    subprocess.run([GIT, "-C", str(work), "commit", "-q", "-m", "old"], check=True, env=env,
                   capture_output=True)
    g(work, "push", "-q", "origin", "main")
    push_branch(work, "pushed-today")            # the tip is 40 days old, the ref is new here
    out = run_branches(sc, work, [], now=time.time())
    assert out["remote_deleted"] == [] and "pushed-today" in heads(origin)


def test_remote_branch_used_by_an_open_pull_request_is_kept(sc, repos):
    origin, work = repos
    push_branch(work, "pr-base")
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS, pr_refs=lambda: {"pr-base"})
    assert out["remote_deleted"] == [] and "pr-base" in heads(origin)


def test_unreadable_pull_request_list_keeps_every_remote_branch(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS, pr_refs=lambda: None)
    assert out["remote_deleted"] == [] and "old-feature" in heads(origin)
    assert "pull requests unreadable" in out["note"]


def test_remote_branch_with_a_surviving_local_branch_is_kept(sc, repos):
    origin, work = repos
    push_branch(work, "shared")
    g(work, "branch", "shared")                  # not checked out anywhere, and kept locally
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS,
                       cfg={"delete_local_merged": False})
    assert out["local_deleted"] == [] and out["remote_deleted"] == []
    assert "shared" in heads(origin) and "shared" in heads(work)


def test_remote_delete_is_refused_by_the_remote_when_the_branch_moved(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    stale = g(work, "rev-parse", "origin/old-feature")
    commit(work, "more.txt")
    g(work, "push", "-q", "origin", "main:refs/heads/old-feature")   # moved on the remote
    rows = []
    assert sc.delete_remote_branch(work, "old-feature", stale,
                                   lambda e: rows.append(e) or True) is False
    assert "old-feature" in heads(origin)
    assert rows[-1]["action"] == "result" and rows[-1]["ok"] is False


def test_a_remote_branch_someone_else_moved_is_never_asked_for(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    stale = g(work, "rev-parse", "origin/old-feature")
    moved = commit(work, "more.txt")
    g(work, "push", "-q", "origin", "main")
    g(origin, "update-ref", "refs/heads/old-feature", moved)     # moved from another clone
    assert g(work, "rev-parse", "origin/old-feature") == stale   # this clone has not seen it
    rows = []
    out = run_branches(sc, work, rows, now=time.time() + 30 * DAYS)
    assert out["remote_deleted"] == [] and rows == [] and "old-feature" in heads(origin)


def test_remote_heads_matches_whole_names_and_tells_silence_from_empty(sc, repos, tmp_path):
    origin, work = repos
    push_branch(work, "x")
    push_branch(work, "deep/x")
    got = sc.remote_heads(work, "origin")
    assert set(got) == {"main", "x", "deep/x"} and got["x"] == g(work, "rev-parse", "main")
    g(work, "remote", "add", "dead", str(tmp_path / "nowhere.git"))
    assert sc.remote_heads(work, "dead") is None


# ── a mirror of origin ───────────────────────────────────────────────────────

def add_mirror(work, tmp_path, branch):
    mirror = tmp_path / "mirror.git"
    subprocess.run([GIT, "init", "-q", "--bare", "-b", "main", str(mirror)], check=True,
                   capture_output=True)
    g(work, "remote", "add", "github", str(mirror))
    g(work, "push", "-q", "github", "main", "main:refs/heads/%s" % branch)
    push_branch(work, branch)
    return mirror


MIRRORED = {"mirror_remotes": ["github"]}


def test_a_mirrored_branch_is_deleted_on_the_mirror_first_then_on_origin(sc, repos, tmp_path):
    origin, work = repos
    mirror = add_mirror(work, tmp_path, "old-feature")
    rows = []
    out = run_branches(sc, work, rows, now=time.time() + 30 * DAYS, cfg=MIRRORED)
    assert out["remote_deleted"] == ["old-feature"]
    assert "old-feature" not in heads(origin) and "old-feature" not in heads(mirror)
    assert [r["remote"] for r in rows if r["action"] == "delete"] == ["github", "origin"]


def test_a_mirror_holding_another_commit_keeps_the_branch_everywhere(sc, repos, tmp_path):
    origin, work = repos
    mirror = add_mirror(work, tmp_path, "old-feature")
    g(mirror, "update-ref", "refs/heads/old-feature", g(mirror, "rev-parse", "main~0"))
    commit(work, "later.txt")
    g(work, "push", "-q", "github", "main:refs/heads/old-feature")
    rows = []
    out = run_branches(sc, work, rows, now=time.time() + 30 * DAYS, cfg=MIRRORED)
    assert out["remote_deleted"] == [] and rows == []
    assert "old-feature" in heads(origin) and "old-feature" in heads(mirror)


def test_a_mirror_that_does_not_answer_keeps_every_remote_branch(sc, repos, tmp_path):
    origin, work = repos
    add_mirror(work, tmp_path, "old-feature")
    g(work, "remote", "set-url", "github", str(tmp_path / "nowhere.git"))
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS, cfg=MIRRORED)
    assert out["remote_deleted"] == [] and "old-feature" in heads(origin)
    assert out["note"] == "remote github did not answer, remote branches left"


def test_a_mirror_this_clone_does_not_have_is_skipped(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS, cfg=MIRRORED)
    assert out["remote_deleted"] == ["old-feature"] and "old-feature" not in heads(origin)


def test_a_mirror_that_refuses_leaves_origin_untouched(sc, repos, tmp_path):
    origin, work = repos
    mirror = add_mirror(work, tmp_path, "old-feature")
    judged = g(work, "rev-parse", "origin/old-feature")
    commit(work, "later.txt")
    g(work, "push", "-q", "github", "main:refs/heads/old-feature")   # the mirror moved
    rows = []
    assert sc.delete_remote_branch(work, "old-feature", judged,
                                   lambda e: rows.append(e) or True, ["github"]) is False
    assert "old-feature" in heads(origin) and "old-feature" in heads(mirror)
    assert [r["remote"] for r in rows] == ["github", "github"]      # origin was never asked


def test_remote_switch_off_keeps_remote_branches(sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")
    out = run_branches(sc, work, [], now=time.time() + 30 * DAYS,
                       cfg={"delete_remote_merged": False})
    assert out["remote_deleted"] == [] and "old-feature" in heads(origin)


# ── tracking refs ────────────────────────────────────────────────────────────

def test_refs_lane_prunes_refs_whose_branch_is_gone(sc, repos):
    origin, work = repos
    push_branch(work, "gone")
    g(origin, "branch", "-D", "gone")
    dry = sc.lane_refs(work, True, sc.Budget(60))
    assert dry["ok"] and dry["would_prune"] == 1
    assert "origin/gone" in g(work, "branch", "-r")
    out = sc.lane_refs(work, False, sc.Budget(60))
    assert out == {"ok": True, "pruned": 1}
    assert "origin/gone" not in g(work, "branch", "-r")


def test_refs_lane_says_not_ok_when_origin_cannot_be_read(sc, repos, tmp_path):
    _, work = repos
    g(work, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))
    assert sc.lane_refs(work, False, sc.Budget(60))["ok"] is False
    g(work, "remote", "remove", "origin")
    out = sc.lane_refs(work, False, sc.Budget(60))
    assert out["ok"] is False and out["note"] == "no origin remote"


# ── worktrees ────────────────────────────────────────────────────────────────

def add_wt(work, tmp_path, name="wt1"):
    path = tmp_path / name
    g(work, "worktree", "add", "-q", "--detach", str(path), "main")
    return path


def test_clean_merged_idle_worktree_is_removed_and_logged(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    rows = []
    out = run_worktrees(sc, work, rows)
    assert len(out["removed"]) == 1 and not wt.exists()
    assert rows[0]["lane"] == "worktree" and rows[0]["action"] == "remove"
    assert rows[0]["restore"].startswith("git worktree add ")


def test_worktree_with_an_uncommitted_file_is_kept(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    (wt / "notes.txt").write_text("mine\n", encoding="utf-8")
    out = run_worktrees(sc, work, [])
    assert out["removed"] == [] and wt.exists() and out["left"] == 1
    assert out["kept"][0]["why"] == "has uncommitted or ignored files"


def test_worktree_with_an_unmerged_commit_is_kept(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    commit(wt, "local-only.txt")
    out = run_worktrees(sc, work, [])
    assert out["removed"] == [] and wt.exists()


def test_worktree_whose_head_once_named_an_unmerged_commit_is_kept(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    commit(wt, "local-only.txt")
    g(wt, "checkout", "-q", "--detach", "origin/main")    # HEAD is merged again, the reflog is not
    out = run_worktrees(sc, work, [])
    assert out["removed"] == [] and wt.exists()


def test_worktree_used_inside_the_idle_window_is_kept(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    out = run_worktrees(sc, work, [], now=time.time())
    assert out["removed"] == [] and wt.exists()


def test_locked_worktree_is_kept(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    g(work, "worktree", "lock", str(wt))
    rows = []
    out = run_worktrees(sc, work, rows)
    assert out["removed"] == [] and wt.exists()
    assert rows == []                            # judged and left, not tried and refused


def test_worktree_holding_a_link_is_kept(sc, repos, tmp_path, monkeypatch):
    _, work = repos
    wt = add_wt(work, tmp_path)
    monkeypatch.setattr(sc, "has_links", lambda root, deadline: True)
    out = run_worktrees(sc, work, [])
    assert out["removed"] == [] and wt.exists()


def test_has_links_finds_a_real_junction_or_symlink(sc, tmp_path):
    tree = tmp_path / "tree"
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "a" / "f.txt").write_text("x", encoding="utf-8")
    assert sc.has_links(tree, time.time() + 30) is False
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tree / "a" / "b" / "link"
    if os.name == "nt":
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                              capture_output=True).returncode == 0
    else:
        os.symlink(target, link)
        made = True
    if not made:
        pytest.skip("could not create a junction on this box")
    assert sc.has_links(tree, time.time() + 30) is True
    assert sc.has_links(tree, time.time() - 1) is True      # out of time reads as a link


def test_ignored_build_output_does_not_keep_a_worktree_but_an_ignored_secret_does(
        sc, repos, tmp_path):
    _, work = repos
    built = add_wt(work, tmp_path, "built")
    (built / "__pycache__").mkdir()
    (built / "__pycache__" / "m.pyc").write_bytes(b"\0")
    secret = add_wt(work, tmp_path, "secret")
    (secret / ".env").write_text("K=v\n", encoding="utf-8")
    out = run_worktrees(sc, work, [])
    assert len(out["removed"]) == 1 and not built.exists() and secret.exists()


def test_worktree_dry_run_and_switch_change_nothing(sc, repos, tmp_path):
    _, work = repos
    wt = add_wt(work, tmp_path)
    rows = []
    assert len(run_worktrees(sc, work, rows, dry=True)["removed"]) == 1
    assert run_worktrees(sc, work, rows, cfg={"remove_worktrees": False})["removed"] == []
    assert wt.exists() and rows == []


def test_gone_worktree_record_is_pruned_only_when_its_reflog_is_all_merged(sc, repos, tmp_path):
    _, work = repos
    merged = add_wt(work, tmp_path, "merged")
    lost = add_wt(work, tmp_path, "lost")
    commit(lost, "only-here.txt")
    g(lost, "checkout", "-q", "--detach", "origin/main")   # now only its reflog names the commit
    shutil.rmtree(merged)
    shutil.rmtree(lost)
    out = run_worktrees(sc, work, [])
    assert out["pruned"] == 0 and out["left"] == 2
    assert g(work, "worktree", "list", "--porcelain").count("worktree ") == 3
    g(work, "worktree", "prune")                 # start again with only the merged one gone
    merged = add_wt(work, tmp_path, "merged2")
    shutil.rmtree(merged)
    out = run_worktrees(sc, work, [])
    assert out["pruned"] == 1
    assert g(work, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_one_unproven_gone_record_keeps_every_worktree(sc, repos, tmp_path):
    _, work = repos
    done = add_wt(work, tmp_path, "done")
    lost = add_wt(work, tmp_path, "lost")
    commit(lost, "only-here.txt")
    g(lost, "checkout", "-q", "--detach", "origin/main")
    shutil.rmtree(lost)                          # the teardown's prune would drop its reflog
    rows = []
    out = run_worktrees(sc, work, rows)
    assert out["removed"] == [] and done.exists() and rows == []
    assert "would be pruned with it" in out["kept"][0]["why"]
    assert g(work, "worktree", "list", "--porcelain").count("worktree ") == 3


def test_a_gone_record_that_appears_mid_run_stops_the_removal(sc, repos, tmp_path, monkeypatch):
    _, work = repos
    done = add_wt(work, tmp_path, "done")
    real, looks = sc.worktrees, []

    def worktrees(repo):
        looks.append(1)
        return real(repo) + ([{"path": "gone", "prunable": True}] if len(looks) > 1 else [])
    monkeypatch.setattr(sc, "worktrees", worktrees)
    out = run_worktrees(sc, work, [])
    assert out["removed"] == [] and done.exists()
    assert out["kept"][0]["why"] == "a gone worktree record appeared while this ran"


def test_a_removal_is_not_started_without_time_for_all_of_it(sc, repos, tmp_path):
    _, work = repos
    done = add_wt(work, tmp_path, "done")
    rows = []
    out = run_worktrees(sc, work, rows, budget=sc.Budget(sc.TEARDOWN_S - 30))
    assert out["removed"] == [] and done.exists() and rows == []
    assert out["kept"][0]["why"] == "no time left this stop"


def test_only_an_empty_leftover_folder_is_cleared(sc, repos):
    _, work = repos
    empty = work / ".claude" / "worktrees" / "agent-empty" / "mind_api" / "state"
    empty.mkdir(parents=True)
    full = work / ".claude" / "worktrees" / "agent-full" / "mind_api"
    full.mkdir(parents=True)
    (full / "kept.txt").write_text("x", encoding="utf-8")
    out = run_worktrees(sc, work, [])
    assert out["empty_dirs"] == 1
    assert not (work / ".claude" / "worktrees" / "agent-empty").exists()
    assert (full / "kept.txt").exists()


# ── the loop, the encode check, scratch ──────────────────────────────────────

LIVE = ("[runner-claim] status: LIVE (backend=ddb) — 'alpha' is RUNNING on 'box-04', "
        "heartbeat 94s old (threshold 3900s)")


def test_a_chat_stop_names_the_box_where_the_loop_still_runs(sc, repos):
    _, work = repos
    need = sc.lane_loop(work, "alpha", "chat", status_text=LIVE)
    assert "STILL RUNNING on box-04" in need and "/stop alpha" in need and "94 s" in need
    assert sc.lane_loop(work, "alpha", "runner", status_text=LIVE) is None
    for quiet in ("[runner-claim] status: NOT-RUNNING (backend=ddb)",
                  "[runner-claim] status: ABSENT", "", "status: FAILED could not reach"):
        assert sc.lane_loop(work, "alpha", "chat", status_text=quiet) is None


def test_encode_check_reads_only_this_sessions_rows(sc, tmp_path):
    ledger = tmp_path / "skill-invocations.jsonl"
    rows = [{"ts": "2026-01-01T00:00:01", "skill": "encode-session", "sid": "other"},
            {"ts": "2026-01-01T00:00:02", "skill": "prime", "sid": "mine"},
            {"ts": "2026-01-01T00:00:03", "skill": "encode-session", "sid": "mine"}]
    ledger.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json mine encode-session\n",
                      encoding="utf-8")
    assert sc.encode_ran("a", "mine", ledger) == "2026-01-01T00:00:03"
    assert sc.encode_ran("a", "nobody", ledger) == ""
    assert sc.encode_ran("a", "mine", tmp_path / "missing.jsonl") is None
    assert sc.encode_ran("a", "", ledger) is None    # no id would match every row


def test_housekeeping_pass_is_fired_by_a_real_stop_only(sc, repos):
    _, work = repos
    cfg = dict(sc.DEFAULTS)
    ok = [sys.executable, "-c", "pass"]
    bad = [sys.executable, "-c", "raise SystemExit(3)"]
    assert sc.lane_housekeeping(work, cfg, False, sc.Budget(60), cmd=ok) == {"fired": True}
    assert sc.lane_housekeeping(work, cfg, True, sc.Budget(60), cmd=ok)["fired"] is False
    off = dict(cfg, fire_housekeeping=False)
    assert sc.lane_housekeeping(work, off, False, sc.Budget(60), cmd=ok)["fired"] is False
    out = sc.lane_housekeeping(work, cfg, False, sc.Budget(60), cmd=bad)
    assert out["fired"] is False and "rc 3" in out["note"]
    # with no command injected a test run must never start the box's real pass
    assert sc.lane_housekeeping(work, cfg, False, sc.Budget(60))["fired"] is False


# ── the run and its one block ────────────────────────────────────────────────

def quiet_lanes(sc, monkeypatch, ahead=0, push=None, loop=None, refs_ok=True, save=None):
    calls = []
    monkeypatch.setattr(sc, "lane_save", lambda *a, **k: dict(save or {"commit_rc": 0},
                                                              push=push))
    monkeypatch.setattr(sc, "lane_refs", lambda *a, **k: {"ok": refs_ok, "pruned": 0})
    monkeypatch.setattr(sc, "ahead_of_origin", lambda repo: ahead)
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: calls.append("branches") or {"left": 0})
    monkeypatch.setattr(sc, "lane_worktrees", lambda *a, **k: calls.append("worktrees") or {"left": 0})
    monkeypatch.setattr(sc, "lane_loop", lambda *a, **k: loop)
    monkeypatch.setattr(sc, "encode_ran", lambda *a, **k: "2026-01-01T00:00:00")
    return calls


def close(sc, work, path="chat", dry=False):
    return sc.closeout(work, "alpha", "sid-1", path, dry, dict(sc.DEFAULTS),
                       log=lambda e: True, session_agent="bravo")


def test_a_clean_stop_needs_nothing_and_says_so_in_one_line(sc, repos, monkeypatch):
    _, work = repos
    calls = quiet_lanes(sc, monkeypatch)
    res = close(sc, work)
    text = sc.render(res)
    assert res["needs"] == [] and calls == ["branches", "worktrees"]
    assert text.splitlines()[2] == "NEEDED BY USER BEFORE STOPPING: nothing"
    assert "Ask nothing, offer nothing, start nothing." in text
    assert "reply with the block above and write nothing after it." in text
    assert "last two calls of the stop sequence" in sc.render(close(sc, work, "runner"))
    assert "THE TIDY-UP IS DONE. Run the stop's remaining steps" in sc.render(
        close(sc, work, "worker"))


def test_commits_that_did_not_reach_the_remote_are_named_under_the_heading(
        sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch, ahead=2,
                push={"rc": 1, "route": "normal", "tail": ["! [rejected] main"]})
    res = close(sc, work)
    text = sc.render(res)
    assert len(res["needs"]) == 1 and "2 commit(s) on this box are NOT on origin" in res["needs"][0]
    assert text.splitlines()[1] == "#  NEEDED BY USER BEFORE STOPPING (1)"
    assert "  1. 2 commit(s)" in text
    assert "NEEDED BY USER BEFORE STOPPING: nothing" not in text


def test_a_deep_backlog_shipped_as_only_the_sessions_commit_is_not_a_problem(
        sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch, ahead=3,
                push={"rc": 0, "route": "only-session", "tail": []})
    assert close(sc, work)["needs"] == []
    quiet_lanes(sc, monkeypatch, ahead=sc.BULK_ALARM, push={"rc": 0, "route": "normal", "tail": []})
    assert close(sc, work)["needs"] == []


def test_a_failed_push_is_named_even_when_origin_could_not_be_read(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch, ahead=7, refs_ok=False,
                push={"rc": 1, "route": "normal", "tail": ["could not read from remote"]})
    res = close(sc, work)
    assert len(res["needs"]) == 1 and "push at the end of this session FAILED" in res["needs"][0]
    assert res["ahead"] is None                  # a count against an unread remote is no count


def test_commits_are_not_counted_from_a_side_branch(sc, repos, monkeypatch):
    _, work = repos
    g(work, "checkout", "-q", "-b", "side")
    quiet_lanes(sc, monkeypatch, ahead=2, push={"rc": 0, "route": "normal", "tail": []})
    res = close(sc, work)
    assert res["needs"] == [] and res["ahead"] is None


def test_a_save_that_did_not_happen_is_named_and_never_reads_as_saved(sc, repos, monkeypatch):
    _, work = repos
    for save, words in (({"no_sid": True}, "NOT committed: no session id"),
                        ({"commit_rc": 1, "commit_tail": ["index.lock exists"]},
                         "could NOT be committed (index.lock exists)"),
                        ({"note": "lane error: boom"}, "could NOT be committed (lane error: boom)")):
        quiet_lanes(sc, monkeypatch, save=save)
        res = close(sc, work)
        assert len(res["needs"]) == 1 and words in res["needs"][0], save
        assert "Saved:   NOTHING, see the numbered list above" in sc.render(res)
        assert close(sc, work, "runner")["needs"] == []     # a runner's stop saved elsewhere


def test_the_saved_line_says_what_the_commit_and_the_push_did(sc, repos, monkeypatch):
    _, work = repos
    done = {"commit_rc": 0, "committed": 2}
    quiet_lanes(sc, monkeypatch, save=done, push={"rc": 0, "route": "normal", "tail": []})
    assert "Saved:   2 file(s) committed and pushed" in sc.render(close(sc, work))
    quiet_lanes(sc, monkeypatch, save=done, push={"rc": 1, "route": "normal", "tail": []})
    res = close(sc, work)
    assert "Saved:   2 file(s) committed, NOT pushed" in sc.render(res) and len(res["needs"]) == 1
    quiet_lanes(sc, monkeypatch, save={})
    res = close(sc, work, dry=True)
    assert res["needs"] == [] and "Saved:   not run in a dry run" in sc.render(res)


def test_a_chat_stop_with_no_session_id_commits_nothing_and_says_so(sc, repos, monkeypatch):
    _, work = repos
    ran = []
    monkeypatch.setattr(sc, "run", lambda *a, **k: ran.append(a[0]) or (0, "", ""))
    assert sc.lane_save(work, "bravo", "", "chat", False, sc.Budget(60)) == {
        "committed": 0, "push": None, "no_sid": True}
    assert ran == []


def test_a_loop_alive_on_another_box_is_named_under_the_heading(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch, loop="alpha's loop is STILL RUNNING on box-04.")
    res = close(sc, work)
    assert res["needs"] == ["alpha's loop is STILL RUNNING on box-04."]


def test_closing_your_own_chat_session_only_mentions_the_loop_elsewhere(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch, loop="alpha's loop keeps running on box-04")
    res = sc.closeout(work, "alpha", "sid-1", "chat", False, dict(sc.DEFAULTS),
                      log=lambda e: True, session_agent="alpha")
    text = sc.render(res)
    assert res["needs"] == [] and res["loop"] == "alpha's loop keeps running on box-04"
    assert text.splitlines()[2] == "NEEDED BY USER BEFORE STOPPING: nothing"
    assert "Loop:    alpha's loop keeps running on box-04" in text


def test_the_loop_is_own_only_for_a_session_bound_to_that_agent(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    asked = []
    monkeypatch.setattr(sc, "lane_loop", lambda *a, **k: asked.append(k.get("own")) or "said")
    monkeypatch.setattr(sc, "bound_agent_of", lambda repo, sid: "")
    monkeypatch.setenv("MIND_AGENT", "alpha")      # a name in the environment is not a binding
    res = sc.closeout(work, "alpha", "sid-1", "chat", False, dict(sc.DEFAULTS), log=lambda e: True)
    assert asked == [False] and res["needs"] == ["said"] and "loop" not in res
    monkeypatch.setattr(sc, "bound_agent_of", lambda repo, sid: "alpha")
    res = sc.closeout(work, "alpha", "sid-1", "chat", False, dict(sc.DEFAULTS), log=lambda e: True)
    assert asked == [False, True] and res["needs"] == [] and res["loop"] == "said"


def test_a_chat_stop_of_your_own_session_words_the_loop_as_a_plain_line(sc, repos):
    _, work = repos
    said = sc.lane_loop(work, "alpha", "chat", status_text=LIVE, own=True)
    assert "keeps running on box-04" in said and "94 s" in said
    assert "STILL RUNNING" not in said and "/stop" not in said


def test_only_a_session_binding_names_the_bound_agent(sc, repos, monkeypatch):
    _, work = repos
    out, ran = {"v": (0, "bravo\n", "")}, []
    monkeypatch.setattr(sc, "run", lambda *a, **k: ran.append(a[0]) or out["v"])
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sc.bound_agent_of(work, "sid-1") == "bravo"
    for v in ((1, "", "no binding"), (0, "", ""), (0, "not a name!\n", "")):
        out["v"] = v
        assert sc.bound_agent_of(work, "sid-1") == ""
    assert sc.session_agent_of(work, "sid-1", "zeta") == "alpha"     # the fallback, not a binding
    n = len(ran)
    assert sc.bound_agent_of(work, "") == "" and len(ran) == n


def test_no_branch_or_worktree_is_judged_when_origin_was_not_read(sc, repos, monkeypatch):
    _, work = repos
    calls = quiet_lanes(sc, monkeypatch, refs_ok=False)
    res = close(sc, work)
    assert calls == [] and res["needs"] == []
    assert any("origin was not read" in n for n in res["notes"])


def test_a_lane_that_raises_never_breaks_the_stop(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("git exploded")
    monkeypatch.setattr(sc, "lane_branches", boom)
    res = close(sc, work)
    assert any("lane error" in n for n in res["notes"])
    assert "STOP CLOSE-OUT" in sc.render(res)


def test_a_worker_stop_never_deletes_on_the_remote(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = {}
    monkeypatch.setattr(sc, "lane_branches",
                        lambda repo, cfg, *a, **k: seen.update(remote=cfg["delete_remote_merged"])
                        or {"left": 0})
    close(sc, work, "worker")
    assert seen == {"remote": False}
    close(sc, work, "runner")
    assert seen == {"remote": True}


def test_a_runner_stop_never_commits_and_a_worker_stop_never_pushes(sc, repos, monkeypatch):
    _, work = repos
    ran = []
    monkeypatch.setattr(sc, "run", lambda *a, **k: ran.append(a[0]) or (0, "", ""))
    for path in ("runner", "worker"):
        assert sc.lane_save(work, "bravo", "sid-1", path, False, sc.Budget(60)) == {
            "committed": 0, "push": None}
    assert sc.lane_save(work, "bravo", "sid-1", "chat", True, sc.Budget(60))["push"] is None
    assert ran == []


def test_main_does_nothing_under_pytest_without_a_repo_and_never_fails(sc, repos, capsys):
    _, work = repos
    assert sc.main(["--agent", "bravo"]) == 0
    assert "skipped under pytest" in capsys.readouterr().out
    assert sc.main(["--agent", "bravo", "--repo", str(work), "--dry-run", "--path", "runner",
                    "--sid", ""]) == 0
    out = capsys.readouterr().out
    assert "STOP CLOSE-OUT: bravo (runner stop)  DRY RUN" in out
    assert "NEEDED BY USER BEFORE STOPPING" in out


def test_the_script_holds_no_forced_or_history_rewriting_git_call():
    src = MODULE_PATH.read_text(encoding="utf-8")
    # The one force the script may hold is a lease: the remote compares before it deletes.
    assert src.count("--force-with-lease=") == 1
    src = src.replace("--force-with-lease=", "")
    for banned in ("--force", '"-f"', '"-D"', "reset", '"clean"', '"rebase"', "--no-verify",
                   "rmtree"):
        assert banned not in src, banned
