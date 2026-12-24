"""framework-merge.sh: a cloned install goes to a newer or an older release and keeps its own work.

What an update of a customer's Mind must never do is lose that customer's work or leave a tree that is half one release
and half another. Every case here is a real origin with four releases and a real clone, and the command is read from a
pipe, as the update-framework skill runs it.

* forward, back, forward again and on to a later release, for every history an install can have: a plain clone, one that
  took a release back by hand, one copied into a repository of its own, a shallow one, and one that holds a release
  without a tag;
* a clone made before the releases' history started anew is refused whole, and the guide's way out keeps its owner's work;
* an update killed at every file it writes, by this command and by a plain `git merge`, then run again;
* no room for one of the command's own work lists (a full /tmp): it never takes the empty list for a whole tree;
* no room while git calls a merge off, or while a copy is joined to the releases: nothing stays that stops a later run;
* own work that stands in the way is named and never touched.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402

TOOL = TESTS.parent / "framework-merge.sh"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
ENV.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
WHO = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

MANY = [f"core/lib/m{i}.txt" for i in range(8)]


def release_files(n):
    """Release v1.<n>.0: its version, files that change in each, one that comes in v1.1.0, one that goes in it."""
    files = {"mind_api/src/__init__.py": f'__version__ = "1.{n}.0"\n',
             "CLAUDE.md": f"rules of release {n}\n" + "shared line\n" * 8 + "your notes:\n",
             "core/same.txt": "never changes\n",
             **{rel: f"{rel} of release {n}\n" for rel in MANY}}
    files["core/retired.txt" if n == 0 else "core/added.txt"] = f"only from here to there, {n}\n"
    return files


NOTE = "- the ferry leaves at nine\n"
OWN = {"core/mine.txt": "a script of my own\n", "agents/a/journal.txt": "day one\n",
       "core/added": "mine, with a name that is half of another's\n"}


def want(n):
    """What the install must hold on release n: that release's files, its own note in one of them, its own files."""
    files = release_files(n)
    files["CLAUDE.md"] += NOTE
    return {**files, **OWN}


def g(repo, *args, check=True, **env):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env={**ENV, **WHO, **env})
    assert r.returncode == 0 or not check, (args, r.stdout, r.stderr)
    return r.stdout.strip()


def put(repo, files):
    for rel, text in files.items():
        p = Path(repo) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


def commit(repo, files, message, gone=(), day=None):
    """`day`: a release's commit has a time of its own, long before any of the customer's."""
    put(repo, files)
    for rel in gone:
        (Path(repo) / rel).unlink()
    g(repo, "add", "-A")
    when = {} if day is None else dict.fromkeys(("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"), f"2026-10-2{day}T12:00:00Z")
    g(repo, "commit", "-qm", message, **when)


def held(repo):
    """Every file outside .git, by content."""
    root = Path(repo)
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts}


def merge(repo, *args, env=None):
    with open(TOOL, "rb") as script:
        return subprocess.run([BASH, "-s", "--", *args], cwd=str(repo), stdin=script, capture_output=True, text=True,
                              env={**ENV, **(WHO if env is None else env)}, timeout=120)


def on(repo, n):
    """The install holds release n whole, with its own work, and nothing is left over."""
    assert held(repo) == want(n)
    assert g(repo, "status", "--porcelain") == ""
    assert not list((Path(repo) / ".git").glob("framework-merge")) and not (Path(repo) / ".git/index.lock").exists()


@pytest.fixture(scope="module")
def origin(tmp_path_factory):
    """The staging repo: releases v1.0.0 to v1.3.0, each a tagged commit on main."""
    repo = tmp_path_factory.mktemp("origin")
    g(repo, "init", "-q", "-b", "main")
    for n in range(4):
        commit(repo, release_files(n), f"release {n}", gone=["core/retired.txt"] if n == 1 else (), day=n)
        g(repo, "tag", f"v1.{n}.0")
    return repo


@pytest.fixture
def clone(origin, tmp_path):
    """A customer on v1.0.0 with commits of their own."""
    repo = tmp_path / "mind"
    g(tmp_path, "clone", "-q", str(origin), str(repo))
    g(repo, "reset", "-q", "--hard", "v1.0.0")
    own_work(repo)
    return repo


def own_work(repo):
    text = (Path(repo) / "CLAUDE.md").read_text(encoding="utf-8")
    commit(repo, {"core/mine.txt": OWN["core/mine.txt"], "CLAUDE.md": text + NOTE}, "my own work, before my first agent")
    commit(repo, OWN, "my first agent")


# --------------------------------------------------------------------------- forward, back, forward again


