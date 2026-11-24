"""History snapshots taken under a lock are written after it ().

A write to a store held under a fleet-wide lock used to take its history snapshot
inside the lock, so every peer queued for that store waited out the snapshot's chain
resolve, diff, gzip and writes. With FILEOPS_HISTORY_DEFER=1, inside a
deferred_history() block, save_history() reads the bytes under the lock and the
block writes them once the lock is free, on one ordered thread. Measured costs and
why it is a switch: core/config/rationale/history-snapshot-deferral.md.

Pinned here:
  * the snapshot lands after the block ends, on the writer thread, and holds the
    PRE-image: the bytes the write replaced, not the ones it wrote;
  * a run of writes leaves one snapshot per write, in order, each restorable, and the
    same manifests (hash, encoding, base, chain length) the inline writer leaves;
  * the manifest is stamped with the moment the bytes were read, not the moment the
    queue wrote them;
  * a full queue writes the snapshot on the caller, after the lock, behind the file's
    queued ones: none dropped, none out of order;
  * a snapshot written inline waits for the same file's queued ones;
  * a failed write is recorded in the telemetry row (deferred, delay_s) and never
    raised into the writer's caller;
  * the refusal that guards a snapshot (a corrupt JSONL source) still runs at the call,
    under the lock;
  * deferral is off unless FILEOPS_HISTORY_DEFER=1, whatever the backend;
  * a normal interpreter exit writes the snapshots still queued;
  * outside a block nothing changes, and a nested block hands its snapshots to the
    outermost one.
"""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _fileops  # noqa: E402
import _history_store  # noqa: E402

WRITER = "history-snapshot-writer"
STATIC = [json.dumps({"id": "rec-%d" % n, "pad": "x" * 400}) for n in range(60)]


def version(i):
    return ("\n".join(STATIC + [json.dumps({"id": "tail", "rev": i})]) + "\n").encode("utf-8")


@pytest.fixture
def world(tmp_path, monkeypatch):
    base = tmp_path / "world"
    base.mkdir()
    (tmp_path / "meta").mkdir()
    monkeypatch.setattr(_fileops, "META_DIR", tmp_path / "meta")
    monkeypatch.setenv("FILEOPS_HISTORY_DEFER", "1")
    monkeypatch.delenv("FILEOPS_HISTORY_USE_NEW_STORE", raising=False)
    monkeypatch.delenv("FILEOPS_HISTORY_KEEP_LEGACY_WRITES", raising=False)
    store = base / "store.jsonl"
    store.write_bytes(version(0))
    yield base, store, store.with_suffix(".lock")
    assert _fileops.drain_deferred_history(timeout=30), "a snapshot is still queued after the test"


def locked_write(store, lock, payload, summary="w"):
    """What a locked daemon write does: lock, snapshot the bytes about to go, write, unlock."""
    with _fileops.deferred_history():
        _fileops.acquire_lock(lock)
        try:
            _fileops.save_history(store, store.parent, "tester", summary)
            store.write_bytes(payload)
        finally:
            _fileops.release_lock(lock)


def manifests(base):
    d = _history_store._manifest_dir(base, base / "store.jsonl")
    return sorted(d.glob("*.yaml")) if d.exists() else []


def restored(base, manifest):
    return _history_store.restore(base / "store.jsonl", manifest.name, base)


def signature(base):
    rows = []
    for m in manifests(base):
        d = _history_store._read_manifest(m)
        rows.append((d["hash"], d["encoding"], d["base"], d["chain_length"],
                     d["size_bytes"], d["agent"], d["summary"]))
    return rows


class Gate:
    """Hold the history store's save() until opened; note which thread called it."""

    def __init__(self, monkeypatch, first_only=False):
        self.open = threading.Event()
        self.entered = threading.Event()
        self.threads = []
        self.completed = []  # content hash of each save(), in the order the saves finished
        real = _history_store.save

        def gated(*a, **k):
            self.threads.append(threading.current_thread().name)
            self.entered.set()
            if not (first_only and len(self.threads) > 1):
                assert self.open.wait(30), "the gate never opened"
            result = real(*a, **k)
            self.completed.append(_history_store._hash(a[1]))
            return result

        monkeypatch.setattr(_history_store, "save", gated)


