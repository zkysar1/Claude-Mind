"""test_owncloud_pull_agent_stores.py — , step 2a.

THE GAP. On an own-cloud deployment the loop-written agent stores (aspirations,
experience/, journal/, health/, the *.jsonl stores and their archives) have two
writers today: the box sync and git's churn commit. g-115-16885 takes git out of
that, and then a fresh clone, a new owner box or a wiped agent dir has NO copy of
those files: pull_bootstrap and pull_sweep cover world/ and meta/ only
(_BOOTSTRAP_ROOTS), pull_continuity reads the session manifest and pull_temp reads
temp/. Nothing pulled agents/<name>/ — so a box that then started the loop wrote
fresh stores over the agent's history.

pull_agent_stores is that pull. These tests pin the decisions that make it safe to
run on a live agent dir:

  * what it never lists or writes: session/, sessions/ and temp/ (their own pulls),
    machine-local names, excluded dirs, a peer agent's objects;
  * what it leaves to git: every path git's index carries, and a FAIL-CLOSED
    refusal when the index cannot be read (a file git carries must not be
    overwritten from the store);
  * the no-clobber gate it inherits from _pull_one (a local file that left its
    baseline is never overwritten) and two rules of its own. (1) An ETag that equals
    the local md5 settles a file with NO per-file HEAD — but only for a file that
    EXISTS. A baseline-only pre-filter would skip a wiped agent dir whose manifest
    baselines survived (they live in RUNTIME_DIR, outside agents/), which is the
    exact case this pull exists for. (2) A file that differs and has NO baseline is
    left alone and counted (local_unbaselined_skipped): a live box's newest appends
    sit in that state until the push sweep stamps them, so the pull never replaces,
    snapshots or baselines it.

The wrapper half (owncloud-pull.sh --with-stores / --stores-dry-run) is pinned the
way test_owncloud_pull_adopt_store.py pins --adopt-store: the SHIPPED printer is
extracted off disk and fed on stdin, and the shipped argument and auto-enable
blocks are extracted by content markers and run against stubs, so none of it can
drift from what ships. WHAT THIS FILE DOES NOT COVER, stated rather than left
implicit: the HTTP round trip (the endpoint's own tests are in mind_api/tests) and
a real bucket listing (measured read-only in the evidence deposit for this unit).
"""

from __future__ import annotations

import json
import os
import re
import shutil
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

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import owncloud_sync as _mod  # noqa: E402
from _bash_helpers import BASH  # noqa: E402 — never a bare "bash" argv[0] (guard-580)
from test_owncloud_sync import FakeBackend, _IsolatedFakeBackend, _md5  # noqa: E402

PULL_SCRIPT = SCRIPTS / "owncloud-pull.sh"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """One agents root under tmp_path and a private RUNTIME_DIR (the manifest).

    GIT_CEILING_DIRECTORIES stops git's upward search at tmp_path's parent, so a
    tmp dir that happens to sit inside a work tree cannot answer for this test."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    for k in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "MACHINE_MULTI",
              "OWNERSHIP_STALE_SECONDS", "STORAGE_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    agents = tmp_path / "agents"
    agents.mkdir()
    return types.SimpleNamespace(root=tmp_path, agents=agents, agent=agents / "alpha")


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def _put(be, env, files, agent="alpha"):
    for rel, data in files.items():
        be.s3[str(env.agents / agent / rel)] = data


FOUR = {
    "aspirations.jsonl": b'{"id":"asp-1"}\n',
    "experience/exp-a.md": b"experience a",
    "journal/2026-12.jsonl": b'{"j":1}\n',
    "health/h.json": b"{}",
}


# --- the pull itself --------------------------------------------------------

def test_fresh_box_materialises_every_store_and_records_baselines(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_stores(be, "alpha")
    assert "error" not in stats and stats["errors"] == 0
    assert (stats["listed"], stats["scanned"], stats["pulled"]) == (4, 4, 4)
    assert sorted(stats["pulled_files"]) == sorted(FOUR)
    for rel, data in FOUR.items():
        assert (env.agent / rel).read_bytes() == data
    manifest = _mod._load_manifest()
    for rel, data in FOUR.items():
        assert manifest[f"agents/alpha/{rel}"]["md5"] == _md5(data)


def test_a_second_run_settles_by_listing_alone(env):
    """Warm box: every file is in sync, so no per-file HEAD is made. This is what
    keeps a re-run at one listing instead of one request per object."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    _mod.pull_agent_stores(be, "alpha")
    heads = []
    real = be.stat
    be.stat = lambda p: (heads.append(str(p)), real(p))[1]
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (stats["pulled"], stats["in_sync"]) == (0, 4)
    assert heads == [], "an in-sync file must not cost a HEAD"
    # control: a file that differs DOES go through the authoritative compare
    be.s3[str(env.agent / "journal/2026-12.jsonl")] = b'{"j":2}\n'
    stats = _mod.pull_agent_stores(be, "alpha")
    assert stats["pulled"] == 1 and len(heads) == 1


