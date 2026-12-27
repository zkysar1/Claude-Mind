"""An unfinished change of framework code does not travel to main (wip_commit_gate.py, ).

On 2026-12-25 a worker committed another goal's half-done change as "wip: ..." to get past the
uncommitted-work gate; one push later it was on main, and every goal write of the fleet stopped for
minutes. Pinned here, each with real git commands and the real hooks in a throwaway repo:

  - the commit is refused, and the refusal names the way to keep the change without a commit
  - a push of such a commit to main or to a worker's carrier ref is refused, every remedy the refusal
    prints does clear it, and nothing else is refused: another branch, a file outside the framework, a
    commit some main holds already, a commit whose change is gone again, the way back from such a change
  - --take-out undoes the change and nothing beside it, and what it cannot do leaves everything as it was
  - a fault of the check itself lets the push go (guard-1562)
  - the reducer neither merges a ref that holds one nor carries its file, it can merge the ref without the
    file, and its plan names the commit before it

The way to keep such a change without a commit is park-change.sh; its tests are in test_composite_layout_guard.py.
Hermetic: tmp repos, a bare "origin", STORAGE_BACKEND=local, a tmp world and meta.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv)
import wip_commit_gate as WG  # noqa: E402

CONSUME = SCRIPTS / "worker-ref-consume.sh"
CORE_FILE = "core/config/layout.yaml"
CARRIER = "refs/workers/alpha/s-1"
LINES = [f"line {i}\n" for i in range(1, 21)]


class Repo:
    def __init__(self, tmp_path):
        self.root, self.origin = tmp_path / "work", tmp_path / "origin.git"
        self.world, self.meta = tmp_path / "world", tmp_path / "meta"
        for d in (self.world, self.meta, self.root / "core" / "githooks"):
            d.mkdir(parents=True)
        (tmp_path / "gitconfig-empty").write_text("", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(STORAGE_BACKEND="local", MIND_WORLD=str(self.world), MIND_META=str(self.meta),
                        MIND_AGENT="gatetest", GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=str(tmp_path / "gitconfig-empty"))
        self.env.pop("MIND_SID", None)  # the goal-claim gate of the same hook abstains without it
        os.symlink(SCRIPTS, self.root / "core" / "scripts", target_is_directory=True)
        for hook in ("commit-msg", "pre-push"):
            shutil.copy(ROOT / "core" / "githooks" / hook, self.root / "core" / "githooks" / hook)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True,
                       env=self.env, capture_output=True)
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.name", "t"), ("user.email", "t@t.invalid"), ("core.hooksPath", "core/githooks")):
            self.git("config", k, v)
        self.git("remote", "add", "origin", str(self.origin))
        self.write(".gitignore", "core/scripts\ncore/.pycache/\n__pycache__/\n")
        self.write(CORE_FILE, "layout: 1\n")
        self.write("RELEASES.json", "[]\n")
        self.commit("seed")
        assert self.push().returncode == 0

    def git(self, *args, check=True):
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, env=self.env)
        assert r.returncode == 0 or not check, f"git {args}: {r.stdout}{r.stderr}"
        return r

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def commit(self, *messages, hooks=True, check=True):
        """`hooks=False` is a commit from a checkout that has no such hook yet."""
        self.git("add", "-A")
        args = [a for m in messages for a in ("-m", m)]
        r = self.git("commit", "-q", "--allow-empty", *args, *([] if hooks else ["--no-verify"]), check=check)
        return self.head() if check else r

    def unfinished(self, subject="wip: half a layout", rel=CORE_FILE, text="layout: half\n"):
        self.write(rel, text)
        return self.commit(subject, hooks=False)

    def head(self):
        return self.git("rev-parse", "HEAD").stdout.strip()

    def text(self, rel=CORE_FILE):
        return (self.root / rel).read_text(encoding="utf-8")

    def state(self):
        """HEAD, the index and the files: what a command that refuses must not change."""
        return self.head(), self.git("status", "--porcelain").stdout, self.git("diff", "HEAD", "--binary").stdout

    def push(self, ref="refs/heads/main", **env):
        return subprocess.run(["git", "-C", str(self.root), "push", "origin", f"HEAD:{ref}"], capture_output=True,
                              text=True, env={**self.env, **env})

    def take_out(self, refusal=None, cwd=None):
        """The command as the refusal prints it, and what a test puts behind it."""
        line = re.search(r"^\s*(py -3 core/scripts/wip_commit_gate.py --take-out)$", refusal or
                         self.push().stderr, re.M).group(1)
        more = re.findall(r" --line '(.*)'", refusal or "")
        script = str(self.root / line.split()[2])
        return subprocess.run([sys.executable, script, *line.split()[3:], *(a for m in more for a in ("--line", m))],
                              cwd=cwd or self.root, env=self.env, capture_output=True, text=True)

    def say_so(self, refusal, why):
        """The commit that a refusal prints for a change that is finished, with its <why> filled in."""
        line = re.search(r'^\s*(git commit --only --allow-empty -m ".*)$', refusal, re.M).group(1)
        return subprocess.run([BASH, "-c", line.replace("<why>", why)], cwd=self.root, env=self.env,
                              capture_output=True, text=True)

    def on_origin(self, ref="refs/heads/main"):
        r = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "-q", "--verify", ref],
                           capture_output=True, text=True, env=self.env)
        return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


# --- the commit ----------------------------------------------------------------------------------

@pytest.mark.parametrize("subject", ["wip: half a layout", "WIP", "[wip] layout", "wip(g-1-1): layout", "wip-half"])
@pytest.mark.parametrize("rel", [CORE_FILE, ".claude/rules/x.md", "mind_api/src/x.py"])
def test_a_wip_commit_of_framework_code_is_refused_and_told_where_the_change_goes(repo, subject, rel):
    before = repo.head()
    repo.write(rel, "half\n")
    r = repo.commit(subject, check=False)
    assert r.returncode != 0 and repo.head() == before
    assert "REFUSED" in r.stderr and rel in r.stderr
    assert WG.PARK in r.stderr and (ROOT / WG.PARK.split()[1]).is_file()


@pytest.mark.parametrize("subject, rel", [
    ("wip: notes for tomorrow", "agents/alpha/notes.md"),     # nothing any machine runs
    ("feat(g-1-1): the new layout", CORE_FILE),               # says what it does
    ("wipe the old layout at the start", CORE_FILE),          # another word
    ("wip-commit-gate: refuse one more spelling", CORE_FILE),  # the next repair of this gate
    ("[wip-commit-gate] say it in fewer words", CORE_FILE),
])
def test_every_other_commit_is_let_through(repo, subject, rel):
    repo.write(rel, "text\n")
    assert repo.commit(subject) == repo.head()


def test_the_override_line_lets_it_through_and_is_written_down(repo):
    repo.write(CORE_FILE, "layout: 2\n")
    r = repo.commit("wip limit per column", "wip-commit-override: the board's own setting, see agents/<agent>/notes",
                    check=False)
    assert r.returncode == 0, r.stderr
    (row,) = [json.loads(x) for x in (repo.world / "override-bypass-ledger.jsonl").read_text().splitlines()]
    assert row["gate"] == "wip-commit-gate" and row["context"]["paths"] == [CORE_FILE]
    assert repo.push().returncode == 0  # the push reads the same line


@pytest.mark.parametrize("why", ["because", "<why>"])
def test_an_override_line_without_a_reason_is_not_one(repo, why):
    repo.write(CORE_FILE, "layout: 2\n")
    r = repo.commit("wip: layout", f"wip-commit-override: {why}", check=False)
    assert r.returncode != 0 and "needs a reason" in r.stderr
    assert not (repo.world / "override-bypass-ledger.jsonl").exists()


def _merge_with(repo, half):
    """main and a branch changed different files; `half` adds a change that neither side has."""
    repo.git("checkout", "-q", "-b", "unit")
    repo.write("core/config/other.yaml", "whole\n")
    repo.commit("feat(g-1-1): a finished unit")
    repo.git("checkout", "-q", "main")
    repo.write("agents/alpha/notes.md", "text\n")
    repo.commit("notes")
    repo.git("merge", "-q", "--no-ff", "--no-commit", "unit")
    if half:
        repo.write(CORE_FILE, "layout: half\n")
    repo.git("add", "-A")


@pytest.mark.parametrize("half", [True, False])
def test_of_a_merge_only_what_neither_side_has_counts(repo, half):
    _merge_with(repo, half)
    r = repo.git("commit", "-q", "-m", "wip: merge of the unit", check=False)
    assert (r.returncode != 0) is half, r.stderr
    if half:
        assert CORE_FILE in r.stderr and "other.yaml" not in r.stderr
        repo.git("commit", "-q", "--no-verify", "-m", "wip: merge of the unit")
        r = repo.push()
        assert r.returncode != 0 and CORE_FILE in r.stderr and "other.yaml" not in r.stderr
        repo.write(CORE_FILE, "layout: 1\n")
        repo.commit("g-1-1: the layout as it was")
    r = repo.push()
    assert r.returncode == 0, r.stderr


# --- the push ------------------------------------------------------------------------------------

@pytest.mark.parametrize("ref", ["refs/heads/main", CARRIER])
def test_a_push_that_carries_one_is_refused_until_the_printed_command_ran(repo, ref):
    was = repo.on_origin(ref)
    sha = repo.unfinished()
    repo.write("agents/alpha/notes.md", "later work\n")
    repo.commit("feat(g-1-1): later work")
    r = repo.push(ref)
    assert r.returncode != 0 and repo.on_origin(ref) == was
    assert sha[:10] in r.stderr and CORE_FILE in r.stderr and ref in r.stderr
    out = repo.take_out(r.stderr)
    assert out.returncode == 0, out.stderr
    assert repo.text() == "layout: 1\n" and repo.text("agents/alpha/notes.md") == "later work\n"
    r = repo.push(ref)
    assert r.returncode == 0, r.stderr
    assert repo.on_origin(ref) == repo.head()


@pytest.mark.parametrize("where", ["the refusal", "the answer of --take-out"])
def test_the_change_comes_back_from_the_history_as_the_text_says(repo, where):
    repo.write("core/config/map.bin", "")
    (repo.root / "core/config/map.bin").write_bytes(bytes(range(256)))
    repo.unfinished()
    said = repo.push().stderr
    out = repo.take_out(said)
    assert not (repo.root / "core/config/map.bin").exists()
    back = re.search(r"^\s*(git show .* \| git apply)$", said if where == "the refusal" else out.stderr, re.M).group(1)
    done = subprocess.run([BASH, "-c", back], cwd=repo.root, env=repo.env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert repo.text() == "layout: half\n" and (repo.root / "core/config/map.bin").read_bytes() == bytes(range(256))


def test_a_later_commit_can_say_that_the_change_is_finished(repo):
    sha = repo.unfinished()
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-1-1): the layout, whole", f"wip-commit-override: {sha[:10]} short")
    printed = re.search(r"""^\s*git commit --only --allow-empty -m "(.*?)" -m "(.*?)"$""", repo.push().stderr, re.M)
    repo.write("agents/alpha/notes.md", "staged, and of another matter\n")
    repo.git("add", "-A")
    for why in ("<why>", "whole and tested in the commit after it"):
        r = repo.git("commit", "-q", "--only", "--allow-empty", "-m", printed.group(1), "-m",
                     printed.group(2).replace("<why>", why))
        assert (repo.push().returncode != 0) is ("clears nothing" in r.stderr) is (why == "<why>")
    assert repo.on_origin() == repo.head()
    assert repo.git("status", "--porcelain").stdout == "A  agents/alpha/notes.md\n"
    (row,) = [json.loads(x) for x in (repo.world / "override-bypass-ledger.jsonl").read_text().splitlines()]
    assert row["gate"] == "wip-commit-gate" and row["context"]["paths"] == ["commit " + sha[:10]]


def test_later_work_on_the_same_file_after_the_revert_goes_through(repo):
    repo.unfinished()
    repo.git("revert", "--no-edit", "HEAD")
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-1-1): the layout, whole")
    assert repo.push().returncode == 0


def test_bringing_the_change_back_by_a_revert_of_the_revert_is_refused_again(repo):
    repo.unfinished()
    repo.git("revert", "--no-edit", "HEAD")
    repo.git("revert", "--no-edit", "HEAD")
    assert (repo.root / CORE_FILE).read_text() == "layout: half\n"
    assert repo.push().returncode != 0


@pytest.mark.parametrize("ref", ["refs/heads/main", CARRIER])
@pytest.mark.parametrize("how", ["put back by hand", "put back onto the branch's own finished change",
                                 "put back, with a finished change elsewhere in the file",
                                 "main's newer file taken in a merge"])
def test_a_commit_whose_change_is_gone_again_does_not_stop_a_push(repo, how, ref):
    """The incident's commit came to main a second time inside a merge that held the repaired file."""
    repo.git("checkout", "-q", "-b", "unit")
    before = "layout: 1\n"
    if how != "put back by hand" and how.startswith("put back"):
        before = "layout: 1b\n" + "".join(LINES)
        repo.write(CORE_FILE, before)
        repo.commit("feat(g-1-1): a small thing, finished")
    repo.unfinished(text=before.replace("layout: 1", "layout: half"))
    assert repo.push(ref).returncode != 0
    if how.startswith("put back"):
        repo.write(CORE_FILE, before + ("a finished line\n" if how.endswith("elsewhere in the file") else ""))
        repo.commit("g-1-1: the layout as it was")
    else:
        repo.git("checkout", "-q", "main")
        repo.write(CORE_FILE, "layout: 2\n")
        repo.commit("feat(g-2-2): the new layout")
        assert repo.push().returncode == 0
        repo.git("checkout", "-q", "unit")
        repo.git("merge", "-q", "--no-edit", "-X", "theirs", "main")
        assert (repo.root / CORE_FILE).read_text() == "layout: 2\n"
    r = repo.push(ref)
    assert r.returncode == 0, r.stderr
    assert repo.on_origin(ref) == repo.head()


