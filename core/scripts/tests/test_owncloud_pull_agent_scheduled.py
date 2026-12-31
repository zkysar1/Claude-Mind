"""test_owncloud_pull_agent_scheduled.py — , .

The scheduled, timer-driven sibling of pull_agent_stores: a no-clobber pull of
agents/<name>/** onto every machine that does not hold <name>'s runner claim.
pull_agent_stores never runs on a timer because the store keeps every object a box
deleted (a delete never propagates, g-115-2121); this variant adds the four rules the
owner's directive names so it CAN run on a schedule:

  rule 1 — a path the deletion record marks deleted is NEVER pulled (deletion_skip).
  rule 2 — a local copy whose bytes equal the blob git holds for the path is
           REPLACEABLE (git_replaced), not local authorship.
  rule 3 — a local copy that is neither at its baseline nor a git version is never
           overwritten, only counted (local_change_skipped).
  rule 4 — machine-local names and excluded dirs never pull.

Two git-history guards sit beside rules 1 and 2: a path git removed on purpose is not
pulled back (git_deletion_skip; an untrack commit is not a removal), and a store copy
that is an older git version does not replace the local copy (store_behind_git_skip).
History that cannot be read (shallow clone) withholds instead (history_unknown_skip).

Each rule has a test that FAILS when the rule is removed (mutation-proven): the rule's
counter goes to 0 and the guarded behavior is absent. The switch is pinned ON by default
(g-399-08), and the dry-run report is pinned to name would-pull and the skip counters.
The g-399-08 untracking is covered as git history: a moved path, a merge-only or
side-branch version, the timer's store-channel-only mode, the delivery pass over the
agents this machine does not hold, and the skill-ledger fold for the ones it does.

WHAT THIS FILE DOES NOT COVER, stated rather than left implicit: a real bucket listing
(the FakeBackend doubles model it) and the sweep thread in mind_api/src/__main__.py
that calls the two passes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
HERE = Path(__file__).resolve().parent
for _p in (str(SCRIPTS), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

pytest.importorskip("boto3")
import owncloud_sync as _mod  # noqa: E402
import _deletion_record as _dr  # noqa: E402
from test_owncloud_sync import FakeBackend, _IsolatedFakeBackend, _md5  # noqa: E402

SWITCH = _mod._SCHEDULED_AGENT_PULL_ENV


@pytest.fixture
def env(tmp_path, monkeypatch):
    """One agents root under tmp_path, a private RUNTIME_DIR, and the switch ON.

    The deletion record lives at the agents root (world/deletions.jsonl is the WORLD
    record; the agents record is the SAME file shape under the agents root, keyed on
    agents-root rel paths). GIT_CEILING_DIRECTORIES stops git's upward search so a
    tmp dir inside a work tree cannot answer for this test."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv(SWITCH, "1")
    for k in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "MACHINE_MULTI",
              "OWNERSHIP_STALE_SECONDS", "STORAGE_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    _dr._CACHE.update(key=None, rows={})
    agents = tmp_path / "agents"
    agents.mkdir()
    return types.SimpleNamespace(root=tmp_path, agents=agents, agent=agents / "alpha")


def _put(be, env, files, agent="alpha"):
    for rel, data in files.items():
        be.s3[str(env.agents / agent / rel)] = data


def _record(env, *rows):
    """Write agents-root deletion-record rows (the SAME JSONL shape world-delete
    writes, keyed on agents-root rel paths like "alpha/journal/x.jsonl")."""
    (env.agents / _dr.RECORD).write_text(
        "".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in rows),
        encoding="utf-8")
    _dr._CACHE.update(key=None, rows={})


def _delete_row(rel, md5=None, ts="2026-01-01T00:00:00", op="delete"):
    return {"id": f"del-{op}-{rel}", "ts": ts, "op": op, "path": rel,
            "md5": md5 or _md5(b"the archived bytes\n")}


FOUR = {
    "aspirations.jsonl": b'{"id":"asp-1"}\n',
    "experience/exp-a.md": b"experience a",
    "journal/2026-12.jsonl": b'{"j":1}\n',
    "health/h.json": b"{}",
}


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


