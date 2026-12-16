"""test_session_close_push.py — : encode-session Phase Final.5 must publish the
session's own commit, never a worker box's whole local main.

Black-box subprocess tests of session-close-push.sh against HERMETIC tmp git repos: a bare
"origin" plus two clones (A = the box under test, B = another machine), file:// remotes only,
no network — the harness of test_iteration_push.py.

The scenario under test is the one bravo measured (g-115-15166): a box whose main is never
pushed and sits hundreds of commits ahead of origin runs the session-close push. Pre-fix that
was `iteration-push.sh --min-commits 1`, which pushes the whole branch. Post-fix the route is
chosen by the ahead count against the stranded-depth alarm depth:

  * below it  -> iteration-push.sh --min-commits 1, exactly as before;
  * at/above  -> ONLY the commit(s) named with --commit reach origin, built onto origin's tip
                 inside the object store, local main/index/worktree untouched.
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
    """ahead counts the session commit too: 24 ahead is below the depth of 25, 25 is at it."""
    origin, a, _b = _box(tmp_path, unrelated=unrelated)
    session = _session_commit(a)

    r = _run(a, "--commit", session, "--strict")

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

    r = _run(a, "--commit", session, "--strict", env={"ITERATION_PUSH_BULK_ALARM": "3"})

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


# --------------------------------------------------------------------------- #
# outcome 1: the skill's Final.5 calls the route selector, not the bare branch push
# --------------------------------------------------------------------------- #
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