def test_the_snapshot_is_written_after_the_lock_is_released(world, monkeypatch, tmp_path):
    base, store, lock = world
    gate = Gate(monkeypatch)
    try:
        locked_write(store, lock, version(1))
        # The block has ended: the lock is free and the new bytes are in place, while
        # the writer still holds the snapshot.
        assert not lock.exists()
        assert store.read_bytes() == version(1)
        assert gate.entered.wait(10)
        assert manifests(base) == []
    finally:
        gate.open.set()
    assert _fileops.drain_deferred_history(timeout=30)
    assert gate.threads == [WRITER]
    (m,) = manifests(base)
    assert restored(base, m) == version(0)  # the bytes the write replaced
    row = json.loads((tmp_path / "meta" / "history-save-telemetry.jsonl").read_text().splitlines()[-1])
    assert row["ok"] is True and row["deferred"] is True and row["delay_s"] >= 0


def test_a_run_of_writes_keeps_every_pre_image_in_order(world):
    base, store, lock = world
    for i in range(1, 8):
        locked_write(store, lock, version(i))
    assert _fileops.drain_deferred_history(timeout=30)
    assert [restored(base, m) for m in manifests(base)] == [version(i) for i in range(0, 7)]


def test_the_deferred_writer_leaves_the_manifests_the_inline_writer_does(tmp_path, monkeypatch):
    def run(flag, name, queued=False):
        monkeypatch.setenv("FILEOPS_HISTORY_DEFER", flag)
        base = tmp_path / name
        base.mkdir()
        store = base / "store.jsonl"
        store.write_bytes(version(0))
        gate = Gate(monkeypatch) if queued else None  # parks the first save: the rest queue behind it
        try:
            for i in range(1, 25):  # past one anchor
                locked_write(store, store.with_suffix(".lock"), version(i), summary="w%d" % i)
        finally:
            if gate:
                gate.open.set()
        assert _fileops.drain_deferred_history(timeout=60)
        return signature(base)

    inline = run("0", "inline")
    deferred = run("1", "deferred", queued=True)
    assert len(inline) == 24
    assert {row[1] for row in inline} == {"full", "delta"}  # the run crossed an anchor
    assert deferred == inline


def test_the_manifest_is_stamped_with_the_moment_the_bytes_were_read(world, monkeypatch):
    base, store, lock = world
    gate = Gate(monkeypatch)
    try:
        before = _history_store._now_iso()
        locked_write(store, lock, version(1))
        time.sleep(0.05)
        released = _history_store._now_iso()
    finally:
        gate.open.set()
    assert _fileops.drain_deferred_history(timeout=30)
    (m,) = manifests(base)
    stamp = _history_store._read_manifest(m)["timestamp"]
    assert before <= stamp < released  # written after "released", stamped before it
    assert m.name.startswith(stamp + "_")


def test_a_full_queue_writes_on_the_caller_after_the_lock_and_in_order(world, monkeypatch):
    base, store, lock = world
    caller = threading.current_thread().name
    monkeypatch.setattr(_fileops, "_DEFER_MAX_JOBS", 1)
    gate = Gate(monkeypatch, first_only=True)
    try:
        locked_write(store, lock, version(1))  # queued: the writer parks inside save()
        assert gate.entered.wait(10)
        threading.Timer(0.3, gate.open.set).start()
        locked_write(store, lock, version(2))  # queue full: written here, behind the first
    finally:
        gate.open.set()
    assert not lock.exists()
    assert _fileops.drain_deferred_history(timeout=30)
    assert gate.threads == [WRITER, caller]
    assert gate.completed == [_history_store._hash(version(0)), _history_store._hash(version(1))]
    assert [restored(base, m) for m in manifests(base)] == [version(0), version(1)]