# --- the switch: on by default ---------------------------------------------

@pytest.mark.parametrize("off", ["0", "off", "False", "no"])
def test_the_pull_is_on_by_default_and_the_switch_turns_it_off(env, monkeypatch, off):
    monkeypatch.delenv(SWITCH, raising=False)
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    assert _mod.pull_agent_scheduled(be, "alpha")["pulled"] == 4
    monkeypatch.setenv(SWITCH, off)
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert SWITCH in stats["skipped"]
    assert stats["pulled"] == 0 and stats["listed"] == 0
    assert "skipped" in _mod.pull_agents_not_held(be)


def test_a_truthy_switch_turns_it_on(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert "error" not in stats and stats["pulled"] == 4


# --- rule 1: never bring back a recorded delete ----------------------------

def test_a_recorded_delete_is_never_pulled_and_counted_as_a_skip(env):
    """MUTATION PROOF for rule 1: remove the deletion-record check and this file
    is pulled (deletion_skip 0, pulled 1). With the rule, it is skipped."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/gone.jsonl"
    _put(be, env, {rel: b"the store copy\n"})
    _record(env, _delete_row(f"alpha/{rel}"))
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["deletion_skip"] == 1
    assert stats["pulled"] == 0 and stats["would_pull"] == 0
    assert not (env.agent / rel).exists(), "a recorded delete must not be resurrected"


def test_a_delete_record_is_keyed_on_the_agents_root_rel_not_world_rel(env):
    """A world-rel row (the world record's shape) must NOT govern an agents/ path:
    the agents record is read through agent_rows, keyed on agents-root rel."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"store copy\n"})
    _record(env, _delete_row("world/alpha/journal/x.jsonl"))  # wrong key space
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["deletion_skip"] == 0 and stats["pulled"] == 1


def test_a_restore_row_lifts_the_delete_so_the_file_pulls(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"store copy\n"})
    _record(env, _delete_row(f"alpha/{rel}"),
            _delete_row(f"alpha/{rel}", ts="2026-02-01T00:00:00", op="restore"))
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["deletion_skip"] == 0 and stats["pulled"] == 1


def test_an_unreadable_record_fails_open_and_counts(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"store copy\n"})
    # A record that is a DIRECTORY: stat() works, read_text() raises OSError, so
    # rows_at() returns ({"}, OSError) -> counted unreadable, fail-open to empty.
    (env.agents / _dr.RECORD).mkdir()
    _dr._CACHE.update(key=None, rows={})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    # fail-open: behaves as empty, the file pulls, the unreadable record is counted
    assert stats["pulled"] == 1 and stats["deletion_skip"] == 0
    assert stats.get("deletion_record_unreadable", 0) >= 1


# --- rule 2: a git version is replaceable ----------------------------------

def test_a_local_copy_that_equals_its_git_blob_is_replaced(env):
    """MUTATION PROOF for rule 2: remove the git-blob check and a local copy that
    differs from the store but EQUALS the git blob is counted as a local change
    (local_change_skipped 1, pulled 0). With the rule it is replaceable (pulled 1,
    git_replaced 1)."""
    _git(env.root, "init", "-q")
    rel = "journal/x.jsonl"
    (env.agent / rel).parent.mkdir(parents=True)
    (env.agent / rel).write_bytes(b"the git version\n")
    _git(env.root, "add", f"agents/alpha/{rel}")
    _git(env.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"a NEWER store copy\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_replaced"] == 1
    assert stats["pulled"] == 1
    assert (env.agent / rel).read_bytes() == b"a NEWER store copy\n"


