"""Tests for framework-update-preflight.py (LLM-usage reduction).

The script is the read-only half of /update-framework: one call returns the
verdict the model used to reach with six or more hand-run Bash calls. Each case
builds a real origin repo and clone, because every verdict is a fact about git
state: tags, HEAD, the working tree and the fetch.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPTS / "framework-update-preflight.py"
ENV = "test-env"


def load():
    spec = importlib.util.spec_from_file_location("fup_under_test", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def g(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, capture_output=True, text=True)


def write(repo, rel, text):
    p = Path(repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "main")
    write(origin, f"core/config/environments/{ENV}.yaml", "id: test-env\n")
    write(origin, "core/x.txt", "one\n")
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.0"\n')
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "first")
    g(origin, "tag", "v2.0.0")
    write(origin, "core/y.txt", "new in 2.0.1\n")
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.1"\n')
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "second")
    g(origin, "tag", "v2.0.1")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    g(clone, "reset", "-q", "--hard", "v2.0.0")  # installed release is the older one
    world = tmp_path / "world"
    world.mkdir()
    return origin, clone, world


def run(mod, clone, world, env_id=ENV, env_rc=0, fetch=True):
    return mod.preflight(clone, world, env_rc, env_id, fetch=fetch)


def test_dev_origin_refuses(repos):
    _, clone, world = repos
    assert run(load(), clone, world, env_id="ayoai-mind")["verdict"] == "refuse"


@pytest.mark.parametrize("env_id,env_rc", [("", 1), ("not-registered", 0), (ENV, 1)])
def test_unidentified_checkout_refuses(repos, env_id, env_rc):
    _, clone, world = repos
    assert run(load(), clone, world, env_id=env_id, env_rc=env_rc)["verdict"] == "refuse"


def test_no_tags_is_transplant(repos):
    _, clone, world = repos
    for t in ("v2.0.0", "v2.0.1"):
        g(clone, "tag", "-d", t)
    d = run(load(), clone, world, fetch=False)
    assert (d["verdict"], d["shape"]) == ("transplant", "transplant")


def test_older_install_is_adopt(repos):
    _, clone, world = repos
    d = run(load(), clone, world)
    assert d["verdict"] == "adopt"
    assert (d["installed"], d["newest"], d["installed_source"]) == ("v2.0.0", "v2.0.1",
                                                                   "HEAD:mind_api/src/__init__.py")
    assert d["push_hop_unfinished"] is False


def test_current_install_is_noop(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    assert run(load(), clone, world)["verdict"] == "noop"


def test_the_files_win_over_the_record(repos):
    """A step back takes the files back and leaves the record. Believed, the record answered "nothing to adopt" on the
    older release for good."""
    _, clone, world = repos
    (world / "installed-release.yaml").write_text("installed_tag: v2.0.1\n", encoding="utf-8")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed"], d["stale_record"]) == ("adopt", "v2.0.0", "v2.0.1")


def test_the_record_wins_over_describe_where_the_files_name_no_release(repos):
    _, clone, world = repos
    write(clone, "mind_api/src/__init__.py", "")
    g(clone, "commit", "-qam", "no version")
    assert run(load(), clone, world)["installed_source"] == "git describe"
    (world / "installed-release.yaml").write_text("installed_tag: v2.0.1\n", encoding="utf-8")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed_source"]) == ("noop", "installed-release.yaml")


@pytest.mark.parametrize("how", ["the note of framework-merge.sh", "the half a plain merge leaves"])
def test_a_cut_off_update_is_named_before_anything_else_and_without_a_network(repos, how):
    """Its files read as this install's own uncommitted work: committing or restoring them by hand is the wrong step."""
    _, clone, world = repos
    g(clone, "remote", "set-url", "origin", str(clone.parent / "gone"))
    write(clone, "mind_api/src/__init__.py", '__version__ = "2.0.1"\n')
    if how.startswith("the note"):
        (clone / ".git/framework-merge").write_text("v2.0.0 v2.0.1 abc 1 1\n", encoding="utf-8")
    d = run(load(), clone, world)
    assert (d["verdict"], d["target"], d["installed"]) == ("interrupted", "v2.0.1", "v2.0.0")


