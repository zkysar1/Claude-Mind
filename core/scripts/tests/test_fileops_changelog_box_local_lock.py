"""The changelog lock is box-local while the changelog itself is machine-local.

g-115-15190 (measured 2026-11-23): `append_changelog` appends each audit row to
base_dir/changelog.jsonl with a plain local open, and owncloud_sync's
_EXCLUDE_NAMES never syncs that file (the store copy of world/changelog.jsonl
was last written 2026-09-11 while every box appends to its own). Yet every
locked write on every box took the changelog lock through the fleet-wide lock
table, nested inside its own lock (the world goal-store lock included), so the
fleet queued on one table row to append to per-box files.

These tests stand a stub in for the cloud lock backend and check the routing:
the changelog lock goes to a local lock file while the backend reports the
changelog machine-local, every other lock still goes to the backend, and the
changelog lock returns to the backend if the changelog is ever synced again.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _fileops  # noqa: E402


class _StubCloudLocks:
    """Records lock calls the way the fleet-wide table backend would receive them."""

    def __init__(self, machine_local_names=("changelog.jsonl",)):
        self.machine_local_names = set(machine_local_names)
        self.acquired = []
        self.released = []

    def _machine_local(self, path):
        return Path(path).name in self.machine_local_names

    def acquire_lock(self, lock_path, timeout=10, stale_seconds=30):
        self.acquired.append(Path(lock_path).name)

    def release_lock(self, lock_path):
        self.released.append(Path(lock_path).name)


@pytest.fixture
def stub(monkeypatch):
    s = _StubCloudLocks()
    monkeypatch.setattr(_fileops, "_lock_backend", lambda: s)
    return s


def test_changelog_lock_is_a_local_file_not_a_fleet_table_row(tmp_path, stub):
    lock = tmp_path / "changelog.lock"
    _fileops.acquire_lock(lock, stale_seconds=10)
    assert lock.exists(), "the changelog lock should be a local lock file"
    assert stub.acquired == [], "the fleet lock table must not see the changelog lock"
    _fileops.release_lock(lock)
    assert not lock.exists()
    assert stub.released == []


def test_every_other_lock_still_goes_to_the_fleet_table(tmp_path, stub):
    lock = tmp_path / "aspirations.lock"
    _fileops.acquire_lock(lock, stale_seconds=10)
    _fileops.release_lock(lock)
    assert stub.acquired == ["aspirations.lock"]
    assert stub.released == ["aspirations.lock"]
    assert not lock.exists(), "a fleet-table lock writes no local lock file"


def test_changelog_lock_returns_to_the_fleet_table_if_the_changelog_is_synced(tmp_path, monkeypatch):
    synced = _StubCloudLocks(machine_local_names=())
    monkeypatch.setattr(_fileops, "_lock_backend", lambda: synced)
    lock = tmp_path / "changelog.lock"
    _fileops.acquire_lock(lock, stale_seconds=10)
    _fileops.release_lock(lock)
    assert synced.acquired == ["changelog.lock"]
    assert synced.released == ["changelog.lock"]


def test_a_backend_that_cannot_classify_the_path_keeps_the_fleet_lock(tmp_path, monkeypatch):
    class _Raises(_StubCloudLocks):
        def _machine_local(self, path):
            raise ValueError("path is outside every governed root")

    raising = _Raises()
    monkeypatch.setattr(_fileops, "_lock_backend", lambda: raising)
    lock = tmp_path / "changelog.lock"
    _fileops.acquire_lock(lock, stale_seconds=10)
    _fileops.release_lock(lock)
    assert raising.acquired == ["changelog.lock"], "an unclassifiable path keeps the old, fleet-wide behaviour"


def test_append_changelog_appends_locally_without_the_fleet_table(tmp_path, stub):
    target = tmp_path / "notes.jsonl"
    target.write_text("{}\n", encoding="utf-8")
    _fileops.append_changelog(tmp_path, "tester", target, "edit", summary="box-local lock check")
    rows = (tmp_path / "changelog.jsonl").read_text(encoding="utf-8").splitlines()
    assert any("box-local lock check" in r for r in rows), "the audit row should land in the local changelog"
    assert "changelog.lock" not in stub.acquired
    assert not (tmp_path / "changelog.lock").exists(), "the local lock is released after the append"