def test_a_crlf_local_copy_whose_blob_is_lf_is_still_a_git_version(env):
    """The 570-line-endings case: .gitattributes is `* text=auto`, so the blob is
    LF-normalized while a working copy on an autocrlf box is CRLF. hash-object WITH
    filters normalizes the working copy back to the blob, so it matches."""
    _git(env.root, "init", "-q")
    rel = "experience/e.md"
    (env.agent / rel).parent.mkdir(parents=True)
    # The real repo carries `.gitattributes` with `* text=auto`; hash-object's
    # clean filter needs that attribute to normalize a CRLF working copy back to
    # the LF blob, so the test repo must carry the same attribute.
    (env.root / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
    (env.agent / rel).write_bytes(b"line one\nline two\n")  # LF blob
    _git(env.root, "add", f"agents/alpha/{rel}")
    _git(env.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    # rewrite the working copy with CRLF (what an autocrlf checkout produces)
    (env.agent / rel).write_bytes(b"line one\r\nline two\r\n")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"a NEWER store copy\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_replaced"] == 1 and stats["pulled"] == 1


def test_a_local_copy_that_is_not_a_git_version_is_not_replaced(env):
    """Control for rule 2: a local copy that differs from the store AND is not the
    git blob is local authorship — rule 3 counts it, never overwrites."""
    _git(env.root, "init", "-q")
    rel = "journal/x.jsonl"
    (env.agent / rel).parent.mkdir(parents=True)
    (env.agent / rel).write_bytes(b"the git version\n")
    _git(env.root, "add", f"agents/alpha/{rel}")
    _git(env.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    # a LOCAL EDIT on top of the git version (no baseline, so rule 3's floor)
    (env.agent / rel).write_bytes(b"local unpushed edit\n")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"a NEWER store copy\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_replaced"] == 0
    assert stats["local_change_skipped"] == 1
    assert (env.agent / rel).read_bytes() == b"local unpushed edit\n"


# --- rule 3: neither baseline nor git version -> never overwrite -----------

def test_a_local_change_with_no_baseline_and_no_git_blob_is_counted_not_clobbered(env):
    """MUTATION PROOF for rule 3: remove the count-only branch and the local change
    is overwritten (pulled 1). With the rule it is counted (local_change_skipped 1,
    pulled 0) and the bytes survive."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"store copy\n"})
    (env.agent / rel).parent.mkdir(parents=True)
    (env.agent / rel).write_bytes(b"local unpushed append\n")
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["local_change_skipped"] == 1
    assert stats["pulled"] == 0
    assert (env.agent / rel).read_bytes() == b"local unpushed append\n"


def test_a_local_at_its_baseline_with_a_moved_store_pulls(env):
    """Control for rule 3: a local copy AT its baseline with the store moved is the
    peer-advanced case — it pulls (the baseline proves nothing unpushed is lost)."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"v1\n"})
    _mod.pull_agent_scheduled(be, "alpha")  # pull + baseline at v1
    _put(be, env, {rel: b"v2\n"})           # the store moved
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["pulled"] == 1 and stats["local_change_skipped"] == 0
    assert (env.agent / rel).read_bytes() == b"v2\n"


# --- rule 4: machine-local names and excluded dirs never pull -------------

SKIPS = {
    "self.md": b"identity",
    "experience/exp-a.md": b"exp",
    "session/handoff.yaml": b"continuity-tier: pull_continuity's",
    "sessions/abc/binding.yaml": b"per-session machine-local",
    "temp/note.md": b"temp: pull_temp's",
    ".history/h.gz": b"history",
    "local-paths.conf": b"WORLD=...",
}


def test_machine_local_and_excluded_names_are_never_written(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, SKIPS)
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert sorted(stats["pulled_files"]) == ["experience/exp-a.md", "self.md"]
    on_disk = sorted(str(p.relative_to(env.agent)) for p in env.agent.rglob("*") if p.is_file())
    assert on_disk == ["experience/exp-a.md", "self.md"]


# --- the dry-run report ----------------------------------------------------

def test_a_dry_run_reports_would_pull_skip_and_resurrect_without_writing(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "journal/x.jsonl"
    _put(be, env, {rel: b"store copy\n", "journal/gone.jsonl": b"gone\n"})
    _record(env, _delete_row("alpha/journal/gone.jsonl"))
    stats = _mod.pull_agent_scheduled(be, "alpha", dry_run=True)
    # would-pull counts the absent-local store copy; the recorded delete is a
    # would-resurrect (deletion_skip), never pulled
    assert stats["would_pull"] >= 1
    assert stats["deletion_skip"] == 1
    assert stats["pulled"] == 0
    assert not (env.agent / rel).exists()
    assert _mod._load_manifest() == {} and be.puts == []


def test_a_dry_run_names_the_would_pull_files_relative_to_the_agent_dir(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_scheduled(be, "alpha", dry_run=True)
    assert sorted(stats["would_pull_files"]) == sorted(FOUR)


# --- refusals + the listing contract ---------------------------------------

def test_an_agent_name_that_is_not_one_directory_is_refused(env):
    class _Trip(FakeBackend):
        def list_objects(self, path):
            raise AssertionError("a refused agent name must not reach the store")

        def list_objects_isolated(self, path, skip_dir=None):
            raise AssertionError("a refused agent name must not reach the store")

    stats = _mod.pull_agent_scheduled(_Trip([(env.agents, "agents")]), "a/b")
    assert "single directory name" in stats["refused"] and stats["pulled"] == 0


def test_the_listing_cost_is_measured(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["list_calls"] == 1
    # the listing is timed apart from the whole pass, which also asks git
    assert 0.0 < stats["listing_cost_s"] < stats["pass_s"]


def test_a_backend_with_no_agents_root_is_an_error_not_a_crash(env):
    stats = _mod.pull_agent_scheduled(FakeBackend([]), "alpha")
    assert stats["error"] == "no agents root on backend"


# --- rule 1, second record: git history ------------------------------------
# Nothing writes the agents deletion record, so a delete git made is the record.

def _commit(root, msg="x"):
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)


def _write(env, rel, data):
    (env.agent / rel).parent.mkdir(parents=True, exist_ok=True)
    (env.agent / rel).write_bytes(data)


def test_a_path_git_removed_is_not_pulled_back(env):
    """MUTATION PROOF: drop the git-history check and the removed file is pulled
    again (pulled 2, git_deletion_skip 0). A file git never held still pulls."""
    _git(env.root, "init", "-q")
    _write(env, "journal/gone.jsonl", b"archived\n")
    _write(env, "self.md", b"identity\n")
    _commit(env.root)
    _git(env.root, "rm", "-q", "agents/alpha/journal/gone.jsonl")
    _commit(env.root, "remove it")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"journal/gone.jsonl": b"archived\n",
                   "journal/never-committed.jsonl": b"new\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_deletion_skip"] == 1 and stats["pulled"] == 1
    assert not (env.agent / "journal/gone.jsonl").exists()
    assert (env.agent / "journal/never-committed.jsonl").exists()


def test_the_untrack_commit_is_not_a_delete_but_an_earlier_one_stays_one(env):
    """The switch removes files from git and ignores them; the store owns them
    then, so they pull. A file removed BEFORE the switch, and a file that stayed
    tracked and was removed AFTER it, stay removed."""
    _git(env.root, "init", "-q")
    _write(env, "experience/live.md", b"live\n")
    _write(env, "experience/old.md", b"old\n")
    _write(env, "BACKLOG.md", b"backlog\n")
    _commit(env.root)
    _git(env.root, "rm", "-q", "agents/alpha/experience/old.md")
    _commit(env.root, "a real delete")
    (env.agents / ".gitignore").write_text("/*/experience/\n", encoding="utf-8")
    _git(env.root, "rm", "-q", "--cached", "agents/alpha/experience/live.md")
    _commit(env.root, "untrack the store files")
    _git(env.root, "rm", "-q", "agents/alpha/BACKLOG.md")
    _commit(env.root, "remove a file that stayed tracked")
    (env.agent / "experience/live.md").unlink()  # what a merge does elsewhere
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"experience/live.md": b"live, newer\n",
                   "experience/old.md": b"old\n", "BACKLOG.md": b"backlog\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["pulled_files"] == ["experience/live.md"]
    assert stats["git_deletion_skip"] == 2


def test_unreadable_history_withholds_instead_of_pulling(env, tmp_path):
    """A shallow clone cannot see older deletes: absent files stay absent, and a
    git-version file is not replaced (it could not be told from a rollback).
    MUTATION PROOF: drop the shallow check and both pulls happen."""
    _git(env.root, "init", "-q")
    _write(env, "journal/x.jsonl", b"one\n")
    _commit(env.root)
    _write(env, "journal/x.jsonl", b"two\n")
    _commit(env.root, "two")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--depth", "1", env.root.as_uri(), str(clone))
    agents = clone / "agents"
    be = _IsolatedFakeBackend([(agents, "agents")])
    be.s3[str(agents / "alpha/journal/x.jsonl")] = b"a NEWER store copy\n"
    be.s3[str(agents / "alpha/journal/absent.jsonl")] = b"absent here\n"
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["history_unknown_skip"] == 2 and stats["pulled"] == 0
    assert (agents / "alpha/journal/x.jsonl").read_bytes() == b"two\n"
    assert not (agents / "alpha/journal/absent.jsonl").exists()


# --- rule 2's floor: an older git version never rolls the copy back ---------

@pytest.mark.parametrize("store_copy, expect_pull", [
    (b"v1\nsame\n", False),          # git's earlier version
    (b"v1\r\nsame\r\n", False),    # the same, as a CRLF box pushed it
    (b"v2\r\nsame\r\n", True),     # HEAD in other line endings: not older
    (b"v3 never committed\n", True),  # newer than git
])
def test_a_store_copy_older_than_git_does_not_roll_the_local_copy_back(
        env, store_copy, expect_pull):
    """MUTATION PROOF: drop the older-version check and the first two rows roll
    the local copy back to v1."""
    _git(env.root, "init", "-q")
    rel = "journal/x.jsonl"
    _write(env, rel, b"v1\nsame\n")
    _commit(env.root)
    _write(env, rel, b"v2\nsame\n")
    _commit(env.root, "v2")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: store_copy})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["pulled"] == int(expect_pull)
    assert stats["store_behind_git_skip"] == int(not expect_pull)
    assert (env.agent / rel).read_bytes() == (store_copy if expect_pull else b"v2\nsame\n")


