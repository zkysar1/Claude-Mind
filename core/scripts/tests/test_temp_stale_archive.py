#!/usr/bin/env python3
"""test_temp_stale_archive.py - temp-stale-archive.py (), housekeeping lane R's worker.

Pins what the owner approved on 2026-12-13 and nothing more: on a machine that does not run an
agent's main session, temp items that no review has decided and nobody has touched for a week are
moved, never deleted, into a box-local archive with a receipt, a manifest and a decision-log row.

  - it acts only on a successful claim read that puts the agent's main session on ANOTHER machine;
    a failed read (which looks exactly like "runs nothing here") moves nothing
  - every keep reason holds: young, cited, held by a process, git work, a link, a long path, an
    unknown cited set or process scan, an unreadable tracked set, a decision in force
  - a move is verified file by file, and a mismatch or a refused rename leaves the item in temp/
  - the decision log records the move, so the item's history stays readable and a same-named
    newcomer starts undecided

cited_index and tracked_names are monkeypatched, and the claim view, the cited set and the process
scan are injected: the real ones read live stores and this machine's processes.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import temp_decisions as TD  # noqa: E402


def _load():
    spec = importlib.util.spec_from_file_location("temp_stale_archive", SCRIPT_DIR / "temp-stale-archive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TSA = _load()
HAS_GIT = shutil.which("git") is not None
GITC = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
# Items are written now and their mtimes set one day back (past the review's in-flight window,
# which reads the real clock). The script reads the clock it is given: 40 days on, every item is
# past the 7-day mark; 3 days on, none is (its ctime, which a test cannot set, is the write time).
REAL = time.time()
NOW = REAL + 40 * 86400
YOUNG_NOW = REAL + 3 * 86400
VIEW = {"provenance": "live-claims", "mine": {"agent-b"}, "elsewhere": {"agent-a"}, "error": None}
NO_CITES: dict = {}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A project with three agents: agent-a's main session runs on another machine, agent-b's on
    this one, agent-c's nowhere. Nothing is cited and nothing is tracked."""
    proj = tmp_path / "proj"
    agents = proj / "agents"
    for a in ("agent-a", "agent-b", "agent-c"):
        (agents / a / "temp").mkdir(parents=True)
    monkeypatch.setattr(TD, "cited_index", lambda: {})
    monkeypatch.setattr(TD, "tracked_names", lambda temp_dir: set())
    return SimpleNamespace(proj=proj, agents=agents, archive=proj / "core" / "logs" / "temp-archive",
                           temp=lambda a="agent-a": agents / a / "temp")


def _age(p, secs=86400):
    t = time.time() - secs
    p = Path(p)
    if p.is_dir():
        for root, dirs, files in os.walk(p, topdown=False):
            for n in files + dirs:
                os.utime(os.path.join(root, n), (t, t))
    os.utime(p, (t, t))


def _item(temp, name, text="x\n", files=None):
    p = temp / name
    if files is None:
        p.write_text(text, encoding="utf-8")
    else:
        for rel, body in files.items():
            f = p / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body, encoding="utf-8")
    _age(p)
    return p


def _decide(temp, name, decision, *, ts=None, fp=None, where=None):
    p = temp / name
    kind = "dir" if p.is_dir() else "file"
    real_fp, size, _files = TD.stats(p, kind)
    row = {"ts": ts or TD._now_ts(), "item": name, "kind": kind, "bytes": size, "fp": fp or real_fp,
           "decision": decision, "why": "test", "by": "test", "host": "test"}
    if where:
        row["where"] = where
    TD.append_rows(temp, [row])


def _days_ago(days):
    return datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).strftime(TD._TS_FMT)


def _run(box, capsys, *argv, now=NOW, view=VIEW, cited=NO_CITES, holders=None, live=True, clock=None,
         archive=None):
    kw = dict(now=now, agents_dir=box.agents, archive_root=archive or box.archive, project_root=box.proj,
              view_fn=lambda: view, cited_fn=lambda: cited,
              holders_fn=lambda roots: (holders or {}, {"available": live, "scanned": 1 if live else 0}))
    if clock is not None:
        kw["clock"] = clock
    rc = TSA.main(["--format", "json"] + list(argv), **kw)
    return rc, json.loads(capsys.readouterr().out)