@pytest.mark.parametrize("how", ["main's file taken without a merge", "back to where the branch began"])
def test_a_file_that_would_change_nothing_on_the_other_side_does_not_stop_a_push(repo, how):
    """main moved on meanwhile, and the branch did not take that in."""
    repo.git("checkout", "-q", "-b", "unit")
    repo.write(CORE_FILE, "layout: 1b\n")
    repo.commit("feat(g-1-1): a small thing, finished")
    repo.unfinished()
    repo.git("checkout", "-q", "main")
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-2-2): the new layout")
    assert repo.push().returncode == 0
    repo.git("checkout", "-q", "unit")
    assert repo.push(CARRIER).returncode != 0
    repo.git("checkout", "main" if how.startswith("main") else "main~1", "--", CORE_FILE)
    repo.commit("g-1-1: not the small thing either")
    r = repo.push(CARRIER)
    assert r.returncode == 0, r.stderr


def test_a_row_of_a_ledger_in_the_same_commit_neither_counts_nor_stops_the_way_out(repo):
    """Undone, the row would be in conflict with the rows that came after it."""
    ledger = "agents/alpha/ledger.jsonl"
    repo.write(ledger, "half\n")
    repo.unfinished()
    repo.write(ledger, "whole\n")
    repo.commit("g-1-1: a row")
    out = repo.take_out()
    assert out.returncode == 0, out.stderr
    assert repo.text() == "layout: 1\n" and repo.text(ledger) == "whole\n"

    repo.write(ledger, "whole\nhalf\n")
    repo.unfinished()
    repo.write(ledger, "whole\nmore\n")
    repo.write(CORE_FILE, "layout: 1\n")
    repo.commit("g-1-1: a row, and the layout as it was")
    assert repo.push().returncode == 0