def test_an_inline_snapshot_waits_for_the_files_queued_ones(world, monkeypatch):
    base, store, lock = world
    gate = Gate(monkeypatch, first_only=True)
    try:
        locked_write(store, lock, version(1))
        assert gate.entered.wait(10)
        threading.Timer(0.3, gate.open.set).start()
        _fileops.save_history(store, base, "tester", "no block")  # waits, then writes version(1)
    finally:
        gate.open.set()
    assert _fileops.drain_deferred_history(timeout=30)
    # Finished in the order the bytes were read: the queued pre-image first. A manifest
    # name carries its read time, so only the order the saves FINISH can show a skipped wait.
    assert gate.completed == [_history_store._hash(version(0)), _history_store._hash(version(1))]
    assert [restored(base, m) for m in manifests(base)] == [version(0), version(1)]


def test_a_failed_deferred_snapshot_is_recorded_not_raised(world, monkeypatch, tmp_path):
    base, store, lock = world

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(_history_store, "save", boom)
    locked_write(store, lock, version(1))  # nothing is raised into the writer's caller
    assert _fileops.drain_deferred_history(timeout=30)
    assert store.read_bytes() == version(1) and not lock.exists()
    row = json.loads((tmp_path / "meta" / "history-save-telemetry.jsonl").read_text().splitlines()[-1])
    assert row["ok"] is False and row["deferred"] is True
    assert "disk full" in row["error"] and row["delay_s"] >= 0


def test_a_corrupt_source_is_refused_under_the_lock_and_never_queued(world):
    base, store, lock = world
    store.write_bytes(b"{not json\n")
    with pytest.raises(_fileops.CorruptSourceError):
        locked_write(store, lock, version(1))
    assert not lock.exists()
    assert store.read_bytes() == b"{not json\n"
    assert _fileops.drain_deferred_history(timeout=30)
    assert manifests(base) == []


@pytest.mark.parametrize("flag,expected", [
    ("", False),
    ("0", False),
    ("1", True),
])
def test_deferral_is_off_unless_the_switch_is_one(monkeypatch, flag, expected):
    monkeypatch.setenv("FILEOPS_HISTORY_DEFER", flag)
    assert _fileops._history_defer_enabled() is expected


def test_deferral_is_off_when_the_switch_is_unset(monkeypatch):
    monkeypatch.delenv("FILEOPS_HISTORY_DEFER", raising=False)
    assert _fileops._history_defer_enabled() is False


def test_outside_a_block_the_snapshot_is_written_inline(world):
    base, store, lock = world
    _fileops.save_history(store, base, "tester", "no block")
    assert len(manifests(base)) == 1  # no drain: the call itself wrote it


def test_a_nested_block_hands_its_snapshots_to_the_outermost(world, monkeypatch):
    base, store, lock = world
    gate = Gate(monkeypatch)
    try:
        with _fileops.deferred_history():
            with _fileops.deferred_history():
                _fileops.save_history(store, base, "tester", "inner")
            assert len(_fileops._DEFER_SCOPE.jobs) == 1  # the inner block wrote nothing
            assert not gate.entered.is_set()
        assert _fileops._DEFER_SCOPE.jobs is None
        assert gate.entered.wait(10)  # the writer got it when the outer block ended
    finally:
        gate.open.set()
    assert _fileops.drain_deferred_history(timeout=30)
    assert len(manifests(base)) == 1


def test_a_normal_interpreter_exit_drains_the_queue(world, tmp_path):
    base, store, lock = world
    script = tmp_path / "exit_drain.py"
    script.write_text(textwrap.dedent("""
        import sys, time
        from pathlib import Path
        sys.path.insert(0, sys.argv[1])
        import _fileops, _history_store
        _fileops.META_DIR = None
        real = _history_store.save

        def slow(*a, **k):
            time.sleep(1.0)  # the interpreter starts exiting while this is still running
            return real(*a, **k)

        _history_store.save = slow
        store = Path(sys.argv[2])
        with _fileops.deferred_history():
            _fileops.save_history(store, store.parent, "tester", "exit")
        # no drain: the process ends here with the snapshot still being written
    """))
    env = dict(os.environ, FILEOPS_HISTORY_DEFER="1", STORAGE_BACKEND="local")
    done = subprocess.run([sys.executable, str(script), str(Path(_fileops.__file__).parent), str(store)],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    (m,) = manifests(base)
    assert restored(base, m) == version(0)