def _verdicts(doc, agent="agent-a"):
    return {it["name"]: it["verdict"] for it in doc["items"] if it["agent"] == agent}


def _run_dir(box, agent="agent-a"):
    dirs = sorted((box.archive / agent).iterdir())
    assert len(dirs) == 1, dirs
    return dirs[0]


def _moved_rows(temp):
    return [r for r in TD.read_ledger(temp)[0] if r.get("event") == "moved"]


def _git(cwd, *args):
    subprocess.run(["git", *GITC, *args], cwd=str(cwd), check=True, capture_output=True, text=True)


# -- whose temp/ it may act on -------------------------------------------------------------------

def test_local_backend_is_not_applicable(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, "--apply",
                   view={"provenance": "local-backend", "mine": set(), "elsewhere": set(), "error": None})
    assert rc == 0 and doc["not_applicable"]
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()


@pytest.mark.parametrize("provenance", ["transient-error", "unknown-machine", "error"])
def test_a_failed_claim_read_moves_nothing(box, capsys, provenance):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, "--apply",
                   view={"provenance": provenance, "mine": set(), "elsewhere": set(), "error": "boom"})
    assert rc == 3 and "could not be read" in doc["refused"]
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()


def test_only_an_agent_whose_main_session_runs_elsewhere_is_touched(box, capsys):
    for a in ("agent-a", "agent-b", "agent-c"):
        _item(box.temp(a), "notes.md")
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0
    assert {a: d["status"] for a, d in doc["agents"].items()} == {
        "agent-a": "candidate", "agent-b": "runs-here", "agent-c": "runs-nowhere"}
    assert not (box.temp("agent-a") / "notes.md").exists()
    assert (box.temp("agent-b") / "notes.md").exists() and (box.temp("agent-c") / "notes.md").exists()
    assert sorted(p.name for p in box.archive.iterdir()) == ["agent-a"]


def test_claim_view_agrees_with_owned_claims(monkeypatch):
    pytest.importorskip("owncloud_backend")
    import owncloud_sync
    import storage_backend
    from owncloud_backend import RunnerClaim
    now = int(time.time())
    claims = [
        RunnerClaim("agent-a", "box-1", "RUNNING", now - 10),        # runs elsewhere
        RunnerClaim("agent-b", "box-me", "RUNNING", now - 10),       # runs here
        RunnerClaim("agent-c", "box-1", "RUNNING", now - 99999),     # stale: runs nowhere
        RunnerClaim("agent-d", "box-1", "IDLE", now - 10),           # stopped
        RunnerClaim("agent-e", None, "RUNNING", now - 10),           # no machine on the claim
        RunnerClaim("agent-f", "box-me", "RUNNING", now - 10),       # held here and elsewhere:
        RunnerClaim("agent-f", "box-1", "RUNNING", now - 10),        # here wins
    ]

    class Backend:
        machine_id = "box-me"
        runner_stale_seconds = 3900

        def list_runner_claims(self):
            return list(claims)

    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("OWNERSHIP_STALE_SECONDS", "600")
    monkeypatch.setattr(storage_backend, "get_backend", lambda: Backend())
    owned, provenance, _since = owncloud_sync._owned_claims()
    view = TSA.claim_view()
    assert provenance == view["provenance"] == "live-claims"
    assert view["mine"] == owned == {"agent-b", "agent-f"}
    assert view["elsewhere"] == {"agent-a"}


def test_claim_view_never_reads_a_failed_read_as_owning_nothing(monkeypatch):
    pytest.importorskip("owncloud_backend")
    import storage_backend
    from owncloud_backend import OwnCloudPermissionError
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")

    def unreachable():
        raise RuntimeError("claim table unreachable")

    monkeypatch.setattr(storage_backend, "get_backend", unreachable)
    view = TSA.claim_view()
    assert view["provenance"] == "transient-error" and not view["elsewhere"]

    class Denied:
        machine_id = "box-me"

        def list_runner_claims(self):
            raise OwnCloudPermissionError("denied")

    monkeypatch.setattr(storage_backend, "get_backend", lambda: Denied())
    view = TSA.claim_view()
    assert view["provenance"] == "error" and not view["elsewhere"]