def test_a_change_that_is_only_partly_gone_still_stops_the_push(repo):
    repo.write("core/config/second.yaml", "half\n")
    repo.unfinished()
    repo.write(CORE_FILE, "layout: 1\n")
    repo.commit("g-1-1: the layout as it was")
    assert repo.push().returncode != 0
    (repo.root / "core/config/second.yaml").unlink()
    repo.commit("g-1-1: the second file too")
    assert repo.push().returncode == 0


def test_putting_the_half_version_in_once_more_is_seen(repo):
    repo.unfinished()
    for text in ("layout: 1\n", "layout: half\n"):
        repo.write(CORE_FILE, text)
        repo.commit("g-1-1: " + text)
    assert repo.push().returncode != 0


@pytest.mark.parametrize("back", [False, True])
def test_a_new_file_that_only_moved_is_not_gone(repo, back):
    repo.unfinished(rel="core/config/new.yaml", text="half\n" * 5)
    repo.git("mv", "core/config/new.yaml", "core/config/moved.yaml")
    repo.commit("g-1-1: a better name")
    if back:
        repo.git("rm", "-q", "core/config/moved.yaml")
        repo.commit("g-1-1: not needed")
    assert (repo.push().returncode == 0) is back


@pytest.mark.parametrize("later", [False, True])
def test_a_file_whose_merge_keeps_both_sides_is_asked_like_any_other(repo, later):
    """core/config/verify-learning-checks.jsonl has such a merge driver: undone with it below a later row, nothing
    would change."""
    repo.write(".gitattributes", "core/config/rows.jsonl merge=union\n")
    repo.write("core/config/rows.jsonl", "1\n")
    repo.commit("feat(g-1-1): a file of rows")
    assert repo.push().returncode == 0
    repo.unfinished(rel="core/config/rows.jsonl", text="1\nhalf\n")
    if later:
        repo.write("core/config/rows.jsonl", "1\nhalf\n2\n")
        repo.commit("feat(g-1-1): one more row")
    assert repo.push().returncode != 0