def test_a_git_version_the_baseline_gate_keeps_is_not_counted_as_replaced(env):
    """MUTATION PROOF: count before the pull and git_replaced reads 1 for a file
    that was left alone."""
    _git(env.root, "init", "-q")
    _write(env, "self.md", b"identity\n")
    _commit(env.root)
    rel = "journal/x.jsonl"
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"v1\n"})
    _mod.pull_agent_scheduled(be, "alpha")  # pull + baseline at v1
    _write(env, rel, b"v2 from git\n")
    _commit(env.root, "v2")
    _put(be, env, {rel: b"v3 newer\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["local_ahead_skipped"] == 1
    assert stats["git_replaced"] == 0 and stats["pulled"] == 0
    assert (env.agent / rel).read_bytes() == b"v2 from git\n"


# --- the  untracking: a path that moved from git to the store -------

def _untrack(env, top, *rels):
    """The switch: ignore the store path, drop it from the index, keep the file."""
    (env.agents / ".gitignore").write_text(f"/*/{top}/\n", encoding="utf-8")
    for rel in rels:
        _git(env.root, "rm", "-q", "--cached", f"agents/alpha/{rel}")
    _commit(env.root, "untrack the store files")


def test_a_moved_path_with_a_stale_baseline_is_replaced(env):
    """MUTATION PROOF: keep the recorded baseline for a moved path and git's own
    newer version reads as unpushed local work (local_ahead_skipped 1, pulled 0)."""
    rel = "journal/x.jsonl"
    _git(env.root, "init", "-q")
    _write(env, "self.md", b"identity\n")
    _commit(env.root)  # a history to read; with none, absent files stay absent
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"v1\n"})
    _mod.pull_agent_scheduled(be, "alpha")  # pull + baseline at v1
    _commit(env.root, "v1")
    _write(env, rel, b"v2\n")
    _commit(env.root, "v2")
    _untrack(env, "journal", rel)
    _put(be, env, {rel: b"v3\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_replaced"] == 1 and stats["pulled"] == 1
    assert stats["local_ahead_skipped"] == 0
    assert (env.agent / rel).read_bytes() == b"v3\n"


def _merge(env, branch, rel, data):
    """A merge commit whose result for rel is data, conflict or not."""
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t",
                    "merge", "--no-commit", "--no-ff", branch],
                   cwd=str(env.root), capture_output=True)
    _write(env, rel, data)
    _commit(env.root, f"merge {branch}")
    _git(env.root, "rev-parse", "-q", "--verify", "HEAD^2")


