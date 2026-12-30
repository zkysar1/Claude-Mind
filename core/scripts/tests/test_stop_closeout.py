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
        now=kw.pop("now", time.time() + 48 * HOURS), ev=kw.pop("ev", None),
        own_only=kw.pop("own_only", False), handed=kw.pop("handed", ()),
        sent=kw.pop("sent", ()))


def run_worktrees(sc, work, rows, **kw):
    cfg = dict(sc.DEFAULTS)
    cfg.update(kw.pop("cfg", {}))

    def remove(path):
        return subprocess.run([GIT, "-C", str(work), "worktree", "remove", "--force", path],
                              capture_output=True).returncode == 0
    return sc.lane_worktrees(
        work, cfg, kw.pop("dry", False), kw.pop("budget", None) or sc.Budget(300),
        kw.pop("log", lambda e: rows.append(e) or True),
        remover=kw.pop("remover", remove), now=kw.pop("now", time.time() + 100 * HOURS),
        ev=kw.pop("ev", None), own_only=kw.pop("own_only", False),
        handed=kw.pop("handed", ()))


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


def test_refs_lane_reads_a_repo_with_no_remote_as_local_only_never_as_unread(sc, repos):
    """A remote that does not answer is unread; no remote at all is the owner's setup."""
    _, work = repos
    g(work, "remote", "remove", "origin")
    assert sc.lane_refs(work, False, sc.Budget(60)) == {"ok": True, "pruned": 0,
                                                        "local_only": True}
    assert sc.judge_ref(work) == "refs/heads/main" and sc.default_branch(work) == "main"
    g(work, "branch", "-m", "main", "trunk")      # no main, no master: nothing to judge against
    out = sc.lane_refs(work, False, sc.Budget(60))
    assert out["ok"] is False and "no main or master" in out["note"]
    assert sc.judge_ref(work) == ""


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


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink")
def test_a_link_under_the_worktrees_folder_is_removed_and_its_target_is_left_whole(sc, repos, tmp_path):
    """A link to an empty folder outside the repo is cleared as a link: its target and the empty folders in it stay
    (finding of 2026-12-16, the empty-folder sweep follows a symlink)."""
    _, work = repos
    outside = tmp_path / "outside"
    (outside / "empty").mkdir(parents=True)
    home = work / ".claude" / "worktrees"
    home.mkdir(parents=True, exist_ok=True)
    (home / "agent-link").symlink_to(outside, target_is_directory=True)
    out = run_worktrees(sc, work, [])
    assert (outside / "empty").is_dir()
    assert not os.path.lexists(home / "agent-link") and out["empty_dirs"] == 1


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
    assert res["needs"] == [] and calls == ["worktrees", "branches"]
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
    res = close(sc, work)
    assert res["needs"] == []
    # below the depth too: the commits that stay are named, never left unsaid
    assert ("this box holds 3 commit(s) origin does not; the push sent only this session's own "
            "work, and these stay here") in res["notes"]
    quiet_lanes(sc, monkeypatch, ahead=sc.BULK_ALARM, push={"rc": 0, "route": "normal", "tail": []})
    assert close(sc, work)["needs"] == []


def test_a_runner_stop_asks_for_its_whole_branch_and_a_chat_stop_names_its_commit(
        sc, repos, monkeypatch):
    """session-close-push.sh sends only the commits a caller names whenever HEAD holds another
    (alpha's field reading of g-378-18892, item 4). A runner's stop re-pushes its own loop's
    leftovers, which it does not name, so it must ask for the whole branch (guard-3625)."""
    _, work = repos
    argv = []
    monkeypatch.setattr(sc, "run", lambda args, **k: argv.append(args) or (0, "ROUTE normal", ""))
    sc._push(work, {}, sc.Budget(60), "abc123")
    sc._push(work, {}, sc.Budget(60), whole_branch=True)
    assert "--commit" in argv[0] and "--whole-branch" not in argv[0]
    assert "--whole-branch" in argv[1] and "--commit" not in argv[1]
    asked = []
    quiet_lanes(sc, monkeypatch, ahead=2)
    monkeypatch.setattr(sc, "_push", lambda repo, env, budget, sha=None, whole_branch=False:
                        asked.append(whole_branch) or {"rc": 0, "route": "normal", "tail": []})
    close(sc, work, "runner")
    assert asked == [True]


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


_FRAMEWORK_ENV = ("MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_", "RUNTIME_",
                  "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_", "BODY_")


def test_a_chat_stop_in_a_linked_worktree_commits_the_sessions_edit(sc, repos, monkeypatch):
    # RSI desk, 2026-12-16: a linked worktree has a .git FILE, so iteration-commit.sh's
    # `-d $REPO/.git` read it as "git not available", exited 0, and the stop printed
    # "nothing of this session's was left to commit" over an uncommitted edit. Real
    # lane_save, real iteration-commit.sh, real worktree; only the push is held back.
    _, work = repos
    for k in list(os.environ):
        if k.startswith(_FRAMEWORK_ENV) or k == "PROJECT_ROOT":
            monkeypatch.delenv(k)
    commit(work, ".gitignore", "__pycache__/\n.env\n**/session/\n")   # as the real repo
    commit(work, "a.md", "base\n")
    # The fleet repos carry a repo-local git identity and a box may have none globally
    # (bravo's box, 2026-12-19): without one the real iteration-commit.sh below cannot
    # commit ("unable to auto-detect email address"). The linked worktree shares it.
    g(work, "config", "user.name", "t")
    g(work, "config", "user.email", "t@example.invalid")
    wt = work.parent / "wt"
    g(work, "worktree", "add", "-q", "-b", "feat/wt", str(wt))
    assert (wt / ".git").is_file()
    (wt / "a.md").write_text("base\nedited\n", encoding="utf-8")
    log = wt / "agents" / "bravo" / "session" / "uncommitted-edits.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"file": "a.md", "mtime": int(time.time()), "edit_ts": "x",
                               "goal_id": "", "sid": "sid-1"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(sc, "_push", lambda *a, **k: None)
    out = sc.lane_save(wt, "bravo", "sid-1", "chat", False, sc.Budget(200))
    assert out["commit_rc"] == 0 and not out.get("skipped"), out
    assert out["committed"] == 1 and out["sha"] == g(wt, "rev-parse", "HEAD"), out
    assert g(wt, "status", "--porcelain") == ""
    assert g(wt, "show", "--name-only", "--format=", "HEAD") == "a.md"


def test_a_commit_that_skipped_with_rc_0_never_reads_as_nothing_to_commit(
        sc, repos, monkeypatch):
    _, work = repos
    skip = ("[iteration-commit.sh] git not available — iteration commit skipped "
            "(audit trail disabled; loop continues)")
    monkeypatch.setattr(sc, "run", lambda *a, **k: (0, "", skip + "\n"))
    monkeypatch.setattr(sc, "_push", lambda *a, **k: None)
    save = sc.lane_save(work, "bravo", "sid-1", "chat", False, sc.Budget(60))
    assert save["skipped"] is True and save["committed"] == 0
    quiet_lanes(sc, monkeypatch, save=save)
    res = close(sc, work)
    assert len(res["needs"]) == 1 and "could NOT be committed (" in res["needs"][0]
    assert "iteration commit skipped" in res["needs"][0]
    text = sc.render(res)
    assert "Saved:   NOTHING, see the numbered list above" in text
    assert "left to commit" not in text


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


def test_a_worker_stop_deletes_on_the_remote_only_what_it_pushed(sc, repos, monkeypatch):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = {}
    monkeypatch.setattr(sc, "lane_branches",
                        lambda repo, cfg, *a, **k: seen.update(
                            remote=cfg["delete_remote_merged"], handed=k.get("handed"),
                            sent=k.get("sent")) or {"left": 0})
    close(sc, work, "worker")
    assert seen == {"remote": "own", "handed": ("HEAD",), "sent": ("HEAD",)}
    close(sc, work, "runner")
    assert seen == {"remote": True, "handed": (), "sent": ()}
    # Origin's carrier ref does not hold the checkout yet: nothing is deleted on origin for it.
    monkeypatch.setattr(sc, "lane_carrier", lambda *a, **k: {
        "ref": "refs/workers/alpha/sid-1", "published": False, "held": False, "ahead": 1,
        "note": ""})
    close(sc, work, "worker")
    assert seen == {"remote": "own", "handed": ("HEAD",), "sent": ()}
    monkeypatch.undo()
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_branches",
                        lambda repo, cfg, *a, **k: seen.update(
                            remote=cfg["delete_remote_merged"]) or {"left": 0})
    # Switched off stays off: a worker's narrower rule never turns a delete on.
    sc.closeout(work, "alpha", "sid-1", "worker", False,
                dict(sc.DEFAULTS, delete_remote_merged=False), log=lambda e: True,
                session_agent="bravo")
    assert seen["remote"] is False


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
    # The only force the script may hold is a lease: the remote compares before it deletes.
    # Two sites use it: a merged remote branch, and a retired archive past its keep period.
    assert src.count("--force-with-lease=") == 2
    src = src.replace("--force-with-lease=", "")
    for banned in ("--force", '"-f"', '"-D"', "reset", '"clean"', '"rebase"', "--no-verify",
                   "rmtree"):
        assert banned not in src, banned


# ── what the stopping session made itself (owner, 2026-12-16: leave no branch behind) ──

import calendar  # noqa: E402


def ev_for(*names, start=None, commits=(), extra=""):
    """The evidence a session's own record gives: it named these branches, from start on."""
    return {"ok": True, "start": time.time() - 60 if start is None else start, "note": "",
            "inputs": "\n".join(["git switch -c %s" % n for n in names] + [extra]),
            "commits": list(commits)}


def item(res, name):
    return [i for i in res["items"] if i["name"] == name][0]


