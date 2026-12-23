"""git-history-purge.py: one path leaves every commit after the bad one, and no other commit id moves.

Each case builds a throwaway origin (bare, refusing non-fast-forward pushes, as a
fleet's primary remote does) and clones of it, then runs the script itself.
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

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / "core" / "scripts" / "git-history-purge.py"
BIG = "big/blob.bin"
_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_COMMON_DIR")


def _env(tmp):
    env = {k: v for k, v in os.environ.items() if k not in _REDIRECTS}
    env.update(HOME=str(tmp), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return env


class Box:
    def __init__(self, tmp):
        self.tmp = tmp
        self.env = _env(tmp)
        self.n = 0

    def git(self, repo, *args, check=True, stdin=None):
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=self.env, input=stdin)
        if check and p.returncode != 0:
            raise AssertionError("git %s: %s" % (" ".join(args), p.stderr.decode()))
        return p

    def out(self, repo, *args):
        return self.git(repo, *args).stdout.decode().strip()

    def commit(self, repo, msg, files):
        for name, data in files.items():
            f = Path(repo) / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data if isinstance(data, bytes) else data.encode())
        self.n += 1
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = "2026-01-01T00:%02d:%02d +0000" % divmod(self.n, 60)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", msg)
        return self.out(repo, "rev-parse", "HEAD")

    def init(self, path):
        path.mkdir()
        self.git(path, "init", "-q")
        self.git(path, "symbolic-ref", "HEAD", "refs/heads/main")
        self.configure(path)
        return path

    def configure(self, path):
        for k, v in (("commit.gpgsign", "false"), ("core.autocrlf", "false"), ("core.hooksPath", str(self.tmp / "no-hooks")),
                     ("merge.ff", "false"), ("gc.auto", "0")):
            self.git(path, "config", k, v)

    def clone(self, origin, name):
        dst = self.tmp / name
        self.git(self.tmp, "clone", "-q", str(origin), str(dst))
        self.configure(dst)
        return dst

    def tool(self, repo, *extra, bad=None, path=BIG):
        cmd = [sys.executable, str(TOOL), "--repo", str(repo), "--bad", bad or self.bad]
        for p in ([path] if isinstance(path, str) else path):
            cmd += ["--path", p]
        p = subprocess.run(cmd + list(extra), capture_output=True, text=True, env=self.env)
        data = json.loads(p.stdout) if p.stdout.strip().startswith("{") else None
        return p.returncode, data, p.stderr


def _signed(box, repo, parent, msg):
    """A commit carrying a signature header, as a hosted merge button writes one. Returns its id."""
    tree = box.out(repo, "rev-parse", parent + "^{tree}")
    raw = ("tree %s\nparent %s\nauthor s <s@example.invalid> 1700000000 +0000\n"
           "committer s <s@example.invalid> 1700000000 +0000\n"
           "gpgsig -----BEGIN PGP SIGNATURE-----\n \n wsBcBAABCAAQBQJ\n =abcd\n -----END PGP SIGNATURE-----\n"
           "\n%s\n" % (tree, parent, msg)).encode()
    return box.git(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=raw).stdout.decode().strip()


@pytest.fixture()
def box(tmp_path):
    b = Box(tmp_path)
    seed = b.init(tmp_path / "seed")
    b.a = b.commit(seed, "A", {"base.txt": "base\n", "dir/keep.txt": "keep\n"})
    b.signed_before = _signed(b, seed, b.a, "signed before the bad commit")
    b.git(seed, "reset", "-q", "--hard", b.signed_before)
    b.git(seed, "branch", "side")
    (seed / "run.sh").write_text("#!/bin/sh\n")
    os.chmod(seed / "run.sh", 0o755)
    os.symlink("base.txt", seed / "link")
    b.bad = b.commit(seed, "BAD adds the big file", {BIG: b"x" * 5000, "big/other.txt": "other\n", "solo/only.bin": b"y" * 300})
    b.c = b.commit(seed, "C", {"notes.txt": "one\n"})
    b.signed_after = _signed(b, seed, b.c, "signed after the bad commit")
    b.git(seed, "reset", "-q", "--hard", b.signed_after)
    b.git(seed, "checkout", "-q", "side")
    b.s = b.commit(seed, "S on the side", {"side.txt": "side\n"})
    b.git(seed, "checkout", "-q", "main")
    b.git(seed, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    b.m = b.out(seed, "rev-parse", "HEAD")
    b.d = b.commit(seed, "D", {"notes.txt": "one\ntwo\n"})
    b.blob = b.out(seed, "rev-parse", "%s:%s" % (b.bad, BIG))
    b.origin = tmp_path / "origin.git"
    b.git(tmp_path, "clone", "-q", "--bare", str(seed), str(b.origin))
    b.git(b.origin, "config", "receive.denyNonFastForwards", "true")
    b.git(b.origin, "config", "gc.auto", "0")
    b.seed = seed
    return b


def _body(box, repo, sha):
    """A commit without its tree and parent lines: what a twin must keep byte for byte."""
    raw = box.git(repo, "cat-file", "commit", sha).stdout
    return b"\n".join(ln for ln in raw.split(b"\n") if not ln.startswith((b"tree ", b"parent ")))


def _tree(box, repo, rev):
    return box.out(repo, "ls-tree", "-r", "--full-tree", rev).split("\n")


def test_only_commits_after_the_bad_one_change_and_the_file_leaves_every_one(box):
    rc, res, err = box.tool(box.origin, "--apply")
    assert rc == 0, err
    new_main = box.out(box.origin, "rev-parse", "refs/heads/main")
    assert new_main != box.d and [r["ref"] for r in res["refs"]] == ["refs/heads/main"]
    # the side branch and everything before the bad commit keep their ids
    assert box.out(box.origin, "rev-parse", "refs/heads/side") == box.s
    for old in (box.a, box.signed_before, box.s):
        assert box.git(box.origin, "merge-base", "--is-ancestor", old, new_main, check=False).returncode == 0
    assert box.git(box.origin, "merge-base", "--is-ancestor", box.bad, new_main, check=False).returncode == 1
    # same files minus the one path; modes kept (an executable, a symlink)
    before = [ln for ln in _tree(box, box.origin, box.d) if not ln.endswith("\t" + BIG)]
    assert _tree(box, box.origin, new_main) == before and len(before) == len(_tree(box, box.origin, box.d)) - 1
    assert any(ln.startswith("100755") for ln in before) and any(ln.startswith("120000") for ln in before)
    # the object is reachable from no ref
    objs = box.out(box.origin, "rev-list", "--objects", "--all")
    assert box.blob not in objs and BIG not in objs
    # the same number of commits, one for one
    assert box.out(box.origin, "rev-list", "--count", new_main) == box.out(box.origin, "rev-list", "--count", box.d)
    assert res["removed"] == {box.blob: BIG}


def test_a_twin_keeps_author_dates_and_message_byte_for_byte(box):
    rc, res, err = box.tool(box.origin, "--apply", "--map-out", str(box.tmp / "map.txt"))
    assert rc == 0, err
    pairs = dict(ln.split() for ln in (box.tmp / "map.txt").read_text().splitlines())
    assert set(pairs) == {box.bad, box.c, box.signed_after, box.m, box.d}
    for old, new in pairs.items():
        assert old != new
        if old != box.signed_after:
            assert _body(box, box.origin, old) == _body(box, box.origin, new)


def test_a_signed_commit_before_the_bad_one_keeps_its_id_and_one_after_loses_only_its_signature(box):
    rc, res, err = box.tool(box.origin, "--apply", "--map-out", str(box.tmp / "map.txt"))
    assert rc == 0, err
    new_main = box.out(box.origin, "rev-parse", "refs/heads/main")
    assert box.git(box.origin, "merge-base", "--is-ancestor", box.signed_before, new_main, check=False).returncode == 0
    assert b"gpgsig" in box.git(box.origin, "cat-file", "commit", box.signed_before).stdout
    pairs = dict(ln.split() for ln in (box.tmp / "map.txt").read_text().splitlines())
    twin = box.git(box.origin, "cat-file", "commit", pairs[box.signed_after]).stdout
    assert b"gpgsig" not in twin and b"PGP" not in twin
    assert twin.endswith(b"\n\nsigned after the bad commit\n") and b"author s <s@example.invalid> 1700000000 +0000" in twin


def test_a_clone_and_its_origin_write_the_same_ids_independently(box):
    clone = box.clone(box.origin, "clone")
    assert box.tool(box.origin, "--apply")[0] == 0
    rc, res, err = box.tool(clone, "--apply")
    assert rc == 0, err
    assert box.out(clone, "rev-parse", "main") == box.out(box.origin, "rev-parse", "refs/heads/main")
    # the stale remote-tracking ref was twinned too, so the clone is level with a remote it has not fetched yet
    assert box.out(clone, "rev-parse", "origin/main") == box.out(clone, "rev-parse", "main")
    box.git(clone, "fetch", "-q", "origin")
    assert box.out(clone, "status", "--porcelain") == ""


def test_a_clone_keeps_unpushed_commits_and_uncommitted_work_and_then_pushes(box):
    clone = box.clone(box.origin, "clone")
    local = box.commit(clone, "local unpushed", {"notes.txt": "one\ntwo\nthree\n"})
    (clone / "base.txt").write_text("base edited, not staged\n")
    (clone / "new.txt").write_text("staged\n")
    box.git(clone, "add", "new.txt")
    (clone / "untracked.txt").write_text("untracked\n")
    status = box.out(clone, "status", "--porcelain")
    assert box.tool(box.origin, "--apply")[0] == 0
    rc, res, err = box.tool(clone, "--apply")
    assert rc == 0, err
    assert box.out(clone, "status", "--porcelain") == status
    assert not (clone / BIG).exists() and (clone / "big" / "other.txt").exists()
    assert (clone / "base.txt").read_text() == "base edited, not staged\n"
    head = box.out(clone, "rev-parse", "HEAD")
    assert head != local and box.out(clone, "log", "-1", "--format=%s") == "local unpushed"
    assert box.out(clone, "rev-parse", "HEAD~1") == box.out(box.origin, "rev-parse", "refs/heads/main")
    assert res["deleted_files"] == {str(clone): [BIG]}
    box.git(clone, "push", "-q", "origin", "main")       # a fast-forward: the origin refuses anything else
    assert box.out(box.origin, "rev-parse", "refs/heads/main") == head


def test_a_clone_that_merged_the_new_line_into_the_old_one_is_folded_back(box):
    plain, ahead = box.clone(box.origin, "plain"), box.clone(box.origin, "ahead")
    local = box.commit(ahead, "local unpushed", {"mine.txt": "mine\n"})
    assert box.tool(box.origin, "--apply")[0] == 0
    new_main = box.out(box.origin, "rev-parse", "refs/heads/main")
    for c in (plain, ahead):
        box.git(c, "fetch", "-q", "origin")
        box.git(c, "merge", "-q", "-m", "merge the rewritten main", "origin/main")
        assert (c / BIG).exists()                         # the merge kept the file: the old side added it
    rc, res, err = box.tool(plain, "--apply")
    assert rc == 0, err
    assert box.out(plain, "rev-parse", "HEAD") == new_main and res["merges_folded"] == 1
    assert box.out(plain, "status", "--porcelain") == ""
    rc, res, err = box.tool(ahead, "--apply")
    assert rc == 0, err
    assert box.out(ahead, "log", "-1", "--format=%s") == "local unpushed" and res["merges_folded"] == 1
    assert box.out(ahead, "rev-parse", "HEAD~1") == new_main
    for c in (plain, ahead):
        for line in box.out(c, "rev-list", "--parents", "HEAD").split("\n"):
            parents = line.split()[1:]
            assert len(parents) == len(set(parents))
        assert box.git(c, "merge-base", "--is-ancestor", box.bad, "HEAD", check=False).returncode == 1
    box.git(ahead, "push", "-q", "origin", "main")


def test_without_apply_no_ref_index_or_file_changes(box):
    clone = box.clone(box.origin, "clone")
    refs = box.out(clone, "for-each-ref")
    rc, res, err = box.tool(clone)
    assert rc == 0 and res["mode"] == "plan" and [r["ref"] for r in res["refs"]] == ["refs/heads/main", "refs/remotes/origin/main"]
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists() and box.out(clone, "status", "--porcelain") == ""


def test_a_merge_in_progress_is_refused_and_nothing_changes(box):
    clone = box.clone(box.origin, "clone")
    (clone / ".git" / "MERGE_HEAD").write_text(box.s + "\n")
    refs = box.out(clone, "for-each-ref")
    rc, res, err = box.tool(clone, "--apply")
    assert rc == 3 and "MERGE_HEAD" in err
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists()


def test_a_ref_that_moved_meanwhile_fails_the_whole_move(box):
    spec = importlib.util.spec_from_file_location("ghp", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old_env = dict(os.environ)
    os.environ.update(box.env)
    try:
        repo = mod.Repo(str(box.origin))
        res = mod.plan(repo, box.bad, [BIG], ("refs/stash",), log=lambda m: None)
        stale = [dict(res["refs"][0], old=box.c), {"ref": "refs/heads/side", "new": box.a, "old": box.s}]
        with pytest.raises(mod.Fail) as e:
            mod.move_refs(repo, stale)
        repo.close()
    finally:
        os.environ.clear()
        os.environ.update(old_env)
    assert e.value.code == 4
    assert box.out(box.origin, "rev-parse", "refs/heads/main") == box.d
    assert box.out(box.origin, "rev-parse", "refs/heads/side") == box.s      # all or none


def test_a_second_run_and_a_repository_without_the_bad_commit_have_nothing_to_do(box):
    assert box.tool(box.origin, "--apply")[0] == 0
    refs = box.out(box.origin, "for-each-ref")
    rc, res, err = box.tool(box.origin, "--apply")
    assert rc == 0 and res["refs"] == [] and "nothing to do" in res["note"]
    assert box.out(box.origin, "for-each-ref") == refs
    fresh = box.init(box.tmp / "fresh")
    box.commit(fresh, "unrelated", {"f.txt": "f\n"})
    rc, res, err = box.tool(fresh, "--apply")
    assert rc == 0 and res["bad"] is None and "not in this repository" in res["note"]


def test_linked_and_detached_worktrees_are_cleaned_and_moved(box):
    clone = box.clone(box.origin, "clone")
    linked, detached = box.tmp / "linked", box.tmp / "detached"
    box.git(clone, "worktree", "add", "-q", "-b", "feature", str(linked), "main")
    box.git(clone, "worktree", "add", "-q", "--detach", str(detached), "main")
    (linked / "wip.txt").write_text("wip\n")
    rc, res, err = box.tool(clone, "--apply")
    assert rc == 0, err
    new = box.out(clone, "rev-parse", "main")
    for wt in (clone, linked, detached):
        assert not (wt / BIG).exists() and (wt / "big" / "other.txt").exists()
        assert box.out(wt, "rev-parse", "HEAD") == new
    assert box.out(linked, "status", "--porcelain") == "?? wip.txt"
    assert box.out(detached, "status", "--porcelain") == "" and box.out(clone, "status", "--porcelain") == ""
    assert [d["path"] for d in res["detached"]] == [str(detached)]


def test_the_stash_is_left_alone_and_reported(box):
    clone = box.clone(box.origin, "clone")
    (clone / "base.txt").write_text("stashed edit\n")
    box.git(clone, "stash", "-q")
    stash = box.out(clone, "rev-parse", "refs/stash")
    rc, res, err = box.tool(clone, "--apply")
    assert rc == 0, err
    assert box.out(clone, "rev-parse", "refs/stash") == stash and res["skipped"]["refs"] == ["refs/stash"]
    box.git(clone, "stash", "pop", "-q")
    assert (clone / "base.txt").read_text() == "stashed edit\n" and not (clone / BIG).exists()


def test_a_directory_left_empty_leaves_the_tree(box):
    rc, res, err = box.tool(box.origin, "--apply", path="solo/only.bin")
    assert rc == 0, err
    names = box.out(box.origin, "ls-tree", "--name-only", "refs/heads/main").split("\n")
    assert "solo" not in names and "big" in names
    # the tree is the one git itself writes for the same files
    probe = box.clone(box.origin, "probe")
    box.git(probe, "read-tree", "HEAD")
    assert box.out(probe, "write-tree") == box.out(box.origin, "rev-parse", "refs/heads/main^{tree}")


def test_a_second_copy_of_the_object_under_another_name_stops_the_run(box):
    seed2 = box.init(box.tmp / "seed2")
    a = box.commit(seed2, "A", {"base.txt": "base\n"})
    bad = box.commit(seed2, "BAD", {BIG: b"z" * 4000, "copy/again.bin": b"z" * 4000})
    box.commit(seed2, "C", {"notes.txt": "n\n"})
    refs = box.out(seed2, "for-each-ref")
    rc, res, err = box.tool(seed2, "--apply", bad=bad)
    assert rc == 5 and "copy/again.bin" in err
    assert box.out(seed2, "for-each-ref") == refs and (seed2 / BIG).exists()
    rc, res, err = box.tool(seed2, "--apply", bad=bad, path=[BIG, "copy/again.bin"])
    assert rc == 0, err
    assert not (seed2 / BIG).exists() and not (seed2 / "copy").exists()
    assert box.out(seed2, "ls-tree", "-r", "--name-only", "HEAD").split("\n") == ["base.txt", "notes.txt"]


def test_naming_the_wrong_commit_or_path_is_a_usage_error(box):
    rc, res, err = box.tool(box.origin, "--apply", path="no/such/file")
    assert rc == 2 and "nothing to purge" in err
    rc, res, err = box.tool(box.origin, "--apply", bad=box.c)
    assert rc == 2 and "ADDED" in err
    rc, res, err = box.tool(box.origin, "--apply", path="../outside")
    assert rc == 2
    assert box.out(box.origin, "rev-parse", "refs/heads/main") == box.d


def test_a_held_lock_refuses_and_a_free_one_is_released(box):
    clone = box.clone(box.origin, "clone")
    lock = clone / ".sweep-lock"
    lock.mkdir()
    refs = box.out(clone, "for-each-ref")
    rc, res, err = box.tool(clone, "--apply", "--mkdir-lock", str(lock), "--lock-wait", "1")
    assert rc == 3 and "held" in err
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    lock.rmdir()
    rc, res, err = box.tool(clone, "--apply", "--mkdir-lock", str(lock), "--lock-wait", "1")
    assert rc == 0 and not lock.exists() and not (clone / BIG).exists()


def test_a_clone_changes_nothing_until_the_ref_it_follows_holds_the_twin(box):
    clone = box.clone(box.origin, "clone")
    refs = box.out(clone, "for-each-ref")
    rc, res, err = box.tool(clone, "--apply", "--require-twin-on", "origin/main")
    assert rc == 6 and "does not hold" in err, "the remote made no purge, so a clone must not start one: " + err
    rc, res, err = box.tool(clone, "--apply", "--require-twin-on", "origin/no-such-branch")
    assert rc == 6 and "is not a commit here" in err
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    rc, res, err = box.tool(box.origin, "--apply")
    assert rc == 0, err
    box.git(clone, "fetch", "-q", "origin")
    # the same commit with another set of paths has another twin: the remote did not make THAT purge
    rc, res, err = box.tool(clone, "--apply", "--require-twin-on", "origin/main", path=[BIG, "solo/only.bin"])
    assert rc == 6 and "does not hold" in err
    assert (clone / BIG).exists() and (clone / "solo" / "only.bin").exists()
    rc, res, err = box.tool(clone, "--apply", "--require-twin-on", "origin/main")
    assert rc == 0, err
    assert box.out(clone, "rev-parse", "HEAD") == box.out(box.origin, "rev-parse", "refs/heads/main")
    assert not (clone / BIG).exists()


# --------------------------------------------------------------------------- #
# git-history-purge.sh: the wrapper a live checkout runs
# --------------------------------------------------------------------------- #

WRAPPER = REPO / "core" / "scripts" / "git-history-purge.sh"
TREE_LOCK = REPO / "core" / "scripts" / "tree-lock.sh"


def _bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) >= 2 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _bash():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _bash_helpers import BASH
    return BASH


def _wrapper(box, repo, *extra, **env):
    cmd = [_bash(), _bash_path(WRAPPER), "--repo", _bash_path(repo), "--bad", box.bad, "--path", BIG, *extra]
    p = subprocess.run(cmd, capture_output=True, text=True, env=dict(box.env, **env))
    data = json.loads(p.stdout) if p.stdout.strip().startswith("{") else None
    return p.returncode, data, p.stderr


def test_wrapper_plans_without_changing_anything(box):
    clone = box.clone(box.origin, "clone")
    refs = box.out(clone, "for-each-ref")
    rc, res, err = _wrapper(box, clone)
    assert rc == 0, err
    assert res["mode"] == "plan"
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    assert not (clone / ".iteration-commit-lock").exists()


def test_wrapper_applies_under_the_commit_sweep_lock_and_releases_it(box):
    clone = box.clone(box.origin, "clone")
    lock = clone / ".iteration-commit-lock"
    lock.mkdir()
    (lock / "timestamp").write_text("%d\n" % time.time())
    rc, res, err = _wrapper(box, clone, "--apply", "--lock-wait", "1", "--ignore-tree-lock")
    assert rc == 3 and "held" in err, "a commit sweep in flight holds this lock: " + err
    assert (clone / BIG).exists()
    shutil.rmtree(lock)
    rc, res, err = _wrapper(box, clone, "--apply", "--lock-wait", "1", "--ignore-tree-lock")
    assert rc == 0, err
    assert res["mode"] == "apply" and not lock.exists() and not (clone / BIG).exists()
    assert box.git(clone, "merge-base", "--is-ancestor", box.bad, "HEAD", check=False).returncode == 1


def test_wrapper_takes_no_checkout_lock_on_a_bare_repository(box):
    rc, res, err = _wrapper(box, box.origin, "--apply")
    assert rc == 0, err
    assert not (box.origin / ".iteration-commit-lock").exists()
    assert box.git(box.origin, "merge-base", "--is-ancestor", box.bad, "refs/heads/main", check=False).returncode == 1


def test_wrapper_refuses_while_another_body_holds_the_tree_lock(box):
    clone = box.clone(box.origin, "clone")
    held = subprocess.run([_bash(), _bash_path(TREE_LOCK), "acquire", "--project-root", _bash_path(clone),
                           "--reason", "a suite is running against this HEAD"],
                          capture_output=True, text=True, env=dict(box.env, MIND_SID="sid-of-the-suite", MIND_AGENT="alpha"))
    if held.returncode != 0:
        pytest.skip("tree-lock.sh could not take a lock on this box: " + (held.stderr or held.stdout)[:200])
    refs = box.out(clone, "for-each-ref")
    rc, res, err = _wrapper(box, clone, "--apply", "--lock-wait", "1", MIND_SID="sid-of-the-migration")
    assert rc == 3 and "another Body holds this working tree" in err, err
    assert box.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    rc, res, err = _wrapper(box, clone, "--lock-wait", "1", MIND_SID="sid-of-the-migration")
    assert rc == 0 and res["mode"] == "plan", "a plan changes nothing, so no lock stops it: " + err
    rc, res, err = _wrapper(box, clone, "--apply", "--lock-wait", "1", "--ignore-tree-lock", MIND_SID="sid-of-the-migration")
    assert rc == 0 and not (clone / BIG).exists(), err


def test_wrapper_names_a_directory_that_is_not_a_repository(box):
    rc, res, err = _wrapper(box, box.tmp / "no-such-dir", "--apply")
    assert rc == 2 and "not a git repository" in err


def test_wrapper_run_from_a_copy_asks_the_checkouts_own_tree_lock(box):
    """A clone that lacks the purge scripts runs copies of them from a scratch directory
    (history-purge.md, Limits; g-378-19402). A tree-lock.sh copied beside them has no
    _paths.sh, fails rc 1, and read as a held tree. The checkout's own tool decides."""
    clone = box.clone(box.origin, "clone")
    kit = box.tmp / "kit"
    kit.mkdir()
    for name in ("git-history-purge.sh", "git-history-purge.py", "_python_launcher.sh", "tree-lock.sh"):
        shutil.copy2(REPO / "core" / "scripts" / name, kit / name)
    calls = box.tmp / "own-tree-lock.calls"
    own = clone / "core" / "scripts" / "tree-lock.sh"
    own.parent.mkdir(parents=True)
    own.write_text('#!/usr/bin/env bash\necho "$*" >> "%s"\nexit "${OWN_TREE_LOCK_RC:-0}"\n' % _bash_path(calls))
    cmd = [_bash(), _bash_path(kit / "git-history-purge.sh"), "--repo", _bash_path(clone),
           "--bad", box.bad, "--path", BIG, "--apply", "--lock-wait", "1"]
    held = subprocess.run(cmd, capture_output=True, text=True, env=dict(box.env, OWN_TREE_LOCK_RC="1"))
    assert held.returncode == 3 and "another Body holds this working tree" in held.stderr, held.stderr
    assert (clone / BIG).exists()
    free = subprocess.run(cmd, capture_output=True, text=True, env=dict(box.env, OWN_TREE_LOCK_RC="0"))
    assert free.returncode == 0, "the copy beside the wrapper must not decide: " + free.stderr
    assert not (clone / BIG).exists()
    assert box.git(clone, "merge-base", "--is-ancestor", box.bad, "HEAD", check=False).returncode == 1
    asked = calls.read_text().splitlines()
    assert len(asked) == 2 and all(a.startswith("check --project-root") for a in asked), asked