def plain(clone, origin, tmp_path):
    return clone


def taken_back_by_hand(clone, origin, tmp_path):
    """Updated with `git merge`, then `git revert -m 1`: git now calls v1.1.0 merged and would keep the old files."""
    g(clone, "merge", "-q", "--no-edit", "v1.1.0")
    g(clone, "revert", "-m", "1", "--no-edit", "HEAD")
    return clone


def copied_into_its_own_repository(clone, origin, tmp_path):
    """The files were copied next to the customer's own; no commit ever held the release alone."""
    repo = tmp_path / "copied"
    repo.mkdir()
    g(repo, "init", "-q", "-b", "main")
    put(repo, release_files(0))
    own_work(repo)
    g(repo, "fetch", "-q", str(origin), "refs/tags/v*:refs/tags/v*")
    return repo


def shallow(clone, origin, tmp_path):
    """`git clone --depth 1`, no branch checked out: one commit, and the tags fetched later bring theirs."""
    repo = tmp_path / "shallow"
    g(tmp_path, "clone", "-q", "--depth", "1", "--branch", "v1.0.0", origin.as_uri(), str(repo))
    assert g(repo, "rev-list", "--count", "HEAD") == "1"
    own_work(repo)
    g(repo, "fetch", "-q", "--all", "--tags")
    return repo


HISTORIES = [plain, taken_back_by_hand, copied_into_its_own_repository, shallow]


@pytest.mark.parametrize("history", HISTORIES, ids=lambda f: f.__name__)
def test_forward_back_forward_and_on_keeps_the_installs_own_work(history, clone, origin, tmp_path):
    repo = history(clone, origin, tmp_path)
    on(repo, 0)
    for n in (1, 0, 1, 2, 0, 3, 2):
        r = merge(repo, f"v1.{n}.0")
        assert r.returncode == 0, (n, r.stdout, r.stderr)
        assert f"this checkout holds v1.{n}.0" in r.stdout and "CLAUDE.md" in r.stdout  # it names the file it differs in
        on(repo, n)


def cloned_before(origin, folder, title="release 0"):
    """A clone from before the releases' history started anew: the same releases at the same times, under other ids."""
    folder.mkdir()
    g(folder, "init", "-q", "-b", "main")
    commit(folder, {"core/long-gone.txt": "older than any release there is now\n"}, "the years before", day=0)
    commit(folder, release_files(0), title, gone=["core/long-gone.txt"], day=0)
    g(folder, "tag", "v1.0.0")
    own_work(folder)
    g(folder, "remote", "add", "origin", str(origin))
    return folder


@pytest.mark.parametrize("kind", ["its_old_tag_kept", "every_tag_taken_anew", "in_a_repository_of_its_own", "shallow",
                                  "a_later_release_copied_in"])
def test_a_clone_from_before_the_history_started_anew_is_refused(kind, origin, tmp_path):
    """The two histories are never joined, whatever the clone looks like by now."""
    repo = own = cloned_before(origin, tmp_path / "old")
    if kind == "shallow":  # of the customer's own repository, and so short that no release is in it
        g(tmp_path, "clone", "-q", "--depth", "2", own.as_uri(), "one")
        repo = tmp_path / "one"
        g(repo, "remote", "add", "framework", str(origin))
    if kind == "in_a_repository_of_its_own":
        g(repo, "remote", "rename", "origin", "framework")
    if kind == "a_later_release_copied_in":  # no commit of the releases brought the one it holds
        commit(repo, release_files(1), "the new files", gone=["core/retired.txt"])
    g(repo, "fetch", "-q", "--all", "--tags", *(["--force"] if kind == "every_tag_taken_anew" else []), check=False)
    before, head = held(repo), g(repo, "rev-parse", "HEAD")
    for tag in ("v1.2.0", "v1.3.0"):
        assert g(repo, "merge-base", "HEAD", tag, check=False) == ""
        r = merge(repo, tag)
        if kind == "shallow":
            assert r.returncode == 2 and "git fetch --unshallow --tags" in r.stderr, (r.stdout, r.stderr)
            g(repo, "fetch", "-q", "--unshallow", "--tags", check=False)
            r, kind = merge(repo, tag), "whole again"
        assert r.returncode == 2 and "made before 19 December 2026" in r.stderr, (r.stdout, r.stderr)
    assert (held(repo), g(repo, "rev-parse", "HEAD"), g(repo, "status", "--porcelain")) == (before, head, "")


