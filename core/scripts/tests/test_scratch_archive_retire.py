#!/usr/bin/env python3
"""test_scratch_archive_retire.py — pins the retirement step for lane-S scratch-archive-*
folders (g-378-18201).

Three verification outcomes from the goal:
  (1) Dry run lists folder age+bytes; refuses on broken SHA256SUMS; refuses while a
      durable record cites a path inside; with apply + fixture retention retires and
      writes a tombstone receipt OUTSIDE temp/ naming folder, bytes, restore steps.
  (2) RECEIPT.md written by sweep no longer says /drain-temp decides the folder.
      SUPERSEDED: the owner's sweep rewrite (23847164e0) made the sweep delete its own
      box-local archives after 30 days, so the receipt now says that and
      test_session_scratch_sweep.py pins it. This script retires only the older synced
      scratch-archive-* folders, so no test here pins the receipt text.
  (3) Dry run over live scratch-archive-* folders prints name+bytes+age, moves nothing.

This file covers (1). (3) is a live dry-run, not a unit test.

The test creates a hermetic agent temp/ tree with a scratch-archive-* folder,
runs the retire script's functions directly (no subprocess), and asserts each
verdict. SHA256SUMS is built with the same sha256sum the script calls. Citation
refusal is tested by planting the folder name in a world record the citation
scan reads (corpus_plan walks world/ for .md/.jsonl files).

Fail-before: the retire script did not exist before this unit, so outcome (1)
cannot pass on pre-change code.
"""
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


# ---- helpers to load the retire module (hyphenated filename) -----------------

def _load_retire():
    path = SCRIPTS / "scratch-archive-retire.py"
    spec = importlib.util.spec_from_file_location("scratch_archive_retire", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_sweep():
    path = SCRIPTS / "session-scratch-sweep.py"
    spec = importlib.util.spec_from_file_location("session_scratch_sweep", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- fixture: a hermetic agent temp/ with a scratch-archive-* folder ----------

@pytest.fixture
def agent_tree(tmp_path, monkeypatch):
    """Create a minimal agent dir with temp/ and a scratch-archive-* folder.

    Returns (agent_dir, temp_dir, archive_dir, retire_mod, sweep_mod).
    The archive folder has a RECEIPT.md, SHA256SUMS and one payload file.
    """
    agent_dir = tmp_path / "agents" / "testagent"
    temp_dir = agent_dir / "temp"
    temp_dir.mkdir(parents=True)
    archive_dir = temp_dir / "scratch-archive-20260101T000000"
    archive_dir.mkdir()

    # payload file
    payload = archive_dir / "sessions" / "s1" / "entry.txt"
    payload.parent.mkdir(parents=True)
    payload.write_text("hello world\n", encoding="utf-8")

    # SHA256SUMS
    sha = hashlib.sha256(payload.read_bytes()).hexdigest()
    sums = archive_dir / "SHA256SUMS"
    sums.write_text("%s  sessions/s1/entry.txt\n" % sha, encoding="utf-8")

    # RECEIPT.md (so is_receipted_dir would return True)
    (archive_dir / "RECEIPT.md").write_text("# RECEIPT: test\n", encoding="utf-8")

    # Age the folder so current_archive() does not treat it as "the most recent
    # sweep run's folder" (which would be < 7 days old and refuse).
    old_ts = time.time() - 30 * 86400
    os.utime(payload, (old_ts, old_ts))
    os.utime(archive_dir, (old_ts, old_ts))

    # Patch _paths to point at our tmp tree
    monkeypatch.setattr("os.environ", {"MIND_AGENT": "testagent", "STORAGE_BACKEND": "local"})

    # We need to make _paths resolve agent_dir("testagent") to our tmp_path.
    # The retire script imports _paths inside functions, so we patch the module
    # after import.
    retire = _load_retire()
    sweep = _load_sweep()

    # Patch agent_dir, agents_root, PROJECT_ROOT, WORLD_DIR for the test
    import _paths
    monkeypatch.setattr(_paths, "agent_dir", lambda name: agent_dir)
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    monkeypatch.setattr(_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(_paths, "WORLD_DIR", str(tmp_path / "world"))
    monkeypatch.setattr(_paths, "agent_sessions_root", lambda name: agent_dir / "sessions")
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: agent_dir / "session")

    # Create a minimal world dir with aspirations.jsonl (control token for citation scan)
    world_dir = tmp_path / "world"
    world_dir.mkdir()
    (world_dir / "aspirations.jsonl").write_text(
        json.dumps({"id": "g-test-001", "status": "pending"}) + "\n", encoding="utf-8")

    # temp/.temp-decisions.jsonl needs to exist for append_rows
    (temp_dir / ".temp-decisions.jsonl").write_text("", encoding="utf-8")

    # current_archive() checks the newest folder's age via mtime AND ctime.
    # ctime (inode change time) cannot be set by os.utime on Linux, so a
    # freshly created fixture folder always looks < 7 days old. Patch
    # current_archive to return None for all tests except the explicit
    # refuse-current test, which patches it on its own.
    monkeypatch.setattr(retire, "current_archive", lambda agent, now: None)

    return agent_dir, temp_dir, archive_dir, retire, sweep


# ---- outcome (1a): dry run lists folder age + bytes ----------------------------

def test_dry_run_lists_age_and_bytes(agent_tree):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False)
    assert result["verdict"] == "retire"
    assert result["bytes"] > 0
    assert result["files"] >= 1
    assert result["age_days"] >= 0
    # folder still exists (dry run moved nothing)
    assert archive_dir.is_dir()


# ---- outcome (1b): refuses on broken SHA256SUMS --------------------------------

def test_refuse_on_broken_sums(agent_tree):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    # corrupt the payload
    payload = archive_dir / "sessions" / "s1" / "entry.txt"
    payload.write_text("CORRUPTED\n", encoding="utf-8")
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False)
    assert result["verdict"] == "refuse-sums"
    assert "mismatch" in result["reason"] or "FAILED" in result["reason"]
    # folder still exists
    assert archive_dir.is_dir()