def test_a_push_of_another_commit_than_the_one_checked_out_says_so(repo):
    sha = repo.unfinished()
    assert "checkout of" not in repo.push().stderr
    repo.git("branch", "unit")
    repo.git("checkout", "-q", "--detach", "HEAD~1")
    r = repo.git("push", "origin", "unit:refs/heads/main", check=False)
    assert r.returncode != 0 and f"in a checkout of {sha[:10]}" in r.stderr


def test_the_first_commit_of_a_history_counts_too(repo):
    repo.git("checkout", "-q", "--orphan", "a-new-start")
    sha = repo.unfinished()
    assert repo.git("rev-list", "--parents", "-1", "HEAD").stdout.split() == [sha]
    r = repo.push(CARRIER)
    assert r.returncode != 0 and sha[:10] in r.stderr and not repo.on_origin(CARRIER)


def test_a_file_that_was_renamed_and_named_back_is_as_it_was(repo):
    repo.git("mv", CORE_FILE, "core/config/moved.yaml")
    repo.commit("wip: another name", hooks=False)
    assert repo.push().returncode != 0
    repo.git("mv", "core/config/moved.yaml", CORE_FILE)
    repo.commit("g-1-1: the old name")
    assert repo.push().returncode == 0


def test_a_file_name_is_a_name_and_no_pattern(repo):
    for name in ("t[a].yaml", "ta.yaml"):
        repo.write(f"core/config/{name}", "1\n")
    repo.commit("feat(g-1-1): two files")
    repo.unfinished(rel="core/config/t[a].yaml", text="half\n")
    repo.write("core/config/t[a].yaml", "1\n")
    repo.commit("wip: as it was", hooks=False)
    repo.write("core/config/ta.yaml", "half\n")
    repo.commit("feat(g-1-1): the other file, whole")
    assert repo.push().returncode == 0


def test_other_branches_and_other_files_are_not_asked(repo):
    repo.unfinished(rel="agents/alpha/notes.md", text="half a note\n")
    assert repo.push().returncode == 0
    repo.unfinished()
    assert repo.push("refs/heads/feature").returncode == 0
    assert repo.push().returncode != 0  # the control: the same commit, to main


def test_the_removal_of_a_ref_in_the_same_push_does_not_hide_one(repo):
    """git names the removed ref with an empty commit, and that can be the first line the hook reads."""
    assert repo.push(CARRIER).returncode == 0
    repo.unfinished()
    r = subprocess.run(["git", "-C", str(repo.root), "push", "origin", f":{CARRIER}", "HEAD:refs/heads/main"],
                       capture_output=True, text=True, env=repo.env)
    assert r.returncode != 0 and "wip: half a layout" in r.stderr and "not checked" not in r.stderr
    assert WG.pre_push(repo.root, [f"(delete) {'0' * 40} {CARRIER} {repo.head()}"]) == 0


def test_a_commit_that_a_main_holds_already_does_not_stop_a_push(repo):
    """A deployment that takes a release gets our history with it, this incident's commits included. A tag is
    no main: a release is tagged here before it is pushed."""
    sha = repo.unfinished()
    repo.commit("feat(g-1-1): more")
    repo.git("tag", "v1.0.0")
    assert repo.push().returncode != 0
    repo.git("update-ref", "refs/remotes/upstream/main", sha)
    assert repo.push().returncode == 0


def test_another_remote_that_has_the_file_as_it_is_here_does_not_let_it_through(repo):
    """framework_pull.py has a deployment add the remote it takes its releases from."""
    repo.git("update-ref", "refs/remotes/framework/main", repo.head())
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-1-1): the new layout")
    assert repo.push().returncode == 0
    repo.unfinished("wip: the old layout for a try", text="layout: 1\n")
    assert repo.push().returncode != 0


def test_the_way_past_the_tag_check_is_none_past_this_one(repo):
    repo.unfinished()
    r = repo.push(RELEASE_FORCE_PUSH_TAG="1")
    assert r.returncode != 0 and "[wip-commit-gate] REFUSED" in r.stderr


def test_nothing_in_the_environment_but_that_word_turns_the_tag_check_off(repo):
    repo.git("tag", "v7.0.0")
    for env, passes in (({"SKIP_TAGS": "1"}, False), ({"RELEASE_FORCE_PUSH_TAG": "1"}, True)):
        r = subprocess.run(["git", "-C", str(repo.root), "push", "origin", "v7.0.0"], capture_output=True, text=True,
                           env={**repo.env, **env})
        assert (r.returncode == 0) is passes, r.stderr


# --- the way back ------------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["both here", "both here, on a finished change", "the half on main"])
@pytest.mark.parametrize("half", ["changes a file", "adds a file", "makes a file executable"])
def test_a_wip_commit_that_takes_the_half_change_back_goes_through(repo, where, half):
    """On 2026-12-25 the half-done file was on main, and the way back was what had to get there."""
    rel, whole = CORE_FILE, "layout: 1\n"
    if half == "adds a file":
        rel, whole = "core/config/new.yaml", None
    elif where == "both here, on a finished change":
        whole = "layout: 1b\n"
        repo.write(rel, whole)
        repo.commit("feat(g-1-1): a small thing, finished")
    if half == "makes a file executable":
        (repo.root / rel).chmod(0o755)
    repo.unfinished(rel=rel, text=repo.text() if half == "makes a file executable" else "layout: half\n")
    if where == "the half on main":
        repo.git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main")
    (repo.root / rel).unlink()
    if whole is not None:
        repo.write(rel, whole)
    repo.commit("wip: the file as it was", hooks=False)
    r = repo.push()
    assert r.returncode == 0, r.stderr
    assert repo.on_origin() == repo.head()


