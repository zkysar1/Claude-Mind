"""test_session_close_push.py — : encode-session Phase Final.5 must publish the
session's own commit, never a worker box's whole local main.

Black-box subprocess tests of session-close-push.sh against HERMETIC tmp git repos: a bare
"origin" plus two clones (A = the box under test, B = another machine), file:// remotes only,
no network — the harness of test_iteration_push.py.

The scenario under test is the one bravo measured (g-115-15166): a box whose main is never
pushed and sits hundreds of commits ahead of origin runs the session-close push. Pre-fix that
was `iteration-push.sh --min-commits 1`, which pushes the whole branch. Post-fix the route is
chosen by the ahead count against the stranded-depth alarm depth:

  * below it, every unpublished commit named -> iteration-push.sh --min-commits 1, as before;
  * at/above  -> ONLY the commit(s) named with --commit reach origin, built onto origin's tip
                 inside the object store, local main/index/worktree untouched;
  * a commit HEAD holds that the caller did not name (another session's, g-378-18892) takes the
    at/above route at any depth; --whole-branch keeps the depth as the only test;
  * so does a tracked file outside the agent dirs with uncommitted changes (somebody's work in
    progress: origin is not merged into the tree under it), and a commit whose change origin
    already holds is not counted as unnamed;
  * a normal route whose merge does not land publishes the named commit the at/above way;
  * a repo with no origin remote publishes nothing and exits 0.
"""
from __future__ import annotations

import os
import re
import shutil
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

SCRIPT = CORE_SCRIPTS / "session-close-push.sh"
PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"
SKILL = PROJECT_ROOT / ".claude" / "skills" / "encode-session" / "SKILL.md"

BASE = "base1\nbase2\nbase3\nbase4\nbase5\n"
SESSION_BASE = "SESSION1\nbase2\nbase3\nbase4\nbase5\n"
SESSION_AUTHOR = "Session Author"
SESSION_EMAIL = "author@test.local"


def _git_version() -> tuple:
    out = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


needs_merge_base = pytest.mark.skipif(
    _git_version() < (2, 40), reason="the only-session route needs git >= 2.40 (merge-tree --merge-base)"
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)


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


def _origin_and_clones(tmp_path: Path):
    """bare origin + two configured clones sharing one base commit (base.txt, 5 lines)."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], capture_output=True, text=True, check=True)
    clones = []
    for name in ("boxA", "boxB"):
        c = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(origin), str(c)], capture_output=True, text=True, check=True)
        _must(c, "config", "user.name", f"test-{name}")
        _must(c, "config", "user.email", f"{name}@test.local")
        clones.append(c)
    a, b = clones
    _commit_file(a, "base.txt", BASE, "base commit")
    _must(a, "push", "-q", "-u", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _must(b, "branch", "-q", "--set-upstream-to=origin/main", "main")
    return origin, a, b


def _box(tmp_path: Path, unrelated: int):
    """A box whose main holds `unrelated` local commits origin never saw (the worker-box shape)."""
    origin, a, b = _origin_and_clones(tmp_path)
    for i in range(unrelated):
        _commit_file(a, f"local/u{i:02d}.txt", f"unrelated {i}\n", f"local unrelated {i}")
    return origin, a, b


def _session_commit(repo: Path) -> str:
    """The session's own commit: edits one tracked file, adds one new file, under its own author."""
    (repo / "base.txt").write_text(SESSION_BASE, encoding="utf-8", newline="\n")
    note = repo / "docs" / "session-note.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("session note\n", encoding="utf-8", newline="\n")
    _must(repo, "add", "base.txt", "docs/session-note.md")
    _must(repo, "commit", "-q", "-m", "chore: session-close learning flush\n\nbody line one",
          f"--author={SESSION_AUTHOR} <{SESSION_EMAIL}>")
    return _tip(repo)


