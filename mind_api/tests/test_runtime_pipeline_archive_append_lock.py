""": pipeline_write._append_to_archive must hold the ARCHIVE-path lock.

update and update_field write an ARCHIVED record by reading the whole archive
file and atomically replacing it, all under locked(archive_path). They never
take the live-path lock when the record is not in live. _append_to_archive used
to take no lock at all and rested on "the live-path lock serializes all
pipeline writes", which is false for those paths: an append that landed between
the rewrite's read and its rename went to the file the rename then replaced,
and the row was lost with no error.

This test reproduces that interleaving without a sleep deciding the outcome:
  - Thread A runs the real update_field on an archived record. A hook on
    history.snapshot (called inside the archive lock, after the read and before
    the atomic rewrite) holds the rewrite open.
  - Thread B appends a new row with the real _append_to_archive while A is held
    open.
  - The hook lets A go on as soon as it has OBSERVED what B's attempt did: the
    append finished (no archive lock, so A's rewrite then replaces it), or B is
    blocked on the lock (A finishes and releases, then B appends onto the
    rewritten file).

Before the fix the final archive lacks B's row. After it, the archive holds
A's edit and B's row.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

ARCHIVED_ID = "2026-05-12_test-archived"
APPENDED_ID = "2026-05-13_test-appended"


def _rec(rec_id: str) -> dict:
    return {
        "id": rec_id,
        "title": "Test hypothesis for the archive append lock",
        "stage": "archived",
        "horizon": "session",
        "type": "calibration",
        "confidence": 0.7,
        "position": "YES this is a valid multi-word archived hypothesis position",
        "formed_date": "2026-05-12",
        "category": "test-cat",
        "outcome": "CONFIRMED",
        "outcome_date": "2026-05-12",
        "archived_date": "2026-05-13",
        "reflected": True,
    }


@pytest.fixture
def world(tmp_path: Path) -> Path:
    world = tmp_path / "world"
    world.mkdir()
    (world / "pipeline.jsonl").write_text("", encoding="utf-8")
    (world / "pipeline-archive.jsonl").write_text(
        json.dumps(_rec(ARCHIVED_ID)) + "\n", encoding="utf-8")
    return world


def test_append_during_archive_targeted_update_field_is_not_lost(world, monkeypatch):
    from mind_api.src import file_locks
    from mind_api.src.world import pipeline_write

    archive = world / "pipeline-archive.jsonl"
    ctx = SimpleNamespace(
        paths=SimpleNamespace(world=world),
        headers={"x-mind-agent": "alpha"},
        query={"id": ARCHIVED_ID, "field": "outcome_detail",
               "value": "edited-in-window"},
        body=b"",
    )

    real_snapshot = pipeline_write.history.snapshot
    in_window = threading.Event()
    append_finished = threading.Event()
    observed = {}

    def snapshot_then_hold(path, *args, **kwargs):
        real_snapshot(path, *args, **kwargs)
        if Path(path) != archive or in_window.is_set():
            return
        in_window.set()
        # Hold the rewrite open until B's attempt has shown which way it went.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if append_finished.is_set():
                observed["b"] = "append-finished"
                return
            if file_locks.write_path_status()["blocked_writers"] > 0:
                observed["b"] = "blocked-on-lock"
                return
            time.sleep(0.005)
        observed["b"] = "neither-seen"

    monkeypatch.setattr(pipeline_write.history, "snapshot", snapshot_then_hold)

    results = {}

    def run_update():
        try:
            results["update"] = pipeline_write.update_field(ctx)
        except Exception as e:  # pragma: no cover - surfaced by the asserts
            results["update_error"] = repr(e)

    def run_append():
        try:
            assert in_window.wait(10), "update_field never reached its rewrite"
            pipeline_write._append_to_archive(archive, _rec(APPENDED_ID))
            append_finished.set()
        except Exception as e:  # pragma: no cover - surfaced by the asserts
            results["append_error"] = repr(e)

    threads = [threading.Thread(target=run_update),
               threading.Thread(target=run_append)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a writer thread is still blocked"

    assert "update_error" not in results, results.get("update_error")
    assert "append_error" not in results, results.get("append_error")
    # The interleaving was real: A reached its rewrite, and the hook saw B's
    # attempt resolve one way or the other rather than giving up waiting.
    assert in_window.is_set()
    assert observed.get("b") in ("append-finished", "blocked-on-lock"), observed
    # A's write must have gone through the archive path, or nothing below tests it.
    assert results["update"].status == 200, results["update"].body

    rows = [json.loads(line) for line in
            archive.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {r["id"]: r for r in rows}
    assert by_id[ARCHIVED_ID].get("outcome_detail") == "edited-in-window"
    assert APPENDED_ID in by_id, (
        "the appended archive row was replaced by the concurrent archive "
        f"rewrite (hook saw: {observed.get('b')}); rows={sorted(by_id)}")
    assert len(rows) == 2