@pytest.mark.parametrize("env_local", ["ENVIRONMENT_ID=local\nMY_KEY=x\n", None])
def test_the_guides_way_out_of_an_old_clone_keeps_its_owners_work(env_local, origin, tmp_path):
    guide = (TESTS.parents[2] / "SETUP.md").read_text(encoding="utf-8")
    block = re.search(r"^ *cd \.\. && mv my-mind-project .*?(?=^ *```)", guide, re.S | re.M).group(0)
    repo = cloned_before(origin, tmp_path / "my-mind-project")
    put(repo, {".env.local": env_local} if env_local else {})
    put(repo, {"world/w.txt": "what it knows\n"})  # the default place
    # started outside the folder: Windows renames no folder that a process was started in
    r = subprocess.run([BASH, "-ec", "cd my-mind-project\n" + block.replace("<this-repo>", origin.as_posix())], cwd=str(tmp_path),
                       capture_output=True, text=True, env={**ENV, **WHO}, timeout=120)
    assert r.returncode == 0, (r.stdout, r.stderr)
    now = held(repo)
    assert now["agents/a/journal.txt"] == OWN["agents/a/journal.txt"]
    assert now[".env.local"] == (env_local or "ENVIRONMENT_ID=local\n")
    assert now["world/w.txt"] == "what it knows\n"
    assert {k: v for k, v in now.items() if k in release_files(3)} == release_files(3)
    assert g(repo, "rev-list", "--max-parents=0", "HEAD") == g(origin, "rev-list", "--max-parents=0", "main")
    assert held(tmp_path / "old-mind")["core/mine.txt"] == OWN["core/mine.txt"]


def test_a_shallow_clone_goes_back_past_its_first_commit_once_it_has_the_rest(origin, tmp_path):
    repo = tmp_path / "shallow"
    g(tmp_path, "clone", "-q", "--depth", "1", "--branch", "v1.2.0", origin.as_uri(), str(repo))
    own_work(repo)
    g(repo, "fetch", "-q", "--all", "--tags")
    r = merge(repo, "v1.0.0")
    assert r.returncode == 2 and "git fetch --unshallow --tags" in r.stderr, (r.stdout, r.stderr)
    on(repo, 2)
    g(repo, "fetch", "-q", "--unshallow", "--tags")
    for n in (0, 3):
        r = merge(repo, f"v1.{n}.0")
        assert r.returncode == 0, (r.stdout, r.stderr)
        on(repo, n)


def test_going_to_a_release_without_this_command_says_how_to_leave_it_again(clone, origin):
    said = "git show <tag>:core/scripts/framework-merge.sh"
    assert said in merge(clone, "v1.1.0").stdout
    g(clone, "worktree", "add", "-q", "--detach", str(clone.parent / "wt"), "v1.2.0")
    commit(clone.parent / "wt", {"core/scripts/framework-merge.sh": "the command\n"}, "a release that has it")
    g(clone.parent / "wt", "tag", "-f", "v1.2.0")
    r = merge(clone, "v1.2.0")
    assert r.returncode == 0 and said not in r.stdout, (r.stdout, r.stderr)