# -- what keeps an item in temp/ -----------------------------------------------------------------

def test_dry_run_lists_and_changes_nothing(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys)
    assert rc == 0 and doc["meta"]["mode"].startswith("DRY RUN")
    assert _verdicts(doc) == {"notes.md": "move"}
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()
    assert not TD.ledger_path(box.temp()).exists()
    rc = TSA.main([], now=NOW, agents_dir=box.agents, archive_root=box.archive, project_root=box.proj,
                  view_fn=lambda: VIEW, cited_fn=lambda: {}, holders_fn=lambda r: ({}, {"available": True}))
    out = capsys.readouterr().out
    assert rc == 0 and "DRY RUN" in out and "agent-a/notes.md" in out


def test_a_file_the_lane_cannot_open_keeps_its_item(box, capsys, monkeypatch):
    """The final check inventories without hashing, so a file with mode 000 read as readable and
    its item got "move"; --apply then failed at the pre-move hash (exit 4, nothing moved), the
    tick read that as no progress and did not stamp, and the whole census reran on every tick.
    Opening each file is the check: the item is kept as unreadable, in the dry run and on apply.
    (The test runs as any user, so the refusal is simulated for the one file.)"""
    import builtins
    _item(box.temp(), "proj", files={"a.txt": "a\n", "locked.bin": "secret\n"})
    _item(box.temp(), "loose.md")
    real_open = builtins.open

    def guarded_open(path, mode="r", *a, **k):
        if str(path).endswith("locked.bin") and "r" in mode:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    rc, doc = _run(box, capsys)
    assert rc == 0 and _verdicts(doc) == {"proj": "keep-unreadable", "loose.md": "move"}
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0, doc
    assert (box.temp() / "proj" / "locked.bin").exists() and not (box.temp() / "loose.md").exists()


def test_a_young_item_stays(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, "--apply", now=YOUNG_NOW)
    assert rc == 0 and _verdicts(doc) == {"notes.md": "keep-young"}
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()


def test_a_cited_item_stays(box, capsys):
    _item(box.temp(), "cited.md")
    _item(box.temp(), "loose.md")
    rc, doc = _run(box, capsys, "--apply", cited={"cited.md": ["world/notes/cites-it.md"]})
    assert rc == 0 and _verdicts(doc) == {"cited.md": "keep-cited", "loose.md": "move"}
    assert (box.temp() / "cited.md").exists() and not (box.temp() / "loose.md").exists()


def test_an_unknown_cited_set_moves_nothing(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, cited=None)
    assert rc == 0 and _verdicts(doc) == {"notes.md": "keep-cited-unknown"}
    rc, doc = _run(box, capsys, "--apply", cited=None)
    assert rc == 3 and "cited set" in doc["refused"]
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()


def test_an_item_a_process_holds_stays(box, capsys):
    _item(box.temp(), "held.md")
    _item(box.temp(), "loose.md")
    holders = {(("agent-a", "temp"), TSA.SW._norm("held.md")): [4242]}
    rc, doc = _run(box, capsys, "--apply", holders=holders)
    assert rc == 0 and _verdicts(doc) == {"held.md": "keep-live", "loose.md": "move"}
    assert (box.temp() / "held.md").exists()


def test_an_unavailable_process_scan_moves_nothing(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, "--apply", live=False)
    assert rc == 3 and "live-process scan" in doc["refused"]
    assert _verdicts(doc) == {"notes.md": "keep-live-unknown"}
    assert (box.temp() / "notes.md").exists() and not box.archive.exists()