def _merged_history(env, rel):
    """Two versions a default log walk misses: one a merge discarded with its
    side branch, and one that exists only as a merge result."""
    _git(env.root, "init", "-q")
    _write(env, rel, b"a\n")
    _commit(env.root)
    _git(env.root, "checkout", "-q", "-B", "main")
    _git(env.root, "checkout", "-q", "-b", "drop")
    _write(env, rel, b"a\ndropped\n")
    _commit(env.root, "drop")
    _git(env.root, "checkout", "-q", "main")
    _git(env.root, "-c", "user.name=t", "-c", "user.email=t@t",
         "merge", "-q", "-s", "ours", "drop")
    _git(env.root, "checkout", "-q", "-b", "side")
    _write(env, rel, b"a\nc\n")
    _commit(env.root, "c")
    _git(env.root, "checkout", "-q", "main")
    _write(env, rel, b"a\nb\n")
    _commit(env.root, "b")
    _git(env.root, "branch", "-q", "side2")
    _merge(env, "side", rel, b"a\nb\nc\n")
    _git(env.root, "checkout", "-q", "side2")
    _write(env, rel, b"a\nd\n")
    _commit(env.root, "d")
    _git(env.root, "checkout", "-q", "main")
    _merge(env, "side2", rel, b"a\nb\nc\nd\n")