def test_an_in_sync_file_with_no_baseline_gets_one_without_a_head(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"self.md": b"same"})
    env.agent.mkdir(parents=True)
    (env.agent / "self.md").write_bytes(b"same")
    heads = []
    real = be.stat
    be.stat = lambda p: (heads.append(p), real(p))[1]
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (stats["in_sync"], stats["pulled"]) == (1, 0) and heads == []
    assert _mod._load_manifest()["agents/alpha/self.md"]["md5"] == _md5(b"same")


def test_a_wiped_agent_dir_is_restored_though_its_baselines_survive(env):
    """The case this pull exists for. The manifest lives in RUNTIME_DIR, outside
    agents/, so a wiped dir keeps baselines that say 'in sync'. A pre-filter that
    trusted the baseline against the listing ETag would skip every file."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    _mod.pull_agent_stores(be, "alpha")
    shutil.rmtree(env.agent)
    assert _mod._load_manifest()["agents/alpha/aspirations.jsonl"]["md5"]
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (stats["pulled"], stats["in_sync"]) == (4, 0)
    for rel, data in FOUR.items():
        assert (env.agent / rel).read_bytes() == data


def test_local_ahead_is_never_clobbered_and_an_untouched_copy_follows_the_store(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    ahead, plain = "journal/ahead.jsonl", "journal/plain.jsonl"
    _put(be, env, {ahead: b"v1\n", plain: b"v1\n"})
    _mod.pull_agent_stores(be, "alpha")                       # both baselined at v1
    (env.agent / ahead).write_bytes(b"v1\nunpushed local line\n")  # left its baseline
    _put(be, env, {ahead: b"v1\npeer line\n", plain: b"v2\n"})     # the store moved
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (env.agent / ahead).read_bytes() == b"v1\nunpushed local line\n"
    assert stats["local_ahead_skipped"] == 1
    assert (env.agent / plain).read_bytes() == b"v2\n"          # control: it DID pull
    assert stats["pulled"] == 1


def test_a_differing_file_with_no_baseline_is_left_alone_and_counted(env, monkeypatch):
    """A live box's newest appends sit in this state (a store file the push sweep has
    not stamped yet): nothing proves the local copy is the stale side, so the pull never
    replaces, snapshots or baselines it. Measured 2026-12-02 on the day's health file,
    which the continuity rule would have replaced with the older store copy."""
    snaps = []
    monkeypatch.setattr(_mod, "_snapshot_before_pull", lambda p, **kw: snaps.append(p))
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"experience/e.md": b"store copy"})
    target = env.agent / "experience" / "e.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"newer local appends")
    heads = []
    real = be.stat
    be.stat = lambda p: (heads.append(p), real(p))[1]
    stats = _mod.pull_agent_stores(be, "alpha")
    assert target.read_bytes() == b"newer local appends"
    assert (stats["local_unbaselined_skipped"], stats["pulled"], stats["in_sync"]) == (1, 0, 0)
    assert stats["errors"] == 0 and "error" not in stats
    assert snaps == [] and be.puts == []
    assert heads == [target], "exactly one HEAD tells in-sync from differs"
    assert "agents/alpha/experience/e.md" not in _mod._load_manifest(), \
        "a baseline stamped on a differing file would later read as in sync"


def test_a_stamped_file_follows_the_store_where_its_unstamped_twin_is_left_alone(env):
    """Control for the rule above: with a baseline (what a push or an earlier pull
    leaves behind) the same file DOES follow the store when it moves."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    rel = "experience/e.md"
    _put(be, env, {rel: b"v1"})
    _mod.pull_agent_stores(be, "alpha")                       # pulled and baselined at v1
    _put(be, env, {rel: b"v2"})                               # the store moved
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (env.agent / rel).read_bytes() == b"v2"
    assert (stats["pulled"], stats["local_unbaselined_skipped"]) == (1, 0)


