"""cleanup-stale-bindings.sh moves a stale session dir aside and never deletes
it where it stands; the quarantine is reaped later, after every receipt in it
is logged with size and sha256 (g-115-12044).

The incident: on 2026-10-05 bravo's assistant session 1d2e91a2 on
desktop-host was still open, but nothing in its dir had changed for more than
24 hours. The sweep rm -rf'd the dir, binding and scratch included, with no
copy. Assistant and reader sessions write no running-session-id and no runner
heartbeat, so 24 hours without a write is the only signal the sweep has for
them (the script's OBSERVER-MODE NOTE).

Sandbox: the file set test-cleanup-stale-bindings-residency.sh copies. The
script resolves PROJECT_ROOT from its own location, so it sweeps the sandbox.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402

_FILES = ("cleanup-stale-bindings.sh", "heartbeat-stale.sh", "_paths.sh", "_paths.py",
          "_platform.sh", "_python_launcher.sh")
SID = "sid-idle-assistant-001"
QUARANTINE_RECEIPT = "RECEIPT.stale-session-sweep.txt"


def _age(path: Path, days: float) -> None:
    t = time.time() - days * 86400
    os.utime(path, (t, t))


@pytest.fixture
def box(tmp_path):
    (tmp_path / "core" / "scripts").mkdir(parents=True)
    (tmp_path / "core" / "config").mkdir()
    for f in _FILES:
        shutil.copy2(SCRIPTS / f, tmp_path / "core" / "scripts" / f)
    # heartbeat-stale.sh reads its threshold here (the residency test's reason).
    shutil.copy2(REPO / "core" / "config" / "aspirations.yaml", tmp_path / "core" / "config")
    for d in ("world", "meta"):
        (tmp_path / d).mkdir()
    agent = tmp_path / "agents" / "alpha"
    (agent / "session").mkdir(parents=True)
    (agent / "local-paths.conf").write_text(          # resident: signal 0 answers
        f"WORLD_PATH={(tmp_path / 'world').as_posix()}\n"
        f"META_PATH={(tmp_path / 'meta').as_posix()}\n", encoding="utf-8")
    # Signals 2 and 3 as an idle assistant session leaves them: another SID runs
    # here, and the runner heartbeat is days old.
    (agent / "session" / "running-session-id").write_text("some-other-sid", encoding="utf-8")
    hb = agent / "session" / "runner-heartbeat"
    hb.write_text("", encoding="utf-8")
    _age(hb, 3)
    sd = agent / "sessions" / SID
    (sd / "scratch").mkdir(parents=True)
    (sd / "binding.yaml").write_text("agent: alpha\nmode: assistant\n", encoding="utf-8")
    (sd / "scratch" / "tool.py").write_bytes(b"print('the session cron runs this')\n")
    (sd / "scratch" / "RECEIPT.example.md").write_bytes(b"# what was archived, and where\n")
    for p in sd.rglob("*"):
        if p.is_file():
            _age(p, 3)
    return tmp_path


def _sweep(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, str(root / "core" / "scripts" / "cleanup-stale-bindings.sh")],
                          cwd=root, capture_output=True, text=True, timeout=120)


def _files(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): p.read_bytes()
            for p in d.rglob("*") if p.is_file() and p.name != QUARANTINE_RECEIPT}


def test_an_idle_open_session_dir_is_moved_aside_with_a_receipt_never_deleted(box):
    sd = box / "agents" / "alpha" / "sessions" / SID
    before = _files(sd)
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    moved = box / "core" / "logs" / "stale-sessions" / f"alpha.{SID}"
    assert not sd.exists(), "the sweep left a stale session dir in the sessions tree"
    assert moved.is_dir(), "the session dir was deleted, not moved aside"
    assert _files(moved) == before, "the move lost or changed a file"
    # The session's own receipt now sits outside agents/<agent>/sessions/.
    assert (moved / "scratch" / "RECEIPT.example.md").read_bytes() == before["scratch/RECEIPT.example.md"]
    receipt = (moved / QUARANTINE_RECEIPT).read_text(encoding="utf-8")
    assert f"sid: {SID}\n" in receipt and "\nrestore: " in receipt and "mv " in receipt
    assert f"files: {len(before)}\n" in receipt, receipt
    for rel in before:
        assert f"\n  {rel}\n" in receipt or receipt.endswith(f"\n  {rel}"), f"the RECEIPT omits {rel}"
    log = (box / "core" / "logs" / "stale-session-sweep.log").read_text(encoding="utf-8")
    assert " moved " in log and f"alpha.{SID}" in log, log


def test_when_the_move_cannot_happen_the_session_dir_stays_where_it_is(box):
    logs = box / "core" / "logs"
    logs.mkdir(parents=True)
    (logs / "stale-sessions").write_bytes(b"a file where the quarantine dir goes\n")
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    sd = box / "agents" / "alpha" / "sessions" / SID
    assert (sd / "binding.yaml").exists() and (sd / "scratch" / "RECEIPT.example.md").exists()
    assert not (sd / QUARANTINE_RECEIPT).exists(), "a failed move left its receipt behind"
    log = (logs / "stale-session-sweep.log").read_text(encoding="utf-8")
    assert "kept " in log and SID in log, log


def test_a_quarantined_dir_is_deleted_after_its_keep_days_and_its_receipts_are_logged(box):
    assert _sweep(box).returncode == 0
    root = box / "core" / "logs" / "stale-sessions"
    old = root / f"alpha.{SID}"
    receipt = old / "scratch" / "RECEIPT.example.md"
    data = receipt.read_bytes()
    fresh = root / "alpha.sid-moved-yesterday"
    (fresh / "scratch").mkdir(parents=True)
    (fresh / "scratch" / "RECEIPT.kept.md").write_bytes(b"still inside its keep days\n")
    _age(fresh, 1)
    _age(old, 8)              # an entry's age is its dir's mtime
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert not old.exists(), "an entry past its keep days was not deleted"
    assert (fresh / "scratch" / "RECEIPT.kept.md").exists(), "an entry inside its keep days was deleted"
    log = (box / "core" / "logs" / "stale-session-sweep.log").read_text(encoding="utf-8")
    want = (f"receipt alpha.{SID}/scratch/RECEIPT.example.md size {len(data)} "
            f"sha256 {hashlib.sha256(data).hexdigest()}")
    assert want in log, log
    assert f"deleted alpha.{SID}" in log, log
    assert log.index(want) < log.index(f"deleted alpha.{SID}"), "logged after the delete"
    assert "RECEIPT.kept.md" not in log
    assert f"/{QUARANTINE_RECEIPT} size" not in log, "the sweep logged its own receipt"


def test_typed_messages_go_after_a_day_also_where_nobody_writes_again(box):
    """: rows of a person's typed words older than 24 h go in an open and in a moved-aside
    session dir, and no clock of the sweep moves with them."""
    import json
    from datetime import datetime, timedelta, timezone
    shutil.copy2(SCRIPTS / "_owner_prompt.py", box / "core" / "scripts")
    at = lambda h: (datetime.now(timezone.utc) - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%S")
    row = lambda h, text: json.dumps({"id": "p-1", "ts": at(h), "text": text}) + "\n"
    mixed = box / "agents" / "alpha" / "sessions" / "sid-open" / "owner-prompts.jsonl"
    old = box / "core" / "logs" / "stale-sessions" / "alpha.sid-gone" / "owner-prompts.jsonl"
    for log, text, days in ((mixed, row(30, "old words") + row(2, "new words"), 0.08), (old, row(60, "old words"), 3)):
        log.parent.mkdir(parents=True)
        log.write_text(text, encoding="utf-8")
        _age(log, days)
        _age(log.parent, days)
    before = {p: p.stat().st_mtime for p in (mixed, mixed.parent, old.parent)}
    subprocess.run([BASH, str(box / "core" / "scripts" / "cleanup-stale-bindings.sh")], cwd=str(box), timeout=120,
                   capture_output=True, text=True, check=True)
    assert [json.loads(line)["text"] for line in mixed.read_text(encoding="utf-8").splitlines()] == ["new words"]
    assert not old.exists() and old.parent.is_dir()
    assert {p: p.stat().st_mtime for p in before} == before