@pytest.mark.parametrize("local", [b"a\nb\nc\n", b"a\ndropped\n"],
                         ids=["merge-result-only", "dropped-side"])
def test_a_copy_git_held_only_in_a_merge_or_a_dropped_side_is_replaced(env, local):
    """MUTATION PROOF: drop -c (the first row) or --full-history (the second)
    from the history walk and the copy reads as local work (pulled 0)."""
    rel = "journal/x.jsonl"
    _merged_history(env, rel)
    _untrack(env, "journal", rel)
    _write(env, rel, local)
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"a\nb\nc\nd\ne\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["git_replaced"] == 1 and stats["local_change_skipped"] == 0
    assert (env.agent / rel).read_bytes() == b"a\nb\nc\nd\ne\n"


def test_a_moved_path_is_not_rolled_back_by_an_older_store_copy(env):
    rel = "journal/x.jsonl"
    _git(env.root, "init", "-q")
    _write(env, rel, b"v1\n")
    _commit(env.root)
    _write(env, rel, b"v2\n")
    _commit(env.root, "v2")
    _untrack(env, "journal", rel)
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {rel: b"v1\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha")
    assert stats["store_behind_git_skip"] == 1 and stats["pulled"] == 0
    assert (env.agent / rel).read_bytes() == b"v2\n"


# --- the timer's mode and the delivery pass --------------------------------

def test_the_timer_mode_pulls_only_what_git_leaves_to_the_store(env):
    """MUTATION PROOF: drop the store-channel filter and the tracked files are
    rewritten (pulled 3), dirtying the tree a later integrate has to merge."""
    _git(env.root, "init", "-q")
    _write(env, "journal/tracked.jsonl", b"tracked\n")
    _write(env, "BACKLOG.md", b"backlog\n")
    _commit(env.root)
    (env.agents / ".gitignore").write_text("/*/journal/\n", encoding="utf-8")
    _commit(env.root, "ignore rules")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"journal/tracked.jsonl": b"tracked, newer\n",
                   "BACKLOG.md": b"backlog, newer\n",
                   "journal/new.jsonl": b"new\n"})
    stats = _mod.pull_agent_scheduled(be, "alpha", store_channel_only=True)
    assert stats["pulled_files"] == ["journal/new.jsonl"]
    assert stats["git_channel_skip"] == 2
    assert (env.agent / "journal/tracked.jsonl").read_bytes() == b"tracked\n"
    assert (env.agent / "BACKLOG.md").read_bytes() == b"backlog\n"