def test_a_wip_commit_that_takes_a_finished_change_back_is_no_way_back(repo):
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-1-1): the new layout")
    assert repo.push().returncode == 0
    repo.unfinished("wip: the old layout again", text="layout: 1\n")
    assert repo.push().returncode != 0


@pytest.mark.parametrize("back", ["g-1-1: the layout as it was", "wip: the layout as it was"])
def test_the_half_change_put_back_after_the_way_back_is_none(repo, back):
    repo.unfinished()
    repo.write(CORE_FILE, "layout: more\n")
    repo.commit("wip: more of it", hooks=False)
    repo.git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main")
    repo.write(CORE_FILE, "layout: 1\n")
    repo.commit(back, hooks=False)
    r = repo.push()
    assert r.returncode == 0, r.stderr  # over both of them
    repo.unfinished("wip: half a layout, again")  # as it was before the second of the two, and after the first
    assert repo.push().returncode != 0


@pytest.mark.parametrize("finished", ["by a later commit", "by a line of its own", "by a later line"])
@pytest.mark.parametrize("first", ["changed the file", "added the file"])
def test_the_state_before_a_wip_commit_that_was_finished_is_no_way_back(repo, first, finished):
    """It would take the finished work out of main."""
    rel = CORE_FILE if first == "changed the file" else "core/config/new.yaml"
    repo.write(rel, "layout: half\n" if finished == "by a later commit" else "layout: whole\n")
    own = ["Wip-Commit-Override: whole, and tested"] if finished == "by a line of its own" else []
    sha = repo.commit("wip: the new layout", *own, hooks=False)
    if finished == "by a later commit":
        repo.write(rel, "layout: whole\n")
        repo.commit("feat(g-1-1): the layout is whole")
    elif finished == "by a later line":
        repo.commit("g-1-1: a word on the layout", f"wip-commit-override: {sha[:10]} whole, and tested")
    repo.git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main")
    if first == "changed the file":
        repo.write(rel, "layout: 1\n")
    else:
        (repo.root / rel).unlink()
    half = repo.commit("wip: without it for now", hooks=False)
    r = repo.push()
    assert r.returncode != 0 and half[:10] in r.stderr, r.stderr


def test_a_file_that_moved_after_a_wip_commit_is_not_taken_for_one_that_came_back(repo):
    """Where the change is now, no commit before this one knew the file."""
    repo.unfinished()
    repo.git("mv", CORE_FILE, "core/config/moved.yaml")
    repo.commit("feat(g-1-1): a better name")
    r = repo.push()
    assert r.returncode != 0 and "core/config/moved.yaml" in r.stderr, r.stderr


# --- taking a change out ---------------------------------------------------------------------------

def test_take_out_undoes_every_one_of_them_and_nothing_beside_it(repo):
    """New, binary, deleted and executable files, two commits on one file, a ledger's row in the same commit."""
    repo.write("core/config/list.txt", "".join(LINES))
    repo.write("core/config/gone.txt", "old\n")
    repo.write("core/run.sh", "echo\n")
    repo.commit("feat(g-1-1): the files as they are")
    assert repo.push().returncode == 0
    repo.write("core/config/list.txt", "".join(["half\n", *LINES[1:]]))
    repo.write("agents/alpha/ledger.jsonl", '{"row": 1}\n')
    (repo.root / "core/config/gone.txt").unlink()
    (repo.root / "core/run.sh").chmod(0o755)
    (repo.root / "core/config/map.bin").write_bytes(bytes(range(256)))
    first = repo.commit("wip: half a list", hooks=False)
    repo.write("core/config/list.txt", "".join(["more than half\n", *LINES[1:]]))
    second = repo.unfinished("WIP again")
    repo.write("core/config/list.txt", "".join(["more than half\n", *LINES[1:-1], "a finished line\n"]))
    repo.commit("feat(g-1-1): the last line")
    repo.write("agents/alpha/staged.md", "staged\n")
    repo.git("add", "agents/alpha/staged.md")
    repo.write("agents/alpha/ledger.jsonl", '{"row": 1}\n{"row": 2}\n')

    out = repo.take_out(cwd=repo.root / "core" / "config")

    assert out.returncode == 0, out.stderr
    assert repo.text("core/config/list.txt") == "".join([*LINES[:-1], "a finished line\n"])
    assert repo.text("core/config/gone.txt") == "old\n" and repo.text() == "layout: 1\n"
    assert not (repo.root / "core/config/map.bin").exists() and not os.access(repo.root / "core/run.sh", os.X_OK)
    assert repo.git("show", "HEAD:agents/alpha/ledger.jsonl").stdout == '{"row": 1}\n'
    assert repo.git("status", "--porcelain").stdout == " M agents/alpha/ledger.jsonl\nA  agents/alpha/staged.md\n"
    body = repo.git("log", "-1", "--format=%B").stdout
    assert f"This reverts commit {first}." in body and f"This reverts commit {second}." in body
    assert repo.push().returncode == 0


def test_one_run_is_enough_when_the_newer_one_lies_on_the_older(repo):
    """Without the second commit the first one's line is there again."""
    repo.write("core/config/list.txt", "".join(LINES))
    repo.commit("feat(g-1-1): a list")
    repo.write("core/config/list.txt", "".join(["half\n", *LINES]))
    first = repo.commit("wip: half a list", hooks=False)
    repo.write("core/config/list.txt", "".join(["another half\n", *LINES]))
    second = repo.commit("wip: another way", hooks=False)
    out = repo.take_out()
    assert out.returncode == 0, out.stderr
    assert repo.text("core/config/list.txt") == "".join(LINES)
    assert f"git show --binary {first[:10]} {second[:10]} --" in out.stderr
    assert repo.push().returncode == 0


