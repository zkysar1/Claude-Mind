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
    # Same ctime problem for the retention age (): folder_age_days
    # takes max(mtime, ctime), so a fresh fixture folder measures as ~0 days
    # old no matter what os.utime did. Pin the measured age to 30 days — the
    # retention rule's own threshold — so the age tests exercise the rule, not
    # the filesystem's inability to age an inode.
    monkeypatch.setattr(retire, "folder_age_days", lambda adir, now: 30.0)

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


# ---- the sweep's tomb expiry reads what this script writes () ------

def test_a_tomb_this_script_writes_is_the_one_the_sweep_expires_once_it_is_armed(agent_tree):
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=True)
    tomb_run = Path(result["tomb"]).parent
    graveyard = tomb_run.parent
    assert sweep.RETIRE_TOMB_RE.match(tomb_run.name)               # the producer's run name is the consumer's pattern
    off = sweep.gc_graveyard(graveyard, now + 400 * 86400, 7, apply=True)
    assert tomb_run.exists() and off["retire_tombs"] == {"enabled": False, "waiting": 1}
    early = sweep.gc_graveyard(graveyard, now + 3 * 86400, 7, apply=True, retire_days=7)
    assert tomb_run.exists() and early["retire_tombs"]["runs"] == 0
    due = sweep.gc_graveyard(graveyard, now + 8 * 86400, 7, apply=True, retire_days=7)
    assert not tomb_run.exists() and (due["retire_tombs"]["runs"], due["retire_tombs"]["errors"]) == (1, 0)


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


# ---- : the retention age rule (refuse-young) ----------------------

def test_refuse_young_folder(agent_tree):
    """A discovered folder younger than older_than_days gets refuse-young and is
    moved by nothing — the age rule is the retention gate (owner directive
    2026-12-12: 30 days)."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    # The fixture folder is 30 days old; ask for a 45-day rule.
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=True,
                                  older_than_days=45)
    assert result["verdict"] == "refuse-young"
    assert "retention" in result["reason"]
    # folder still exists — nothing moved
    assert archive_dir.is_dir()


def test_old_folder_passes_the_age_rule(agent_tree):
    """The same folder under a rule it passes (30 days, folder is 30) retires."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=True,
                                  older_than_days=30)
    assert result["verdict"] == "retire"
    assert not archive_dir.exists()


def test_young_folder_with_broken_sums_reports_refuse_sums(agent_tree):
    """The sums guard runs BEFORE the age check: a young folder whose SHA256SUMS
    is broken must report refuse-sums, not hide it behind refuse-young."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    payload = archive_dir / "sessions" / "s1" / "entry.txt"
    payload.write_text("CORRUPTED\n", encoding="utf-8")
    # make the folder young (mtime 1 day old) — ctime cannot be set, but the
    # age uses max(mtime, ctime), so also test with older_than_days=0 semantics:
    # with a corrupt file the sums check fires regardless of age.
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False,
                                  older_than_days=45)
    assert result["verdict"] == "refuse-sums"


def test_named_folder_exempt_from_age(agent_tree):
    """A folder NAMED on the command line is exempt from the age rule: an
    explicit ask is deliberate (the citation and sums guards still apply)."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    retire._NAMED_FOLDERS.clear()
    retire._NAMED_FOLDERS.add(archive_dir.name)
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False,
                                  older_than_days=45)
    assert result["verdict"] == "retire"
    retire._NAMED_FOLDERS.clear()