def test_the_timer_mode_pulls_nothing_when_git_cannot_say(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_scheduled(be, "alpha", store_channel_only=True)
    assert "cannot say" in stats["error"]
    assert stats["pulled"] == 0 and not env.agent.exists()


def _delivery_tree(env, *names):
    _git(env.root, "init", "-q")
    for name in names:
        (env.agents / name).mkdir(parents=True, exist_ok=True)
        (env.agents / name / "self.md").write_bytes(b"identity\n")
    (env.agents / ".gitignore").write_text("/*/journal/\n", encoding="utf-8")
    _commit(env.root)


def _claims(monkeypatch, owned, provenance="live-claims"):
    monkeypatch.setattr(_mod, "_owned_agents_with_provenance",
                        lambda be=None: (owned, provenance))


def test_the_delivery_pass_pulls_only_agents_this_machine_does_not_hold(env, monkeypatch):
    """budget_s=0 is one agent per pass; "next" resumes where the last stopped."""
    _delivery_tree(env, "alpha", "bravo", "echo")
    _claims(monkeypatch, {"alpha"})
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    for name in ("alpha", "bravo", "echo"):
        _put(be, env, {"journal/x.jsonl": name.encode() + b"\n"}, agent=name)
    first = _mod.pull_agents_not_held(be, budget_s=0)
    assert first["agents"] == ["bravo"] and first["next"] == 1
    assert first["pulled"] == 1 and first["errors"] == 0
    second = _mod.pull_agents_not_held(be, budget_s=0, start=first["next"])
    assert second["agents"] == ["echo"] and second["next"] == 0
    assert (env.agents / "bravo/journal/x.jsonl").read_bytes() == b"bravo\n"
    assert (env.agents / "echo/journal/x.jsonl").read_bytes() == b"echo\n"
    assert not (env.agents / "alpha/journal").exists(), "the held agent is never pulled"


@pytest.mark.parametrize("provenance", ["transient-error", "unknown-machine", "local-backend"])
def test_without_a_live_claim_read_nothing_is_delivered_or_folded(env, monkeypatch, provenance):
    _delivery_tree(env, "bravo")
    _claims(monkeypatch, set(), provenance)
    be = _IsolatedFakeBackend([(env.agents, "agents"), (env.root / "world", "world")])
    _put(be, env, {"journal/x.jsonl": b"store\n"}, agent="bravo")
    pulled = _mod.pull_agents_not_held(be)
    assert pulled["agents"] == [] and pulled["pulled"] == 0 and "skipped" in pulled
    folded = _mod.fold_skill_ledgers_held(be)
    assert folded["agents"] == [] and "skipped" in folded
    assert not (env.agents / "bravo/journal").exists()


def test_the_fold_collects_shards_for_a_held_agent_and_keeps_local_rows(env, monkeypatch):
    """The hooks append to the local ledger, so it can hold rows the sweep has
    not pushed; a rewrite from the store copy alone would drop them."""
    pushed, local_only, remote = [json.dumps({"ts": f"2026-12-19T10:00:0{i}", "skill": s})
                                  for i, s in enumerate(("seed", "local", "remote"), 1)]
    env.agent.mkdir()
    (env.agent / "self.md").write_bytes(b"identity\n")
    ledger = env.agent / "skill-invocations.jsonl"
    ledger.write_text(pushed + "\n" + local_only + "\n", encoding="utf-8")
    world = env.root / "world"
    be = _IsolatedFakeBackend([(env.agents, "agents"), (world, "world")])
    be.s3[str(ledger)] = (pushed + "\n").encode()
    be.s3[str(world / "skill-ledgers/alpha/s1/box.jsonl")] = (remote + "\n").encode()
    _claims(monkeypatch, {"alpha"})
    assert _mod.fold_skill_ledgers_held(be) == {"agents": ["alpha"], "added": 1}
    assert be.s3[str(ledger)].decode().splitlines() == [pushed, local_only, remote]