def _run(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    # git reads GIT_COMMITTER_* before user.name, so a committer exported by whoever runs the suite
    # would replace the box identity the tests assert (measured: %cn read the caller's name)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("ITERATION_PUSH_", "GIT_COMMITTER_"))}
    e.update(env or {})
    return subprocess.run([BASH, str(SCRIPT), "--repo", str(repo), *args],
                          capture_output=True, text=True, timeout=180, env=e)


def _origin_files(origin: Path) -> set:
    return set(_must(origin, "ls-tree", "-r", "--name-only", "main").splitlines())


# --------------------------------------------------------------------------- #
# outcome 2: a checkout >= 25 ahead publishes only the session's own commit
# --------------------------------------------------------------------------- #
@needs_merge_base
def test_bulk_box_publishes_only_the_session_commit(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    old_tip = _tip(origin, "main")
    local_head, local_status = _tip(a), _must(a, "status", "--porcelain")

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=31 bulk_alarm=25" in r.stdout
    assert "status=shipped" in r.stdout, r.stdout
    new_tip = _tip(origin, "main")
    assert new_tip != old_tip
    # exactly one commit reached origin, on top of its previous tip, and none of the 30 others
    assert _must(origin, "rev-list", "--count", f"{old_tip}..{new_tip}") == "1"
    assert _must(origin, "rev-parse", f"{new_tip}^") == old_tip
    assert _origin_files(origin) == {"base.txt", "docs/session-note.md"}
    assert _must(origin, "show", "main:base.txt") + "\n" == SESSION_BASE
    # the session's authorship and message travel with it; the committer is the box's identity
    assert _must(origin, "log", "-1", "--format=%an|%ae", "main") == f"{SESSION_AUTHOR}|{SESSION_EMAIL}"
    assert _must(origin, "log", "-1", "--format=%cn", "main") == "test-boxA"
    assert _must(origin, "log", "-1", "--format=%B", "main").startswith("chore: session-close learning flush")
    # the box itself is untouched: HEAD, index, worktree, and every local commit still unpublished
    assert _tip(a) == local_head
    assert _must(a, "status", "--porcelain") == local_status == ""
    assert _must(a, "rev-list", "--count", f"{new_tip}..HEAD") == "31"


@needs_merge_base
@pytest.mark.parametrize("unrelated,route", [(23, "normal"), (24, "only-session")])
def test_the_route_changes_at_the_alarm_depth(tmp_path, unrelated, route):
    """ahead counts the session commit too: 24 ahead is below the depth of 25, 25 is at it.
    --whole-branch leaves the depth as the only test (the unrelated commits are not named)."""
    origin, a, _b = _box(tmp_path, unrelated=unrelated)
    session = _session_commit(a)

    r = _run(a, "--commit", session, "--strict", "--whole-branch")

    assert r.returncode == 0, r.stdout + r.stderr
    assert f"ROUTE {route} ahead={unrelated + 1} bulk_alarm=25" in r.stdout
    files = _origin_files(origin)
    if route == "normal":
        assert _tip(origin, "main") == _tip(a)                       # the whole branch went
        assert f"local/u{unrelated - 1:02d}.txt" in files
    else:
        assert files == {"base.txt", "docs/session-note.md"}         # only the session's commit


@needs_merge_base
def test_the_depth_is_the_iteration_push_alarm_knob(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=2)
    session = _session_commit(a)

    r = _run(a, "--commit", session, "--strict", "--whole-branch",
             env={"ITERATION_PUSH_BULK_ALARM": "3"})

    assert "ROUTE only-session ahead=3 bulk_alarm=3" in r.stdout
    assert _origin_files(origin) == {"base.txt", "docs/session-note.md"}


def test_the_default_depth_is_the_one_iteration_push_alarms_at():
    pat = re.compile(r"ITERATION_PUSH_BULK_ALARM:-(\d+)")
    theirs, ours = pat.findall(PUSH_SH.read_text("utf-8")), pat.findall(SCRIPT.read_text("utf-8"))
    assert theirs and ours and theirs[0] == ours[0], (theirs, ours)


# --------------------------------------------------------------------------- #
# the route is a cherry-pick: it follows origin, and it refuses rather than overwrite
# --------------------------------------------------------------------------- #
@needs_merge_base
def test_an_origin_that_moved_on_elsewhere_is_built_upon_not_overwritten(tmp_path):
    origin, a, b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    _commit_file(b, "other.txt", "from another machine\n", "B: other")
    _must(b, "push", "-q", "origin", "main")
    b_tip = _tip(b)

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    new_tip = _tip(origin, "main")
    assert _must(origin, "rev-parse", f"{new_tip}^") == b_tip
    assert _origin_files(origin) == {"base.txt", "other.txt", "docs/session-note.md"}


@needs_merge_base
def test_a_conflicting_origin_change_is_refused_and_origin_is_left_alone(tmp_path):
    origin, a, b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    _commit_file(b, "base.txt", "REMOTE1\nbase2\nbase3\nbase4\nbase5\n", "B: edits the same line")
    _must(b, "push", "-q", "origin", "main")
    b_tip = _tip(b)

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 3, r.stdout + r.stderr
    assert "status=refused" in r.stdout and "detail=conflict" in r.stdout
    assert _tip(origin, "main") == b_tip


@needs_merge_base
def test_running_it_again_after_it_landed_ships_nothing_more(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    assert _run(a, "--commit", session, "--strict").returncode == 0
    landed = _tip(origin, "main")

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "status=already-landed" in r.stdout
    assert _tip(origin, "main") == landed


@needs_merge_base
def test_dry_run_builds_and_checks_but_pushes_nothing(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    old_tip = _tip(origin, "main")

    r = _run(a, "--commit", session, "--dry-run", "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"status=dry-run .*would_ship=([0-9a-f]{40}) commits=1 paths=2 ", r.stdout)
    assert m, r.stdout
    assert _must(a, "cat-file", "-t", m.group(1)) == "commit"
    assert _tip(origin, "main") == old_tip


@needs_merge_base
def test_a_bulk_box_with_no_session_commit_publishes_nothing(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=30)
    old_tip = _tip(origin, "main")

    r = _run(a, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "status=nothing-to-ship" in r.stdout
    assert _tip(origin, "main") == old_tip


@needs_merge_base
def test_a_sha_this_checkout_does_not_hold_is_refused(tmp_path):
    origin, a, b = _box(tmp_path, unrelated=30)
    _commit_file(b, "elsewhere.txt", "only on B\n", "B: not pushed")
    old_tip = _tip(origin, "main")

    r = _run(a, "--commit", _tip(b), "--strict")

    assert r.returncode == 3, r.stdout + r.stderr
    assert "detail=not-a-commit" in r.stdout
    assert _tip(origin, "main") == old_tip


def test_an_unknown_flag_is_refused_not_skipped(tmp_path):
    _origin, a, _b = _box(tmp_path, unrelated=0)
    r = _run(a, "--comit", "abc")
    assert r.returncode == 2
    assert "ROUTE" not in r.stdout


# --------------------------------------------------------------------------- #
# the runtime check: the property the route exists for is verified before the push
# --------------------------------------------------------------------------- #
@needs_merge_base
@pytest.mark.skipif(sys.platform == "win32", reason="the git shim is a POSIX shell script")
def test_a_build_that_drags_in_unshipped_history_is_refused_before_any_push(tmp_path):
    """Drop --merge-base from merge-tree (a shim on PATH): the merge then spans the box's whole
    unshipped history, which is exactly what this route must never publish. The check refuses."""
    origin, a, _b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    old_tip = _tip(origin, "main")
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "git"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'args=()\n'
        'for x in "$@"; do case "$x" in --merge-base=*) ;; *) args+=("$x");; esac; done\n'
        f'exec {shutil.which("git")} "${{args[@]}}"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    r = _run(a, "--commit", session, "--strict", env={"PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"})

    assert r.returncode == 3, r.stdout + r.stderr
    assert "status=refused" in r.stdout and "detail=check" in r.stdout
    assert _tip(origin, "main") == old_tip


@needs_merge_base
@pytest.mark.skipif(sys.platform == "win32", reason="the git shim is a POSIX shell script")
def test_an_unreadable_ahead_count_takes_the_session_only_route_never_the_branch_push(tmp_path):
    """A shim on PATH fails `rev-list --count <tip>..HEAD`, so the depth cannot be read. Counting
    that as 0 would pick the route that pushes the whole branch; it must ship only the session's
    commit."""
    origin, a, _b = _box(tmp_path, unrelated=30)
    session = _session_commit(a)
    old_tip = _tip(origin, "main")
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "git"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'c=0; h=0\n'
        'for x in "$@"; do case "$x" in --count) c=1;; *..HEAD) h=1;; esac; done\n'
        '[ "$c" = 1 ] && [ "$h" = 1 ] && exit 1\n'
        f'exec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    r = _run(a, "--commit", session, "--strict", env={"PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"})

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=unknown bulk_alarm=25" in r.stdout, r.stdout
    assert "status=shipped" in r.stdout
    assert _must(origin, "rev-list", "--count", f"{old_tip}..main") == "1"
    assert not any(f.startswith("local/") for f in _origin_files(origin))


@needs_merge_base
@pytest.mark.skipif(sys.platform == "win32", reason="the git shim is a POSIX shell script")
def test_an_unreadable_commit_list_takes_the_session_only_route_never_the_branch_push(tmp_path):
    """The same for whose commits they are: a shim fails `rev-list <tip>..HEAD` without --count,
    so the unpublished commits cannot be listed. That must never read as 'none unnamed'."""
    origin, a, _b = _box(tmp_path, unrelated=0)
    session = _session_commit(a)
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "git"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'c=0; h=0; r=0\n'
        'for x in "$@"; do case "$x" in --count) c=1;; rev-list) r=1;; *..HEAD) h=1;; esac; done\n'
        '[ "$r" = 1 ] && [ "$h" = 1 ] && [ "$c" = 0 ] && exit 1\n'
        f'exec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    r = _run(a, "--commit", session, "--strict", env={"PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"})

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=1 bulk_alarm=25 unnamed=unknown" in r.stdout, r.stdout
    assert "status=shipped" in r.stdout


# --------------------------------------------------------------------------- #
# outcome 1: the skill's Final.5 calls the route selector, not the bare branch push
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# a commit the caller did not name is another session's: it never goes out with this one
# (alpha's field reading of , 2026-12-16)
# --------------------------------------------------------------------------- #
@needs_merge_base
def test_a_commit_another_session_left_unpublished_is_never_published(tmp_path):
    """The measured shape: ahead=2 (a sibling session's unpublished commit and the session's own)
    on a shared checkout origin has moved past. The depth alone picked the normal route, which
    merges origin into the shared tree and pushes the sibling's commit with the session's."""
    origin, a, b = _box(tmp_path, unrelated=0)
    _commit_file(a, "sibling/wip.txt", "a sibling session's work\n", "wip: a sibling session")
    session = _session_commit(a)
    _commit_file(b, "elsewhere.txt", "from another machine\n", "elsewhere")
    _must(b, "push", "-q", "origin", "main")
    old_tip, local_head = _tip(origin, "main"), _tip(a)

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=2 bulk_alarm=25" in r.stdout
    assert "status=shipped" in r.stdout, r.stdout
    new_tip = _tip(origin, "main")
    assert _must(origin, "rev-list", "--count", f"{old_tip}..{new_tip}") == "1"
    assert _origin_files(origin) == {"base.txt", "docs/session-note.md", "elsewhere.txt"}
    # the shared tree is untouched: nothing merged in, the sibling's commit still local only
    assert _tip(a) == local_head
    assert _must(a, "status", "--porcelain") == ""
    assert not (a / "elsewhere.txt").exists()


def test_with_no_commit_named_a_sibling_commit_is_not_published(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=1)
    old_tip, local_head = _tip(origin, "main"), _tip(a)

    r = _run(a, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=1 bulk_alarm=25" in r.stdout
    assert "status=nothing-to-ship" in r.stdout
    assert _tip(origin, "main") == old_tip and _tip(a) == local_head


def test_when_every_unpublished_commit_is_named_the_normal_route_runs(tmp_path):
    origin, a, _b = _box(tmp_path, unrelated=0)
    first = _session_commit(a)
    _commit_file(a, "docs/second.md", "second\n", "second commit of the session")
    second = _tip(a)

    r = _run(a, "--commit", first, "--commit", second[:12], "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE normal ahead=2 bulk_alarm=25" in r.stdout
    assert _tip(origin, "main") == _tip(a)


# --------------------------------------------------------------------------- #
# , 2026-12-17: no remote, work in progress in the tree, a merge that does not land
# --------------------------------------------------------------------------- #
def test_a_repo_with_no_remote_publishes_nothing_and_is_not_a_failure(tmp_path):
    """A Mind may live on one box and on no host: its commit is the whole save."""
    repo = tmp_path / "solo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], capture_output=True, text=True, check=True)
    _must(repo, "config", "user.name", "solo")
    _must(repo, "config", "user.email", "solo@test.local")
    _commit_file(repo, "base.txt", BASE, "base commit")
    session = _session_commit(repo)

    r = _run(repo, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE no-remote" in r.stdout and "status=local-only" in r.stdout
    assert _tip(repo) == session and _must(repo, "status", "--porcelain") == ""
    # The loop's own push says the same thing, and tells nobody to push by hand.
    p = subprocess.run([BASH, str(PUSH_SH), "--repo", str(repo), "--min-commits", "1"],
                       capture_output=True, text=True)
    assert p.returncode == 0 and "no origin remote" in p.stdout + p.stderr, p.stdout + p.stderr
    assert "manually" not in p.stdout + p.stderr


@needs_merge_base
def test_work_in_progress_in_the_tree_is_never_merged_under(tmp_path):
    """Every unpublished commit is the session's own, so the depth and the naming test both pick
    the normal route. A tracked file somebody is still editing makes it only-session: origin is
    not merged into the tree under that work, and the session's commit still reaches origin."""
    origin, a, b = _box(tmp_path, unrelated=0)
    _commit_file(a, "core/tool.py", "v1\n", "a tool")
    _must(a, "push", "-q", "origin", "main")
    _must(b, "pull", "-q", "origin", "main")
    _commit_file(b, "elsewhere.txt", "from another machine\n", "elsewhere")
    _must(b, "push", "-q", "origin", "main")
    session = _session_commit(a)
    (a / "core" / "tool.py").write_text("v2, half written by another session\n", encoding="utf-8", newline="\n")
    local_head = _tip(a)

    r = _run(a, "--commit", session, "--strict")

    assert r.returncode == 0, r.stdout + r.stderr
    assert "ROUTE only-session ahead=1 bulk_alarm=25 unnamed=0 inflight=1" in r.stdout
    assert "status=shipped" in r.stdout, r.stdout
    assert {"docs/session-note.md", "elsewhere.txt"} <= _origin_files(origin)
    # the tree somebody is working in was not moved: no merge, the edit as it was
    assert _tip(a) == local_head and not (a / "elsewhere.txt").exists()
    assert (a / "core" / "tool.py").read_text("utf-8") == "v2, half written by another session\n"
    assert _must(origin, "show", "main:core/tool.py") == "v1"


def test_churn_in_the_agent_dirs_is_not_work_in_progress(tmp_path):
    """The agent dirs change under every session (journals, logs); that is the box's own
    bookkeeping, and the normal route settles it by itself."""
    origin, a, _b = _box(tmp_path, unrelated=0)
    _commit_file(a, "agents/zed/journal.jsonl", "row 1\n", "an agent file")
    _must(a, "push", "-q", "origin", "main")
    session = _session_commit(a)
    (a / "agents" / "zed" / "journal.jsonl").write_text("row 1\nrow 2\n", encoding="utf-8", newline="\n")

    r = _run(a, "--commit", session, "--strict")

    assert "ROUTE normal ahead=1 bulk_alarm=25 unnamed=0 inflight=0" in r.stdout, r.stdout + r.stderr
    assert "docs/session-note.md" in _origin_files(origin)


@needs_merge_base
def test_a_commit_origin_already_holds_by_another_id_does_not_block_the_normal_route(tmp_path):
    """An only-session ship leaves the local commit beside its shipped copy: two commits, one
    change. Counted as another session's unpublished work it would pin the checkout to the
    only-session route, and it would never pull again."""
    origin, a, _b = _box(tmp_path, unrelated=0)
    first = _session_commit(a)
    r1 = _run(a, "--commit", first, "--strict", env={"ITERATION_PUSH_BULK_ALARM": "1"})
    assert "status=shipped" in r1.stdout, r1.stdout + r1.stderr
    assert _tip(origin, "main") != first                    # shipped as another commit
    _commit_file(a, "docs/second.md", "second\n", "a later session's commit")
    second = _tip(a)

    r2 = _run(a, "--commit", second, "--strict")

    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert "ROUTE normal ahead=2 bulk_alarm=25 unnamed=0 inflight=0" in r2.stdout, r2.stdout
    assert _must(origin, "merge-base", "--is-ancestor", second, "main") == ""
    assert "docs/second.md" in _origin_files(origin)


@needs_merge_base
def test_when_the_normal_routes_merge_does_not_land_the_commit_is_still_published(tmp_path):
    """The normal route merges origin in before it pushes, and declines a merge that would
    write over a file in the way. Its push then has nothing it can send. The session's commit
    is published the other way, which needs no merge, and the tree stays as it was."""
    origin, a, b = _box(tmp_path, unrelated=0)
    _commit_file(b, "elsewhere.txt", "from another machine\n", "elsewhere")
    _must(b, "push", "-q", "origin", "main")
    session = _session_commit(a)
    (a / "elsewhere.txt").write_text("an untracked local file of the same name\n", encoding="utf-8", newline="\n")
    local_head = _tip(a)

    r = _run(a, "--commit", session, "--strict")

    assert "ROUTE normal ahead=1" in r.stdout, r.stdout + r.stderr
    assert "ROUTE only-session" in r.stdout and "fell_back=1" in r.stdout, r.stdout + r.stderr
    assert "status=shipped" in r.stdout and r.returncode == 0, r.stdout + r.stderr
    assert {"docs/session-note.md", "elsewhere.txt"} <= _origin_files(origin)
    assert _tip(a) == local_head
    assert (a / "elsewhere.txt").read_text("utf-8") == "an untracked local file of the same name\n"


def _final5_block() -> str:
    text = SKILL.read_text("utf-8")
    start = text.index("### Phase Final.5")
    return text[start:text.index("## Chaining", start)]


def test_final5_publishes_through_the_route_selector():
    bash_lines = re.findall(r"^Bash:.*$", _final5_block(), re.M)
    assert any("session-close-push.sh" in ln for ln in bash_lines), bash_lines
    assert not any("iteration-push.sh --min-commits 1" in ln for ln in bash_lines), bash_lines


def test_the_skill_chaining_list_names_the_script():
    text = SKILL.read_text("utf-8")
    chaining = text[text.index("## Chaining"):]
    assert "session-close-push.sh" in chaining
