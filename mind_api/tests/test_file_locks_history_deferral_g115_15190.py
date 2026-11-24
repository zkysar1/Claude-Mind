"""file_locks.locked() writes a daemon write's history snapshot after the lock is free ().

Every goal-store write in the daemon runs under file_locks.locked(path) and calls
history.snapshot() inside it. locked() now encloses the thread lock and the file lock in
_fileops.deferred_history(), so with FILEOPS_HISTORY_DEFER=1 the snapshot's bytes are read
under the lock and written once both locks are released.

Pinned here: the snapshot is not written while the block is open, both locks are free when
it ends, it holds the pre-image, a write that raises still gets its snapshot, and without
the switch the snapshot is written before the block ends, as it always was.
"""
import threading

from mind_api.src import file_locks, history
import _fileops  # noqa: E402
import _history_store  # noqa: E402

OLD = b'{"id": "asp-001", "rev": 0}\n'
NEW = b'{"id": "asp-001", "rev": 1}\n'


def _world(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    store = base / "aspirations.jsonl"
    store.write_bytes(OLD)
    return base, store


def _manifests(base, store):
    d = _history_store._manifest_dir(base, store)
    return sorted(d.glob("*.yaml")) if d.exists() else []


def _gate(monkeypatch):
    open_, entered = threading.Event(), threading.Event()
    real = _history_store.save

    def gated(*a, **k):
        entered.set()
        assert open_.wait(30), "the gate never opened"
        return real(*a, **k)

    monkeypatch.setattr(_history_store, "save", gated)
    return open_, entered


def test_the_snapshot_lands_after_both_locks_are_released(tmp_path, monkeypatch):
    monkeypatch.setenv("FILEOPS_HISTORY_DEFER", "1")
    base, store = _world(tmp_path)
    open_, entered = _gate(monkeypatch)
    try:
        with file_locks.locked(store):
            history.snapshot(store, base, "echo", summary="t")
            store.write_bytes(NEW)
        assert not store.with_suffix(".lock").exists()
        assert not file_locks.manager().get(store).locked()
        assert entered.wait(10)
        assert _manifests(base, store) == []
    finally:
        open_.set()
    assert _fileops.drain_deferred_history(timeout=30)
    (m,) = _manifests(base, store)
    assert _history_store.restore(store, m.name, base) == OLD


def test_a_write_that_raises_still_gets_its_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("FILEOPS_HISTORY_DEFER", "1")
    base, store = _world(tmp_path)
    try:
        with file_locks.locked(store):
            history.snapshot(store, base, "echo", summary="t")
            raise RuntimeError("the write failed")
    except RuntimeError:
        pass
    assert _fileops.drain_deferred_history(timeout=30)
    (m,) = _manifests(base, store)
    assert _history_store.restore(store, m.name, base) == OLD
    assert not store.with_suffix(".lock").exists()


def test_without_the_switch_the_snapshot_is_written_before_the_block_ends(tmp_path, monkeypatch):
    monkeypatch.delenv("FILEOPS_HISTORY_DEFER", raising=False)
    base, store = _world(tmp_path)
    with file_locks.locked(store):
        history.snapshot(store, base, "echo", summary="t")
        assert len(_manifests(base, store)) == 1  # written in the lock, no drain
        store.write_bytes(NEW)