def test_session_evidence_reads_what_the_session_sent_and_committed(sc, tmp_path):
    rows = [
        {"type": "custom-title", "title": "no time on this row"},
        {"type": "user", "timestamp": "2026-12-16T10:00:00.123Z", "message": {"content": "hi"}},
        {"type": "assistant", "timestamp": "2026-12-16T10:01:00.000Z", "message": {"content": [
            {"type": "tool_use", "id": "toolu_a", "name": "Bash",
             "input": {"command": "git switch -c fix/mine && git commit -qF m && "
                                  "git push origin fix/mine",
                       "content": "x = 1\nprint('hello')",
                       "message": "fix\n\nClaude-Session: https://example.invalid/code/session_01AB\n"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_a",
             "content": "[fix/mine 1a2b3c4] a fix\n 1 file changed"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_b", "name": "Bash",
             "input": {"command": "bash core/scripts/iteration-commit.sh g-1-01"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_b",
             "content": [{"type": "text", "text": json.dumps({"commit_sha": "abcdef1234"})}]}]}},
    ]
    home = tmp_path / "projects"
    (home / "C--some-project").mkdir(parents=True)
    path = home / "C--some-project" / "abcd1234-0000.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    assert sc.find_transcript("abcd1234-0000", home=home) == path
    ev = sc.session_evidence("abcd1234-0000", transcript=path)
    assert ev["ok"] and ev["start"] == calendar.timegm((2026, 12, 16, 10, 0, 0))
    assert set(ev["commits"]) == {"1a2b3c4", "abcdef1234"}
    assert ev["trailers"] == ["https://example.invalid/code/session_01AB"]
    assert sc._named(ev, "fix/mine") and sc._pushed_by(ev, "fix/mine")
    # Only lines that name a git verb are kept: the file contents it sent are not searched.
    assert "git switch -c fix/mine" in ev["inputs"] and "print('hello')" not in ev["inputs"]
    # A name is matched whole: a longer or shorter branch name is another branch.
    assert not sc._named(ev, "fix/min") and not sc._named(ev, "mine")
    assert not sc._named(dict(ev, inputs="git switch fix/mine-2\nvim fix/mine.py"), "fix/mine")


def test_a_record_that_cannot_be_read_makes_nothing_this_sessions(sc, repos, tmp_path):
    _, work = repos
    assert sc.find_transcript("../../etc", home=tmp_path) is None
    assert sc.find_transcript("abcd1234-0000", home=tmp_path) is None
    ev = sc.session_evidence("abcd1234-0000", transcript=tmp_path / "missing.jsonl")
    assert ev["ok"] is False and ev["note"]
    g(work, "branch", "fix/unknown-maker")
    res = run_branches(sc, work, [], ev=ev, now=time.time())
    assert "fix/unknown-maker" in heads(work)          # merged, fresh, nobody's: the idle rule
    assert item(res, "fix/unknown-maker")["todo"] is False


def test_a_record_in_a_moved_config_folder_is_found(sc, tmp_path, monkeypatch):
    """A seat started with CLAUDE_CONFIG_DIR keeps its records there, not under ~/.claude. A stop
    that reads only the default folder calls nothing this session's own and names no leftover."""
    home, moved = tmp_path / "home", tmp_path / "moved"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    record = moved / "projects" / "-some-project" / "abcd1234-0000.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text("{}\n", encoding="utf-8")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert sc.find_transcript("abcd1234-0000") is None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(moved))
    assert sc.find_transcript("abcd1234-0000") == record
    # The default folder is still read, so a record made before the move is found too.
    older = home / ".claude" / "projects" / "-some-project" / "abcd1234-1111.jsonl"
    older.parent.mkdir(parents=True)
    older.write_text("{}\n", encoding="utf-8")
    assert sc.find_transcript("abcd1234-1111") == older


def test_an_unmerged_branch_this_session_made_is_its_to_finish(sc, repos):
    _, work = repos
    for name in ("fix/mine", "fix/theirs"):
        g(work, "switch", "-q", "-c", name)
        commit(work, name.replace("/", "-") + ".txt")
        g(work, "switch", "-q", "main")
    res = run_branches(sc, work, [], ev=ev_for("fix/mine"))
    mine, theirs = item(res, "fix/mine"), item(res, "fix/theirs")
    assert mine["todo"] is True and mine["mine"] == "made" and mine["ahead"] == 1
    assert mine["on_origin"] is False and mine["pr"] is False
    assert theirs["todo"] is False and theirs["mine"] == "" and theirs["why"] == "not merged"
    assert {"fix/mine", "fix/theirs"} <= heads(work)


def test_a_merged_branch_this_session_made_goes_with_no_idle_wait(sc, repos):
    _, work = repos
    g(work, "branch", "fix/mine")
    g(work, "branch", "fix/theirs")
    res = run_branches(sc, work, [], ev=ev_for("fix/mine"), now=time.time(),
                       open_goals=({"fix/mine"}, "fix/mine"))
    assert res["local_deleted"] == ["fix/mine"] and "fix/mine" not in heads(work)
    assert item(res, "fix/theirs")["why"] == "inside its idle period"


# ── a stop whose own code is mid-edit deletes nothing (alpha's field reading) ──

LANES = ("lane_worktrees", "lane_branches", "lane_retired", "lane_housekeeping")


def hold_still(sc, monkeypatch):
    """Real branch, worktree and archive lanes; the save, the loop and the open goals held."""
    real = sc.lane_branches
    monkeypatch.setattr(sc, "lane_save", lambda *a, **k: {"commit_rc": 0})
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: real(
        *a, open_goals=(set(), ""), pr_refs=lambda: set(), **k))
    monkeypatch.setattr(sc, "lane_loop", lambda *a, **k: "")
    monkeypatch.setattr(sc, "encode_ran", lambda *a, **k: "2026-01-01T00:00:00")


def stop_run(sc, work, tmp_path):
    return sc.closeout(work, "bravo", "sid-held-0001", "chat", False,
                       dict(sc.DEFAULTS, review_at_stop=False), session_agent="bravo",
                       ledger=tmp_path / "ledger.jsonl", ev=ev_for("fix/mine"))


def test_a_stop_whose_own_code_is_mid_edit_deletes_nothing_and_says_so(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    hold_still(sc, monkeypatch)
    (work / "core" / "scripts").mkdir(parents=True)
    commit(work, "core/scripts/stop-closeout.py", "print('one')\n")
    g(work, "push", "-q", "origin", "main")
    g(work, "branch", "fix/mine")
    (work / "core" / "scripts" / "stop-closeout.py").write_text("print('two')\n",
                                                                 encoding="utf-8")
    res = stop_run(sc, work, tmp_path)
    assert "fix/mine" in heads(work) and res["branches"]["local_deleted"] == ["fix/mine"]
    assert res["lanes_dry"] is True and res["dry_run"] is False
    assert any("core/scripts/stop-closeout.py" in n for n in res["notes"])
    text = sc.render(res)
    assert "1 merged local branch(es) would be deleted" in text and "DRY RUN" not in text
    # The same stop with that edit committed deletes the branch: the edit is what held it.
    g(work, "commit", "-q", "-am", "two")
    g(work, "push", "-q", "origin", "main")
    res = stop_run(sc, work, tmp_path)
    assert "fix/mine" not in heads(work) and "lanes_dry" not in res
    assert "1 merged local branch(es) deleted" in sc.render(res)


def test_every_delete_lane_runs_dry_while_the_stops_own_code_is_uncommitted(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = {}
    for lane in LANES:
        monkeypatch.setattr(sc, lane, lambda *a, _lane=lane, **k: seen.update({_lane: a[2]}) or {})
    (work / "core" / "scripts").mkdir(parents=True)
    commit(work, "core/scripts/worktree-teardown.sh", "echo one\n")
    commit(work, "core/scripts/goal-selector.py", "x = 1\n")
    assert "lanes_dry" not in close(sc, work) and seen == dict.fromkeys(LANES, False)
    # Another script of the checkout mid-edit is not the stop's own code: it holds nothing.
    (work / "core" / "scripts" / "goal-selector.py").write_text("x = 2\n", encoding="utf-8")
    assert "lanes_dry" not in close(sc, work) and seen == dict.fromkeys(LANES, False)
    (work / "core" / "scripts" / "worktree-teardown.sh").write_text("echo two\n",
                                                                     encoding="utf-8")
    res = close(sc, work)
    assert res["lanes_dry"] is True and seen == dict.fromkeys(LANES, True)
    assert "core/scripts/worktree-teardown.sh" in sc.render(res)
    g(work, "add", "core/scripts/worktree-teardown.sh")      # staged is still uncommitted
    assert close(sc, work)["lanes_dry"] is True and seen == dict.fromkeys(LANES, True)
    # A dry run asked for is dry already; a checkout whose state cannot be read holds too.
    seen.clear()
    assert "lanes_dry" not in close(sc, work, dry=True) and seen == dict.fromkeys(LANES, True)
    assert sc.own_code_unsettled(tmp_path / "no-checkout-here").startswith("whether")


@pytest.mark.parametrize("helper", ["temp_decisions.py", "_paths.sh", "_runtime.sh"])
def test_a_helper_the_delete_lanes_load_holds_them_while_mid_edit(sc, repos, helper):
    # housekeeping-tick.py imports temp_decisions.py (its receipt predicate decides what
    # the purge deletes) and worktree-teardown.sh sources _paths.sh and _runtime.sh: a
    # half-written helper is half-written deleting code, the same as the five scripts.
    _, work = repos
    (work / "core" / "scripts").mkdir(parents=True)
    commit(work, "core/scripts/" + helper, "one\n")
    assert sc.own_code_unsettled(work) == ""
    (work / "core" / "scripts" / helper).write_text("two\n", encoding="utf-8")
    assert ("core/scripts/" + helper) in sc.own_code_unsettled(work)


def test_a_review_asked_on_a_checkout_behind_main_says_so_and_marks_what_differs(
        sc, repos, monkeypatch, tmp_path):
    origin, work = repos
    monkeypatch.setattr(sc, "review_records", lambda *a, **k: [])
    (work / "core" / "scripts").mkdir(parents=True)
    commit(work, "core/scripts/moved.py", "a = 1\n")
    commit(work, "core/scripts/same.py", "b = 1\n")
    shas = g(work, "rev-list", "-2", "HEAD").split()
    g(work, "push", "-q", "origin", "main")
    cfg = dict(sc.DEFAULTS)
    out = sc.lane_review(work, dict(SEEN), cfg, sc.Budget(60), extra=shas)
    assert out["pending"] == ["core/scripts/moved.py", "core/scripts/same.py"]
    assert "behind" not in out                         # level with origin: nothing to add
    other = tmp_path / "other"
    subprocess.run([GIT, "clone", "-q", str(origin), str(other)], check=True,
                   capture_output=True)
    g(other, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    commit(other, "core/scripts/moved.py", "a = 2\n")
    commit(other, "notes.txt")
    g(other, "push", "-q", "origin", "main")
    g(work, "fetch", "-q", "origin")
    out = sc.lane_review(work, dict(SEEN), cfg, sc.Budget(60), extra=shas)
    assert out["behind"] == 2 and out["differ"] == ["core/scripts/moved.py"]
    res = {"agent": "bravo", "path": "chat", "dry_run": False, "needs": [], "notes": [],
           "verdict": "RUN AGAIN", "round": 1, "max_rounds": 3, "todo": [], "cut": 0,
           "save": {"commit_rc": 0}, "review": out, "review_skipped": out["pending"]}
    text = sc.render(res)
    assert "this session changed: core/scripts/moved.py*, core/scripts/same.py" in text
    assert "This checkout is 2 commit(s) behind origin/main; the files marked * differ " in text
    assert "YOURS TO FINISH" not in text               # a line in the block, never an item
    # The last round says it the same way.
    text = sc.render(dict(res, verdict="DONE"))
    assert "this session changed: core/scripts/moved.py*, core/scripts/same.py" in text
    assert "This checkout is 2 commit(s) behind origin/main" in text
    # A push that took the only-session route lands this session's change on origin as another
    # commit: the same text there is not a difference (a diff from the fork point says it is).
    late = commit(work, "core/scripts/late.py", "c = 1\n")
    commit(other, "core/scripts/late.py", "c = 1\n")
    g(other, "push", "-q", "origin", "main")
    g(work, "fetch", "-q", "origin")
    out = sc.lane_review(work, dict(SEEN), cfg, sc.Budget(60), extra=shas + [late])
    assert out["behind"] == 3 and out["differ"] == ["core/scripts/moved.py"]
    assert sc._review_behind({"review": dict(out, differ=[])}).endswith(
        "none of these files differ there.")

    def unread(repo, *args, **k):
        return {"symbolic-ref": (0, "origin/main\n", ""), "rev-list": (0, "3\n", ""),
                "diff": (128, "", "no")}[args[0]]
    monkeypatch.setattr(sc, "git", unread)
    out = sc.behind_main(work, ["core/scripts/moved.py"])
    assert out == {"behind": 3, "differ": None, "main_ref": "origin/main"}
    assert sc._review_behind({"review": out}).endswith("could not be read.")


def test_a_branch_named_before_the_session_began_is_not_its_to_finish(sc, repos):
    _, work = repos
    g(work, "switch", "-q", "-c", "fix/older")
    commit(work, "older.txt")
    g(work, "switch", "-q", "main")
    res = run_branches(sc, work, [], ev=ev_for("fix/older", start=time.time() + 3600))
    assert item(res, "fix/older")["mine"] == "used" and item(res, "fix/older")["todo"] is False


def test_a_local_copy_of_someone_elses_remote_branch_is_not_made_here(sc, repos, tmp_path):
    origin, work = repos
    other = clone_of(origin, tmp_path)                  # another box pushes it
    g(other, "switch", "-q", "-c", "feat/theirs")
    commit(other, "theirs.txt")
    g(other, "push", "-q", "origin", "feat/theirs")
    g(work, "fetch", "-q", "origin")
    g(work, "switch", "-q", "feat/theirs")              # git makes the local copy
    g(work, "switch", "-q", "main")
    res = run_branches(sc, work, [], ev=ev_for("feat/theirs"))
    assert item(res, "feat/theirs")["mine"] == "used"
    assert not any(i["todo"] for i in res["items"])
    r = sc.retire(work, "sid-12345678", "chat", "feat/theirs", "not wanted any more at all",
                  dict(sc.DEFAULTS), lambda e: True, ev=ev_for("feat/theirs"),
                  pr_refs=lambda: set())
    assert r["ok"] is False and "did not make" in r["why"]
    assert "feat/theirs" in heads(work)


def test_work_that_landed_by_another_commit_frees_the_sessions_branch(sc, repos):
    _, work = repos
    g(work, "switch", "-q", "-c", "fix/squashed")
    commit(work, "a.txt", "A\n")
    g(work, "branch", "fix/squashed-theirs")
    g(work, "switch", "-q", "-c", "fix/not-landed", "main")
    commit(work, "b.txt", "B\n")
    g(work, "switch", "-q", "main")
    commit(work, "a.txt", "A\n", msg="the same change, landed as one new commit")
    g(work, "push", "-q", "origin", "main")
    assert sc.adds_nothing(work, g(work, "rev-parse", "fix/squashed"), "refs/remotes/origin/main")
    res = run_branches(sc, work, [], ev=ev_for("fix/squashed", "fix/not-landed"))
    assert res["local_deleted"] == ["fix/squashed"]
    assert item(res, "fix/not-landed")["todo"] is True and "fix/not-landed" in heads(work)
    # The same landed work on a branch this session did not make stays: not merged by ancestry.
    assert item(res, "fix/squashed-theirs")["why"] == "not merged"
    assert "fix/squashed-theirs" in heads(work)


def test_a_pushed_branch_with_an_open_pull_request_is_settled(sc, repos):
    origin, work = repos
    g(work, "switch", "-q", "-c", "fix/pr")
    commit(work, "pr.txt")
    g(work, "push", "-q", "origin", "fix/pr")
    g(work, "switch", "-q", "main")
    res = run_branches(sc, work, [], ev=ev_for("fix/pr"), pr_refs=lambda: {"fix/pr"})
    assert res["local_deleted"] == ["fix/pr"] and "fix/pr" in heads(origin)
    assert not any(i["todo"] for i in res["items"])
    assert item(res, "fix/pr")["why"] == "an open pull request uses it"


def test_a_merged_remote_branch_this_session_pushed_goes_with_no_idle_wait(sc, repos):
    origin, work = repos
    for name in ("fix/mine", "fix/theirs"):
        g(work, "branch", name)
        g(work, "push", "-q", "origin", name)
        g(work, "branch", "-q", "-D", name) if name == "fix/theirs" else None
    res = run_branches(sc, work, [], ev=ev_for("fix/mine"), now=time.time())
    assert res["local_deleted"] == ["fix/mine"] and res["remote_deleted"] == ["fix/mine"]
    assert heads(origin) == {"main", "fix/theirs"}


def test_a_cap_cut_is_counted_as_not_reached_never_as_kept(sc, repos):
    _, work = repos
    g(work, "branch", "fix/mine")
    res = run_branches(sc, work, [], ev=ev_for("fix/mine"), cfg={"max_local_branches": 0})
    assert res["cut"] == 1 and item(res, "fix/mine")["why"] in sc.CUTS
    assert item(res, "fix/mine")["todo"] is False and "fix/mine" in heads(work)


def test_a_worktree_this_session_made_goes_with_no_idle_wait_or_is_its_to_finish(
        sc, repos, tmp_path):
    _, work = repos
    paths = {}
    for name in ("mine", "dirty", "theirs"):
        paths[name] = (tmp_path / ("wt-" + name)).as_posix()
        g(work, "worktree", "add", "-q", paths[name], "-b", "wt/" + name)
    (Path(paths["dirty"]) / "note.txt").write_text("unsaved\n", encoding="utf-8")
    ev = ev_for(extra="git worktree add %s\ngit worktree add %s" % (paths["mine"], paths["dirty"]))
    res = run_worktrees(sc, work, [], ev=ev, now=time.time())
    assert [Path(p).name for p in res["removed"]] == ["wt-mine"]
    by = {Path(i["name"]).name: i for i in res["items"]}
    assert by["wt-dirty"]["todo"] is True and by["wt-dirty"]["mine"] == "made"
    assert by["wt-theirs"]["todo"] is False and by["wt-theirs"]["why"].startswith("used in the last")


# ── retire: an unwanted branch is archived on origin, then deleted ───────────

def dead_branch(work, name="fix/dead", push=True):
    g(work, "switch", "-q", "-c", name)
    sha = commit(work, name.replace("/", "-") + ".txt")
    if push:
        g(work, "push", "-q", "origin", name)
    g(work, "switch", "-q", "main")
    return sha


def do_retire(sc, work, rows, name="fix/dead", reason="superseded by another approach", **kw):
    return sc.retire(work, "sid-12345678", kw.pop("path", "chat"), name, reason,
                     dict(sc.DEFAULTS), kw.pop("log", lambda e: rows.append(e) or True),
                     ev=kw.pop("ev", ev_for(name)), pr_refs=kw.pop("pr_refs", lambda: set()),
                     today="20261216", agent="bravo",
                     record=kw.pop("record", lambda *a: rows.append(
                         {"lane": "board", "action": "decision", "args": a}) or True))


def test_retire_archives_on_origin_before_it_deletes_and_the_restore_line_works(sc, repos):
    origin, work = repos
    sha = dead_branch(work)
    rows = []
    r = do_retire(sc, work, rows)
    assert r["ok"], r
    assert "fix/dead" not in heads(work) and "fix/dead" not in heads(origin)
    assert g(origin, "rev-parse", "refs/retired/20261216/fix/dead") == sha
    acts = [(e["lane"], e["action"]) for e in rows]
    assert (acts.index(("retire", "archive")) < acts.index(("board", "decision"))
            < acts.index(("remote-branch", "delete")) < acts.index(("local-branch", "delete")))
    said = rows[acts.index(("board", "decision"))]["args"]
    assert said[1:5] == ("bravo", "fix/dead", sha, "superseded by another approach")
    assert rows[acts.index(("retire", "archive"))]["reason"] == "superseded by another approach"
    g(work, *r["restore"].split()[1:])
    assert g(work, "rev-parse", "fix/dead") == sha


def test_retire_refuses_whatever_is_not_this_sessions_dead_work(sc, repos):
    origin, work = repos
    dead_branch(work)
    rows = []
    cases = [
        (dict(ev=ev_for()), "did not make"),
        (dict(ev={"ok": False, "note": "this session's record was not found on this box"}),
         "cannot be shown"),
        (dict(reason="meh"), "--reason"),
        (dict(pr_refs=lambda: {"fix/dead"}), "open pull request"),
        (dict(pr_refs=lambda: None), "could not be read"),
        (dict(name="main"), "never retired"),
        (dict(name="release/1.0"), "never retired"),
        (dict(log=lambda e: False), "ledger"),
        (dict(record=lambda *a: False), "decisions board"),
    ]
    for kw, word in cases:
        r = do_retire(sc, work, rows, **kw)
        assert r["ok"] is False and word in r["why"], (kw, r)
        assert "fix/dead" in heads(work) and "fix/dead" in heads(origin), kw
    assert not [e for e in rows if e["action"] == "delete"]
    g(work, "switch", "-q", "fix/dead")
    assert "checked out" in do_retire(sc, work, rows)["why"]
    assert "fix/dead" in heads(work)


def test_retire_deletes_nothing_when_origin_will_not_take_the_archive(sc, repos, monkeypatch):
    origin, work = repos
    dead_branch(work)
    real = sc.git

    def git(repo, *args, **kw):
        if args[:2] == ("push", "origin") and "refs/retired/" in args[-1]:
            return 1, "", "remote: denied"
        return real(repo, *args, **kw)
    monkeypatch.setattr(sc, "git", git)
    rows = []
    r = do_retire(sc, work, rows)
    assert r["ok"] is False and "nothing was deleted" in r["why"] and rows == []
    assert "fix/dead" in heads(work) and "fix/dead" in heads(origin)

    def says_yes(repo, *args, **kw):                    # a push that reports success and stores nothing
        if args[:2] == ("push", "origin") and "refs/retired/" in args[-1]:
            return 0, "", ""
        return real(repo, *args, **kw)
    monkeypatch.setattr(sc, "git", says_yes)
    r = do_retire(sc, work, rows)
    assert r["ok"] is False and "did not read back" in r["why"] and rows == []
    assert "fix/dead" in heads(work) and "fix/dead" in heads(origin)


def test_a_retired_archive_is_deleted_only_after_its_keep_period(sc, repos):
    origin, work = repos
    g(work, "push", "-q", "origin", "HEAD:refs/retired/20260101/old/x",
      "HEAD:refs/retired/20261215/new/y")
    now = calendar.timegm((2026, 12, 16, 0, 0, 0))
    cfg, rows = dict(sc.DEFAULTS), []
    log = lambda e: rows.append(e) or True  # noqa: E731
    dry = sc.lane_retired(work, cfg, True, sc.Budget(120), log, now=now)
    assert dry["expired"] == ["refs/retired/20260101/old/x"] and rows == []
    assert len(g(origin, "for-each-ref", "refs/retired").splitlines()) == 2
    # The label is a day: half a day past the period is still inside it, a day and a half is not.
    mid = calendar.timegm((2026, 1, 31, 12, 0, 0))
    assert sc.lane_retired(work, cfg, True, sc.Budget(120), log, now=mid)["expired"] == []
    assert sc.lane_retired(work, cfg, True, sc.Budget(120), log, now=mid + DAYS)["expired"] == [
        "refs/retired/20260101/old/x"]
    res = sc.lane_retired(work, cfg, False, sc.Budget(120), log, now=now)
    assert res["expired"] == ["refs/retired/20260101/old/x"]
    assert g(origin, "for-each-ref", "--format=%(refname)", "refs/retired") == \
        "refs/retired/20261215/new/y"
    assert sc.lane_retired(work, dict(cfg, delete_remote_merged=False), False, sc.Budget(120),
                           lambda e: False, now=now + 90 * DAYS)["expired"] == []


# ── rounds: the stop comes back until the session's own work is settled ──────

MINE = {"kind": "branch", "where": "here", "name": "fix/mine", "sha": "0" * 40,
        "why": "not merged", "mine": "made", "todo": True, "ahead": 2, "on_origin": False,
        "pr": False}
SEEN = {"ok": True, "start": 0, "inputs": "", "commits": [], "note": ""}


def close2(sc, work, ledger, path="chat", dry=False, final=False, cfg=None):
    return sc.closeout(work, "bravo", "sid-rounds-0001", path, dry,
                       dict(sc.DEFAULTS, **(cfg or {})), session_agent="bravo", ledger=ledger,
                       ev=dict(SEEN), final=final)


def test_unfinished_work_of_its_own_sends_the_stop_round_again_then_to_the_user(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: {"left": 1, "items": [dict(MINE)]})
    ledger = tmp_path / "ledger.jsonl"
    r1 = close2(sc, work, ledger)
    text = sc.render(r1)
    assert r1["verdict"] == "RUN AGAIN" and r1["round"] == 1 and r1["needs"] == []
    assert text.splitlines()[-1] == "RUN AGAIN" and "round 1 of 4" in text
    assert "YOURS TO FINISH BEFORE THE STOP ENDS (1)" in text
    assert ("  a. branch fix/mine (2 commit(s) not on the default branch, not pushed, "
            "no open pull request)") in text
    assert "--agent bravo --retire <branch> --reason" in text
    assert "Ask nothing, offer nothing" not in text and "Kept:" not in text
    assert text.splitlines()[2] == "NEEDED BY USER BEFORE STOPPING: nothing"
    assert [close2(sc, work, ledger)["round"] for _ in range(2)] == [2, 3]
    r4 = close2(sc, work, ledger)
    text = sc.render(r4)
    assert r4["verdict"] == "DONE" and r4["round"] == 4 and len(r4["needs"]) == 1
    assert "fix/mine" in r4["needs"][0] and "did not finish it" in r4["needs"][0]
    assert text.startswith("#" * 64) and "NEEDED BY USER BEFORE STOPPING (1)" in text
    assert "RUN AGAIN" not in text and "YOURS TO FINISH" not in text
    assert "Ask nothing, offer nothing, start nothing." in text
    assert close2(sc, work, ledger)["round"] == 1       # a finished stop starts the count anew
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines()]
    assert [r["verdict"] for r in rows if r.get("action") == "closeout"] == \
        ["RUN AGAIN"] * 3 + ["DONE", "RUN AGAIN"]
    assert all(isinstance(r.get("epoch"), int) for r in rows)


def test_final_and_a_dry_run_never_ask_for_another_round_and_a_worker_does(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: {"left": 1, "items": [dict(MINE)]})
    ledger = tmp_path / "ledger.jsonl"
    assert [close2(sc, work, ledger, dry=True)["round"] for _ in range(3)] == [1, 1, 1]
    assert not ledger.exists()                           # a dry run is no round
    done = close2(sc, work, ledger, final=True)
    assert done["verdict"] == "DONE" and len(done["needs"]) == 1
    # A worker Body finishes its own leftovers in rounds, as every other stop does.
    worker = close2(sc, work, ledger, path="worker")
    text = sc.render(worker)
    assert worker["verdict"] == "RUN AGAIN" and worker["round"] == 1 and worker["needs"] == []
    assert [i["name"] for i in worker["todo"]] == ["fix/mine"]
    assert "ends merged into this checkout, which your" in text
    assert text.splitlines()[-1] == "RUN AGAIN" and "Kept:" not in text
    last = close2(sc, work, ledger, path="worker", final=True)
    assert last["verdict"] == "DONE" and last["round"] == 2
    assert "did not finish it. It is still on this box in" in last["needs"][0]
    assert "THE TIDY-UP IS DONE. Run the stop's remaining steps" in sc.render(last)


def test_an_old_unfinished_round_does_not_shorten_todays_stop(sc, tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    row = {"sid": "sid-rounds-0001", "lane": "run", "action": "closeout",
           "verdict": "RUN AGAIN", "ts": "2026-12-16T09:00:00",
           "review_mark": "2026-12-16T08:00:00", "reviewed": ["core/scripts/w.py"],
           "asked_review": {"core/scripts/x.py": "abc"}}
    now = time.time()
    ledger.write_text(json.dumps(dict(row, epoch=int(now) - 7 * HOURS)) + "\n", encoding="utf-8")
    assert sc.prior_rounds("sid-rounds-0001", ledger, now=now) == (0, {}, "", [])
    with open(ledger, "a", encoding="utf-8") as fh:
        fh.write("not json\n" + json.dumps(dict(row, sid="another", epoch=int(now))) + "\n")
        fh.write(json.dumps(dict(row, epoch=int(now) - 10)) + "\n")
    assert sc.prior_rounds("sid-rounds-0001", ledger, now=now) == (
        1, {"core/scripts/x.py": "abc"}, "2026-12-16T08:00:00", ["core/scripts/w.py"])
    assert sc.prior_rounds("", ledger, now=now) == (0, {}, "", [])
    assert sc.prior_rounds("sid-rounds-0001", tmp_path / "none.jsonl") == (0, {}, "", [])


def test_what_is_kept_is_itemized_by_reason_and_a_cut_waits_for_the_next_round(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    other = dict(MINE, name="fix/theirs", mine="", todo=False)
    cut = dict(other, name="fix/late", why=sc.CUTS[0])
    monkeypatch.setattr(sc, "lane_branches",
                        lambda *a, **k: {"left": 3, "cut": 1,
                                         "items": [dict(other), dict(other, name="b"), cut]})
    ledger = tmp_path / "ledger.jsonl"
    r1 = close2(sc, work, ledger)
    text = sc.render(r1)
    assert r1["verdict"] == "RUN AGAIN" and r1["cut"] == 1 and "YOURS TO FINISH" not in text
    assert ("Kept:    2 branch(es) and worktree(s) that are not this session's to finish: "
            "2 not merged") in text
    assert "Waiting: 1 more not reached this round" in text
    last = close2(sc, work, ledger, final=True)
    assert last["verdict"] == "DONE" and last["needs"] == []
    assert any("were not reached" in n for n in last["notes"])
    # A worker Body's stop goes round again for what was not reached, as any stop does.
    assert close2(sc, work, tmp_path / "w.jsonl", path="worker")["verdict"] == "RUN AGAIN"


# ── the review a stop lists and never waits for: the session's own code ──────

def test_only_real_code_counts_as_code_to_review(sc):
    yes = ["core/scripts/stop-closeout.py", "core/scripts/gates/x.sh", "mind_api/src/a/b.py",
           ".claude/skills/stop/SKILL.md"]
    no = ["core/scripts/tests/test_x.py", "core/scripts/test_x.py", "core/config/a.yaml",
          "world/scripts/x.py", ".claude/rules/x.md", "core/scripts/notes.md"]
    assert [sc._is_code(p) for p in yes] == [True] * 4
    assert [sc._is_code(p) for p in no] == [False] * 6


def test_the_review_asks_only_for_this_sessions_code_nobody_reviewed_as_it_stands(
        sc, repos, monkeypatch):
    _, work = repos
    (work / "core" / "scripts" / "tests").mkdir(parents=True)
    (work / "core" / "scripts" / "tests" / "test_x.py").write_text("t\n", encoding="utf-8")
    (work / "core" / "scripts" / "x.py").write_text("one\n", encoding="utf-8")
    g(work, "add", "core")
    g(work, "commit", "-q", "-m", "code")
    sha = g(work, "rev-parse", "HEAD")
    f, ev, cfg = "core/scripts/x.py", ev_for(commits=[sha[:9], "deadbeef12"]), dict(sc.DEFAULTS)
    recs = []
    monkeypatch.setattr(sc, "review_records", lambda repo, budget=None: recs)

    def pending(**kw):
        return sc.lane_review(work, ev, cfg, sc.Budget(60), **kw)["pending"]
    first = sc.lane_review(work, ev, cfg, sc.Budget(60))
    assert first["pending"] == [f] and list(first["asked"]) == [f]
    sig = first["asked"][f]
    recs.append({"files": [f], "time": "2026-12-16T08:00:00", "content_signatures": {f: sig}})
    assert pending() == []                              # reviewed exactly as it stands
    recs[0]["content_signatures"][f] = "an-older-text"
    assert pending() == [f]                             # changed since its review
    asked = {"asked": {f: "x"}, "asked_at": "2026-12-16T09:00:00"}
    assert pending(**asked) == [f]                      # that review predates the ask
    recs[0]["time"] = "2026-12-16T10:00:00"
    assert pending(**asked) == []                       # reviewed since the ask: fixes may follow
    assert sc.lane_review(work, ev_for(commits=["deadbeef12"]), cfg, sc.Budget(60))["pending"] == []
    # A commit that printed nothing is still found by the session line in its message.
    (work / "core" / "scripts" / "y.sh").write_text("two\n", encoding="utf-8")
    g(work, "add", "core")
    g(work, "commit", "-q", "-m", "more\n\nClaude-Session: https://example.invalid/s/01AB")
    quiet = dict(ev_for(), trailers=["https://example.invalid/s/01AB"])
    assert sc.lane_review(work, quiet, cfg, sc.Budget(60))["pending"] == ["core/scripts/y.sh"]
    assert sc.lane_review(work, dict(quiet, trailers=["https://example.invalid/s/01A"]), cfg,
                          sc.Budget(60))["pending"] == []
    monkeypatch.setattr(sc, "review_records", lambda repo, budget=None: None)
    blind = sc.lane_review(work, ev, cfg, sc.Budget(60))
    assert blind["pending"] == [] and "unreadable" in blind["note"]


def test_a_review_not_run_never_holds_the_stop_open_and_is_said_in_one_plain_line(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = []
    monkeypatch.setattr(sc, "lane_review", lambda repo, ev, cfg, budget, extra, asked, at, done:
                        seen.append((dict(asked), at, list(done))) or
                        {"pending": ["core/scripts/x.py"], "asked": {"core/scripts/x.py": "s1"},
                         "mark": "2026-12-16T08:00:00", "done": ["core/scripts/w.py"]})
    ledger = tmp_path / "ledger.jsonl"
    line = "Review:  optional, not run for 1 code file(s) this session changed: core/scripts/x.py"
    # The review is optional (owner, 2026-12-17): with nothing else open, round 1 is the last.
    only = close2(sc, work, tmp_path / "only.jsonl")
    text = sc.render(only)
    assert only["verdict"] == "DONE" and only["round"] == 1 and only["needs"] == []
    assert line in text and "RUN AGAIN" not in text and "YOURS TO FINISH" not in text
    assert "fresh-eyes-code" not in text
    assert text.splitlines()[2] == "NEEDED BY USER BEFORE STOPPING: nothing"
    # Beside work of the session's own it is still that one line, never a lettered item.
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: {"left": 1, "items": [dict(MINE)]})
    r1 = close2(sc, work, ledger)
    text = sc.render(r1)
    assert r1["verdict"] == "RUN AGAIN" and text.splitlines()[-1] == "RUN AGAIN"
    assert "YOURS TO FINISH BEFORE THE STOP ENDS (1)" in text and "  a. branch fix/mine" in text
    assert line in text and "review:" not in text and "fresh-eyes-code" not in text
    last = close2(sc, work, ledger, final=True)
    assert last["verdict"] == "DONE" and line in sc.render(last)
    assert len(last["needs"]) == 1 and "fix/mine" in last["needs"][0]
    assert seen[0] == ({}, "", []) and seen[1] == ({}, "", [])
    # The next round is told what was listed, the mark it was listed at, and what was reviewed.
    assert seen[2] == ({"core/scripts/x.py": "s1"}, "2026-12-16T08:00:00", ["core/scripts/w.py"])
    # Only a chat stop reviews. A Mind with no remote goes round like any other (2026-12-17).
    assert "review" not in close2(sc, work, ledger, path="runner")
    monkeypatch.setattr(sc, "lane_refs",
                        lambda *a, **k: {"ok": True, "pruned": 0, "local_only": True})
    assert close2(sc, work, tmp_path / "other.jsonl")["verdict"] == "RUN AGAIN"

# ── second review, 2026-12-16: naming is not making, a fetch is not a push ───

def test_a_branch_this_session_only_named_is_never_its_own(sc, repos):
    _, work = repos
    g(work, "branch", "fix")                             # a sibling session made these, just now
    g(work, "branch", "scripts")
    ev = ev_for(extra="git log fix\ngit commit -m 'this will fix the login bug'\n"
                      "git branch -d fix\ngit push origin main && ls core/scripts\n"
                      "git push origin main  # deploy to staging")
    assert sc._named(ev, "fix") and not sc._made_by(ev, "fix")
    assert sc._pushed_by(ev, "main")
    assert not sc._pushed_by(ev, "scripts") and not sc._pushed_by(ev, "staging")
    res = run_branches(sc, work, [], ev=ev, now=time.time())
    assert res["local_deleted"] == [] and {"fix", "scripts"} <= heads(work)
    assert item(res, "fix")["mine"] == "used"
    assert item(res, "fix")["why"] == "inside its idle period"
    for cmd in ("git checkout -b fix", "git switch -c fix", "git branch fix main",
                "git -C /r branch --track fix origin/main", "pr-flow.sh --branch=fix",
                'git worktree add ../w -b "fix"'):
        assert sc._made_by(ev_for(extra=cmd), "fix"), cmd
    for cmd in ("git branch -D fix", "git branch -m fix other", "merge branch fix into main",
                "git checkout fix", "git switch -c fix-2"):
        assert not sc._made_by(ev_for(extra=cmd), "fix"), cmd


def clone_of(origin, tmp_path, name="other"):
    other = tmp_path / name
    subprocess.run([GIT, "clone", "-q", str(origin), str(other)], check=True,
                   capture_output=True)
    return other


def test_a_copy_of_someone_elses_branch_is_not_made_here_whatever_it_was_copied_from(
        sc, repos, tmp_path):
    origin, work = repos
    other = clone_of(origin, tmp_path)
    g(other, "switch", "-q", "-c", "feat/theirs")
    commit(other, "theirs.txt")
    g(other, "push", "-q", "origin", "feat/theirs")
    g(work, "fetch", "-q", "origin", "feat/theirs")
    g(work, "switch", "-q", "-c", "feat/theirs", "FETCH_HEAD")
    g(work, "switch", "-q", "main")
    g(work, "fetch", "-q", "origin")
    ev = ev_for("feat/theirs", extra="git push origin feat/theirs")
    assert sc._made_by(ev, "feat/theirs") and sc._pushed_by(ev, "feat/theirs")
    assert not sc._pushed_here(work, ev, "feat/theirs")
    res = run_branches(sc, work, [], ev=ev, now=time.time())
    assert item(res, "feat/theirs")["mine"] == "used"
    assert not any(i["todo"] or i["mine"] == "made" for i in res["items"])
    r = do_retire(sc, work, [], name="feat/theirs", ev=ev)
    assert r["ok"] is False and "did not make" in r["why"]
    assert "feat/theirs" in heads(work) and "feat/theirs" in heads(origin)


def test_retire_leaves_a_same_named_branch_somebody_else_pushed(sc, repos, tmp_path):
    origin, work = repos
    g(work, "switch", "-q", "-c", "fix/clash")
    commit(work, "mine.txt")
    g(work, "switch", "-q", "main")
    other = clone_of(origin, tmp_path)
    g(other, "switch", "-q", "-c", "fix/clash")
    theirs = commit(other, "theirs.txt")
    g(other, "push", "-q", "origin", "fix/clash")
    rows = []
    r = do_retire(sc, work, rows, name="fix/clash")
    assert r["ok"] is False and "somebody else's" in r["why"]
    assert g(origin, "rev-parse", "refs/heads/fix/clash") == theirs and "fix/clash" in heads(work)
    assert not [e for e in rows if e.get("action") == "delete"]


def test_retire_names_both_archives_when_origin_and_this_box_hold_different_tips(sc, repos):
    _, work = repos
    pushed = dead_branch(work)
    g(work, "switch", "-q", "fix/dead")
    local = commit(work, "more.txt")
    g(work, "switch", "-q", "main")
    r = do_retire(sc, work, [])
    assert r["ok"], r
    assert r["refs"] == ["refs/retired/20261216/fix/dead", "refs/retired/20261216/fix/dead.origin"]
    for cmd in r["restore"].split(" && "):
        g(work, *cmd.split()[1:])
    assert g(work, "rev-parse", "fix/dead") == local
    assert g(work, "rev-parse", "fix/dead.origin") == pushed


def test_a_worktree_this_session_only_looked_into_keeps_its_idle_wait(sc, repos, tmp_path):
    _, work = repos
    path = (tmp_path / "wt-sibling").as_posix()
    g(work, "worktree", "add", "-q", path, "-b", "wt/sibling")
    ev = ev_for(extra="git -C %s status\nls %s" % (path, path))
    res = run_worktrees(sc, work, [], ev=ev, now=time.time())
    assert res["removed"] == [] and Path(path).is_dir()
    assert res["items"][0]["mine"] == "" and res["items"][0]["why"].startswith("used in the last")


def test_a_worktree_this_session_made_whose_work_landed_by_another_commit_is_removed(
        sc, repos, tmp_path):
    _, work = repos
    mine, theirs = [(tmp_path / n).as_posix() for n in ("wt-sq", "wt-sq-theirs")]
    g(work, "worktree", "add", "-q", mine, "-b", "wt/sq")
    commit(mine, "a.txt", "A\n")
    g(work, "worktree", "add", "-q", theirs, "-b", "wt/sq-theirs", "wt/sq")
    commit(work, "a.txt", "A\n", msg="the same change, landed as one new commit")
    g(work, "push", "-q", "origin", "main")
    ev = ev_for(extra="git worktree add %s -b wt/sq" % mine)
    res = run_worktrees(sc, work, [], ev=ev)
    assert [Path(p).name for p in res["removed"]] == ["wt-sq"]
    why = {Path(i["name"]).name: i["why"] for i in res["items"]}
    assert why["wt-sq-theirs"].startswith("its HEAD or reflog names a commit")


def test_branches_not_judged_for_lack_of_time_are_counted_as_not_reached(sc, repos):
    _, work = repos
    g(work, "branch", "fix/mine")
    res = sc.lane_branches(work, dict(sc.DEFAULTS), False, sc.Budget(1), lambda e: True,
                           open_goals=(set(), ""), pr_refs=lambda: set(), ev=ev_for("fix/mine"))
    assert res["cut"] == 1 and item(res, "fix/mine")["why"] == sc.CUTS[2]
    assert "fix/mine" in heads(work)


def test_the_rounds_end_when_they_cannot_be_counted(sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: {"left": 1, "items": [dict(MINE)]})
    cfg = dict(sc.DEFAULTS)
    nosid = sc.closeout(work, "bravo", "", "chat", False, cfg, session_agent="bravo",
                        ledger=tmp_path / "l.jsonl", ev=dict(SEEN))
    assert nosid["verdict"] == "DONE" and "fix/mine" in " ".join(nosid["needs"])
    blocked = sc.closeout(work, "bravo", "sid-rounds-0001", "chat", False, cfg,
                          log=lambda e: False, session_agent="bravo",
                          ledger=tmp_path / "l2.jsonl", ev=dict(SEEN))
    assert blocked["verdict"] == "DONE" and "fix/mine" in " ".join(blocked["needs"])
    assert any("ledger could not be written" in n for n in blocked["notes"])
    assert "RUN AGAIN" not in sc.render(blocked)


def test_a_record_that_breaks_its_reader_makes_nothing_this_sessions_and_the_stop_goes_on(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    path = tmp_path / "rec.jsonl"
    path.write_text(json.dumps({"timestamp": "2026-12-16T10:00:00.000Z", "message": {"content": [
        {"type": "tool_use", "input": {"command": "git switch -c fix/mine"}}]}}) + "\n",
        encoding="utf-8")
    assert sc.session_evidence("abcd1234-0000", transcript=path)["ok"] is True

    def boom(*a, **k):
        raise RecursionError("too deep")
    monkeypatch.setattr(sc, "_strings", boom)
    ev = sc.session_evidence("abcd1234-0000", transcript=path)
    assert ev["ok"] is False and "could not be read" in ev["note"]
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "session_evidence", boom)
    res = sc.closeout(work, "bravo", "sid-rounds-0001", "chat", True, dict(sc.DEFAULTS),
                      session_agent="bravo", ledger=tmp_path / "l.jsonl")
    assert res["verdict"] == "DONE"


def test_a_file_reviewed_in_an_earlier_round_stays_reviewed_and_an_old_commit_is_not_its_own(
        sc, repos, monkeypatch):
    _, work = repos
    (work / "core" / "scripts").mkdir(parents=True)
    for n in ("a.py", "b.py"):
        (work / "core" / "scripts" / n).write_text(n + "\n", encoding="utf-8")
    g(work, "add", "core")
    g(work, "commit", "-q", "-m", "code")
    a, b = "core/scripts/a.py", "core/scripts/b.py"
    cfg, ev = dict(sc.DEFAULTS, review_max_files=1), ev_for(commits=[g(work, "rev-parse", "HEAD")])
    recs = [{"files": [a], "time": "2026-12-16T08:00:00", "content_signatures": {a: "older"}}]
    monkeypatch.setattr(sc, "review_records", lambda repo, budget=None: recs)

    def review(**kw):
        return sc.lane_review(work, ev, cfg, sc.Budget(60), **kw)
    r1 = review()
    assert r1["pending"] == [a] and r1["mark"] == "2026-12-16T08:00:00" and r1["done"] == []
    # The stale review that was there when the stop asked is not a review since it asked.
    assert review(asked=r1["asked"], asked_at=r1["mark"])["pending"] == [a]
    recs[0] = {"files": [a], "time": "2026-12-16T08:30:00"}    # a is reviewed, and fixed
    r2 = review(asked=r1["asked"], asked_at=r1["mark"])
    assert r2["pending"] == [b] and r2["done"] == [a]
    recs[0] = {"files": [b], "time": "2026-12-16T09:00:00"}    # the next review replaces the record
    asked = dict(r1["asked"], **r2["asked"])
    assert review(asked=asked, asked_at=r1["mark"])["pending"] == [a]
    r3 = review(asked=asked, asked_at=r1["mark"], done=r2["done"])
    assert r3["pending"] == [] and r3["done"] == [a, b]
    # A commit the record reports but that is older than the session is one it only read about.
    late = dict(ev, start=time.time() + 3600)
    assert sc.lane_review(work, late, cfg, sc.Budget(60))["pending"] == []



# ── a worker Body's stop: its own work ends in its own checkout ──────────────

def test_a_worker_may_retire_its_own_dead_branch(sc, repos):
    origin, work = repos
    dead_branch(work)
    r = do_retire(sc, work, [], path="worker")
    assert r["ok"], r
    assert "fix/dead" not in heads(work) and "fix/dead" not in heads(origin)


def test_a_workers_own_branch_is_finished_once_its_checkout_holds_it(sc, repos):
    _, work = repos
    g(work, "switch", "-q", "-c", "fix/mine")
    commit(work, "m.txt")
    g(work, "switch", "-q", "main")
    ev = ev_for("fix/mine")
    assert item(run_branches(sc, work, [], ev=ev, handed=("HEAD",)), "fix/mine")["todo"] is True
    g(work, "merge", "-q", "--no-ff", "-m", "take fix/mine", "fix/mine")
    # Not on origin's default branch: a chat or runner stop still owes it a landing.
    assert item(run_branches(sc, work, [], ev=ev), "fix/mine")["todo"] is True
    # Somebody else's branch in the same state is left alone, whatever the checkout holds.
    assert run_branches(sc, work, [], ev=ev_for(), handed=("HEAD",))["local_deleted"] == []
    out = run_branches(sc, work, [], ev=ev, handed=("HEAD",))
    assert out["local_deleted"] == ["fix/mine"] and "fix/mine" not in heads(work)


def test_a_worker_deletes_on_origin_only_its_own_push_and_only_once_the_carrier_holds_it(
        sc, repos):
    origin, work = repos
    push_branch(work, "old-feature")                     # merged, and not this session's
    g(work, "switch", "-q", "-c", "fix/mine")
    commit(work, "m.txt")
    g(work, "push", "-q", "origin", "fix/mine")
    g(work, "switch", "-q", "main")
    g(work, "merge", "-q", "--no-ff", "-m", "take fix/mine", "fix/mine")
    own = dict(cfg={"delete_remote_merged": "own"}, handed=("HEAD",),
               ev=ev_for("fix/mine", extra="git push origin fix/mine"))
    late = time.time() + 30 * DAYS
    r1 = run_branches(sc, work, [], now=late, **own)
    assert r1["local_deleted"] == ["fix/mine"] and r1["remote_deleted"] == []
    mine = item(r1, "fix/mine")
    assert mine["where"] == "origin" and mine["todo"] is True
    assert item(r1, "old-feature")["why"] == sc.NOT_OURS
    assert item(r1, "old-feature")["todo"] is False
    r2 = run_branches(sc, work, [], now=late, sent=("HEAD",), **own)
    assert r2["remote_deleted"] == ["fix/mine"]
    assert heads(origin) == {"main", "old-feature"}


def test_a_workers_own_worktree_goes_once_its_checkout_holds_its_commits(sc, repos, tmp_path):
    _, work = repos
    wt = tmp_path / "wt-mine"
    g(work, "worktree", "add", "-q", str(wt), "-b", "wt/mine")
    commit(wt, "w.txt")
    ev = ev_for(extra="git worktree add %s -b wt/mine" % wt.as_posix())
    kept = run_worktrees(sc, work, [], ev=ev, handed=("HEAD",))
    assert kept["removed"] == [] and kept["items"][0]["todo"] is True
    g(work, "merge", "-q", "--no-ff", "-m", "take wt/mine", "wt/mine")
    assert run_worktrees(sc, work, [], ev=ev)["removed"] == []     # not a worker: not landed
    assert run_worktrees(sc, work, [], ev=ev_for(), handed=("HEAD",))["removed"] == []
    out = run_worktrees(sc, work, [], ev=ev, handed=("HEAD",))
    assert len(out["removed"]) == 1 and not wt.exists()


def test_the_carrier_ref_is_read_from_origin_and_a_drained_one_from_the_push_marker(sc, repos):
    origin, work = repos
    ref = "refs/workers/bravo/sid-9"

    def car(sid="sid-9"):
        return sc.lane_carrier(work, "bravo", sid, sc.Budget(60))
    # Nothing here that origin's default branch does not hold: nothing is owed.
    assert car() == {"ref": ref, "published": True, "held": True, "ahead": 0, "note": ""}
    commit(work, "w.txt")
    c = car()
    assert (c["published"], c["held"], c["ahead"]) == (False, False, 1)
    g(work, "push", "-q", "origin", "HEAD:%s" % ref)
    assert (car()["published"], car()["held"]) == (True, True)
    head = commit(work, "w2.txt")
    assert (car()["published"], car()["ahead"]) == (False, 1)
    # The reducer deletes a ref it merged; the push that fed it left a marker for this commit.
    g(work, "push", "-q", "origin", ":%s" % ref)
    marker = Path(g(work, "rev-parse", "--absolute-git-dir")) / "iteration-push-worker-published"
    marker.write_text("%s sid-other\n" % head, encoding="utf-8")
    assert car()["published"] is False
    marker.write_text("%s sid-9\n" % head, encoding="utf-8")
    c = car()
    assert (c["published"], c["held"]) == (True, False)
    commit(work, "w3.txt")                               # the marker names an older commit
    assert car()["published"] is False
    assert car(sid="")["published"] is None and car(sid="")["note"]
    g(work, "remote", "set-url", "origin", str(origin) + "-gone")
    c = car()
    assert c["published"] is None and "did not answer" in c["note"]


def test_a_worker_stop_goes_round_until_its_checkout_is_on_its_carrier_ref(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = {}
    monkeypatch.setattr(sc, "lane_branches",
                        lambda *a, **k: seen.update(sent=k.get("sent")) or {"left": 0})
    commit(work, "unit.txt")
    ledger = tmp_path / "ledger.jsonl"
    r1 = close2(sc, work, ledger, path="worker")
    text = sc.render(r1)
    assert r1["verdict"] == "RUN AGAIN" and seen == {"sent": ()}
    assert [i["kind"] for i in r1["todo"]] == ["carrier"]
    assert ("  a. this checkout: 1 commit(s) are not on your carrier ref "
            "refs/workers/bravo/sid-rounds-0001") in text
    assert "Run: bash core/scripts/iteration-push.sh --push-worker-ref" in text
    last = close2(sc, work, tmp_path / "other.jsonl", path="worker", final=True)
    assert last["verdict"] == "DONE" and "are NOT on its carrier ref" in last["needs"][0]
    g(work, "push", "-q", "origin", "HEAD:refs/workers/bravo/sid-rounds-0001")
    r2 = close2(sc, work, ledger, path="worker")
    assert r2["verdict"] == "DONE" and r2["round"] == 2 and r2["needs"] == []
    assert seen == {"sent": ("HEAD",)}
    assert "carrier" not in close2(sc, work, tmp_path / "chat.jsonl")   # a chat stop reads none


def test_the_main_checkout_left_on_its_own_branch_is_its_to_switch_back(sc, repos):
    _, work = repos
    g(work, "switch", "-q", "-c", "fix/mine")
    it = item(run_branches(sc, work, [], ev=ev_for("fix/mine")), "fix/mine")
    assert it["todo"] is True and it["on_main"] is True
    assert "switch it back to the default branch" in sc._describe(it)
    g(work, "switch", "-q", "main")
    assert run_branches(sc, work, [], ev=ev_for("fix/mine"))["local_deleted"] == ["fix/mine"]
    # Somebody else's branch checked out here is nobody's item to finish.
    g(work, "switch", "-q", "-c", "fix/theirs")
    assert item(run_branches(sc, work, [], ev=ev_for()), "fix/theirs")["todo"] is False


# ── the other repos this session worked in ───────────────────────────────────

def sibling(tmp_path, name="widget-repo"):
    """Another repo on this box: its own bare origin, and a clone whose folder is name."""
    origin, work = tmp_path / (name + "-origin.git"), tmp_path / name
    subprocess.run([GIT, "init", "-q", "--bare", "-b", "main", str(origin)], check=True,
                   capture_output=True)
    subprocess.run([GIT, "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)
    g(work, "symbolic-ref", "HEAD", "refs/heads/main")
    g(work, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (work / "README.md").write_text("one\n", encoding="utf-8")
    g(work, "add", "README.md")
    g(work, "commit", "-q", "-m", "one")
    g(work, "push", "-q", "-u", "origin", "main")
    g(work, "remote", "set-head", "origin", "main")
    return origin, work


def ev_sib(*lines, edits=(), commits=()):
    """A record whose commands were lines and whose edit tools named the paths in edits."""
    return {"ok": True, "start": time.time() - 60, "note": "", "inputs": "\n".join(lines),
            "commits": list(commits), "text": "\n".join(list(lines) + list(edits)),
            "edits": "\n".join(edits).replace("\\", "/")}


def run_siblings(sc, cands, ev, rows=None, dry=False, budget=None):
    rows = [] if rows is None else rows
    return sc.lane_siblings(cands, ev, dict(sc.DEFAULTS), dry, budget or sc.Budget(300),
                            lambda e: rows.append(e) or True, pr_refs=lambda: set(),
                            now=time.time() + 100 * HOURS)


def test_the_record_keeps_what_the_session_changed_apart_from_what_it_only_read(sc, tmp_path):
    rows = [
        {"type": "user", "timestamp": "2026-12-16T10:00:00.123Z", "message": {"content": "hi"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit",
             "input": {"file_path": "C:\\code\\widget-repo\\src\\a.py", "old_string": "x",
                       "new_string": "y"}},
            {"type": "tool_use", "name": "Bash",
             "input": {"command": "cat /code/widget-repo/src/b.py\n"
                                  "echo hi > /code/widget-repo/notes.txt\n"
                                  "cd /code/widget-repo && sed -i s/x/y/ docs/d.md"}},
            {"type": "tool_use", "name": "Read",
             "input": {"file_path": "/code/widget-repo/src/c.py"}}]}},
    ]
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    ev = sc.session_evidence("any", transcript=path)
    assert ev["ok"]
    # A folder name is matched whole: a part of one is another repo.
    assert sc._said(ev, "widget-repo") and not sc._said(ev, "widget") and not sc._said(ev, "repo")
    paths = ("src/a.py", "notes.txt", "docs/d.md", "src/b.py", "src/c.py")
    assert [sc._edited(ev, "widget-repo", p) for p in paths] == [True, True, True, False, False]
    # The same path in another repo, and a root file a deeper path only ends like, are not it.
    assert not sc._edited(ev, "gadget-repo", "src/a.py")
    assert not sc._edited(ev, "widget-repo", "a.py") and not sc._edited(ev, "widget-repo", "d.md")
    assert not sc._edited(dict(ev, ok=False), "widget-repo", "src/a.py")


def test_a_repo_the_session_never_named_is_not_opened(sc, tmp_path):
    _, sib = sibling(tmp_path)
    g(sib, "switch", "-q", "-c", "fix/mine")
    commit(sib, "a.txt")
    g(sib, "switch", "-q", "main")
    (sib / "loose.txt").write_text("x\n", encoding="utf-8")
    ev = ev_sib("git -C /x/another-repo switch -c fix/mine", edits=["/x/another-repo/loose.txt"])
    out = run_siblings(sc, [sib], ev)
    assert out["repos"] == [] and out["items"] == []
    # A longer folder name that only contains this one is another repo.
    ev = ev_sib("git -C /x/widget-repo-2 switch -c fix/mine")
    assert run_siblings(sc, [sib], ev)["repos"] == []
    named = ev_sib("git -C %s switch -c fix/mine" % sib.as_posix())
    assert run_siblings(sc, [sib], dict(named, ok=False))["repos"] == []
    assert run_siblings(sc, [sib], named)["repos"] == ["widget-repo"]


def test_in_another_repo_its_own_finished_branch_goes_and_nobody_elses_is_listed(sc, tmp_path):
    _, sib = sibling(tmp_path)
    g(sib, "branch", "feat/done")                        # this session's, nothing left on it
    g(sib, "branch", "team/landed")                      # merged as well, somebody else's
    g(sib, "branch", "develop")                          # a name no stop ever deletes
    g(sib, "switch", "-q", "-c", "team/wip")
    commit(sib, "w.txt")
    g(sib, "switch", "-q", "main")
    ev = ev_sib("git -C %s branch feat/done" % sib.as_posix(),
                "git -C %s branch develop" % sib.as_posix())
    dry = run_siblings(sc, [sib], ev, dry=True)
    assert dry["local_deleted"] == ["widget-repo: feat/done"] and "feat/done" in heads(sib)
    rows = []
    out = run_siblings(sc, [sib], ev, rows)
    assert out["repos"] == ["widget-repo"] and out["local_deleted"] == ["widget-repo: feat/done"]
    assert out["items"] == [] and out["note"] == ""
    assert heads(sib) == {"main", "team/landed", "team/wip", "develop"}
    assert [r.get("repo") for r in rows if r.get("lane") == "local-branch"] == ["widget-repo"]


def test_in_another_repo_a_branch_older_than_the_session_stays_though_its_name_was_typed(
        sc, tmp_path):
    _, sib = sibling(tmp_path)
    g(sib, "branch", "feat/old")                         # merged, and there before the session
    ev = ev_sib("git -C %s branch feat/old" % sib.as_posix())
    ev["start"] = time.time() + 60
    out = run_siblings(sc, [sib], ev)
    assert out["local_deleted"] == [] and "feat/old" in heads(sib) and out["items"] == []


def test_in_another_repo_what_it_left_unfinished_is_its_to_finish(sc, tmp_path):
    _, sib = sibling(tmp_path)
    g(sib, "switch", "-q", "-c", "fix/mine")
    commit(sib, "m.txt")
    g(sib, "switch", "-q", "main")
    sha = commit(sib, "direct.txt")                      # committed on main, never pushed
    (sib / "src").mkdir()
    (sib / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (sib / "seen.txt").write_text("s\n", encoding="utf-8")
    (sib / "README.md").write_text("changed by somebody else\n", encoding="utf-8")
    ev = ev_sib("git -C %s switch -c fix/mine" % sib.as_posix(),
                "cat %s/seen.txt" % sib.as_posix(),
                edits=[str(sib / "src" / "a.py")], commits=[sha[:9], "0123abc"])
    out = run_siblings(sc, [sib], ev)
    by = {i["kind"]: i for i in out["items"]}
    assert set(by) == {"files", "branch", "commits"} and len(out["items"]) == 3
    assert all(i["todo"] and i["repo"] == "widget-repo" and i["path"] == sib.as_posix()
               for i in out["items"])
    assert by["files"]["files"] == ["src/a.py"] and by["files"]["count"] == 1
    assert by["branch"]["name"] == "fix/mine"
    assert (by["commits"]["name"], by["commits"]["count"], by["commits"]["sha"]) == ("main", 1, sha)
    assert "fix/mine" in heads(sib) and (sib / "src" / "a.py").exists()
    # A commit the record reports that is older than the session is one it only read about.
    old = dict(ev, start=time.time() + 3600)
    assert "commits" not in {i["kind"] for i in run_siblings(sc, [sib], old)["items"]}
    # Pushed and committed, they are nobody's to finish any more.
    g(sib, "push", "-q", "origin", "main")
    g(sib, "add", "src/a.py")
    g(sib, "commit", "-q", "-m", "a")
    g(sib, "push", "-q", "origin", "main")
    assert [i["kind"] for i in run_siblings(sc, [sib], ev)["items"]] == ["branch"]
    # A file it removed and did not commit is a change of its own too.
    (sib / "direct.txt").unlink()
    gone = dict(ev, edits="rm %s/direct.txt" % sib.as_posix())
    assert [i["files"] for i in run_siblings(sc, [sib], gone)["items"] if i["kind"] == "files"] \
        == [["direct.txt"]]


def test_in_another_repo_only_its_own_worktree_is_removed_and_no_record_is_pruned(sc, tmp_path):
    _, sib = sibling(tmp_path)
    mine, theirs, gone = (tmp_path / n for n in ("wt-mine", "wt-theirs", "wt-gone"))
    for p in (mine, theirs, gone):
        g(sib, "worktree", "add", "-q", "--detach", str(p), "main")
    shutil.rmtree(gone)
    ev = ev_sib("git -C %s worktree add --detach %s main" % (sib.as_posix(), mine.as_posix()))
    rows = []
    out = run_siblings(sc, [sib], ev, rows)
    assert len(out["removed"]) == 1 and out["removed"][0].startswith("widget-repo: ")
    assert not mine.exists() and theirs.exists() and out["items"] == []
    assert "prunable" in g(sib, "worktree", "list", "--porcelain")
    assert {r.get("repo") for r in rows if r.get("lane") == "worktree"} == {"widget-repo"}
    # One with a file left in it stays, and is its maker's to finish.
    g(sib, "worktree", "add", "-q", "--detach", str(mine), "main")
    (mine / "left.txt").write_text("x\n", encoding="utf-8")
    again = run_siblings(sc, [sib], ev)
    assert again["removed"] == [] and mine.exists()
    assert [(i["kind"], i["todo"], i["repo"]) for i in again["items"]] == \
        [("worktree", True, "widget-repo")]


def test_a_repo_not_reached_in_time_is_said_so_and_never_called_clean(sc, tmp_path):
    _, sib = sibling(tmp_path)
    out = run_siblings(sc, [sib], ev_sib("ls %s" % sib.as_posix()), budget=sc.Budget(30))
    assert out["repos"] == []
    assert [(i["kind"], i["why"], i["todo"]) for i in out["items"]] == \
        [("repo", sc.CUTS[2], False)]


def test_only_main_checkouts_of_other_repos_are_candidates(sc, monkeypatch, tmp_path):
    a, b = tmp_path / "repo-a", tmp_path / "wt-b"
    (a / ".git").mkdir(parents=True)
    b.mkdir()
    (b / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")

    class Hyg:
        answer = ([sc.PROJECT_ROOT, a, b], None)

        def enumerate_repos(self, root):
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
    hyg = Hyg()
    monkeypatch.setattr(sc, "_hygiene", lambda: hyg)
    assert sc.sibling_candidates() == [a]                # a linked worktree is no candidate
    hyg.answer = ([sc.PROJECT_ROOT], "enumerated 0 product repos -- this is NOT an all-clear")
    assert sc.sibling_candidates() == []
    hyg.answer = ([sc.PROJECT_ROOT], "product-repo-freshness --list failed rc=1: boom")
    assert sc.sibling_candidates() is None               # unread is never an empty roster
    hyg.answer = RuntimeError("boom")
    assert sc.sibling_candidates() is None
    assert sc._other_repos() == []                       # a test run never opens the real ones


def test_a_stop_reads_the_other_repos_only_when_its_record_was_read(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    calls = []
    where = {"repo": "widget-repo", "path": "/x/widget-repo"}
    files = dict(where, kind="files", where="here", name="uncommitted files", files=["src/a.py"],
                 count=1, why="not committed", mine="made", todo=True)
    monkeypatch.setattr(sc, "lane_siblings", lambda cands, ev, *a, **k: calls.append(cands) or {
        "repos": ["widget-repo"], "items": [dict(files), dict(MINE, **where)],
        "local_deleted": ["widget-repo: feat/done"], "remote_deleted": [], "removed": [],
        "note": ""})

    def go(**kw):
        return sc.closeout(work, "bravo", "sid-rounds-0001", "chat", False,
                           dict(sc.DEFAULTS, **kw.pop("cfg", {})), session_agent="bravo",
                           ledger=tmp_path / "l.jsonl", **kw)
    r = go(ev=dict(SEEN), siblings=["/x/widget-repo"])
    text = sc.render(r)
    assert calls == [["/x/widget-repo"]] and r["verdict"] == "RUN AGAIN" and len(r["todo"]) == 2
    assert "  a. 1 file(s) you changed in widget-repo and did not commit: src/a.py" in text
    assert "  b. branch fix/mine in widget-repo (" in text
    assert "    for a branch in another repo, add: --in <repo>" in text
    assert "A change in another repo ends committed and on that repo's origin" in text
    assert ("1 finished branch(es) and worktree(s) of this session's own in other repos "
            "deleted") in text
    assert "Others:  read for this session's own leftovers: widget-repo" in text
    assert "Kept:" not in text                           # another repo lists nothing it keeps
    last = go(ev=dict(SEEN), siblings=["/x/widget-repo"], final=True)
    assert last["needs"][0] == ("This session changed 1 file(s) in /x/widget-repo and did not "
                                "commit them: src/a.py. They are still on this box, uncommitted.")
    assert "on this box in /x/widget-repo" in last["needs"][1]
    for kw in (dict(ev={"ok": False, "note": "unread"}, siblings=["/x"]),
               dict(ev=dict(SEEN), siblings=[]), dict(ev=dict(SEEN)),
               dict(ev=dict(SEEN), siblings=["/x"], cfg={"sibling_repos": False})):
        go(**kw)
    assert len(calls) == 2
    monkeypatch.setattr(sc, "_other_repos", lambda: None)
    assert any("could not be listed" in n for n in go(ev=dict(SEEN))["notes"])
    assert len(calls) == 2


def test_the_other_repos_lane_deletes_nothing_while_the_stops_own_code_is_uncommitted(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    seen = []
    monkeypatch.setattr(sc, "lane_siblings", lambda cands, ev, cfg, dry, *a, **k: seen.append(
        dry) or {"repos": ["widget-repo"], "items": [], "remote_deleted": [], "removed": [],
                 "local_deleted": ["widget-repo: feat/done"], "note": ""})
    (work / "core" / "scripts").mkdir(parents=True)
    commit(work, "core/scripts/stop-closeout.py", "print('one')\n")

    def go():
        return sc.closeout(work, "bravo", "sid-held-0002", "chat", False, dict(sc.DEFAULTS),
                           session_agent="bravo", ledger=tmp_path / "l.jsonl", ev=dict(SEEN),
                           siblings=["/x/widget-repo"])
    assert "would be deleted" not in sc.render(go()) and seen == [False]
    (work / "core" / "scripts" / "stop-closeout.py").write_text("print('two')\n",
                                                                 encoding="utf-8")
    text = sc.render(go())
    assert seen == [False, True]
    assert ("1 finished branch(es) and worktree(s) of this session's own in other repos "
            "would be deleted") in text


def test_every_kind_of_leftover_reads_as_one_plain_line(sc):
    where = {"repo": "widget-repo", "path": "/x/widget-repo"}
    f = dict(where, kind="files", files=["a.py", "b.py"], count=5)
    c = dict(where, kind="commits", name="main", count=2, sha="1234567890abcdef")
    k = {"kind": "carrier", "name": "refs/workers/bravo/s1", "ahead": 3}
    b = dict(MINE, **where)
    assert sc._describe(f) == ("5 file(s) you changed in widget-repo and did not commit: "
                               "a.py, b.py and 3 more")
    assert sc._describe(c) == ("2 commit(s) of yours on branch main in widget-repo that origin "
                               "does not hold (newest 1234567890)")
    assert sc._describe(k) == ("this checkout: 3 commit(s) are not on your carrier ref "
                               "refs/workers/bravo/s1")
    assert sc._describe(b).startswith("branch fix/mine in widget-repo (")
    assert sc._describe(dict(MINE)).startswith("branch fix/mine (")
    assert "on this box in /x/widget-repo" in sc._left_behind(b, "/x/home")
    assert "on this box in /x/home" in sc._left_behind(dict(MINE), "/x/home")
    assert "on branch main in /x/widget-repo that origin does not hold" in sc._left_behind(
        c, "/x/home")
    assert "iteration-push.sh --push-worker-ref" in sc._left_behind(k, "/x/home")


def test_a_retire_in_another_repo_archives_there_and_is_posted_from_this_one(
        sc, repos, tmp_path):
    _, work = repos
    origin, sib = sibling(tmp_path)
    sha = dead_branch(sib)
    rows = []
    r = sc.retire(sib, "sid-12345678", "worker", "fix/dead", "superseded by another approach",
                  dict(sc.DEFAULTS), lambda e: rows.append(e) or True, ev=ev_for("fix/dead"),
                  pr_refs=lambda: set(), today="20261216", agent="bravo",
                  record=lambda *a: rows.append({"lane": "board", "args": a}) or True,
                  home=work, label="widget-repo")
    assert r["ok"], r
    assert "fix/dead" not in heads(sib) and "fix/dead" not in heads(origin)
    said = [e for e in rows if e.get("lane") == "board"][0]["args"]
    assert said[0] == work and said[2] == "fix/dead in widget-repo" and said[3] == sha


def test_retire_in_another_repo_goes_by_its_folder_name_and_refuses_an_unknown_one(
        sc, repos, monkeypatch, tmp_path, capsys):
    _, work = repos
    _, sib = sibling(tmp_path)
    got = {}
    monkeypatch.setattr(sc, "sibling_candidates", lambda: [sib])
    monkeypatch.setattr(sc, "retire", lambda repo, sid, path, name, reason, cfg, log, **k:
                        got.update(repo=repo, name=name, **k)
                        or {"ok": True, "refs": ["refs/retired/x"], "restore": "git fetch"})
    argv = ["--agent", "bravo", "--sid", "sid-1", "--repo", str(work), "--retire", "fix/dead",
            "--reason", "superseded by another approach"]
    assert sc.main(argv + ["--in", "widget-repo"]) == 0
    assert (got["repo"], got["label"], got["home"], got["name"]) == \
        (sib, "widget-repo", work, "fix/dead")
    got.clear()
    assert sc.main(argv + ["--in", "gadget-repo"]) == 2 and got == {}
    assert "retire REFUSED: gadget-repo is not the folder name" in capsys.readouterr().out
    monkeypatch.setattr(sc, "sibling_candidates", lambda: None)
    assert sc.main(argv + ["--in", "widget-repo"]) == 2 and got == {}
    assert sc.main(argv) == 0 and (got["repo"], got["label"]) == (work, "")


# ── a stop on a checkout other sessions share (the first real stop, 2026-12-16) ──────────────

def test_a_worker_told_to_go_round_is_told_to_hold_the_steps_that_close_its_body(
        sc, repos, monkeypatch, tmp_path):
    _, work = repos
    quiet_lanes(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_branches", lambda *a, **k: {"left": 1, "items": [dict(MINE)]})
    hold = "Do not run the stop's later steps yet: closing this Body cannot be undone."
    text = sc.render(close2(sc, work, tmp_path / "w.jsonl", path="worker"))
    assert text.splitlines()[-2:] == [hold, "RUN AGAIN"]
    chat = sc.render(close2(sc, work, tmp_path / "c.jsonl"))
    assert chat.endswith("RUN AGAIN") and hold not in chat


# ── a Mind with no remote, and a chat stop that publishes every commit of its own ──

@pytest.fixture
def solo(tmp_path):
    """A repo with no origin remote: a Mind that lives on one box and on no host."""
    work = tmp_path / "solo"
    subprocess.run([GIT, "init", "-q", "-b", "main", str(work)], check=True, capture_output=True)
    g(work, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (work / ".gitignore").write_text("__pycache__/\n.env\n", encoding="utf-8")
    g(work, "add", ".gitignore")
    g(work, "commit", "-q", "-m", "one")
    return work


def test_with_no_remote_branches_are_judged_against_the_repos_own_default_branch(sc, solo):
    g(solo, "branch", "feat/done")
    for name in ("feat/wip", "fix/mine"):
        g(solo, "switch", "-q", "-c", name)
        commit(solo, name.replace("/", "-") + ".txt")
        g(solo, "switch", "-q", "main")
    rows = []
    res = run_branches(sc, solo, rows, ev=ev_for("fix/mine"))
    assert res["local_deleted"] == ["feat/done"] and res["remote_deleted"] == []
    assert rows[0]["restore"].startswith("git branch feat/done ")
    assert item(res, "feat/wip")["why"] == "not merged" and item(res, "feat/wip")["todo"] is False
    mine = item(res, "fix/mine")
    assert mine["todo"] is True and mine["ahead"] == 1 and mine["local"] is True
    # nothing to push and no pull request to open where there is no remote
    assert sc._describe(mine) == "branch fix/mine (1 commit(s) not on the default branch)"
    g(solo, "merge", "-q", "--no-ff", "-m", "land it", "fix/mine")
    res = run_branches(sc, solo, [], ev=ev_for("fix/mine"), now=time.time())
    assert res["local_deleted"] == ["fix/mine"] and {"main", "feat/wip"} == heads(solo)


def test_with_no_remote_a_finished_worktree_is_removed_and_an_unfinished_one_kept(
        sc, solo, tmp_path):
    done = add_wt(solo, tmp_path, "done")
    open_ = add_wt(solo, tmp_path, "open")
    commit(open_, "wip.txt")
    out = run_worktrees(sc, solo, [])
    assert [Path(p).name for p in out["removed"]] == ["done"] and not done.exists()
    assert open_.exists() and "not on the default branch" in out["kept"][0]["why"]


def test_with_no_remote_retire_archives_in_this_repo_and_the_restore_line_works(sc, solo):
    import calendar
    sha = dead_branch(solo, push=False)
    rows = []
    r = do_retire(sc, solo, rows)
    assert r["ok"] and r["local"] is True, r
    assert "fix/dead" not in heads(solo)
    assert g(solo, "rev-parse", "refs/retired/20261216/fix/dead") == sha
    acts = [(e["lane"], e["action"]) for e in rows]
    assert (acts.index(("retire", "archive")) < acts.index(("board", "decision"))
            < acts.index(("local-branch", "delete")))
    assert ("remote-branch", "delete") not in acts
    assert r["restore"] == "git branch fix/dead refs/retired/20261216/fix/dead"
    g(solo, *r["restore"].split()[1:])
    assert g(solo, "rev-parse", "fix/dead") == sha
    # an archive of that name made the same day is never written over
    g(solo, "switch", "-q", "fix/dead")
    other = commit(solo, "more.txt")
    g(solo, "switch", "-q", "main")
    again = do_retire(sc, solo, [])
    assert not again["ok"] and "holds another commit" in again["why"]
    assert g(solo, "rev-parse", "fix/dead") == other
    assert g(solo, "rev-parse", "refs/retired/20261216/fix/dead") == sha
    # and it is deleted after its keep period, like one on origin
    cfg, log = dict(sc.DEFAULTS), (lambda e: True)
    soon = calendar.timegm((2026, 12, 20, 0, 0, 0))
    assert sc.lane_retired(solo, cfg, False, sc.Budget(60), log, now=soon)["expired"] == []
    late = calendar.timegm((2027, 2, 1, 0, 0, 0))
    assert sc.lane_retired(solo, dict(cfg, delete_local_merged=False), False, sc.Budget(60), log,
                           now=late)["expired"] == []
    assert sc.lane_retired(solo, cfg, False, sc.Budget(60), log, now=late)["expired"] == [
        "refs/retired/20261216/fix/dead"]
    assert g(solo, "for-each-ref", "refs/retired") == ""


def test_a_stop_in_a_mind_with_no_remote_saves_tidies_goes_round_and_reports_no_problem(
        sc, solo, monkeypatch, tmp_path):
    """Until 2026-12-17 this stop told the user its push FAILED and to run git push origin main,
    judged no branch at all, and handed its own unfinished branch to the user in round one."""
    hold_still(sc, monkeypatch)
    monkeypatch.setattr(sc, "lane_save", lambda *a, **k: {
        "commit_rc": 0, "committed": 2, "push": {"rc": 0, "route": "no-remote", "tail": []}})
    g(solo, "branch", "feat/done")
    g(solo, "switch", "-q", "-c", "fix/mine")
    commit(solo, "mine.txt")
    g(solo, "switch", "-q", "main")
    ledger = tmp_path / "ledger.jsonl"

    def stop(path="chat"):
        return sc.closeout(solo, "bravo", "sid-solo-0001", path, False,
                           dict(sc.DEFAULTS, review_at_stop=False, local_branch_idle_hours=0),
                           session_agent="bravo", ledger=ledger, ev=ev_for("fix/mine"))
    r1 = stop()
    text = sc.render(r1)
    assert r1["local_only"] is True and r1["needs"] == [] and r1["verdict"] == "RUN AGAIN"
    assert r1["branches"]["local_deleted"] == ["feat/done"]
    assert "Saved:   2 file(s) committed (this Mind has no remote: kept in this repo)" in text
    assert "  a. branch fix/mine (1 commit(s) not on the default branch)" in text
    assert "A branch ends one of two ways: merged into the default branch here" in text
    assert "retired (kept in this repo 30 days)" in text
    assert "origin" not in text and "push" not in text.lower()
    g(solo, "merge", "-q", "--no-ff", "-m", "land it", "fix/mine")
    r2 = stop()
    assert r2["verdict"] == "DONE" and r2["needs"] == [] and r2["round"] == 2
    assert heads(solo) == {"main"}
    assert sc.render(r2).splitlines()[2] == "NEEDED BY USER BEFORE STOPPING: nothing"
    # a worker Body there has no carrier ref to be on: its checkout is all there is
    r3 = stop("worker")
    assert "carrier" not in r3 and r3["needs"] == [] and r3["verdict"] == "DONE"


def test_the_push_call_reads_the_route_and_real_script_says_no_remote(sc, solo, monkeypatch):
    real = sc.run
    r = sc._push(solo, dict(os.environ), sc.Budget(120), "HEAD")
    assert r["rc"] == 0 and r["route"] == "no-remote" and r["inflight"] == 0
    argv = []
    out = ("ROUTE normal ahead=1 bulk_alarm=25 unnamed=0 inflight=0\n"
           "ROUTE only-session ahead=1 bulk_alarm=25 unnamed=0 inflight=0 fell_back=1\n"
           "RESULT route=only-session status=shipped")
    monkeypatch.setattr(sc, "run", lambda args, **k: argv.append(args) or (0, out, ""))
    assert sc._push(solo, {}, sc.Budget(60), ["aaa1111", "bbb2222"])["route"] == "only-session"
    assert [a for a in argv[0] if a in ("aaa1111", "bbb2222")] == ["aaa1111", "bbb2222"]
    assert argv[0].count("--commit") == 2
    out = "ROUTE only-session ahead=1 bulk_alarm=25 unnamed=0 inflight=3 fell_back=0\nRESULT x"
    monkeypatch.setattr(sc, "run", lambda args, **k: (0, out, ""))
    assert sc._push(solo, {}, sc.Budget(60), "aaa1111") == {
        "rc": 0, "route": "only-session", "tail": ["RESULT x"], "inflight": 3}
    monkeypatch.setattr(sc, "run", real)


SESSION_URL = "https://claude.ai/code/session_test0001"


def test_a_sessions_own_unpublished_commits_are_the_ones_it_reported_or_signed(sc, repos):
    _, work = repos
    start = time.time()
    old = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_COMMITTER_DATE="2020-01-01T00:00:00+0000")
    (work / "old.txt").write_text("x\n", encoding="utf-8")
    g(work, "add", "old.txt")
    subprocess.run([GIT, "-C", str(work), "commit", "-q", "-m", "long before"], env=old, check=True)
    before = g(work, "rev-parse", "HEAD")
    said = commit(work, "said.txt")
    theirs = commit(work, "theirs.txt", msg="another session's commit")
    signed = commit(work, "signed.txt", msg="mine too\n\nClaude-Session: %s" % SESSION_URL)
    lookalike = commit(work, "other.txt", msg="x\n\nClaude-Session: %s9" % SESSION_URL)
    ev = dict(ev_for(start=start, commits=[said[:9], before[:9]]), trailers=[SESSION_URL])
    assert sc._own_unpublished(work, ev) == [said, signed]
    assert theirs and lookalike                   # neither named, neither signed by this session
    assert sc._own_unpublished(work, dict(ev, ok=False)) == []
    g(work, "push", "-q", "origin", "main")
    g(work, "fetch", "-q", "origin")
    assert sc._own_unpublished(work, ev) == []    # origin holds them now
    g(work, "remote", "remove", "origin")
    assert sc._own_unpublished(work, ev) == []    # no remote: nothing is unpublished


def _record(tmp_path, calls):
    """A session record of (id, command, output) Bash calls, written as the harness writes it."""
    rows = [{"type": "user", "timestamp": "2026-12-16T10:00:00.000Z", "message": {"content": "hi"}}]
    for cid, cmd, out in calls:
        rows.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": cmd}}]}})
        rows.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": cid, "content": out}]},
            "toolUseResult": {"stdout": out}})
    path = tmp_path / "rec.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_a_commit_the_session_only_read_about_is_not_its_own(sc, repos, tmp_path):
    """A chat stop pushed another session's unpublished commit because its sha was printed in
    something this session only read (a log, a goal record, a ledger)."""
    _, work = repos
    start = time.time()
    mine = commit(work, "mine.txt")
    theirs = commit(work, "theirs.txt", msg="another session's commit")
    goal = commit(work, "goal.txt", msg="another session's goal commit")
    path = _record(tmp_path, [
        ("toolu_1", "git add mine.txt && git commit -m 'add mine.txt'",
         "[main %s] add mine.txt\n 1 file changed" % mine[:7]),
        ("toolu_2", "git log --oneline -3 && git show --stat HEAD~1",
         "[main %s] another session's commit" % theirs[:7]),
        ("toolu_3", "bash core/scripts/aspirations-read.sh --goal g-1-01",
         json.dumps({"id": "g-1-01", "commit_sha": goal[:12]})),
    ])
    ev = sc.session_evidence("abcd1234-0000", transcript=path)
    assert ev["ok"] and ev["commits"] == [mine[:7]]
    assert sc._own_unpublished(work, dict(ev, start=start)) == [mine]


def test_a_chat_stop_names_every_commit_of_its_own_not_only_the_one_it_just_made(
        sc, repos, monkeypatch):
    """A chat session that committed along the way left those commits unnamed, so the push took
    them for another session's, sent only the stop's own, and said the rest 'stay here'."""
    _, work = repos
    start = time.time()
    earlier = commit(work, "earlier.txt")
    last = commit(work, "last.txt")
    ev = ev_for(start=start, commits=[earlier[:9], last[:9]])
    sent, real = [], sc.run
    monkeypatch.setattr(sc, "run", lambda args, **k: (      # only the commit call is stood in
        0, json.dumps({"commit_sha": last[:12], "files_committed": ["last.txt"]}), "")
        if any("iteration-commit.sh" in str(a) for a in args) else real(args, **k))
    monkeypatch.setattr(sc, "_push", lambda repo, env, budget, sha=None, whole_branch=False:
                        sent.append(sha) or {"rc": 0, "route": "normal", "tail": []})
    out = sc.lane_save(work, "bravo", "sid-1", "chat", False, sc.Budget(60), ev=ev)
    assert sent == [[earlier, last]] and out["named"] == [earlier, last] and out["committed"] == 1
    # with no record read, only the stop's own commit is named, as before
    sent.clear()
    sc.lane_save(work, "bravo", "sid-1", "chat", False, sc.Budget(60), ev={"ok": False})
    assert sent == [[last[:12]]]


def test_what_the_push_sent_is_not_counted_as_left_here_and_an_unmerged_tree_is_said(
        sc, repos, monkeypatch):
    _, work = repos
    push = {"rc": 0, "route": "only-session", "tail": [], "inflight": 2}
    quiet_lanes(sc, monkeypatch, ahead=2, push=push,
                save={"commit_rc": 0, "committed": 1, "named": ["a" * 40, "b" * 40]})
    res = close(sc, work)
    assert res["needs"] == [] and not any("stay here" in n for n in res["notes"])
    assert ("origin was not merged into this checkout: 2 tracked file(s) here hold uncommitted "
            "work this stop did not commit") in res["notes"]
    quiet_lanes(sc, monkeypatch, ahead=3, push=dict(push, inflight=0),
                save={"commit_rc": 0, "committed": 1, "named": ["a" * 40, "b" * 40]})
    res = close(sc, work)
    assert any(n.startswith("this box holds 1 commit(s) origin does not") for n in res["notes"])
    assert not any("was not merged" in n for n in res["notes"])


def test_a_commit_in_another_repo_with_no_remote_is_saved_not_owed_to_an_origin(sc, solo):
    g(solo, "switch", "-q", "-c", "feat/side")    # not on main either: still nothing to push
    sha = commit(solo, "there.txt")
    assert sc._unpushed(solo, [sha], set()) == []