def test_a_release_someone_went_back_from_waits_for_the_next_one(repos):
    """The recurring check would otherwise take the bad release again within the week."""
    origin, clone, world = repos
    write(clone, "core/own.txt", "mine\n")
    g(clone, "add", "-A")
    g(clone, "commit", "-qm", "my own work")
    g(clone, "merge", "-q", "--no-edit", "v2.0.1")
    assert run(load(), clone, world)["verdict"] == "noop"
    g(clone, "revert", "-m", "1", "--no-edit", "HEAD")
    d = run(load(), clone, world)
    assert d["verdict"] == "noop" and "went back from v2.0.1 to v2.0.0" in d["reason"]
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.2"\n')
    g(origin, "commit", "-qam", "third")
    g(origin, "tag", "v2.0.2")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed"], d["newest"]) == ("adopt", "v2.0.0", "v2.0.2")


def test_a_release_whose_tag_is_not_set_yet_is_not_downgraded(repos):
    origin, clone, world = repos
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.2"\n')
    g(origin, "commit", "-qam", "merged, not tagged")
    g(clone, "fetch", "-q", "origin")
    g(clone, "reset", "-q", "--hard", "origin/main")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed"]) == ("noop", "v2.0.2") and "newer than the newest release tag" in d["reason"]


def test_a_clone_from_before_the_history_started_anew_is_refused(repos, tmp_path):
    """The two histories are never joined (framework-merge.sh refuses it too), so the check does not send it there."""
    origin, _, world = repos
    old = tmp_path / "old"
    g(tmp_path, "init", "-q", "-b", "main", str(old))
    write(old, f"core/config/environments/{ENV}.yaml", "id: test-env\n")
    write(old, "mind_api/src/__init__.py", '__version__ = "2.0.0"\n')
    g(old, "add", "-A")
    at = subprocess.run(["git", "-C", str(origin), "log", "-1", "--format=%cI", "v2.0.0"], capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "-C", str(old), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first", "--date", at],
                   check=True, env={**os.environ, "GIT_COMMITTER_DATE": at})  # the same release under another id
    g(old, "tag", "v2.0.0")
    g(old, "remote", "add", "origin", str(origin))
    for force in ((), ("--force",)):  # with its own old tag, and with every tag taken anew
        subprocess.run(["git", "-C", str(old), "fetch", "-q", "--tags", *force, "origin"], capture_output=True)
        d = run(load(), old, world)
        assert (d["verdict"], d["newest"]) == ("refuse", "v2.0.1") and "Clone again" in d["reason"], d


def test_a_copy_whose_owner_named_a_commit_like_the_release_is_no_old_clone(repos, tmp_path):
    """The release is read off its files; the tag of that name is the owner's own, on a commit of their own."""
    origin, clone, world = repos
    g(clone, "archive", "--format=tar", "-o", str(tmp_path / "files.tar"), "v2.0.0")
    copy = tmp_path / "copy"
    g(tmp_path, "init", "-q", "-b", "main", str(copy))
    subprocess.run(["tar", "-xf", str(tmp_path / "files.tar"), "-C", str(copy)], check=True)
    g(copy, "add", "-A")
    g(copy, "commit", "-qm", "my copy")
    g(copy, "tag", "v2.0.0")
    g(copy, "remote", "add", "framework", str(origin))
    d = run(load(), copy, world)
    assert (d["verdict"], d["installed"], d["newest"]) == ("adopt", "v2.0.0", "v2.0.1"), d["reason"]


def test_an_old_tag_of_the_clones_own_is_not_a_failed_fetch(repos):
    """A tag that means something else at the origin: git keeps the clone's, takes the rest and returns 1."""
    _, clone, world = repos
    g(clone, "tag", "-f", "v2.0.0", "v2.0.0^{tree}")
    g(clone, "tag", "-d", "v2.0.1")
    d = run(load(), clone, world)
    assert (d["verdict"], d["newest"]) == ("adopt", "v2.0.1"), d["reason"]