def test_the_older_one_is_looked_for_again_where_it_is_once_the_newer_one_is_out(repo):
    """The newer one gave the file another name, so the older one's change is there until then."""
    repo.write(CORE_FILE, "layout: 1\n" * 5)
    repo.commit("feat(g-1-1): a longer layout")
    assert repo.push().returncode == 0
    repo.unfinished(text="layout: 1\n" * 4 + "layout: half\n")
    repo.git("mv", CORE_FILE, "core/config/moved.yaml")
    repo.commit("wip: another name", hooks=False)
    out = repo.take_out()
    assert out.returncode == 0, out.stderr
    assert repo.text() == "layout: 1\n" * 5 and not (repo.root / "core/config/moved.yaml").exists()
    assert repo.push().returncode == 0


def test_take_out_leaves_a_file_alone_that_is_as_main_has_it(repo):
    """Undone, it would be older than main's."""
    other = "core/config/other.yaml"
    repo.write(other, "one\n")
    repo.commit("feat(g-1-1): another file")
    assert repo.push().returncode == 0
    repo.git("checkout", "-q", "-b", "unit")
    repo.write(other, "two\n")
    repo.unfinished()
    repo.git("checkout", "-q", "main")
    repo.write(other, "two\n")
    repo.commit("feat(g-2-2): the other file, whole")
    assert repo.push().returncode == 0
    repo.git("checkout", "-q", "unit")
    out = repo.take_out(repo.push(CARRIER).stderr)
    assert out.returncode == 0, out.stderr
    assert repo.text() == "layout: 1\n" and repo.text(other) == "two\n"
    assert repo.push(CARRIER).returncode == 0


@pytest.mark.parametrize("came", ["with a push", "with a push, as a new file", "with a merge, beside a change on main",
                                  "with a push, renamed since"])
def test_what_may_be_the_repair_of_a_half_change_on_main_is_not_taken_out(repo, came):
    """The file has finished work since, so the repair is no plain way back. Without it main would keep the half."""
    rel, half = CORE_FILE, "".join(["half\n", *LINES[1:]])
    if came == "with a push, as a new file":
        rel = "core/config/new.yaml"
    else:
        repo.write(rel, "".join(LINES))
        repo.commit("feat(g-1-1): a longer layout")
    if came == "with a merge, beside a change on main":
        repo.git("checkout", "-q", "-b", "unit")
        repo.unfinished(rel=rel, text=half)
        repo.git("checkout", "-q", "main")
        repo.write(rel, "".join([*LINES[:-1], "a finished line\n"]))
        repo.commit("feat(g-1-1): the last line")
        repo.git("merge", "-q", "--no-edit", "unit")
    else:
        repo.unfinished(rel=rel, text=half)
        repo.write(rel, "".join(["half\n", *LINES[1:-1], "a finished line\n"]))
        repo.commit("feat(g-1-1): the last line")
    if came == "with a push, renamed since":
        rel = "core/config/renamed_since.yaml"
        repo.git("mv", CORE_FILE, rel)
        repo.commit("feat(g-1-1): another name")
    repo.git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main")
    whole = "".join([*LINES[:-1], "a finished line\n"])
    repo.unfinished("wip: the first line as it was", rel=rel, text=whole)
    before = repo.state()
    out = repo.take_out()
    assert out.returncode == 1 and "may be its repair" in out.stderr and repo.state() == before, out.stderr
    assert repo.say_so(out.stderr, "it is the repair").returncode == 0
    assert repo.push().returncode == 0 and repo.git("show", f"origin/main:{rel}").stdout == whole


@pytest.mark.parametrize("now", ["gone", "called finished"])
def test_a_half_change_that_main_has_no_more_does_not_hold_the_next_one(repo, now):
    """The one of 2026-12-25 stays in main's history for good."""
    repo.unfinished()
    if now == "gone":
        repo.write(CORE_FILE, "layout: 1\n")
        repo.commit("g-1-1: the layout as it was")
    else:
        repo.git("commit", "-q", "--allow-empty", "-m", "g-1-1: it is whole", "-m",
                 "wip-commit-override: %s whole and tested since" % repo.git("rev-parse", "HEAD").stdout[:12])
    repo.git("push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main")
    before = repo.text()
    repo.unfinished("wip: another half", text="layout: another half\n")
    out = repo.take_out()
    assert out.returncode == 0 and repo.text() == before, out.stderr


def test_the_printed_line_clears_every_one_of_them(repo):
    repo.unfinished()
    repo.unfinished("wip: half a file", rel="core/config/new.yaml")
    done = repo.say_so(repo.push().stderr, "both are whole and tested")
    assert done.returncode == 0, done.stderr
    assert repo.push().returncode == 0


def test_a_run_that_was_cut_short_is_finished_by_the_next(repo):
    """The commit's hooks can take longer than the caller waits. The files are back by then."""
    repo.unfinished()
    refusal = repo.push().stderr
    repo.git("checkout", "HEAD~1", "--", CORE_FILE)
    out = repo.take_out(refusal)
    assert out.returncode == 0, out.stderr
    assert repo.text() == "layout: 1\n" and repo.push().returncode == 0


def test_a_line_that_a_hook_asks_for_can_be_given(repo):
    repo.unfinished()
    refusal = repo.push().stderr
    (repo.root / "core/githooks/commit-msg").write_text(
        '#!/bin/sh\ngrep -q "^size-ok: " "$1" || { echo "the line size-ok: <why> is missing" >&2; exit 1; }\n',
        encoding="utf-8")
    out = repo.take_out(refusal)
    assert out.returncode == 1 and "size-ok: <why> is missing" in out.stderr and "--line" in out.stderr
    out = repo.take_out(refusal + " --line 'size-ok: it was there before'")
    assert out.returncode == 0, out.stderr
    assert "\nsize-ok: it was there before\n" in repo.git("log", "-1", "--format=%B").stdout