def test_an_unreadable_tracked_set_moves_nothing(box, capsys, monkeypatch):
    _item(box.temp(), "notes.md")
    monkeypatch.setattr(TD, "tracked_names", lambda temp_dir: None)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4 and doc["agents"]["agent-a"]["status"] == "tracked-lookup-failed"
    assert doc["unmeasured"] == ["agent-a"]      # an unjudged agent makes the run partial, never clean
    assert (box.temp() / "notes.md").exists()


def test_a_census_that_fails_is_reported_unmeasured(box, capsys, monkeypatch):
    _item(box.temp(), "notes.md")

    def broken(temp, detail=False):
        raise ValueError("an unreadable ledger")

    monkeypatch.setattr(TD, "build_pending", broken)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4 and doc["unmeasured"] == ["agent-a"]
    assert doc["agents"]["agent-a"] == {"status": "census-error", "error": "an unreadable ledger"}
    assert (box.temp() / "notes.md").exists()


def test_a_decision_in_force_is_left_to_the_review(box, capsys):
    t = box.temp()
    for n in ("kept.md", "junk.md", "encoded.md", "old-keep.md", "edited.md", "new.md"):
        _item(t, n, text=n)
    _decide(t, "kept.md", "keep")
    _decide(t, "junk.md", "discard")
    _decide(t, "encoded.md", "encode", where="some-node")
    _decide(t, "old-keep.md", "keep", ts=_days_ago(31))
    _decide(t, "edited.md", "discard", fp="sha256:" + "0" * 64)
    rc, doc = _run(box, capsys)
    assert rc == 0
    assert _verdicts(doc) == {"old-keep.md": "move", "edited.md": "move", "new.md": "move"}
    assert {it["name"]: it["why_pending"] for it in doc["items"]} == {
        "old-keep.md": "keep-expired", "edited.md": "changed-since-decision", "new.md": "undecided"}
    assert doc["agents"]["agent-a"]["decided"] == 1        # encoded.md: the review that decided it finishes it


@pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
def test_git_work_stays_and_a_clean_pushed_clone_moves(box, capsys, tmp_path):
    t = box.temp()
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    for name, dirty in (("pushed", False), ("dirty", True)):
        (t / name).mkdir()
        _git(t / name, "clone", str(origin), "repo")
        repo = t / name / "repo"
        (repo / "f.txt").write_text(name, encoding="utf-8")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-m", name)
        _git(repo, "push", "origin", "HEAD")
        if dirty:
            (repo / "f.txt").write_text("changed", encoding="utf-8")
    lone = t / "unpushed"
    lone.mkdir()
    _git(lone, "init")
    (lone / "f.txt").write_text("x", encoding="utf-8")
    _git(lone, "add", "f.txt")
    _git(lone, "commit", "-m", "local only")
    worktree = t / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n", encoding="utf-8")
    for n in ("pushed", "dirty", "unpushed", "worktree"):
        _age(t / n)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0
    assert _verdicts(doc) == {"pushed": "move", "dirty": "keep-git", "unpushed": "keep-git",
                              "worktree": "keep-git"}
    assert (_run_dir(box) / "items" / "pushed" / "repo" / ".git").is_dir()
    assert all((t / n).is_dir() for n in ("dirty", "unpushed", "worktree"))


@pytest.mark.skipif(os.name != "nt", reason="the 259-character limit is a Windows one")
def test_a_path_too_long_for_windows_tools_stays(box, capsys):
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, archive=box.proj / ("d" * 120) / ("e" * 120))
    assert rc == 0 and _verdicts(doc) == {"notes.md": "keep-long-path"}


def _link(target, link):
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return
        except OSError:
            pass
    pytest.skip("this machine can make neither a symlink nor a junction")


def test_a_link_is_never_followed(box, monkeypatch):
    target = box.proj / "elsewhere"
    target.mkdir()
    (target / "f.txt").write_text("x", encoding="utf-8")
    _link(target, box.temp() / "linked")
    monkeypatch.setattr(TD, "build_pending", lambda temp, detail=False: (
        [{"name": "linked", "kind": "dir", "why_pending": "undecided"}], {"tracked_lookup": "ok", "pending": 1}))
    c = TSA.census("agent-a", box.temp(), VIEW, NOW, NOW - 7 * 86400)
    assert [(e["name"], e["verdict"]) for e in c["items"]] == [("linked", "keep-link")]