def test_a_mind_in_a_repository_of_its_own_reads_the_releases_from_the_remote_framework(repos, tmp_path):
    """Its `origin` is the customer's own repository, where no release ever arrives: it answered "nothing to adopt"."""
    staging, clone, world = repos
    g(tmp_path, "init", "-q", "--bare", "own.git")
    g(clone, "push", "-q", str(tmp_path / "own.git"), "HEAD:refs/heads/main")
    g(clone, "remote", "set-url", "origin", str(tmp_path / "own.git"))
    g(clone, "tag", "-d", "v2.0.1")
    assert run(load(), clone, world)["verdict"] == "noop"
    g(clone, "remote", "add", "framework", str(staging))
    write(staging, "mind_api/src/__init__.py", '__version__ = "2.0.2"\n')
    g(staging, "commit", "-qam", "merged, not tagged")
    d = run(load(), clone, world)
    assert (d["verdict"], d["newest"], d["origin_main_version"], d["push_hop_unfinished"]) == ("adopt", "v2.0.1", "2.0.2", True)


def test_a_v_tag_of_the_owners_own_is_not_a_release(repos):
    """Taken for the newest one, it is in this history already: "went back from v3.0.0", and no update is ever named."""
    _, clone, world = repos
    write(clone, "core/own.txt", "mine\n")
    g(clone, "add", "-A")
    g(clone, "commit", "-qm", "my own work")
    g(clone, "tag", "v3.0.0")
    d = run(load(), clone, world)
    assert (d["verdict"], d["installed"], d["newest"]) == ("adopt", "v2.0.0", "v2.0.1"), d["reason"]
    g(clone, "tag", "-d", "v2.0.0", "v2.0.1")
    assert run(load(), clone, world, fetch=False)["verdict"] == "transplant"


def test_own_files_the_release_never_had_do_not_block(repos):
    _, clone, world = repos
    write(clone, "agents/a/journal.txt", "day one\n")
    g(clone, "add", "-A")
    g(clone, "commit", "-qm", "my journal")
    write(clone, "agents/a/journal.txt", "day two\n")
    assert run(load(), clone, world)["verdict"] == "adopt"


def test_dirty_incoming_path_blocks(repos):
    _, clone, world = repos
    write(clone, "core/y.txt", "local file in the way\n")  # untracked, and incoming
    d = run(load(), clone, world)
    assert d["verdict"] == "blocked"
    assert d["overlap"] == ["core/y.txt"]


def test_dirty_framework_paths_are_listed(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    write(clone, "core/x.txt", "edited locally\n")
    d = run(load(), clone, world)
    assert d["verdict"] == "noop"
    assert d["dirty_framework"] == ["core/x.txt"]


def test_untagged_version_on_main_flags_unfinished_push_hop(repos):
    origin, clone, world = repos
    write(origin, "mind_api/src/__init__.py", '__version__ = "2.0.2"\n')
    g(origin, "commit", "-qam", "bumped but never tagged")
    d = run(load(), clone, world)
    assert d["push_hop_unfinished"] is True
    assert (d["origin_main_version"], d["newest"]) == ("2.0.2", "v2.0.1")


def test_failed_fetch_is_an_error_not_a_noop(repos):
    _, clone, world = repos
    g(clone, "reset", "-q", "--hard", "v2.0.1")
    g(clone, "remote", "set-url", "origin", str(clone.parent / "gone"))
    assert run(load(), clone, world)["verdict"] == "error"


def test_cli_prints_a_verdict():
    """The real CLI, as the skill calls it: exit 0 and a JSON verdict."""
    p = subprocess.run([sys.executable, str(SCRIPT), "--no-fetch"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr[-400:]
    assert json.loads(p.stdout)["verdict"] in (
        "refuse", "transplant", "interrupted", "error", "noop", "blocked", "adopt")