def test_take_out_with_nothing_to_do_says_so(repo):
    before = repo.state()
    r = repo.take_out("    py -3 core/scripts/wip_commit_gate.py --take-out")
    assert r.returncode == 0 and "nothing to take out" in r.stderr and repo.state() == before


@pytest.mark.parametrize("case, why", [
    ("later work on the same lines", "CONFLICT (content)"),
    ("a new file that was renamed since", "CONFLICT (rename/delete)"),
    ("edits in the file", "edits that are not committed"),
    ("edits after a run that was cut short", "edits that are not committed"),
    ("an ignored file where one has to come back", "edits that are not committed"),
    ("a merge is open", "a merge is not finished"),
    ("a merge commit", "is a merge"),
    ("a hook refuses the commit", "the commit was refused"),
])
def test_what_take_out_cannot_do_leaves_everything_as_it_was(repo, case, why):
    if case == "a merge commit":
        _merge_with(repo, half=True)
        repo.git("commit", "-q", "--no-verify", "-m", "wip: merge of the unit")
    elif case == "a new file that was renamed since":
        repo.unfinished(rel="core/config/new.yaml", text="half\n" * 5)
        repo.git("mv", "core/config/new.yaml", "core/config/moved.yaml")
        repo.commit("g-1-1: a better name")
    elif case == "an ignored file where one has to come back":
        repo.git("rm", "-q", "--cached", CORE_FILE)
        repo.write(".gitignore", repo.text(".gitignore") + CORE_FILE + "\n")
        repo.commit("wip: no layout file any more", hooks=False)
    else:
        repo.unfinished()
    if case == "later work on the same lines":
        repo.write(CORE_FILE, "layout: more than half\n")
        repo.commit("g-1-1: more")
    elif case == "a merge is open":
        repo.git("checkout", "-q", "-b", "unit", "HEAD~1")
        repo.write("core/config/other.yaml", "whole\n")
        repo.commit("feat(g-1-1): a finished unit")
        repo.git("checkout", "-q", "main")
        repo.git("merge", "-q", "--no-commit", "unit")
    elif case == "a hook refuses the commit":
        (repo.root / "core/githooks/commit-msg").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusal = repo.push().stderr
    if case == "edits after a run that was cut short":
        repo.git("checkout", "HEAD~1", "--", CORE_FILE)
    if case.startswith("edits"):
        repo.write(CORE_FILE, "layout: mine\n")
    before = repo.state()

    r = repo.take_out(refusal)

    assert r.returncode == 1 and why in r.stderr and "NOT TAKEN OUT, nothing was changed" in r.stderr, r.stderr
    assert repo.state() == before


def test_one_that_cannot_be_undone_is_named_and_the_others_go_after_the_printed_line(repo):
    repo.write("core/config/list.txt", "".join(LINES))
    repo.commit("feat(g-1-1): a list")
    other = repo.unfinished(rel="core/config/list.txt", text="".join(["half\n", *LINES]))
    stuck = repo.unfinished()
    repo.write(CORE_FILE, "layout: 2\n")
    repo.commit("feat(g-1-1): the layout, whole")
    said = repo.take_out().stderr
    assert stuck[:10] in said and other[:10] not in said
    line = re.search(r"""^\s*git commit --only --allow-empty -m ".*?" -m "(.*?)"$""", said, re.M).group(1)
    repo.git("commit", "-q", "--allow-empty", "-m", "g-1-1: a word on the layout", "-m",
             line.replace("<why>", "whole in the commit after it"))
    out = repo.take_out()
    assert out.returncode == 0, out.stderr
    assert repo.text("core/config/list.txt") == "".join(LINES) and repo.text() == "layout: 2\n"
    assert repo.push().returncode == 0


# --- a fault of its own ----------------------------------------------------------------------------