# -- the move ------------------------------------------------------------------------------------

def test_apply_moves_verifies_and_records_each_item(box, capsys):
    t = box.temp()
    _item(t, "notes.md", text="some notes\n")
    _item(t, "bundle", files={"a.txt": "a", "sub/b.txt": "bb", "sub/deeper/c.txt": "ccc"})
    _item(t, "old-keep.md", text="kept once\n")
    _decide(t, "old-keep.md", "keep", ts=_days_ago(31))
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0 and doc["apply"]["moved"] == doc["apply"]["planned"] == 3
    assert not any((t / n).exists() for n in ("notes.md", "bundle", "old-keep.md"))
    run_dir = _run_dir(box)
    assert run_dir.name == time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(NOW))
    assert "Status: COMPLETE" in (run_dir / "RECEIPT.md").read_text(encoding="utf-8")
    manifest = json.loads((run_dir / "MANIFEST.json").read_text(encoding="utf-8"))
    assert sorted(i["name"] for i in manifest["items"]) == ["bundle", "notes.md", "old-keep.md"]
    bundle = next(i for i in manifest["items"] if i["name"] == "bundle")
    assert sorted(bundle["sha256"]) == ["a.txt", "sub/b.txt", "sub/deeper/c.txt"]
    sums = (run_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    assert len(sums) == 5
    for line in sums:
        sha, rel = line.split("  ", 1)
        assert hashlib.sha256((run_dir / rel).read_bytes()).hexdigest() == sha
    rows = {r["item"]: r for r in _moved_rows(t)}
    assert sorted(rows) == ["bundle", "notes.md", "old-keep.md"]
    assert rows["bundle"]["files"] == 3 and rows["bundle"]["lane"] == "temp-archive"
    assert rows["notes.md"]["where"] == "core/logs/temp-archive/agent-a/%s/items/notes.md" % run_dir.name
    archived = (run_dir / "items" / "notes.md").read_bytes()
    assert rows["notes.md"]["fp"] == "sha256:" + hashlib.sha256(archived).hexdigest()
    items, _summary = TD.build_pending(t, detail=False)
    assert items == []
    TD.cmd_show(t, argparse.Namespace(item=None, deleted=False, since=None, limit=0, json=False))
    assert capsys.readouterr().out.count("MOVED") == 3
    _item(t, "old-keep.md", text="a newcomer with the same name\n")    # the move ended the old keep
    items, _summary = TD.build_pending(t, detail=False)
    assert [(i["name"], i["why_pending"]) for i in items] == [("old-keep.md", "undecided")]


def test_a_refused_move_leaves_the_item_and_reports_partial(box, capsys, monkeypatch):
    t = box.temp()
    _item(t, "locked.md")
    _item(t, "free.md")
    real_rename = os.rename

    def rename(src, dst, *a, **k):
        if os.fspath(src).endswith("locked.md"):
            raise PermissionError(13, "in use by another process")
        return real_rename(src, dst, *a, **k)

    monkeypatch.setattr(os, "rename", rename)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4
    assert (t / "locked.md").exists() and not (t / "free.md").exists()
    assert [n["item"] for n in doc["apply"]["not_moved"]] == ["agent-a/locked.md"]
    assert "move refused" in doc["apply"]["not_moved"][0]["outcome"]
    receipt = (_run_dir(box) / "RECEIPT.md").read_text(encoding="utf-8")
    assert "Status: PARTIAL" in receipt and "locked.md: kept: move refused" in receipt
    assert [r["item"] for r in _moved_rows(t)] == ["free.md"]


def test_a_run_where_nothing_lands_leaves_no_folder(box, capsys, monkeypatch):
    # A file a program keeps open is refused on every retry: no empty run folder may pile up.
    t = box.temp()
    _item(t, "locked.md")
    real_rename = os.rename

    def rename(src, dst, *a, **k):
        if os.fspath(src).endswith("locked.md"):
            raise PermissionError(13, "in use by another process")
        return real_rename(src, dst, *a, **k)

    monkeypatch.setattr(os, "rename", rename)
    for _ in range(2):
        rc, doc = _run(box, capsys, "--apply")
        assert rc == 4 and "move refused" in doc["apply"]["not_moved"][0]["outcome"]
        assert doc["apply"]["run_dirs"] == [] and doc["agents"]["agent-a"]["apply"]["run_dir"] is None
    assert (t / "locked.md").exists() and not _moved_rows(t)
    assert not any((box.archive / "agent-a").iterdir())


def test_a_move_that_does_not_verify_is_moved_back(box, capsys, monkeypatch):
    t = box.temp()
    _item(t, "bundle", files={"a.txt": "a"})
    real_inventory = TSA.inventory

    def inventory(path, hashes=True):
        inv = real_inventory(path, hashes)
        if "temp-archive" in os.fspath(path):
            inv["files"]["planted.txt"] = [1, "0" * 64]
        return inv

    monkeypatch.setattr(TSA, "inventory", inventory)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4
    assert (t / "bundle" / "a.txt").exists()
    assert doc["apply"]["not_moved"][0]["outcome"].startswith("moved back")
    assert not _moved_rows(t)
    assert doc["agents"]["agent-a"]["apply"]["run_dir"] is None     # nothing landed: no folder is left
    assert not any((box.archive / "agent-a").iterdir())


def test_a_changed_file_in_the_archive_copy_is_moved_back(box, capsys, monkeypatch):
    """The same paths and sizes with one different sha256 still fails the check: the content is
    compared, not only the list of files."""
    t = box.temp()
    _item(t, "bundle", files={"a.txt": "a"})
    real_inventory = TSA.inventory

    def inventory(path, hashes=True):
        inv = real_inventory(path, hashes)
        if "temp-archive" in os.fspath(path):
            inv["files"]["a.txt"] = [inv["files"]["a.txt"][0], "f" * 64]
        return inv

    monkeypatch.setattr(TSA, "inventory", inventory)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4 and doc["apply"]["not_moved"][0]["outcome"].startswith("moved back")
    assert (t / "bundle" / "a.txt").exists() and not _moved_rows(t)


def test_a_run_stopped_after_a_rename_leaves_the_item_named(box, capsys, monkeypatch):
    """The tick's timeout stops the script with no handler running: the receipt names each item
    before its rename, so what such a run left in items/ can still be found."""
    t = box.temp()
    _item(t, "notes.md")
    real_inventory = TSA.inventory

    def stop_after_rename(path, hashes=True):
        if "temp-archive" in os.fspath(path):
            raise SystemExit("stopped")          # not an Exception: no handler in the script sees it
        return real_inventory(path, hashes)

    monkeypatch.setattr(TSA, "inventory", stop_after_rename)
    with pytest.raises(SystemExit):
        _run(box, capsys, "--apply")
    run = _run_dir(box)
    receipt = (run / "RECEIPT.md").read_text(encoding="utf-8")
    assert "Status: IN-PROGRESS" in receipt and "\n- notes.md\n" in receipt
    assert (run / "items" / "notes.md").exists() and not _moved_rows(t)


def test_an_item_the_receipt_cannot_name_first_stays(box, capsys, monkeypatch):
    _item(box.temp(), "notes.md")
    real_open = open

    def guarded_open(path, mode="r", *a, **k):
        if mode == "a" and os.fspath(path).endswith("RECEIPT.md"):
            raise PermissionError(13, "denied")
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr(TSA, "open", guarded_open, raising=False)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4 and "could not name it first" in doc["apply"]["not_moved"][0]["outcome"]
    assert (box.temp() / "notes.md").exists() and not _moved_rows(box.temp())


def test_a_file_name_the_receipt_cannot_encode_still_finishes_the_run(box, capsys):
    """A lone surrogate in a file name (a non-UTF-8 name on Linux, an odd NTFS name) is written to
    SHA256SUMS escaped instead of stopping the run after its moves."""
    t = box.temp()
    try:
        (t / "bundle").mkdir()
        (t / "bundle" / ("odd" + chr(0xDCFF) + ".txt")).write_text("x", encoding="utf-8")
    except (OSError, UnicodeError):
        pytest.skip("this filesystem refuses the name")
    _age(t / "bundle")
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0 and doc["apply"]["moved"] == 1
    run = _run_dir(box)
    assert "Status: COMPLETE" in (run / "RECEIPT.md").read_text(encoding="utf-8")
    assert "odd\\udcff.txt" in (run / "SHA256SUMS").read_text(encoding="utf-8")


def test_the_real_process_scan_keys_are_the_ones_judge_reads(box, capsys, monkeypatch):
    """live_holders runs for real over a stubbed process list: a process whose cwd is inside an item
    keeps it, so the scan's keys and judge()'s lookup cannot drift apart unseen."""
    t = box.temp()
    _item(t, "held", files={"a.txt": "a"})
    _item(t, "loose.md")

    def targets(stats):
        stats["scanned"] += 1
        yield 4242, [str(t / "held")]

    monkeypatch.setattr(TSA.SW, "_psutil_targets", targets)
    monkeypatch.setattr(TSA.SW, "_proc_targets", targets)
    rc = TSA.main(["--format", "json", "--apply"], now=NOW, agents_dir=box.agents, archive_root=box.archive,
                  project_root=box.proj, view_fn=lambda: VIEW, cited_fn=lambda: NO_CITES)
    doc = json.loads(capsys.readouterr().out)
    assert rc == 0 and _verdicts(doc) == {"held": "keep-live", "loose.md": "move"}
    assert (t / "held" / "a.txt").exists()


def test_the_time_budget_leaves_unstarted_items(box, capsys, monkeypatch):
    for n in ("a.md", "b.md", "c.md"):
        _item(box.temp(), n)
    clock = {"t": 0.0}
    real_move = TSA.move_item

    def slow_move(*a, **k):
        r = real_move(*a, **k)
        clock["t"] += 100
        return r

    monkeypatch.setattr(TSA, "move_item", slow_move)
    monkeypatch.setattr(TSA, "MIN_APPLY_S", 0.0)
    rc, doc = _run(box, capsys, "--apply", "--time-budget-s", "10", clock=lambda: clock["t"])
    assert rc == 4
    assert (doc["apply"]["moved"], doc["apply"]["deferred"], doc["apply"]["planned"]) == (1, 2, 3)
    receipt = (_run_dir(box) / "RECEIPT.md").read_text(encoding="utf-8")
    assert "Status: PARTIAL" in receipt and "Left for the next run: 2" in receipt


def test_no_item_starts_long_after_a_census_that_overran_the_budget(box, capsys, monkeypatch):
    """After a slow census the apply phase may run at most MIN_APPLY_S past the budget: a move that
    started later could be stopped halfway by the tick's timeout."""
    _item(box.temp(), "a.md")
    clock = {"t": 0.0}
    real_census = TSA.census

    def slow_census(*a, **k):
        clock["t"] += 1000
        return real_census(*a, **k)

    monkeypatch.setattr(TSA, "census", slow_census)
    rc, doc = _run(box, capsys, "--apply", "--time-budget-s", "10", clock=lambda: clock["t"])
    assert rc == 4 and (doc["apply"]["moved"], doc["apply"]["deferred"]) == (0, 1)
    assert (box.temp() / "a.md").exists()


def test_limit_items_moves_at_most_n(box, capsys):
    for n in ("a.md", "b.md"):
        _item(box.temp(), n)
    rc, doc = _run(box, capsys, "--apply", "--limit-items", "1")
    assert rc == 0 and doc["apply"]["moved"] == doc["apply"]["planned"] == 1
    assert len([n for n in ("a.md", "b.md") if (box.temp() / n).exists()]) == 1


def test_a_run_folder_is_never_reused(box, capsys):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(NOW))
    (box.archive / "agent-a" / stamp).mkdir(parents=True)
    _item(box.temp(), "notes.md")
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0
    assert doc["agents"]["agent-a"]["apply"]["run_dir"].endswith(stamp + "-2")
    assert not list((box.archive / "agent-a" / stamp).iterdir())