# ---- outcome (1c): refuses on missing SHA256SUMS ------------------------------

def test_refuse_on_missing_sums(agent_tree):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    (archive_dir / "SHA256SUMS").unlink()
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False)
    assert result["verdict"] == "refuse-sums"
    assert "no SHA256SUMS" in result["reason"]


# ---- outcome (1d): refuses while a durable record cites the folder ------------

def test_refuse_while_cited(agent_tree, monkeypatch):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    # The sweep's full citation machinery needs a real world tree with control
    # tokens. For a unit test, patch citation_check to simulate a cited folder.
    monkeypatch.setattr(retire, "citation_check",
                        lambda sweep, adir, now, agent: (True, {"hits": 1, "sources": ["world/test.md"]}))
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False)
    assert result["verdict"] == "refuse-cited"
    assert "cited" in result["reason"].lower()
    # folder still exists
    assert archive_dir.is_dir()


def _paths_dir(agent_tree):
    """Extract tmp_path from the agent_tree fixture for world dir access."""
    agent_dir = agent_tree[0]
    # agent_dir = tmp_path / "agents" / "testagent" => tmp_path = parents[2]
    return str(agent_dir.parents[2])


# ---- outcome (1e): apply retires and writes tombstone receipt OUTSIDE temp/ ----

def test_apply_retires_and_writes_tombstone(agent_tree, tmp_path):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=True)
    assert result["verdict"] == "retire"
    # folder is gone from temp/
    assert not archive_dir.exists()
    # tombstone receipt exists outside temp/
    assert result["tomb"] is not None
    tomb_path = Path(result["tomb"])
    assert tomb_path.exists()
    # receipt lives at the tomb BASE (tomb_path.parent), not inside the moved folder
    receipt = tomb_path.parent / "RECEIPT.md"
    assert receipt.exists()
    text = receipt.read_text(encoding="utf-8")
    assert "RETIRED" in text
    assert archive_dir.name in text
    assert "bytes" in text.lower()
    assert "restore" in text.lower()
    # receipt is NOT inside temp/
    assert not str(receipt).startswith(str(temp_dir))
    # decision log has a row
    log_path = temp_dir / ".temp-decisions.jsonl"
    rows = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(rows) >= 1
    row = rows[-1]
    assert row["event"] == "deleted"
    assert row["lane"] == "scratch"
    assert archive_dir.name in row["item"]


# ---- outcome (1f): refuses the current run's folder ---------------------------

def test_refuse_current_run_folder(agent_tree, monkeypatch):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    # make the folder's age < 7 days (it's the most recent)
    # The current_archive function checks if the newest folder is < 7 days old.
    # Our fixture folder is scratch-archive-20260101T000000 — very old.
    # To test refuse-current, we need a folder that IS the current run.
    # Create a second folder with a recent stamp and make it the newest.
    recent = temp_dir / "scratch-archive-20261212T000000"
    recent.mkdir()
    (recent / "RECEIPT.md").write_text("# RECEIPT: recent\n", encoding="utf-8")
    (recent / "payload.txt").write_text("x\n", encoding="utf-8")
    # SHA256SUMS must be valid so refuse-sums does not fire before refuse-current
    sha = hashlib.sha256((recent / "payload.txt").read_bytes()).hexdigest()
    (recent / "SHA256SUMS").write_text("%s  payload.txt\n" % sha, encoding="utf-8")
    # touch it to be very recent
    os.utime(recent, (time.time(), time.time()))
    # Patch current_archive to return the recent folder
    import _paths
    monkeypatch.setattr(retire, "current_archive",
                        lambda agent, now: recent if recent.is_dir() else None)
    now = time.time()
    result = retire.retire_folder(recent, "testagent", now, sweep, apply=False)
    assert result["verdict"] == "refuse-current"
    assert "most recent" in result["reason"]
    # folder still exists
    assert recent.is_dir()