def test_a_fault_of_the_check_lets_the_push_go(repo, tmp_path):
    repo.unfinished()
    assert repo.push().returncode != 0
    broken = tmp_path / "scripts"
    shutil.copytree(SCRIPTS, broken, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.jsonl"))
    (broken / "wip_commit_gate.py").write_text("def broken(:\n", encoding="utf-8")
    link = repo.root / "core" / "scripts"
    link.unlink()
    os.symlink(broken, link, target_is_directory=True)
    assert repo.push().returncode == 0


def test_unreadable_history_warns_and_allows(repo, capsys):
    assert WG.main(["--repo", str(repo.root), "--range", "no-such-ref..HEAD"]) == 0
    assert "WARN: not checked" in capsys.readouterr().err


# --- the reducer ---------------------------------------------------------------------------------

def _consume(repo, *args):
    return subprocess.run([BASH, CONSUME.as_posix(), "--repo", str(repo.root), *args],
                          capture_output=True, text=True, env=repo.env, timeout=180)


@pytest.fixture
def carried(repo):
    """A worker's ref with a finished commit and then an unfinished one, pushed from a box without the check."""
    repo.git("checkout", "-q", "-b", "unit")
    repo.write("core/config/other.yaml", "whole\n")
    whole = repo.commit("feat(g-1-1): a finished unit")
    half = repo.unfinished()
    repo.git("push", "-q", "--no-verify", "origin", f"HEAD:{CARRIER}")
    repo.git("checkout", "-q", "main")
    repo.git("fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    return repo, whole, half


@pytest.mark.parametrize("extra", [(), ("--hold",), ("--hold", "--hold-path", CORE_FILE)])
def test_the_reducer_does_not_merge_a_ref_that_holds_one(carried, extra):
    repo, _whole, half = carried
    before = repo.head()
    r = _consume(repo, "--merge", CARRIER, *extra)
    assert r.returncode == 1 and repo.head() == before
    assert half[:10] in r.stderr and "nothing was merged" in r.stderr
    assert "git commit" not in r.stderr, "a commit made here does not change what is on the ref"


@pytest.mark.parametrize("shape", ["a new file", "a new file, renamed since", "a changed file", "a changed file, renamed since"])
def test_the_file_goes_neither_by_merge_nor_alone_and_what_is_finished_goes_as_the_refusal_says(repo, shape):
    repo.write(CORE_FILE, "layout: 1\n" * 5)
    repo.commit("feat(g-1-1): a longer layout")
    assert repo.push().returncode == 0
    repo.git("checkout", "-q", "-b", "unit")
    was = CORE_FILE if shape.startswith("a changed") else "core/config/new.yaml"
    half = repo.unfinished(rel=was, text="layout: 1\n" * 4 + "layout: half\n")
    now = was
    if shape.endswith("renamed since"):
        now = "core/config/moved.yaml"
        repo.git("mv", was, now)
    repo.write("core/config/other.yaml", "whole\n")
    repo.write("core/config/third.yaml", "whole too\n")
    repo.commit("feat(g-1-1): a finished unit")
    repo.git("push", "-q", "--no-verify", "origin", f"HEAD:{CARRIER}")
    repo.git("checkout", "-q", "main")
    repo.git("fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    before = repo.head()
    for how in (("--merge", CARRIER), ("--port", CARRIER, "--wanted", now)):
        r = _consume(repo, *how)
        assert r.returncode == 1 and repo.head() == before
        assert half[:10] in r.stderr and now in r.stderr, r.stderr
    said = _consume(repo, "--merge", CARRIER).stderr
    printed = re.search(r"^\s*bash core/scripts/worker-ref-consume.sh (--port .*) \[(--wanted <file>) \.\.\.\]$", said, re.M)
    files = iter(["core/config/other.yaml", "core/config/third.yaml"])
    r = _consume(repo, *(next(files) if w == "<file>" else w for w in " ".join(printed.groups()).split()))
    assert r.returncode == 0 and repo.text("core/config/other.yaml") == "whole\n", r.stderr
    assert repo.text("core/config/third.yaml") == "whole too\n"
    assert not (repo.root / now).exists() or now == CORE_FILE


def test_the_reducer_does_not_carry_the_file_but_others_beside_it(carried):
    repo, _whole, half = carried
    before = repo.head()
    r = _consume(repo, "--port", CARRIER, "--wanted", "core/config/other.yaml", "--wanted", "./" + CORE_FILE)
    assert r.returncode == 1 and repo.head() == before and half[:10] in r.stderr, r.stderr
    assert "carry other files only" in r.stderr and "--merge" not in r.stderr, "it asked for files, not for a merge"
    r = _consume(repo, "--port", CARRIER, "--wanted", "core/config/other.yaml")
    assert r.returncode == 0 and repo.text("core/config/other.yaml") == "whole\n", r.stderr


def test_the_file_as_it_was_before_the_unfinished_commit_can_be_carried(repo):
    """--from takes the files as of an earlier commit of the ref, and that commit is what the check looks at."""
    lines = [f"line {n}\n" for n in range(12)]
    repo.write(CORE_FILE, "".join(lines))
    repo.commit("feat(g-1-1): a longer layout")
    assert repo.push().returncode == 0
    repo.git("checkout", "-q", "-b", "unit")
    done = "".join(["finished\n"] + lines[1:])
    repo.write(CORE_FILE, done)
    whole = repo.commit("feat(g-1-1): a finished change at the top")
    half = repo.unfinished(text="".join(["finished\n"] + lines[1:-1] + ["half\n"]))
    repo.git("push", "-q", "--no-verify", "origin", f"HEAD:{CARRIER}")
    repo.git("checkout", "-q", "main")
    repo.git("fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    before = repo.head()
    r = _consume(repo, "--port", CARRIER, "--wanted", CORE_FILE)
    assert r.returncode == 1 and repo.head() == before and half[:10] in r.stderr, r.stderr
    r = _consume(repo, "--port", CARRIER, "--wanted", CORE_FILE, "--from", whole)
    assert r.returncode == 0 and repo.text() == done, r.stdout + r.stderr


def test_a_file_that_the_reducer_has_like_that_does_not_stop_the_merge(carried):
    """It came another way, finished, and is not pushed yet."""
    repo, _whole, _half = carried
    repo.write(CORE_FILE, "layout: half\n")
    repo.commit("feat(g-2-2): the same layout, and it is whole")
    r = _consume(repo, "--merge", CARRIER)
    assert r.returncode == 0, r.stderr


def test_what_is_on_main_already_does_not_stop_the_reducer(carried):
    """Its checkout is behind main, and the ref holds what main holds."""
    repo, _whole, _half = carried
    repo.git("push", "-q", "--no-verify", "origin", f"{CARRIER}:refs/heads/main")
    repo.git("fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    plan = json.loads(_consume(repo, "--drain", "--json").stdout)
    assert plan["tips"] and all(r["code"] != "wip" for t in plan["tips"] for r in t["reasons"])
    r = _consume(repo, "--merge", CARRIER)
    assert r.returncode == 0, r.stderr


def test_the_reducer_still_merges_the_finished_commit_below_it(carried):
    repo, whole, _half = carried
    r = _consume(repo, "--merge", CARRIER, "--tip", whole)
    assert r.returncode == 0, r.stderr
    assert (repo.root / "core/config/other.yaml").exists()
    assert repo.push().returncode == 0


def test_the_drain_plan_stops_at_it_and_names_the_commit_below(carried):
    repo, whole, half = carried
    r = _consume(repo, "--drain", "--json")
    assert r.returncode == 0, r.stderr
    plan = json.loads(r.stdout)
    (tip,) = plan["tips"]
    assert tip["verdict"] == "STOP" and [x["code"] for x in tip["reasons"] if x["verdict"] == "STOP"] == ["wip"]
    assert half[:10] in json.dumps(tip["reasons"])
    (row,) = plan["prefixes"]
    assert row["status"] == "found" and row["prefix"] == whole