def test_a_move_the_log_could_not_record_is_partial(box, capsys, monkeypatch):
    _item(box.temp(), "notes.md")

    def locked(*a, **k):
        raise OSError("log locked")

    monkeypatch.setattr(TD, "append_rows", locked)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 4 and doc["apply"]["unlogged"] == 1
    run_dir = _run_dir(box)
    assert (run_dir / "items" / "notes.md").exists()
    assert "NOT recorded in the decision log" in (run_dir / "RECEIPT.md").read_text(encoding="utf-8")


def test_usage_refusals(box, capsys):
    kw = dict(now=NOW, agents_dir=box.agents, project_root=box.proj, view_fn=lambda: VIEW)
    assert TSA.main(["--min-age-days", "0.5"], archive_root=box.archive, **kw) == 2
    assert TSA.main([], archive_root=box.agents / "agent-a" / "archive", **kw) == 2


def test_the_decision_log_treats_a_move_as_the_item_leaving():
    rows = [{"item": "x.md", "decision": "keep", "ts": "2026-01-01T00:00:00"},
            {"item": "x.md", "event": "moved", "lane": "temp-archive"}]
    assert TD.current_decisions(rows) == {}
    rows.append({"item": "x.md", "decision": "discard"})
    assert TD.current_decisions(rows)["x.md"]["decision"] == "discard"


@pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
def test_untracked_stashed_and_detached_git_work_stays(box, capsys, tmp_path):
    # A rename loses no git data, but the review's rule is that git work stays where its owner left
    # it. Work that is not a changed tracked file or a branch commit counts too: a new file never
    # added, a stash, and a commit on a detached HEAD.
    t = box.temp()
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    for name in ("pushed", "untracked", "stashed", "detached"):
        (t / name).mkdir()
        _git(t / name, "clone", str(origin), "repo")
        repo = t / name / "repo"
        (repo / "f.txt").write_text(name, encoding="utf-8")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-m", name)
        _git(repo, "push", "origin", "HEAD")
    (t / "untracked" / "repo" / "new-notes.md").write_text("never added", encoding="utf-8")
    (t / "stashed" / "repo" / "f.txt").write_text("work in progress", encoding="utf-8")
    _git(t / "stashed" / "repo", "stash")
    _git(t / "detached" / "repo", "checkout", "--detach")
    (t / "detached" / "repo" / "f.txt").write_text("on no branch", encoding="utf-8")
    _git(t / "detached" / "repo", "commit", "-am", "detached work")
    for n in ("pushed", "untracked", "stashed", "detached"):
        _age(t / n)
    rc, doc = _run(box, capsys, "--apply")
    assert rc == 0
    assert _verdicts(doc) == {"pushed": "move", "untracked": "keep-git", "stashed": "keep-git",
                              "detached": "keep-git"}
    assert all((t / n / "repo" / "f.txt").is_file() for n in ("untracked", "stashed", "detached"))


def test_git_hold_subtracts_commits_the_project_holds(tmp_path):
    # A commit on no remote-tracking branch is git work, unless the project itself holds it
    # (main() passes primary_refs() as `held`): then losing the clone loses nothing.
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    item = tmp_path / "item"
    item.mkdir()
    _git(item, "clone", str(origin), "repo")
    repo = item / "repo"
    (repo / "f.txt").write_text("x", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-m", "x")
    _git(repo, "push", "origin", "HEAD")
    _git(repo, "checkout", "--detach")
    (repo / "f.txt").write_text("on no branch", encoding="utf-8")
    _git(repo, "commit", "-am", "detached work")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), check=True,
                         capture_output=True, text=True).stdout.strip()
    assert TSA.git_hold(str(item), ["repo"]) is not None
    assert TSA.git_hold(str(item), ["repo"], held=[sha]) is None