def test_a_transport_encoded_object_with_no_baseline_is_in_sync_by_plaintext_md5(env):
    """: an encoded object's listing ETag digests the stored (compressed) bytes,
    so it never equals the local md5; the HEAD's plain_md5 settles it. Without that read
    the file would count as differing and never receive a baseline."""
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    stored = b"<the object as stored, in its encoded form>"
    plain = b"a journal row of the loop " * 20
    _put(be, env, {"journal/enc.jsonl": stored})
    target = env.agent / "journal" / "enc.jsonl"
    target.parent.mkdir(parents=True)
    target.write_bytes(plain)
    heads = []

    def head(p):
        heads.append(p)
        return types.SimpleNamespace(
            version='"' + _md5(stored) + '"', plain_md5=_md5(plain), size=len(plain), mtime_ns=0)

    be.stat = head
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (stats["in_sync"], stats["local_unbaselined_skipped"], stats["pulled"]) == (1, 0, 0)
    assert heads == [target], "the HEAD that settled it is the only one this file costs"
    assert target.read_bytes() == plain
    assert _mod._load_manifest()["agents/alpha/journal/enc.jsonl"]["md5"] == _md5(plain)


def test_an_object_gone_between_the_listing_and_the_head_is_s3_absent(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"journal/gone.jsonl": b"store copy"})
    target = env.agent / "journal" / "gone.jsonl"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"local")
    be.stat = lambda p: None
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (stats["s3_absent"], stats["local_unbaselined_skipped"], stats["pulled"]) == (1, 0, 0)
    assert target.read_bytes() == b"local"


def test_a_failing_head_is_counted_and_the_rest_of_the_run_goes_on(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"journal/a.jsonl": b"store a", "journal/b.jsonl": b"store b",
                   "journal/c.jsonl": b"store c"})
    (env.agent / "journal").mkdir(parents=True)
    (env.agent / "journal" / "a.jsonl").write_bytes(b"local a")
    (env.agent / "journal" / "b.jsonl").write_bytes(b"local b")    # c is absent locally
    real = be.stat

    def flaky(p):
        if Path(p).name == "a.jsonl":
            raise TimeoutError("HEAD never answered")
        return real(p)

    be.stat = flaky
    stats = _mod.pull_agent_stores(be, "alpha")
    assert stats["errors"] == 1
    assert [e["phase"] for e in stats["error_paths"]] == ["agent-stores-stat"]
    assert (stats["local_unbaselined_skipped"], stats["pulled"]) == (1, 1)   # b left, c pulled
    assert (env.agent / "journal" / "a.jsonl").read_bytes() == b"local a"
    assert (env.agent / "journal" / "b.jsonl").read_bytes() == b"local b"
    assert (env.agent / "journal" / "c.jsonl").read_bytes() == b"store c"


def test_a_dry_run_counts_the_unbaselined_differing_file_and_stamps_nothing(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"experience/e.md": b"store copy"})
    target = env.agent / "experience" / "e.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"local")
    stats = _mod.pull_agent_stores(be, "alpha", dry_run=True)
    assert (stats["local_unbaselined_skipped"], stats["would_pull"], stats["pulled"]) == (1, 0, 0)
    assert target.read_bytes() == b"local"
    assert _mod._load_manifest() == {} and be.puts == []


# --- what it never lists or writes -----------------------------------------

SKIPS = {
    "self.md": b"identity",
    "experience/exp-a.md": b"exp",
    "session/handoff.yaml": b"continuity-tier: pull_continuity's",
    "sessions/abc/binding.yaml": b"per-session machine-local",
    "temp/note.md": b"temp: pull_temp's",
    ".history/h.gz": b"history",
    "experience/.history/snap.gz": b"nested history",
    "local-paths.conf": b"WORLD=...",
}