def test_the_guides_block_for_a_copy_works_where_the_commit_checks_refuse_the_framework(origin, tmp_path):
    """Every session switches the commit checks on, and they refuse the framework as one commit: its publish workflow names
    a sample key, for one. A customer who keeps the copy in a repository of their own could not take the first step."""
    guide = (TESTS.parents[2] / "SETUP.md").read_text(encoding="utf-8")
    block = re.search(r"^ *git init .*?(?=^ *```)", guide, re.S | re.M).group(0)
    repo, checks = tmp_path / "copy", tmp_path / "checks"
    put(repo, want(0))
    put(checks, {"pre-commit": "#!/bin/sh\nexit 1\n"})
    (checks / "pre-commit").chmod(0o755)
    g(repo, "init", "-q", "-b", "main")
    g(repo, "config", "core.hooksPath", checks.as_posix())
    r = subprocess.run([BASH, "-ec", block.replace("<this-repo>", f"'{origin.as_posix()}'")], cwd=str(repo), capture_output=True,
                       text=True, env={**ENV, **WHO}, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert merge(repo, "v1.1.0").returncode == 0
    on(repo, 1)


def test_the_same_release_again_changes_nothing(clone):
    assert merge(clone, "v1.1.0").returncode == 0
    head = g(clone, "rev-parse", "HEAD")
    r = merge(clone, "v1.1.0")
    assert r.returncode == 0 and "already holds v1.1.0" in r.stdout
    assert g(clone, "rev-parse", "HEAD") == head
    on(clone, 1)


@pytest.mark.parametrize("to", [0, 3])
@pytest.mark.parametrize("own_tag, at", [("v9.0.0", "HEAD"), ("v1.1.0", "HEAD"), ("v1.1.0", "HEAD~1")])
@pytest.mark.parametrize("history", ["cloned", "pushed_to_its_own_origin", "copied"])
def test_a_release_without_a_tag_is_looked_for_in_the_releases_only(history, own_tag, at, to, origin, tmp_path):
    """v1.1.0 was on the releases' main and never got its tag. The newest commit that `origin` and this install share, and a
    `v` tag, can be the customer's own: taken for the release, they took every own file away, with rc 0."""
    repo = tmp_path / "mind"
    if history == "copied":
        g(tmp_path, "init", "-q", "-b", "main", str(repo))
        commit(repo, release_files(1), "my own Mind")
    else:
        g(tmp_path, "clone", "-q", "--no-tags", str(origin), str(repo))
        g(repo, "reset", "-q", "--hard", g(origin, "rev-parse", "v1.1.0"))
    own_work(repo)
    g(repo, "tag", own_tag, at)
    if history != "cloned":
        g(tmp_path, "init", "-q", "--bare", "-b", "main", "own.git")
        g(repo, "remote", "remove", "origin", check=False)
        g(repo, "remote", "add", "origin", str(tmp_path / "own.git"))
        g(repo, "push", "-q", "origin", "HEAD:main")
        g(repo, "fetch", "-q", "origin")
        g(repo, "remote", "set-head", "origin", "main")  # as in a clone of it
    g(repo, "fetch", "-q", "--no-tags", str(origin), "refs/tags/v1.0.0:refs/tags/v1.0.0")
    r = merge(repo, "v1.0.0")  # only an own tag inside the releases' history can tell yet what v1.1.0 held
    found = own_tag == "v1.1.0" and history != "copied"
    assert r.returncode == (0 if found else 2), (r.stdout, r.stderr)
    assert own_tag == "v1.1.0" or "v1.1.0, which is neither a release tag here" in r.stderr
    on(repo, 0 if found else 1)
    g(repo, "fetch", "-q", str(origin), "refs/tags/v*:refs/tags/v*", check=False)  # git keeps an own tag of the same name
    if own_tag != "v1.1.0":
        g(repo, "tag", "-d", "v1.1.0")
    for n in (to, 2):
        r = merge(repo, f"v1.{n}.0")
        assert r.returncode == 0, (n, r.stdout, r.stderr)
        on(repo, n)


# --------------------------------------------------------------------------- cut off, at every file

needs_proc = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="the kill finds git by /proc")

# A smudge filter: git runs it for each file it writes. At the k-th it kills git, and the command that started git too.
CUT = """#!/bin/sh
n=$(($(cat "$0.n" 2>/dev/null || echo 0) + 1)); echo $n > "$0.n"
if [ $n = "$(cat "$0.at")" ]; then
  read -r a b c tool d 2>/dev/null < .git/framework-merge; [ -z "$tool" ] || [ -e "$0.git-only" ] || kill -9 $tool
  p=$PPID; while [ $p -gt 1 ] && [ "$(cat /proc/$p/comm)" != git ]; do p=$(sed 's/.*) //' /proc/$p/stat | cut -d' ' -f2); done
  while [ $p -gt 1 ] && [ "$(cat /proc/$p/comm)" = git ]; do q=$(sed 's/.*) //' /proc/$p/stat | cut -d' ' -f2); kill -9 $p; p=$q; done
fi
cat
"""


def cut_at(repo, tmp_path, k, git_only=False):
    script = tmp_path / "cut.sh"
    script.write_text(CUT, encoding="utf-8")
    for name in ("cut.sh.n", "cut.sh.git-only"):
        (tmp_path / name).unlink(missing_ok=True)
    (tmp_path / "cut.sh.at").write_text(str(k))
    if git_only:
        (tmp_path / "cut.sh.git-only").touch()
    g(repo, "config", "filter.cut.smudge", f"sh '{script}'")
    (repo / ".git/info/attributes").write_text("* filter=cut\n")


# v1.0.0 -> v1.1.0 writes the version, CLAUDE.md, the eight and the new file.
WRITES = len(MANY) + 3


def half_updated(repo):
    files = held(repo)
    return files != want(0) and files != want(1)


