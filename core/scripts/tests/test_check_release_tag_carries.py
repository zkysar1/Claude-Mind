"""check-release-tag-carries.sh: a wait for a release opens when a release holds the CHANGE ().

A release is cut from replayed commits, so the sha a goal names (the pull request's own commit,
or its merge commit on main) is in no tag's history although the release holds every line.

The repositories are real, `origin` is a local bare one, and the script is started as the wait
starts it. Not covered: a fetch that the network refuses (the script then judges by the tags the
clone has).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPT = Path(__file__).resolve().parent.parent / "check-release-tag-carries.sh"
OLD = [f"old line {i}" for i in range(20)]
NEW = [f"new line {i}" for i in range(10)]


def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, f"git {' '.join(args)}: {p.stderr}"
    return p.stdout.strip()


def commit(repo, message, lines=None):
    if lines is not None:
        (repo / "tool.txt").write_text("\n".join(lines) + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def release(repo, tag):
    git(repo, "tag", "-a", tag, "-m", tag)
    git(repo, "push", "-q", "origin", tag)


def carries(clone, *sha):
    p = subprocess.run([BASH, str(SCRIPT), *sha], cwd=clone, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


@pytest.fixture
def repos(tmp_path):
    """(dev, box): dev writes main and cuts releases, box is the clone in which a goal waits."""
    origin, dev, box = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "box"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, timeout=60)
    subprocess.run(["git", "clone", "-q", str(origin), str(dev)], check=True, capture_output=True, timeout=60)
    git(dev, "checkout", "-q", "-B", "main")
    commit(dev, "base", OLD)
    release(dev, "v1.0.0")
    git(dev, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(box)], check=True, capture_output=True, timeout=60)
    return dev, box


def land_pull_request(dev):
    """Pull request 7 replaces two old lines by ten new ones. Returns (its own commit, the merge on main)."""
    git(dev, "checkout", "-q", "-b", "pr-7", "v1.0.0")
    own = commit(dev, "Ten new lines", OLD[:5] + NEW + OLD[7:])
    git(dev, "checkout", "-q", "main")
    commit(dev, "something else on main", OLD + ["main moved on"])
    git(dev, "merge", "-q", "--no-ff", "-m", "Merge pull request #7 from a/pr-7", "pr-7")
    merge = git(dev, "rev-parse", "HEAD")
    git(dev, "push", "-q", "origin", "main")
    git(dev, "checkout", "-q", "-b", "candidate", "v1.0.0")
    return own, merge


def test_a_release_that_contains_the_commit_carries_it(repos):
    dev, box = repos
    _, merge = land_pull_request(dev)
    git(dev, "tag", "-a", "v1.0.1", "-m", "v1.0.1", merge)
    git(dev, "push", "-q", "origin", "v1.0.1")
    git(box, "fetch", "-q", "--tags")
    assert carries(box, merge) == (0, f"release tag v1.0.1 carries {merge}\n")


def test_a_commit_the_clone_has_not_fetched_yet_is_fetched_first(repos):
    dev, box = repos
    sha = commit(dev, "new on main", OLD + NEW)
    release(dev, "v1.0.1")
    code, said = carries(box, sha)
    assert code == 0, said


@pytest.mark.parametrize("named", ["own commit", "merge commit"])
def test_a_release_that_replayed_the_change_carries_it(repos, named):
    """Also when the release changed one of its lines again, and a later release holds it too."""
    dev, box = repos
    own, merge = land_pull_request(dev)
    replay = commit(dev, "Ten new lines (PR 7)", OLD[:5] + NEW + OLD[7:])
    commit(dev, "One of them again (PR 8)", OLD[:5] + ["better line"] + NEW[1:] + OLD[7:])
    release(dev, "v1.0.1")
    commit(dev, "Next release", ["first line"] + OLD)
    release(dev, "v1.0.2")
    code, said = carries(box, own if named == "own commit" else merge)
    assert code == 0, said
    assert "release tag v1.0.1 " in said and replay[:12] in said


def test_a_release_that_reached_main_before_the_pull_request_carries_it(repos):
    """The merge then changes nothing on main, so it is read as what its branch changed."""
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "pr-7")
    commit(dev, "Ten new lines", OLD[:5] + NEW + OLD[7:])
    git(dev, "checkout", "-q", "-b", "candidate", "main")
    commit(dev, "Ten new lines (PR 7)", OLD[:5] + NEW + OLD[7:])
    release(dev, "v1.0.1")
    git(dev, "checkout", "-q", "main")
    git(dev, "merge", "-q", "--no-ff", "-m", "Main takes the release", "v1.0.1")
    git(dev, "merge", "-q", "--no-ff", "-m", "Merge pull request #7 from a/pr-7", "pr-7")
    git(dev, "push", "-q", "origin", "main")
    assert git(dev, "diff", "main^1", "main") == ""
    code, said = carries(box, git(dev, "rev-parse", "main"))
    assert code == 0 and "release tag v1.0.1 " in said, said


@pytest.mark.parametrize("taken, code", [(9, 0), (8, 1)])
def test_nine_in_ten_of_the_lines_are_the_change_and_eight_are_not(repos, taken, code):
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "pr-9", "v1.0.0")
    own = commit(dev, "Ten new lines", OLD + NEW)
    git(dev, "push", "-q", "origin", "pr-9")
    git(dev, "checkout", "-q", "-b", "candidate", "v1.0.0")
    commit(dev, "A part of them", OLD + NEW[:taken])
    release(dev, "v1.0.1")
    assert carries(box, own)[0] == code


@pytest.mark.parametrize("before, change, released", [
    pytest.param([OLD], OLD + NEW, [OLD + ["other line"]], id="another change of the file"),
    pytest.param([OLD], OLD + NEW, [OLD + [NEW[0]] * 10], id="one of its lines ten times"),
    pytest.param([OLD], OLD + NEW, [OLD + NEW[:5], OLD, OLD + NEW[:5]], id="half of its lines, twice"),
    pytest.param([OLD], OLD + NEW, [OLD + NEW[:5] * 3], id="half of its lines, three times at once"),
    pytest.param([NEW + OLD], NEW + OLD + NEW, [OLD], id="the same lines taken out"),
    pytest.param([OLD + NEW, OLD], OLD + NEW, [OLD + ["other line"]], id="its first try, before a revert"),
])
def test_a_release_with_something_else_does_not_carry_it(repos, before, change, released):
    """Each argument is a list of states of the file, one commit each; both sides start after `before`."""
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "candidate")
    for state in before:
        commit(dev, "where both start", state)
    git(dev, "checkout", "-q", "-b", "pr-9")
    own = commit(dev, "the change", change)
    git(dev, "push", "-q", "origin", "pr-9")
    git(dev, "checkout", "-q", "candidate")
    for state in released:
        commit(dev, "what the release has", state)
    release(dev, "v1.0.1")
    code, said = carries(box, own)
    assert code == 1, said


@pytest.mark.parametrize("released_in, code", [("a", 1), ("b", 0)])
def test_a_short_change_is_known_by_the_line_before_it(repos, released_in, code):
    dev, box = repos
    file = ["def a():", "    work()", "", "def b():", "    rest()", "", "end"]
    with_line = {"a": file[:2] + ["", "    return 0"] + file[2:], "b": file[:5] + ["", "    return 0"] + file[5:]}
    commit(dev, "two functions", file)
    git(dev, "push", "-q", "origin", "main")
    git(dev, "checkout", "-q", "-b", "candidate")
    git(dev, "checkout", "-q", "main")
    own = commit(dev, "b returns 0", with_line["b"])
    git(dev, "push", "-q", "origin", "main")
    git(dev, "checkout", "-q", "candidate")
    commit(dev, "what the release has", with_line[released_in])
    release(dev, "v1.0.1")
    assert carries(box, own)[0] == code


def test_a_new_first_line_has_no_line_before_it(repos):
    """The release changed the end of the file as well, and that commit is read first."""
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "pr-9")
    own = commit(dev, "a first line", ["first line"] + OLD)
    git(dev, "push", "-q", "origin", "pr-9")
    git(dev, "checkout", "-q", "-b", "candidate", "main")
    commit(dev, "a first line (PR 9)", ["first line"] + OLD)
    commit(dev, "something else", ["first line"] + OLD + ["other line"])
    release(dev, "v1.0.1")
    code, said = carries(box, own)
    assert code == 0, said


def test_a_shallow_clone_answers_only_what_a_tag_contains(repos, tmp_path):
    dev, box = repos
    _, merge = land_pull_request(dev)
    commit(dev, "something else", OLD + ["other line"])
    release(dev, "v1.0.1")
    released = git(dev, "rev-parse", "HEAD")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "2", (tmp_path / "origin.git").as_uri(), str(shallow))
    assert carries(box, merge)[0] == 1
    code, said = carries(shallow, merge)
    assert code == 2 and "shallow" in said
    assert carries(shallow, released)[0] == 0


def test_a_merge_of_main_into_local_work_is_not_a_change(repos):
    """What such a merge brings is main's, and a release may well have that."""
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "work", "v1.0.0")
    commit(dev, "local work", ["local line"] + OLD)
    git(dev, "checkout", "-q", "main")
    commit(dev, "ten new lines on main", OLD + NEW)
    git(dev, "push", "-q", "origin", "main")
    git(dev, "checkout", "-q", "work")
    git(dev, "merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main'", "main")
    sync = git(dev, "rev-parse", "HEAD")
    git(dev, "push", "-q", "origin", "work")
    git(dev, "checkout", "-q", "-b", "candidate", "v1.0.0")
    commit(dev, "what the release has", OLD + NEW)
    release(dev, "v1.0.1")
    code, said = carries(box, sync)
    assert code == 2 and "not of a pull request" in said