@pytest.mark.parametrize("backend_cls,listed,other_pull,machine_local", [
    # the real backend prunes the top-level skip dirs AT the listing, so they are
    # never requested and never counted ...
    (_IsolatedFakeBackend, 4, 0, 2),
    # ... a backend without the isolated lister lists everything and the loop skips.
    (FakeBackend, 8, 3, 3),
])
def test_other_pulls_machine_local_and_excluded_names_are_never_written(
        env, backend_cls, listed, other_pull, machine_local):
    be = backend_cls([(env.agents, "agents")])
    _put(be, env, SKIPS)
    stats = _mod.pull_agent_stores(be, "alpha")
    assert stats["listed"] == listed
    assert stats["skipped_other_pull"] == other_pull
    assert stats["skipped_machine_local"] == machine_local
    assert sorted(stats["pulled_files"]) == ["experience/exp-a.md", "self.md"]
    on_disk = sorted(str(p.relative_to(env.agent)) for p in env.agent.rglob("*") if p.is_file())
    assert on_disk == ["experience/exp-a.md", "self.md"]


def test_a_peer_agents_objects_are_never_touched(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"journal/x.jsonl": b"mine"})
    _put(be, env, {"journal/x.jsonl": b"theirs"}, agent="bravo")
    _put(be, env, {"journal/x.jsonl": b"lookalike"}, agent="alpha2")
    stats = _mod.pull_agent_stores(be, "alpha")
    assert stats["pulled"] == 1
    assert not (env.agents / "bravo").exists() and not (env.agents / "alpha2").exists()


# --- what it leaves to git ---------------------------------------------------

def test_a_path_git_carries_is_left_to_git_and_the_control_is_not(env, monkeypatch):
    monkeypatch.setattr(_mod, "_snapshot_before_pull", lambda p, **kw: None)
    _git(env.root, "init", "-q")
    env.agent.mkdir(parents=True)
    (env.agent / "self.md").write_bytes(b"identity from git")
    (env.agent / "profile.yaml").write_bytes(b"profile from the working tree")
    _git(env.root, "add", "agents/alpha/self.md")             # profile.yaml is NOT staged
    # Both files sit AT their baseline while the store has moved on: the one case in
    # which only the git rule stands between the store copy and the working tree (a
    # differing file with no baseline is left alone whether or not git carries it).
    _mod._save_manifest({
        "agents/alpha/self.md": {"mtime": 0, "md5": _md5(b"identity from git")},
        "agents/alpha/profile.yaml": {"mtime": 0, "md5": _md5(b"profile from the working tree")}})
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"self.md": b"a NEWER copy in the store",
                   "profile.yaml": b"the store's profile",
                   "experience/e.md": b"exp"})
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (env.agent / "self.md").read_bytes() == b"identity from git"
    assert stats["skipped_git_carried"] == 1
    # control: the same shape (at its baseline, store moved), not carried by git, IS replaced
    assert (env.agent / "profile.yaml").read_bytes() == b"the store's profile"
    assert (env.agent / "experience" / "e.md").read_bytes() == b"exp"
    assert _mod._load_manifest()["agents/alpha/self.md"]["md5"] == _md5(b"identity from git"), \
        "a path git carries must keep its baseline untouched"


def test_git_carried_paths_are_relative_to_the_agent_dir(env):
    _git(env.root, "init", "-q")
    for rel in ("alpha/self.md", "alpha/deep/er/x.yaml", "bravo/self.md"):
        p = env.agents / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    _git(env.root, "add", "agents")
    assert _mod._git_carried_paths(env.agents, "alpha") == {"self.md", "deep/er/x.yaml"}
    assert _mod._git_carried_paths(env.agents, "nobody") == set()


def test_outside_any_work_tree_nothing_is_carried(env):
    assert _mod._git_carried_paths(env.agents, "alpha") == set()


def test_an_unreadable_git_index_fails_closed_and_pulls_nothing(env):
    _git(env.root, "init", "-q")
    (env.root / ".git" / "index").write_bytes(b"this is not an index")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_stores(be, "alpha")
    assert "git" in stats["error"] and stats["pulled"] == 0 and stats["listed"] == 0
    assert not env.agent.exists()
    assert _mod._load_manifest() == {}