@needs_proc
@pytest.mark.parametrize("history", [plain, copied_into_its_own_repository], ids=lambda f: f.__name__)
def test_an_update_killed_at_any_file_is_finished_by_running_it_again(history, clone, origin, tmp_path):
    first = history(clone, origin, tmp_path)
    halves = 0
    for k in range(1, WRITES + 1):
        repo = tmp_path / f"k{k}"
        g(tmp_path, "clone", "-q", str(first), str(repo))
        if history is copied_into_its_own_repository:
            g(repo, "fetch", "-q", str(first), "refs/tags/v*:refs/tags/v*")
        cut_at(repo, tmp_path, k)
        assert merge(repo, "v1.1.0").returncode == -9, k
        halves += half_updated(repo)
        r = merge(repo, "v1.1.0")
        assert r.returncode == 0 and "was cut off" in r.stdout, (k, r.stdout, r.stderr)
        on(repo, 1)
        assert merge(repo, "v1.0.0").returncode == 0  # and the way back is still there
        on(repo, 0)
    assert halves >= WRITES - 1  # the kills landed where they were meant to


@needs_proc
def test_when_only_git_is_killed_the_command_puts_the_files_back_itself(clone, tmp_path):
    for k in (1, 5, WRITES):
        cut_at(clone, tmp_path, k, git_only=True)
        r = merge(clone, "v1.1.0")
        assert r.returncode == 2 and "holds v1.0.0 as before" in r.stderr, (k, r.stdout, r.stderr)
        on(clone, 0)


@needs_proc
def test_a_cut_off_update_can_be_left_for_the_old_release_or_another(clone, tmp_path):
    cut_at(clone, tmp_path, 6)
    assert merge(clone, "v1.1.0").returncode == -9 and half_updated(clone)
    assert merge(clone, "v1.0.0").returncode == 0  # the one it still holds by its last commit
    on(clone, 0)
    cut_at(clone, tmp_path, 6)
    assert merge(clone, "v1.1.0").returncode == -9
    assert merge(clone, "v1.2.0").returncode == 0
    on(clone, 2)


@needs_proc
def test_a_plain_merge_that_was_cut_off_is_finished_once_the_caller_says_so(clone, origin, tmp_path):
    """What an older release's own instructions run. It leaves a dead lock and no note."""
    for k in range(1, WRITES + 1):
        repo = tmp_path / f"p{k}"
        g(tmp_path, "clone", "-q", str(clone), str(repo))
        cut_at(repo, tmp_path, k)
        g(repo, "merge", "--no-edit", "v1.1.0", check=False)
        half = held(repo)
        assert (repo / ".git/index.lock").exists(), k
        if k == 6:
            r = merge(repo, "v1.1.0")
            assert r.returncode == 2 and "--cut-off" in r.stderr and held(repo) == half, r.stderr
        r = merge(repo, "v1.1.0", "--cut-off")
        assert r.returncode == 0, (k, r.stdout, r.stderr)
        on(repo, 1)


@needs_proc
def test_a_file_neither_release_holds_is_kept_before_it_is_put_back(origin, tmp_path):
    """And no name or address is needed for it: a clone nobody ever committed in is recovered too."""
    repo = tmp_path / "mind"
    g(tmp_path, "clone", "-q", str(origin), str(repo))
    g(repo, "reset", "-q", "--hard", "v1.0.0")
    cut_at(repo, tmp_path, 7)
    assert merge(repo, "v1.1.0", env={}).returncode == -9
    (repo / MANY[0]).write_text("half a line of rele", encoding="utf-8")
    r = merge(repo, "v1.1.0", env={})
    assert r.returncode == 0 and "1 file(s) that neither release holds" in r.stdout, (r.stdout, r.stderr)
    assert held(repo) == release_files(1)
    ref = g(repo, "for-each-ref", "--format=%(refname)", "refs/framework-merge/")
    assert g(repo, "show", f"{ref}:{MANY[0]}") == "half a line of rele"


# --------------------------------------------------------------------------- no room for a work list, or for git's report

# Stands in for sort and tr: the k-th list that one of them writes has room for its first bytes only.
NO_ROOM = """case "$(readlink /proc/$$/fd/1)" in */tmp.*/*)
  n=$(($(cat '{count}' 2>/dev/null || echo 0) + 1)); echo $n > '{count}'
  [ $n != {k} ] || {{ {real} "$@" | head -c {room}; echo 'no room' >&2; exit 2; }} ;;
esac
exec {real} "$@"
"""
# The three that the shell or git writes. /dev/full is only for the shell's: git, as root, puts its file in the device's place.
NO_ROOM_AT = {name: 'd="$({real} "$@")" && ln -s ' + place + ' "$d/' + name + '" && echo "$d"\n'
              for name, place in (("odd", "/dev/full"), ("index", '"$d/no/room"'), ("out", '"$d/no/room"'))}