def test_a_tag_that_is_no_release_does_not_count(repos):
    dev, box = repos
    own, merge = land_pull_request(dev)
    commit(dev, "Ten new lines (PR 7)", OLD[:5] + NEW + OLD[7:])
    release(dev, "snapshot-1")
    assert [carries(box, sha)[0] for sha in (own, merge)] == [1, 1]


def test_a_commit_that_changes_nothing_is_in_no_release(repos):
    dev, box = repos
    git(dev, "checkout", "-q", "-b", "pr-9", "v1.0.0")
    own = commit(dev, "nothing")
    git(dev, "push", "-q", "origin", "pr-9")
    git(dev, "checkout", "-q", "main")
    commit(dev, "something", OLD + NEW)
    release(dev, "v1.0.1")
    assert carries(box, own)[0] == 1


def test_what_cannot_be_judged_is_an_error_and_never_a_yes(repos):
    dev, box = repos
    assert carries(box)[0] == 2
    code, said = carries(box, "0123456789abcdef0123456789abcdef01234567")
    assert code == 2 and "not a commit object" in said
    git(dev, "checkout", "-q", "--orphan", "elsewhere")
    first = commit(dev, "a first commit has nothing to be compared with", OLD)
    git(dev, "push", "-q", "origin", "elsewhere")
    code, said = carries(box, first)
    assert code == 2 and "cannot be read" in said