@pytest.mark.parametrize("run,expected", [
    (lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("git")), None),
    (lambda *a, **k: types.SimpleNamespace(returncode=128, stdout=b"",
                                           stderr=b"fatal: index file smaller than expected"), None),
    (lambda *a, **k: types.SimpleNamespace(returncode=128, stdout=b"",
                                           stderr=b"fatal: not a git repository (or any parent)"), set()),
    (lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=b"alpha/a\0alpha/b/c\0alphabet/x\0",
                                           stderr=b""), {"a", "b/c"}),
])
def test_git_carried_paths_reads_every_outcome_of_the_git_call(env, monkeypatch, run, expected):
    monkeypatch.setattr(_mod.subprocess, "run", run)
    assert _mod._git_carried_paths(env.agents, "alpha") == expected


def test_git_runs_without_the_repository_variables_a_hook_leaves_behind(env, monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen["env"] = kw["env"]
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setenv("GIT_DIR", "/elsewhere/.git")
    monkeypatch.setenv("GIT_INDEX_FILE", "/elsewhere/index")
    monkeypatch.setenv("GIT_WORK_TREE", "/elsewhere")
    monkeypatch.setattr(_mod.subprocess, "run", fake)
    _mod._git_carried_paths(env.agents, "alpha")
    assert not {"GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"} & set(seen["env"])
    assert seen["env"].get("RUNTIME_DIR"), "the rest of the environment must pass through"


# --- refusals ----------------------------------------------------------------

class _Trip(FakeBackend):
    def list_objects(self, path):
        raise AssertionError("a refused agent name must not reach the store")

    def list_objects_isolated(self, path, skip_dir=None):
        raise AssertionError("a refused agent name must not reach the store")


@pytest.mark.parametrize("name", [
    "", ".", "..", "../x", "a/b", "a\\b", " alpha", "alpha ", "al*", "a?", "a[b]", "a\x00b", None,
])
def test_an_agent_name_that_is_not_one_directory_is_refused_before_anything_is_read(env, name):
    stats = _mod.pull_agent_stores(_Trip([(env.agents, "agents")]), name)
    assert "single directory name" in stats["refused"] and stats["error"] == stats["refused"]
    assert stats["listed"] == 0 and stats["pulled"] == 0
    assert list(env.agents.iterdir()) == []


@pytest.mark.parametrize("name", ["alpha-2", "alpha.v2", "zeta_1"])
def test_ordinary_agent_names_are_accepted(env, name):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {"self.md": b"x"}, agent=name)
    stats = _mod.pull_agent_stores(be, name)
    assert "error" not in stats and stats["pulled"] == 1


def test_an_unreadable_manifest_fails_closed_and_is_left_for_repair(env):
    mp = _mod._manifest_path()
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text("{ this is not json", encoding="utf-8")
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    stats = _mod.pull_agent_stores(be, "alpha")
    assert "manifest" in stats["error"] and stats["pulled"] == 0
    assert stats["errors"] == 1 and not env.agent.exists()
    assert mp.read_text(encoding="utf-8") == "{ this is not json"


def test_a_backend_with_no_agents_root_is_an_error_not_a_crash(env):
    stats = _mod.pull_agent_stores(FakeBackend([]), "alpha")
    assert stats["error"] == "no agents root on backend"


# --- listing failures --------------------------------------------------------

class _FlatBoom(FakeBackend):
    def list_objects(self, path):
        raise TimeoutError("page never answered")


def test_a_failed_listing_is_counted_and_surfaced_never_raised(env):
    stats = _mod.pull_agent_stores(_FlatBoom([(env.agents, "agents")]), "alpha")
    assert stats["errors"] == 1 and "list failed" in stats["error"]
    assert stats["error_paths"][0]["phase"] == "agent-stores-list"
    assert stats["pulled"] == 0