def shimmed(folder, script, *names, **parts):
    """An environment in which each of `names` is this script; {real} in it is the program itself."""
    folder.mkdir()
    for name in names:
        real = subprocess.run([BASH, "-c", f"command -v {name}"], capture_output=True, text=True).stdout.strip()
        text = script.format(real=real, **parts) if parts else script.replace("{real}", real)
        (folder / name).write_text("#!/bin/sh\n" + text, encoding="utf-8")
        (folder / name).chmod(0o755)
    return {**WHO, "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}


@needs_proc
@pytest.mark.parametrize("room", [0, -5], ids=["none", "all but five bytes"])
@pytest.mark.parametrize("state", ["in order", "unsaved work in the way", "cut off"])
def test_a_list_without_room_is_never_taken_for_the_whole_one(state, room, clone, tmp_path):
    """A full /tmp, at each list in turn. What the command answers must be true, and with room again it must finish."""
    if state == "unsaved work in the way":
        put(clone, {"CLAUDE.md": "unsaved\n"})
    if state == "cut off":
        cut_at(clone, tmp_path, 7)
        assert merge(clone, "v1.1.0").returncode == -9
        put(clone, {MANY[0]: "half a line of rele"})
    was = held(clone)
    shutil.copytree(clone, tmp_path / "with-room", symlinks=True)
    odd = re.findall(r"(\d+) file\(s\) that neither release holds", merge(tmp_path / "with-room", "v1.1.0").stdout)
    for at in [*NO_ROOM_AT, *range(1, 99)]:
        repo, count, folder = tmp_path / f"mind-{at}", tmp_path / f"count-{at}", tmp_path / f"bin-{at}"
        shutil.copytree(clone, repo, symlinks=True)
        env = (shimmed(folder, NO_ROOM_AT[at], "mktemp") if at in NO_ROOM_AT
               else shimmed(folder, NO_ROOM, "sort", "tr", count=count, k=at, room=room))
        r = merge(repo, "v1.1.0", env=env)
        now, said = held(repo), (at, r.stdout, r.stderr)
        if at not in NO_ROOM_AT and int(count.read_text()) < at:
            break  # there are no more lists
        if r.returncode == 1:  # half-way: the next run will know, and only the new release's own file may be gone
            assert (repo / ".git/framework-merge").exists() and {*was} - {*now} <= {"core/added.txt"}, said
        else:
            assert now == (want(1) if r.returncode == 0 else want(0) if state == "cut off" else was), said
        assert re.findall(r"(\d+) file\(s\) that neither release holds", r.stdout) in ([], odd), said
        if state != "unsaved work in the way":
            r = merge(repo, "v1.1.0")
            assert r.returncode == 0, (at, r.stdout, r.stderr)
            on(repo, 1)
        if state == "cut off":
            kept = g(repo, "for-each-ref", "--format=%(refname)", "refs/framework-merge/").split()
            assert "half a line of rele" in [g(repo, "show", f"{ref}:{MANY[0]}") for ref in kept], at
    assert at > (9 if state == "cut off" else 3)


@needs_proc
def test_an_index_that_a_power_cut_emptied_is_not_a_whole_tree(clone, tmp_path):
    cut_at(clone, tmp_path, 2)  # before the release's new file: only git could tell what is different
    assert merge(clone, "v1.1.0").returncode == -9
    (clone / ".git/index").write_bytes(b"")
    r = merge(clone, "v1.1.0")
    assert r.returncode == 1 and (clone / ".git/framework-merge").exists(), (r.stdout, r.stderr)
    (clone / ".git/index").unlink()
    g(clone, "read-tree", "HEAD")
    assert merge(clone, "v1.1.0").returncode == 0
    on(clone, 1)


def test_a_finished_merge_is_called_finished_whatever_git_answers(clone, tmp_path):
    """With no room for its report git ends with 128 although the release is merged and committed."""
    late = '{real} "$@"; rc=$?\ncase " $* " in *" --no-edit "*) exit 128 ;; esac\nexit $rc\n'
    r = merge(clone, "v1.1.0", env=shimmed(tmp_path / "bin", late, "git"))
    assert r.returncode == 0 and "this checkout holds v1.1.0" in r.stdout and "as before" not in r.stderr, (r.stdout, r.stderr)
    on(clone, 1)


def test_an_update_begins_only_once_its_note_is_written(clone):
    (clone / ".git/framework-merge").mkdir()  # nothing can be written at that name, whoever runs this
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and "nothing changed" in r.stderr and held(clone) == want(0), (r.stdout, r.stderr)


@needs_proc
def test_a_copy_is_no_old_clone_only_because_a_list_has_no_room(clone, origin, tmp_path):
    """An empty list of the releases' commits says nothing about this checkout's history."""
    repo = copied_into_its_own_repository(clone, origin, tmp_path)
    was, head = held(repo), g(repo, "rev-parse", "HEAD")
    full = 'case "$(readlink /proc/$$/fd/1)" in */theirs) exit 128 ;; esac\nexec {real} "$@"\n'
    r = merge(repo, "v1.1.0", env=shimmed(tmp_path / "bin", full, "git"))
    assert r.returncode == 2 and "nothing changed" in r.stderr and "19 December" not in r.stderr, (r.stdout, r.stderr)
    assert held(repo) == was and g(repo, "rev-parse", "HEAD") == head
    assert merge(repo, "v1.1.0").returncode == 0
    on(repo, 1)


@pytest.mark.parametrize("at", ["its merge", "its ref", "the note"])
def test_a_copy_that_could_not_be_joined_is_as_it_was(at, clone, origin, tmp_path):
    """No room while the held release is recorded as merged: a merge that stayed open would stop every later run."""
    repo = copied_into_its_own_repository(clone, origin, tmp_path)
    was, head, note = held(repo), g(repo, "rev-parse", "HEAD"), repo / ".git/framework-merge"
    full = {"its merge": 'case " $* " in *" -s ours "*) {real} rev-parse HEAD > .git/MERGE_HEAD; exit 128 ;; esac\n',
            "its ref": 'case " $* " in *" update-ref HEAD "*) exit 128 ;; esac\n', "the note": ""}[at]
    if at == "the note":
        note.mkdir()
    r = merge(repo, "v1.1.0", env=shimmed(tmp_path / "bin", full + 'exec {real} "$@"\n', "git"))
    if at == "the note":
        note.rmdir()
    if r.returncode != 0:
        assert r.returncode == 2 and "nothing changed" in r.stderr, (r.stdout, r.stderr)
        assert held(repo) == was and g(repo, "rev-parse", "HEAD") == head and not (repo / ".git/MERGE_HEAD").exists()
        assert merge(repo, "v1.1.0").returncode == 0
    on(repo, 1)


def test_a_commit_that_an_agent_makes_while_a_copy_is_joined_is_kept(clone, origin, tmp_path):
    """HEAD moves only from the commit the join was made on. Over any other it would take that commit off the branch."""
    repo = copied_into_its_own_repository(clone, origin, tmp_path)
    at_work = """case " $* " in *" update-ref HEAD "*) echo 'day two' >> agents/a/journal.txt; {real} commit -qam 'an agent at work' ;; esac
exec {real} "$@"
"""
    r = merge(repo, "v1.1.0", env=shimmed(tmp_path / "bin", at_work, "git"))
    assert r.returncode == 2 and "nothing changed" in r.stderr and not (repo / ".git/framework-merge").exists(), (r.stdout, r.stderr)
    assert g(repo, "log", "-1", "--format=%s") == "an agent at work"
    assert merge(repo, "v1.1.0").returncode == 0
    assert held(repo) == {**want(1), "agents/a/journal.txt": "day one\nday two\n"} and g(repo, "status", "--porcelain") == ""


def test_an_abort_that_had_no_room_for_the_index_is_finished_later(clone, tmp_path):
    """git puts the files back first and writes the index last. Without that last step it refuses every later abort."""
    commit(clone, {MANY[3]: "my own line\n"}, "my own change of a line both releases have")
    was, aside = held(clone), tmp_path / "aside"
    aside.mkdir()
    full = """case " $* " in *" merge --abort "*|*" reset -q "*)
  cp .git/index .git/MERGE_HEAD '{aside}' && {real} "$@" && cp '{aside}/index' '{aside}/MERGE_HEAD' .git; exit 128 ;;
esac
exec {real} "$@"
"""
    r = merge(clone, "v1.1.0", env=shimmed(tmp_path / "bin", full, "git", aside=aside))
    assert r.returncode == 1 and held(clone) == was and (clone / ".git/MERGE_HEAD").exists(), (r.stdout, r.stderr)
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and MANY[3] in r.stderr and held(clone) == was, (r.stdout, r.stderr)
    assert g(clone, "status", "--porcelain") == "" and not (clone / ".git/MERGE_HEAD").exists()


# --------------------------------------------------------------------------- own work in the way


def test_lines_both_sides_changed_are_named_and_nothing_changes(clone):
    commit(clone, {MANY[2]: "my own version\n"}, "my change")
    before, head = held(clone), g(clone, "rev-parse", "HEAD")
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and f"  {MANY[2]}\n" in r.stderr and MANY[3] not in r.stderr, r.stderr
    assert held(clone) == before and g(clone, "rev-parse", "HEAD") == head and g(clone, "status", "--porcelain") == ""
    # What it says to do, done.
    g(clone, "checkout", "v1.1.0", "--", MANY[2])
    g(clone, "commit", "-qm", "take the release's copy")
    assert merge(clone, "v1.1.0").returncode == 0
    on(clone, 1)


@pytest.mark.parametrize("rel,text", [("CLAUDE.md", "unsaved\n"), ("core/added.txt", "a file of mine\n")],
                         ids=["an unsaved edit", "an untracked file"])
def test_uncommitted_work_where_the_release_writes_is_refused_and_left_alone(clone, rel, text):
    put(clone, {rel: text})
    before = held(clone)
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and rel in r.stderr and held(clone) == before, r.stderr


def test_uncommitted_work_elsewhere_stays_as_it_is(clone):
    put(clone, {"core/mine.txt": "unsaved edit\n", "agents/a/new.txt": "a new page\n", "core/same.txt": "edited\n"})
    assert merge(clone, "v1.1.0").returncode == 0
    assert held(clone) == {**want(1), "core/mine.txt": "unsaved edit\n", "agents/a/new.txt": "a new page\n",
                           "core/same.txt": "edited\n"}


def test_a_merge_someone_is_working_on_is_not_called_off(clone):
    commit(clone, {MANY[2]: "my own version\n"}, "my change")
    g(clone, "merge", "--no-edit", "v1.1.0", check=False)
    before = held(clone)
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and "a merge is in progress" in r.stderr and held(clone) == before
    assert (clone / ".git/MERGE_HEAD").exists()


@needs_proc
def test_a_lock_that_a_running_process_holds_is_never_removed(clone):
    lock = clone / ".git/index.lock"
    with open(lock, "w") as holder:
        r = merge(clone, "v1.1.0", "--cut-off")
        assert r.returncode == 2 and "still running" in r.stderr and lock.exists(), r.stderr
        holder.write("")
    r = merge(clone, "v1.1.0")
    assert r.returncode == 2 and lock.exists() and "--cut-off" in r.stderr  # a dead one: only when told
    assert merge(clone, "v1.1.0", "--cut-off").returncode == 0
    on(clone, 1)


def test_what_it_cannot_do_it_says_and_changes_nothing(clone, tmp_path):
    before = held(clone)
    g(clone, "tag", "v9.9.9", "v1.1.0")
    for args, words in (((), "which release"), (("v7.7.7",), "git fetch --all --tags"), (("v9.9.9",), "not a release"),
                        (("--force", "v1.1.0"), "unknown option"), (("v1.1.0", "v1.2.0"), "not two")):
        r = merge(clone, *args)
        assert r.returncode == 2 and words in r.stderr, (args, r.stderr)
    assert held(clone) == before
    outside = tmp_path / "plain"
    outside.mkdir()
    r = merge(outside, "v1.1.0")
    assert r.returncode == 2 and "not a git checkout" in r.stderr


@pytest.mark.skipif(os.name != "nt", reason="the ps of Git Bash does not list a git that Windows started")
def test_a_git_started_outside_bash_that_holds_the_lock_counts_as_running(clone):
    lock = clone / ".git/index.lock"
    holder = subprocess.Popen(["git", "-C", str(clone), "update-index", "--index-info"], stdin=subprocess.PIPE, env=ENV)
    try:
        for _ in range(300):
            if lock.exists():
                break
            time.sleep(0.2)
        r = merge(clone, "v1.1.0", "--cut-off")
        assert r.returncode == 2 and "still running" in r.stderr and lock.exists(), (r.stdout, r.stderr)
    finally:
        holder.stdin.close()
        holder.wait(timeout=60)


def test_an_old_clone_is_refused_where_time_and_title_do_not_tell(origin, tmp_path):
    """The new history can bring a release under a time and title of its own (v2.12.103, its first commit). The old
    history's own first commit still tells."""
    repo = cloned_before(origin, tmp_path / "old", title="Merge of release 0")
    g(repo, "fetch", "-q", "--all", "--tags", check=False)
    root = g(repo, "rev-list", "--max-parents=0", "HEAD")
    script = TOOL.read_bytes().replace(b"f197e688a6cb7e6cbae26b42507b313d302ebff4", root.encode())
    head = g(repo, "rev-parse", "HEAD")
    r = subprocess.run([BASH, "-s", "--", "v1.1.0"], cwd=str(repo), input=script, capture_output=True, env={**ENV, **WHO}, timeout=120)
    assert r.returncode == 2 and b"made before 19 December 2026" in r.stderr, (r.stdout, r.stderr)
    assert g(repo, "rev-parse", "HEAD") == head
