"""history-purge-check.sh: a clone follows a purge its remote made, and nothing else moves it.

Each case builds a throwaway origin (bare, refusing non-fast-forward pushes) whose main
lists a purge in core/config/history-purges.tsv, and clones of it. The purge itself is
made on the origin with git-history-purge.py, as it would be on a fleet's primary remote.
Every "nothing changed" case has a case on the same fixture where the same call does
migrate, so none of them can pass on a fixture that could never move.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_history_purge import BIG, TREE_LOCK, Box, _bash, _bash_path  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
CHECK = REPO / "core" / "scripts" / "history-purge-check.sh"
REG = "core/config/history-purges.tsv"
HEADER = "# the purges made to this repository's history\n#\n"


@pytest.fixture()
def fx(tmp_path):
    """origin: A - BAD(adds the big file) - C - D(lists the purge, ahead of it)."""
    b = Box(tmp_path)
    seed = b.init(tmp_path / "seed")
    b.a = b.commit(seed, "A", {"base.txt": "base\n", REG: HEADER})
    b.bad = b.commit(seed, "BAD adds the big file", {BIG: b"x" * 5000, "big/other.txt": "other\n"})
    b.c = b.commit(seed, "C", {"notes.txt": "one\n"})
    b.d = b.commit(seed, "D lists the purge", {REG: HEADER + "%s\t%s\n" % (b.bad, BIG)})
    b.origin = tmp_path / "origin.git"
    b.git(tmp_path, "clone", "-q", "--bare", str(seed), str(b.origin))
    b.git(b.origin, "config", "receive.denyNonFastForwards", "true")
    b.git(b.origin, "config", "gc.auto", "0")
    return b


def _check(box, repo, *extra, **env):
    p = subprocess.run([_bash(), _bash_path(CHECK), "--repo", _bash_path(repo), *extra],
                       capture_output=True, text=True, env=dict(box.env, **env))
    return p.returncode, p.stdout, p.stderr


def _purge_origin(box):
    rc, res, err = box.tool(box.origin, "--apply")
    assert rc == 0, err
    return box.out(box.origin, "rev-parse", "refs/heads/main")


def _holds_bad(box, repo, rev="HEAD"):
    return box.git(repo, "merge-base", "--is-ancestor", box.bad, rev, check=False).returncode == 0


def _publish_list(box, text):
    """A peer commits a new list and pushes it: how a line reaches origin/main."""
    peer = box.clone(box.origin, "peer-%d" % box.n)
    box.commit(peer, "the list changes", {REG: text})
    box.git(peer, "push", "-q", "origin", "main")


def test_a_purge_listed_ahead_of_time_moves_nothing_and_says_nothing(fx):
    clone = fx.clone(fx.origin, "clone")
    refs = fx.out(clone, "for-each-ref")
    rc, out, err = _check(fx, clone)
    assert (rc, out) == (0, ""), out + err
    assert fx.out(clone, "for-each-ref") == refs and (clone / BIG).exists()


def test_a_clone_follows_the_remote_once_it_has_fetched_the_purge(fx):
    clone = fx.clone(fx.origin, "clone")
    new_main = _purge_origin(fx)
    rc, out, err = _check(fx, clone)
    assert (rc, out) == (0, ""), "origin/main here is still the old line until a fetch: " + out + err
    assert _holds_bad(fx, clone)
    fx.git(clone, "fetch", "-q", "origin")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and out.count("\n") == 1 and "history-purge: migrated" in out, out + err
    assert fx.out(clone, "rev-parse", "HEAD") == new_main == fx.out(clone, "rev-parse", "origin/main")
    assert not _holds_bad(fx, clone) and not (clone / BIG).exists()
    assert fx.out(clone, "status", "--porcelain") == ""
    assert (clone / "big" / "other.txt").read_text() == "other\n", "only the listed path leaves"
    rc, out, err = _check(fx, clone)
    assert (rc, out) == (0, ""), "a second run has nothing to do: " + out + err


def test_unpushed_commits_and_uncommitted_work_survive_and_the_push_is_a_fast_forward(fx):
    clone = fx.clone(fx.origin, "clone")
    fx.commit(clone, "E, not pushed", {"mine.txt": "mine\n"})
    (clone / "notes.txt").write_text("one\nedited, not committed\n")
    (clone / "scratch.txt").write_text("untracked\n")
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    assert fx.out(clone, "rev-list", "--count", "origin/main..HEAD") == "1"
    assert fx.out(clone, "rev-parse", "HEAD~1") == new_main
    assert fx.out(clone, "log", "-1", "--format=%s") == "E, not pushed"
    assert (clone / "notes.txt").read_text() == "one\nedited, not committed\n"
    assert sorted(fx.git(clone, "status", "--porcelain").stdout.decode().splitlines()) == [" M notes.txt", "?? scratch.txt"]
    fx.git(clone, "push", "-q", "origin", "main")
    assert fx.out(fx.origin, "rev-parse", "refs/heads/main") == fx.out(clone, "rev-parse", "HEAD")


def test_a_line_the_remote_never_acted_on_is_refused_with_one_warning(fx):
    clone = fx.clone(fx.origin, "clone")
    mine = fx.commit(clone, "L, local only, adds a file", {"mine/large.bin": b"z" * 4000})
    _publish_list(fx, HEADER + "%s\t%s\n" % (mine, "mine/large.bin"))
    fx.git(clone, "fetch", "-q", "origin")
    refs = fx.out(clone, "for-each-ref")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and out.count("\n") == 1, out + err
    assert "WARN" in out and "not a purge that remote made" in out
    assert fx.out(clone, "for-each-ref") == refs and (clone / "mine" / "large.bin").exists()
    assert fx.out(clone, "rev-parse", "HEAD") == mine


def test_dry_run_names_the_migration_and_changes_nothing(fx):
    clone = fx.clone(fx.origin, "clone")
    _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    refs = fx.out(clone, "for-each-ref")
    objects = fx.out(clone, "count-objects")
    rc, out, err = _check(fx, clone, "--dry-run")
    assert rc == 0 and "dry-run" in out and fx.bad[:12] in out and BIG in out, out + err
    assert fx.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    assert fx.out(clone, "count-objects") == objects, "a dry run writes no object"
    assert not (clone / ".git" / "history-purged").exists()


def test_an_operation_in_progress_leaves_the_purge_pending_until_it_is_over(fx):
    clone = fx.clone(fx.origin, "clone")
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    marker = clone / ".git" / "CHERRY_PICK_HEAD"
    marker.write_text(fx.c + "\n")
    refs = fx.out(clone, "for-each-ref")
    rc, out, err = _check(fx, clone)
    assert rc == 10 and "PENDING" in out and "CHERRY_PICK_HEAD" in out, out + err
    assert fx.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    marker.unlink()
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    assert fx.out(clone, "rev-parse", "HEAD") == new_main


def test_kept_commit_ids_move_to_their_twins_and_the_old_and_new_ids_are_kept(fx):
    clone = fx.clone(fx.origin, "clone")
    fx.git(clone, "worktree", "add", "-q", "-b", "second", str(fx.tmp / "second"), "HEAD")
    git_dir = clone / ".git"
    kept = {
        git_dir / "iteration-push-store-regression-watermark": fx.d + "\n",
        git_dir / "iteration-push-experience-reconcile-watermark": fx.c + "\n",
        git_dir / "iteration-push-worker-published": fx.d + " sid-1\n",
        git_dir / "iteration-push-assistant-published": fx.a + "\n",       # before the bad commit: it has no twin
        git_dir / "worktrees" / "second" / "iteration-push-store-regression-watermark": fx.d + "\n",
    }
    for path, text in kept.items():
        path.write_text(text)
    new_main = _purge_origin(fx)
    new_c = fx.out(fx.origin, "rev-parse", "refs/heads/main~1")
    fx.git(clone, "fetch", "-q", "origin")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    got = {p.relative_to(git_dir).as_posix(): p.read_text() for p in kept}
    assert got == {
        "iteration-push-store-regression-watermark": new_main + "\n",
        "iteration-push-experience-reconcile-watermark": new_c + "\n",
        "iteration-push-worker-published": new_main + " sid-1\n",
        "iteration-push-assistant-published": fx.a + "\n",
        "worktrees/second/iteration-push-store-regression-watermark": new_main + "\n",
    }
    pairs = dict(ln.split() for ln in (git_dir / "history-purged" / (fx.bad + ".map")).read_text().splitlines())
    assert pairs[fx.d] == new_main and pairs[fx.c] == new_c and fx.a not in pairs
    assert fx.out(fx.tmp / "second", "rev-parse", "HEAD") == new_main, "the linked worktree follows too"
    assert not (fx.tmp / "second" / BIG).exists()
    assert not list(git_dir.glob("history-purge-map.*")), "the working copy of the map is removed"


def test_a_merge_of_the_new_line_into_the_old_one_is_folded_back(fx):
    clone = fx.clone(fx.origin, "clone")
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    fx.git(clone, "merge", "-q", "--no-edit", "origin/main")
    assert fx.out(clone, "rev-list", "--count", "--merges", "origin/main..HEAD") == "1"
    assert (clone / BIG).exists(), "the merge keeps the file: only the old side has it"
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    assert fx.out(clone, "rev-parse", "HEAD") == new_main
    assert not (clone / BIG).exists() and fx.out(clone, "status", "--porcelain") == ""


def test_lines_that_cannot_be_read_or_name_another_repository_are_passed_over(fx):
    clone = fx.clone(fx.origin, "clone")
    text = (HEADER + "\n"
            + "not-a-commit-id\tsome/path\r\n"                       # not 40 hex: one WARN
            + ("0" * 39 + "1") + "\tsome/other/path\r\n"            # a commit this repository never had
            + "%s\t%s\r\n" % (fx.bad, BIG))                          # the real line, with a CR as a Windows edit leaves
    _publish_list(fx, text)
    fx.git(clone, "fetch", "-q", "origin")
    refs = fx.out(clone, "for-each-ref")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and out.count("\n") == 1 and "WARN" in out and "ignored" in out, out + err
    assert fx.out(clone, "for-each-ref") == refs, "origin still holds the bad commit, so nothing moves"
    # the same list once origin has made the purge: the CR-ended line is read and acted on
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    # the clone never merged the peer's commit, so it now sits one behind the new line, on it
    assert fx.out(clone, "rev-parse", "origin/main") == new_main
    assert fx.out(clone, "rev-parse", "HEAD") == fx.out(clone, "rev-parse", "origin/main~1")
    assert not _holds_bad(fx, clone)


def test_no_list_on_the_remote_ref_is_silence(fx):
    clone = fx.clone(fx.origin, "clone")
    _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    rc, out, err = _check(fx, clone, "--ref", "origin/no-such-branch")
    assert (rc, out) == (0, ""), out + err
    assert _holds_bad(fx, clone)
    rc, out, err = _check(fx, clone, "--no-such-option")
    assert rc == 2 and out == "" and "unknown option" in err


def test_a_held_working_tree_leaves_the_purge_pending(fx):
    clone = fx.clone(fx.origin, "clone")
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")

    def lock(verb, sid, *extra):
        return subprocess.run([_bash(), _bash_path(TREE_LOCK), verb, "--project-root", _bash_path(clone), *extra],
                              capture_output=True, text=True, env=dict(fx.env, MIND_SID=sid, MIND_AGENT="alpha"))

    held = lock("acquire", "sid-of-the-suite", "--reason", "a suite is running against this HEAD")
    if held.returncode != 0:
        pytest.skip("tree-lock.sh could not take a lock on this box: " + (held.stderr or held.stdout)[:200])
    refs = fx.out(clone, "for-each-ref")
    rc, out, err = _check(fx, clone, MIND_SID="sid-of-the-suite")
    assert rc == 10 and "PENDING" in out and "own suite" in out, out + err
    rc, out, err = _check(fx, clone, MIND_SID="another-session")
    assert rc == 10 and "PENDING" in out and "another Body holds this working tree" in out, out + err
    assert fx.out(clone, "for-each-ref") == refs and (clone / BIG).exists()
    assert lock("release", "sid-of-the-suite").returncode == 0
    rc, out, err = _check(fx, clone, MIND_SID="another-session")
    assert rc == 0 and "migrated" in out, out + err
    assert fx.out(clone, "rev-parse", "HEAD") == new_main


def test_copies_run_from_scratch_migrate_a_clone_that_lacks_the_scripts(fx):
    """The stale-clone route (history-purge.md, Limits; ): the scripts copied into
    a scratch directory, a tree-lock.sh copy among them that cannot run there (no _paths.sh),
    and --repo the clone. The clone's own tree-lock.sh answers, so nothing reads as held."""
    clone = fx.clone(fx.origin, "clone")
    new_main = _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    kit = fx.tmp / "kit"
    kit.mkdir()
    for name in ("history-purge-check.sh", "git-history-purge.sh", "git-history-purge.py",
                 "_python_launcher.sh", "tree-lock.sh"):
        shutil.copy2(REPO / "core" / "scripts" / name, kit / name)
    own = clone / "core" / "scripts" / "tree-lock.sh"
    own.parent.mkdir(parents=True)
    own.write_text('#!/usr/bin/env bash\n[ "$1" = held-by-me ] && exit 1\nexit 0\n')

    def run(*extra):
        p = subprocess.run([_bash(), _bash_path(kit / "history-purge-check.sh"), "--repo", _bash_path(clone), *extra],
                           capture_output=True, text=True, env=fx.env)
        return p.returncode, p.stdout, p.stderr

    rc, out, err = run("--dry-run")
    assert rc == 0 and "dry-run" in out and "would migrate" in out, out + err
    assert _holds_bad(fx, clone)
    rc, out, err = run()
    assert rc == 0 and "history-purge: migrated" in out, out + err
    assert fx.out(clone, "rev-parse", "HEAD") == new_main
    assert not _holds_bad(fx, clone) and not (clone / BIG).exists()