def test_one_failing_child_costs_only_that_child(env, capsys):
    be = _IsolatedFakeBackend([(env.agents, "agents")], failing=("experience",))
    _put(be, env, {"experience/e.md": b"behind the slow page", "journal/j.jsonl": b"j\n", "self.md": b"s"})
    stats = _mod.pull_agent_stores(be, "alpha")
    assert (env.agent / "journal" / "j.jsonl").read_bytes() == b"j\n"
    assert not (env.agent / "experience").exists()
    assert stats["errors"] == 1 and "error" not in stats
    assert stats["error_paths"][0]["path"] == str(env.agent / "experience")
    assert "experience" in capsys.readouterr().err


# --- the stats contract ------------------------------------------------------

def test_name_lists_are_capped_and_every_counter_stays_exact(env, monkeypatch):
    monkeypatch.setattr(_mod, "_AGENT_STORE_FILE_LIST_CAP", 3)
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, {f"journal/{i}.jsonl": b"x%d" % i for i in range(5)})
    stats = _mod.pull_agent_stores(be, "alpha")
    assert stats["pulled"] == 5 and len(stats["pulled_files"]) == 3
    assert stats["pulled_files_truncated"] == 2
    shutil.rmtree(env.agent)
    dry = _mod.pull_agent_stores(be, "alpha", dry_run=True)
    assert dry["would_pull"] == 5 and len(dry["would_pull_files"]) == 3
    assert dry["would_pull_files_truncated"] == 2


def test_a_dry_run_writes_nothing_and_names_files_relative_to_the_agent_dir(env):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    env.agent.mkdir(parents=True)
    (env.agent / "health").mkdir()
    (env.agent / "health" / "h.json").write_bytes(b"{}")      # in sync: no baseline written either
    stats = _mod.pull_agent_stores(be, "alpha", dry_run=True)
    assert (stats["would_pull"], stats["pulled"], stats["in_sync"]) == (3, 0, 1)
    assert sorted(stats["would_pull_files"]) == [
        "aspirations.jsonl", "experience/exp-a.md", "journal/2026-12.jsonl"]
    assert sorted(p.name for p in env.agent.rglob("*") if p.is_file()) == ["h.json"]
    assert _mod._load_manifest() == {} and be.puts == []


# --- the wrapper: the SHIPPED printer ---------------------------------------

def _printer() -> str:
    src = PULL_SCRIPT.read_text(encoding="utf-8")
    blocks = re.findall(r"<<'PYEOF'\n(.*?)\nPYEOF", src, re.S)
    assert len(blocks) == 2, f"expected exactly 2 PYEOF heredocs, found {len(blocks)}"
    return blocks[1]


def _render(response: dict, *, stores_req: str = ""):
    """Run the shipped single-agent printer the way bash runs it (stdin, env)."""
    return subprocess.run(
        [sys.executable, "-"], input=_printer(), capture_output=True, text=True,
        env={"RESPONSE": json.dumps(response), "ADOPT_REQ": "", "STORES_REQ": stores_req,
             "PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"})


def _resp(stores=None, **over):
    r = {"backend": "own-cloud", "ok": True, "agent": "alpha", "scanned": 17, "pulled": 0,
         "in_sync": 17, "would_pull": 0, "s3_absent": 0, "local_ahead_skipped": 0,
         "multipart_deferred": 0, "errors": 0, "pulled_files": []}
    if stores is not None:
        r["stores"] = stores
    r.update(over)
    return r


def _real_stores(env, **kw):
    be = _IsolatedFakeBackend([(env.agents, "agents")])
    _put(be, env, FOUR)
    return _mod.pull_agent_stores(be, "alpha", **kw)