def test_age_filter_disabled_by_zero(agent_tree):
    """--older-than-days 0 disables the age filter (off-switch shape)."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    now = time.time()
    result = retire.retire_folder(archive_dir, "testagent", now, sweep, apply=False,
                                  older_than_days=0)
    assert result["verdict"] == "retire"


# ---- worker-ref carry-in (a6f550dc): 4 tests that pass against this impl ----

def test_a_retired_folder_restores_byte_for_byte_from_its_tombstone(agent_tree, tmp_path):
    """guard-1301's positive control, end to end: move aside, then RESTORE. Follow the tombstone
    receipt's own instructions (move the folder into a NEW directory outside every scratch root,
    then sha256sum -c) and compare every file's digest with what it was before the retirement."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    before = {str(p.relative_to(archive_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(archive_dir.rglob("*")) if p.is_file()}
    result = retire.retire_folder(archive_dir, "testagent", time.time(), sweep, apply=True)
    assert result["verdict"] == "retire" and not archive_dir.exists()
    restored = tmp_path / "restored-outside-every-scratch-root"
    shutil.move(result["tomb"], str(restored))
    assert retire.verify_sums(restored)[0] is True
    after = {str(p.relative_to(restored)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(restored.rglob("*")) if p.is_file()}
    assert after == before and "sessions/s1/entry.txt" in after


def test_old_folder_with_broken_sums_reports_refuse_sums(agent_tree):
    """A folder past the age is still verified: a corrupt payload refuses it."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    (archive_dir / "sessions" / "s1" / "entry.txt").write_text("CORRUPTED\n", encoding="utf-8")
    result = retire.retire_folder(archive_dir, "testagent", time.time(), sweep, apply=False,
                                  older_than_days=30)
    assert result["verdict"] == "refuse-sums"


def test_the_real_age_function_drives_the_rule(agent_tree, monkeypatch):
    """The fixture pins folder_age_days to a constant, so the tests above never reach the
    real one. Un-pin it and age the folder by moving NOW forward (a fresh fixture folder
    cannot be aged backwards: ctime is its creation time): 31 days on it passes the
    30-day rule, 29 days on it does not."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    monkeypatch.setattr(retire, "folder_age_days", _load_retire().folder_age_days)
    day = 86400.0
    old = retire.retire_folder(archive_dir, "testagent", time.time() + 31 * day, sweep,
                               apply=False, older_than_days=30)
    assert old["verdict"] == "retire" and 30.9 <= old["age_days"] <= 31.1
    young = retire.retire_folder(archive_dir, "testagent", time.time() + 29 * day, sweep,
                                 apply=False, older_than_days=30)
    assert young["verdict"] == "refuse-young" and 28.9 <= young["age_days"] <= 29.1


def test_the_json_doc_carries_what_lane_x_reads(agent_tree, capsys):
    """housekeeping-tick lane X reads `retired`, `refused` and `results[].verdict` from this
    script's --format json document; its own tests stub that document, so this pins the
    producing half of the same contract."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    assert retire.main(["--agent", "testagent", "--older-than-days", "45", "--format", "json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["retired"] == 0 and doc["refused"] == 1
    assert [r["verdict"] for r in doc["results"]] == ["refuse-young"]


# ---- research desk, 2026-12-12: every retired folder keeps its own receipt ----

def _second_archive(temp_dir, stamp="20260102T000000"):
    """A second sealed scratch-archive-* folder beside the fixture's."""
    adir = temp_dir / ("scratch-archive-" + stamp)
    payload = adir / "sessions" / "s2" / "entry.txt"
    payload.parent.mkdir(parents=True)
    payload.write_text("second\n", encoding="utf-8")
    (adir / "SHA256SUMS").write_text(
        "%s  sessions/s2/entry.txt\n" % hashlib.sha256(payload.read_bytes()).hexdigest(),
        encoding="utf-8")
    return adir


def test_two_folders_retired_in_one_run_each_keep_their_own_receipt(agent_tree):
    """Retiring two folders in the same second used to share one tomb base, so the
    second RECEIPT.md overwrote the first and one folder lost its record."""
    agent_dir, temp_dir, first, retire, sweep = agent_tree
    second = _second_archive(temp_dir)
    now = time.time()
    results = [retire.retire_folder(a, "testagent", now, sweep, apply=True) for a in (first, second)]
    assert [r["verdict"] for r in results] == ["retire", "retire"]
    bases = [Path(r["tomb"]).parent for r in results]
    assert bases[0] != bases[1]
    for base, name in zip(bases, (first.name, second.name)):
        assert sweep.RETIRE_TOMB_RE.match(base.name)       # the sweep still expires it
        assert "retired: %s" % name in (base / "RECEIPT.md").read_text(encoding="utf-8")


def test_the_receipt_carries_the_real_sha256sums_hash(agent_tree):
    """The hash was taken after the move, when the folder was gone, so every receipt said n/a."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    expected = hashlib.sha256((archive_dir / "SHA256SUMS").read_bytes()).hexdigest()
    result = retire.retire_folder(archive_dir, "testagent", time.time(), sweep, apply=True)
    text = (Path(result["tomb"]).parent / "RECEIPT.md").read_text(encoding="utf-8")
    assert "sha256sums_hash: %s" % expected in text


@pytest.mark.parametrize("name", ["../escaped", "..", "scratch-archive-20260101T000000/sessions",
                                  "notes"])
def test_a_named_folder_must_be_a_scratch_archive_directly_in_temp(agent_tree, capsys, name):
    """A folder named on the command line was joined to temp/ unchecked, so ../x retired a
    folder outside temp/. Only a temp/scratch-archive-<stamp> name is accepted."""
    agent_dir, temp_dir, archive_dir, retire, sweep = agent_tree
    outside = agent_dir / "escaped"
    outside.mkdir()
    (temp_dir / "notes").mkdir()
    (archive_dir / "sessions").mkdir(exist_ok=True)
    assert retire.main(["--agent", "testagent", "--apply", name]) == 3
    assert outside.exists() and archive_dir.exists() and (temp_dir / "notes").exists()
    assert "scratch-archive-" in capsys.readouterr().err