def test_a_framework_plant_never_ships_the_list_and_never_removes_a_destinations_own(tmp_path):
    """The list names one repository's commits. A plant copies core/ whole and then removes
    what the source no longer has, so both halves have to hold, and the drift gate must
    read a destination's own list as deployment-local."""
    import importlib.util

    import yaml

    def load(name, rel):
        spec = importlib.util.spec_from_file_location(name, REPO / rel)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    engine = load("_seed_engine_for_purge_list", "core/scripts/_seed_engine.py")
    preflight = load("promotion_preflight_for_purge_list", "core/scripts/promotion-preflight.py")
    manifest = yaml.safe_load((REPO / "core" / "config" / "seed-manifest.yaml").read_text(encoding="utf-8"))
    core_only = {"version": 1, "min_skill_version": 1, "max_skill_version": 1,
                 "include": [e for e in manifest["include"] if e["path"] == "core/"]}
    sibling, stale = "core/config/tree.yaml", "core/config/gone-upstream.md"
    src, dest = tmp_path / "src", tmp_path / "dest"
    for root, files in ((src, (sibling, REG)), (dest, (sibling, REG, stale))):
        for rel in files:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(HEADER, encoding="utf-8")

    shipped = set(engine.resolve_include_set(core_only, src))
    assert sibling in shipped, "control: this is the include set a plant copies"
    assert REG not in shipped, "the source repository's purges would ride the next plant"
    swept = engine.do_remove_orphans(dest, core_only, src, dry_run=True)["removed"]
    assert swept == [stale], "only the real orphan goes: a destination keeps its own list"
    assert REG in preflight.DEPLOYMENT_LOCAL and "CLAUDE.md" in preflight.DEPLOYMENT_LOCAL