def test_the_printer_reports_what_the_stores_pull_did(env):
    r = _render(_resp(_real_stores(env)), stores_req="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "stores: listed=4 scanned=4 pulled=4 would_pull=0 in_sync=0" in r.stdout
    assert "errors=0" in r.stdout and "stores pulled:" in r.stdout
    assert "aspirations.jsonl" in r.stdout
    assert "unbaselined=0" in r.stdout


def test_the_printer_names_the_files_left_alone_for_want_of_a_baseline(env):
    st = _real_stores(env)
    st["local_unbaselined_skipped"] = 3
    r = _render(_resp(st), stores_req="1")
    assert r.returncode == 0 and "unbaselined=3" in r.stdout


def test_the_printer_names_a_dry_run_as_would_pull(env):
    r = _render(_resp(_real_stores(env, dry_run=True)), stores_req="1")
    assert r.returncode == 0
    assert "pulled=0 would_pull=4" in r.stdout and "stores would pull:" in r.stdout


def test_a_daemon_that_dropped_the_stores_param_is_not_reported_as_success():
    """guard-2374 + guard-2018: an older daemon accepts the query param, ignores it and
    answers an ordinary continuity pull. No 'stores' key, rc 0, nothing materialised."""
    r = _render(_resp(), stores_req="1")
    assert r.returncode == 7, r.stdout
    assert "no 'stores' field" in r.stdout and "NOTHING was materialised" in r.stdout


def test_without_a_stores_request_the_output_is_what_it_always_was():
    r = _render(_resp(), stores_req="")
    assert r.returncode == 0 and "stores" not in r.stdout


def test_stores_errors_are_a_non_zero_exit(env):
    st = _real_stores(env)
    st["errors"] = 2
    assert _render(_resp(st), stores_req="1").returncode == 2


def test_a_fail_closed_stores_pull_is_a_failure_and_never_a_no_op():
    """ok=False with the reason UNDER stores and no top-level error used to print
    'no-op (...)' and exit 0."""
    st = {"agent": "alpha", "errors": 0, "error": "git's index could not be read"}
    r = _render({"backend": "own-cloud", "ok": False, "agent": "alpha", "stores": st}, stores_req="1")
    assert r.returncode == 2 and "stores FAILED" in r.stdout and "no-op" not in r.stdout
    # control: the old shape still reads as a no-op
    r = _render({"backend": "local", "ok": False, "reason": "local files are the store"})
    assert r.returncode == 0 and "no-op" in r.stdout


def test_an_empty_store_says_so_beside_the_zero(env):
    st = _mod.pull_agent_stores(_IsolatedFakeBackend([(env.agents, "agents")]), "alpha")
    r = _render(_resp(st), stores_req="1")
    assert r.returncode == 0 and "lists NO object" in r.stdout
    assert "listed=0" in r.stdout


def test_a_long_name_list_is_cut_and_the_rest_counted(env):
    names = [f"journal/{i}.jsonl" for i in range(25)]
    st = {"listed": 25, "scanned": 25, "pulled": 25, "errors": 0, "pulled_files": names}
    r = _render(_resp(st), stores_req="1")
    assert "(+15 more)" in r.stdout and "journal/9.jsonl" in r.stdout
    assert "journal/10.jsonl" not in r.stdout


# --- the wrapper: the SHIPPED argument and auto-enable blocks ---------------

def _head() -> str:
    src = PULL_SCRIPT.read_text(encoding="utf-8")
    return src[:src.index("# --- Local-backend continuity pull (g-115-3871)")]


def _parse(*args):
    """Run the shipped argument parser and its refusals, and nothing after them."""
    script = _head() + '\necho "PARSED stores=$WITH_STORES dry=$STORES_DRY_RUN all=$ALL_AGENTS only=$ONLY"\n'
    return subprocess.run([BASH, "-c", script, str(PULL_SCRIPT), *args],
                          capture_output=True, text=True, timeout=60)


def test_the_flags_parse():
    r = _parse("--agent", "alpha", "--with-stores")
    assert r.returncode == 0 and "stores=1 dry= all= only=" in r.stdout, r.stderr
    r = _parse("--agent", "alpha", "--stores-dry-run")
    assert r.returncode == 0 and "stores= dry=1" in r.stdout, r.stderr


@pytest.mark.parametrize("args,why", [
    (("--all-agents", "--with-stores"), "per-agent only"),
    (("--all-agents", "--stores-dry-run"), "per-agent only"),
    (("--agent", "alpha", "--only", "handoff.yaml", "--with-stores"), "cannot be combined"),
    (("--agent", "alpha", "--only", "handoff.yaml", "--stores-dry-run"), "cannot be combined"),
])
def test_the_flags_are_refused_where_they_cannot_be_safe(args, why):
    r = _parse(*args)
    assert r.returncode == 2 and why in r.stderr and "PARSED" not in r.stdout


def _auto_block() -> str:
    src = PULL_SCRIPT.read_text(encoding="utf-8")
    a = src.index("# --- agent stores (g-115-16885, step 2a): auto-enable")
    b = src.index('# rt_python_launcher is the SSOT launcher')
    return src[a:b]


def _auto(tmp_path, *, has_file, timeout_env=None, **v):
    """Run the shipped auto-enable block against a stub agent_dir. Returns the
    variables it leaves behind, plus stderr."""
    adir = tmp_path / "agents" / "alpha"
    adir.mkdir(parents=True, exist_ok=True)
    if has_file:
        (adir / "aspirations.jsonl").write_text("{}\n")
    sets = {"ALL_AGENTS": "", "ONLY": "", "WITH_STORES": "", "STORES_DRY_RUN": "", "AGENT": "alpha"}
    sets.update(v)
    pre = "".join(f'{k}="{val}"\n' for k, val in sets.items())
    script = ("set -euo pipefail\n" + pre + "RT_CURL_TIMEOUT=90\n"
              + f'agent_dir() {{ echo "{tmp_path}/agents/$1"; }}\n'
              + _auto_block()
              + '\necho "OUT stores=$WITH_STORES dry=$STORES_DRY_RUN req=$STORES_REQ timeout=$RT_CURL_TIMEOUT"\n')
    env = {k: val for k, val in os.environ.items() if k != "OWNCLOUD_PULL_STORES_TIMEOUT"}
    if timeout_env is not None:
        env["OWNCLOUD_PULL_STORES_TIMEOUT"] = timeout_env
    r = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr
    line = re.search(r"OUT (.*)", r.stdout).group(1)
    return dict(tok.split("=", 1) for tok in line.split(" ")), r.stderr


def test_a_fresh_agent_dir_switches_the_stores_pull_on_and_lengthens_the_timeout(tmp_path):
    o, err = _auto(tmp_path, has_file=False)
    assert o == {"stores": "1", "dry": "", "req": "1", "timeout": "1800"}
    assert "no aspirations.jsonl here" in err


def test_an_agent_dir_that_has_its_stores_is_left_alone(tmp_path):
    o, err = _auto(tmp_path, has_file=True)
    assert o == {"stores": "", "dry": "", "req": "", "timeout": "90"}
    assert err == ""


@pytest.mark.parametrize("over", [{"ONLY": "handoff.yaml"}, {"ALL_AGENTS": "1"}])
def test_the_auto_switch_never_fires_for_only_or_fleet_mode(tmp_path, over):
    o, _ = _auto(tmp_path, has_file=False, **over)
    assert o == {"stores": "", "dry": "", "req": "", "timeout": "90"}


def test_an_explicit_dry_run_lengthens_the_timeout_without_the_auto_switch(tmp_path):
    o, err = _auto(tmp_path, has_file=False, STORES_DRY_RUN="1")
    assert o == {"stores": "", "dry": "1", "req": "1", "timeout": "1800"}
    assert err == "", "an explicit request needs no auto-switch notice"


def test_the_timeout_can_be_overridden(tmp_path):
    o, _ = _auto(tmp_path, has_file=False, timeout_env="7")
    assert o["timeout"] == "7"


def test_the_request_carries_the_flags():
    src = PULL_SCRIPT.read_text(encoding="utf-8")
    a = src.index("_do_call() {")
    fn = src[a:src.index("\n}\n", a) + 3]
    script = ('rt_url_encode() { printf %s "$1"; }\n'
              'rt_call() { echo "CALL $*"; }\n'
              + fn + 'ONLY=""; WITH_TEMP=""; ADOPT_STORE=""\n'
              'WITH_STORES=""; STORES_DRY_RUN=""\n_do_call alpha\n'
              'WITH_STORES=1; _do_call alpha\n'
              'WITH_STORES=""; STORES_DRY_RUN=1; _do_call alpha\n')
    r = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60)
    lines = [l for l in r.stdout.splitlines() if l.startswith("CALL")]
    assert lines == ["CALL POST /v1/admin/owncloud-pull --query agent=alpha",
                     "CALL POST /v1/admin/owncloud-pull --query agent=alpha&with_stores=1",
                     "CALL POST /v1/admin/owncloud-pull --query agent=alpha&stores_dry_run=1"], r.stdout + r.stderr
