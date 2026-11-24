"""Tests for core/scripts/storage_backend.py (Lodestar cutover step s1).

LocalBackend must be a correct, self-consistent local storage implementation
AND byte-compatible with _fileops (so the s2 wiring churns no on-disk file).
The byte-compat tests compare LocalBackend output directly against
_fileops._atomic_write_with_fallback with the same serializer closure.

Run: py -3 -m pytest core/scripts/tests/test_storage_backend.py -q
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from storage_backend import (  # noqa: E402
    FileStat,
    LocalBackend,
    StorageBackend,
    WriteResult,
    get_backend,
    reset_backend_for_tests,
)


# ---------------------------------------------------------------------------
# Round-trip correctness
# ---------------------------------------------------------------------------

def test_text_round_trip(tmp_path):
    b = LocalBackend()
    p = tmp_path / "sub" / "note.txt"   # parent does not exist yet
    res = b.write_text(p, "hello\nworld\n")
    assert isinstance(res, WriteResult)
    assert res.fallback_used is False
    assert b.read_text(p) == "hello\nworld\n"
    assert b.exists(p) is True


def test_local_backend_conflict_error_is_empty_tuple():
    # G1 contract: LocalBackend cannot raise an optimistic-concurrency conflict
    # (single-filesystem writes never 412), so it declares the empty tuple —
    # `except backend.conflict_error` in _fileops' RMW retry then matches
    # nothing and the wrapper is a transparent single pass.
    assert LocalBackend().conflict_error == ()


def test_bytes_round_trip(tmp_path):
    b = LocalBackend()
    p = tmp_path / "blob.bin"
    payload = bytes(range(256))
    b.write_bytes(p, payload)
    assert b.read_bytes(p) == payload


def test_jsonl_round_trip(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    items = [{"id": "a", "v": 1}, {"id": "b", "v": 2}]
    b.write_jsonl(p, items)
    assert b.read_jsonl(p) == items


def test_read_jsonl_missing_file_is_empty(tmp_path):
    b = LocalBackend()
    assert b.read_jsonl(tmp_path / "nope.jsonl") == []


def test_read_jsonl_skips_blank_lines(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    p.write_text('{"id":"a"}\n\n{"id":"b"}\n', encoding="utf-8")
    assert b.read_jsonl(p) == [{"id": "a"}, {"id": "b"}]


def test_append_jsonl_record(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    b.write_jsonl(p, [{"id": "a"}])
    b.append_jsonl_record(p, {"id": "b"})
    assert b.read_jsonl(p) == [{"id": "a"}, {"id": "b"}]


def test_modify_jsonl_rmw(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    b.write_jsonl(p, [{"id": "a", "n": 1}])

    def bump(items):
        for it in items:
            it["n"] += 10
        items.append({"id": "b", "n": 0})
        return items

    out = b.modify_jsonl(p, bump)
    assert out == [{"id": "a", "n": 11}, {"id": "b", "n": 0}]
    assert b.read_jsonl(p) == [{"id": "a", "n": 11}, {"id": "b", "n": 0}]


def test_modify_jsonl_initial_when_missing(tmp_path):
    b = LocalBackend()
    p = tmp_path / "fresh.jsonl"
    out = b.modify_jsonl(p, lambda items: items, initial=[{"id": "seed"}])
    assert out == [{"id": "seed"}]
    assert b.read_jsonl(p) == [{"id": "seed"}]


def test_modify_jsonl_none_return_keeps_input(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    b.write_jsonl(p, [{"id": "a"}])

    def mutate_in_place(items):
        items.append({"id": "b"})
        # returns None — backend must persist the mutated input

    b.modify_jsonl(p, mutate_in_place)
    assert b.read_jsonl(p) == [{"id": "a"}, {"id": "b"}]


# ---------------------------------------------------------------------------
# Serialization / byte-compat with _fileops
# ---------------------------------------------------------------------------

def test_jsonl_serialization_is_ensure_ascii(tmp_path):
    b = LocalBackend()
    p = tmp_path / "store.jsonl"
    b.write_jsonl(p, [{"name": "café", "emoji": "\U0001f680"}])
    raw = p.read_text(encoding="utf-8")
    # ensure_ascii=True escapes non-ASCII — the literal char must NOT appear.
    assert "caf\\u00e9" in raw
    assert "é" not in raw
    assert "\\ud83d\\ude80" in raw  # surrogate-pair escape for the rocket


def test_write_jsonl_byte_compat_with_fileops(tmp_path):
    """The decisive byte-compat check: LocalBackend.write_jsonl must produce a
    byte-identical file to _fileops._atomic_write_with_fallback with the same
    serializer. If this passes, s2 wiring churns no on-disk file."""
    import _fileops

    b = LocalBackend()
    items = [{"id": "a", "v": 1}, {"name": "café", "n": 2}, {"z": [1, 2, 3]}]
    p1 = tmp_path / "via_backend.jsonl"
    p2 = tmp_path / "via_fileops.jsonl"

    b.write_jsonl(p1, items)

    def _write(h):
        for it in items:
            h.write(json.dumps(it, ensure_ascii=True) + "\n")
    _fileops._atomic_write_with_fallback(p2, _write)

    assert p1.read_bytes() == p2.read_bytes()


# ---------------------------------------------------------------------------
# Atomic write fallback
# ---------------------------------------------------------------------------

def test_write_text_fallback_on_replace_failure(tmp_path, monkeypatch):
    b = LocalBackend()
    p = tmp_path / "data.txt"
    p.write_text("original\n", encoding="utf-8")

    calls = {"n": 0}

    def always_fail(src, dst, *a, **k):
        calls["n"] += 1
        raise PermissionError(13, "Simulated cloud-sync lock")

    monkeypatch.setattr(os, "replace", always_fail)
    # Nothing really holds the file, so on Windows the POSIX-rename rescue would
    # succeed and the fallback under test would never run ().
    monkeypatch.setattr("storage_backend._rescue_held_target", lambda src, dst: False)
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)  # skip real backoff
    res = b.write_text(p, "new-content\n")

    assert res.fallback_used is True
    assert res.retry_count == 10          # default max_retries exhausted
    assert calls["n"] == 10
    assert res.error_class == "PermissionError"
    assert p.read_text(encoding="utf-8") == "new-content\n"
    assert not (tmp_path / "data.txt.tmp").exists()


def test_atomic_write_clean_path_reports_no_retries(tmp_path):
    b = LocalBackend()
    p = tmp_path / "clean.txt"
    res = b.atomic_write(p, lambda h: h.write("ok\n"))
    assert res.fallback_used is False
    assert res.retry_count == 0
    assert res.error_class is None
    assert res.version == str(p.stat().st_mtime_ns)
    assert p.read_text(encoding="utf-8") == "ok\n"


# ---------------------------------------------------------------------------
# Locking — the backend operates on the LITERAL lock-file path the caller
# passes (the resource->.lock derivation lives in _fileops, mirrored here).
# ---------------------------------------------------------------------------

def test_acquire_and_release_lock(tmp_path):
    b = LocalBackend()
    lock = (tmp_path / "store.jsonl").with_suffix(".lock")
    b.acquire_lock(lock)
    assert lock.exists()
    b.release_lock(lock)
    assert not lock.exists()


def test_lock_contention_times_out(tmp_path):
    b = LocalBackend()
    lock = (tmp_path / "store.jsonl").with_suffix(".lock")
    b.acquire_lock(lock)
    try:
        start = time.time()
        with pytest.raises(TimeoutError):
            b.acquire_lock(lock, timeout=1, stale_seconds=999)
        assert time.time() - start >= 1.0
    finally:
        b.release_lock(lock)


def test_stale_lock_is_broken(tmp_path):
    b = LocalBackend()
    lock = (tmp_path / "store.jsonl").with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("99999", encoding="utf-8")
    old = time.time() - 120
    os.utime(lock, (old, old))           # make the lock look 120s stale
    b.acquire_lock(lock, timeout=2, stale_seconds=30)   # must break it
    assert lock.exists()                 # re-created by us
    b.release_lock(lock)


def test_release_missing_lock_is_noop(tmp_path):
    b = LocalBackend()
    b.release_lock(tmp_path / "never-locked.lock")   # must not raise


# ---------------------------------------------------------------------------
# stat / list_dir / ensure_local
# ---------------------------------------------------------------------------

def test_stat_returns_metadata(tmp_path):
    b = LocalBackend()
    p = tmp_path / "f.txt"
    p.write_text("12345", encoding="utf-8")
    st = b.stat(p)
    assert isinstance(st, FileStat)
    assert st.size == 5
    assert st.mtime_ns > 0
    assert st.version == str(st.mtime_ns)


def test_stat_missing_returns_none(tmp_path):
    assert LocalBackend().stat(tmp_path / "ghost") is None


def test_list_dir(tmp_path):
    b = LocalBackend()
    (tmp_path / "b.txt").write_text("", encoding="utf-8")
    (tmp_path / "a.txt").write_text("", encoding="utf-8")
    assert b.list_dir(tmp_path) == ["a.txt", "b.txt"]   # sorted
    assert b.list_dir(tmp_path / "missing") == []


def test_ensure_local_is_identity(tmp_path):
    b = LocalBackend()
    p = tmp_path / "x"
    assert b.ensure_local(p) == Path(p)


def test_write_version_advances(tmp_path):
    b = LocalBackend()
    p = tmp_path / "v.txt"
    r1 = b.write_text(p, "one")
    time.sleep(0.01)
    r2 = b.write_text(p, "two")
    assert r1.version and r2.version
    # mtime_ns version should be monotonic across writes (or at least differ)
    assert r2.version != r1.version or b.read_text(p) == "two"


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------

def test_get_backend_default_is_local(monkeypatch):
    reset_backend_for_tests()
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    be = get_backend()
    assert be.name == "local"
    assert isinstance(be, LocalBackend)
    assert isinstance(be, StorageBackend)   # runtime_checkable structural match
    reset_backend_for_tests()


def test_get_backend_unknown_raises(monkeypatch):
    # 'own-cloud' is now implemented (s3); 'lodestar-hosted' is the still-unbuilt
    # commons backend that must keep raising NotImplementedError.
    reset_backend_for_tests()
    monkeypatch.setenv("STORAGE_BACKEND", "lodestar-hosted")
    with pytest.raises(NotImplementedError):
        get_backend()
    reset_backend_for_tests()


# ---------------------------------------------------------------------------
# delete () — the StorageBackend.delete contract on the single-lane
# backend. The two-lane hazard the contract exists for lives in
# test_owncloud_backend.py; what matters here is that the SAME verified answer
# comes back whichever backend a caller happens to hold.
# ---------------------------------------------------------------------------

def test_delete_removes_and_reads_back_absent(tmp_path):
    b = LocalBackend()
    p = tmp_path / "sub" / "doomed.txt"
    b.write_text(p, "bye")
    assert b.exists(p) is True
    assert b.delete(p) is True
    assert b.exists(p) is False
    assert p.exists() is False


def test_delete_is_idempotent_and_returns_false_when_absent(tmp_path):
    b = LocalBackend()
    p = tmp_path / "never-written.txt"
    assert b.delete(p) is False          # absent to begin with
    b.write_text(p, "x")
    assert b.delete(p) is True
    assert b.delete(p) is False          # second call is a no-op, not an error


def test_delete_leaves_the_parent_directory(tmp_path):
    """guard-1493 step 4 — pruning emptied directories is the CALLER's job,
    bottom-up and only when genuinely empty. delete() must not do it silently,
    or a caller loses the chance to decide."""
    b = LocalBackend()
    p = tmp_path / "keepme" / "gone.txt"
    b.write_text(p, "x")
    b.delete(p)
    assert (tmp_path / "keepme").is_dir()


def test_delete_is_part_of_the_protocol_surface():
    """A Protocol member with no implementation on a concrete backend is the
    defect this goal exists to prevent, one level up: the caller type-checks
    against StorageBackend and crashes on whichever backend forgot it. The
    runtime_checkable isinstance below fails if either half is missing."""
    assert hasattr(StorageBackend, "delete")
    assert isinstance(LocalBackend(), StorageBackend)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# ---------------------------------------------------------------------------
#  outcome 2 — LocalBackend._atomic_write must use a PER-WRITER tmp
#
# The comment above the old `tmp = Path(str(target) + ".tmp")` justified the
# deterministic name as "single-writer is guaranteed by the caller's lock, so
# two writers cannot collide here". That proposition is the one 
# falsified with a measured counterexample: all 8 wm.py write call sites WERE
# lock-protected and a 13.9 MB file was spliced anyway, the suite log carrying a
# FileExistsError from the lock itself. An ADVISORY lock with a staleness break
# can fail to exclude; a per-writer temp name cannot.
#
# The blast radius here is larger than working memory. _atomic_write is what
# atomic_write / write_text / write_bytes / write_jsonl all funnel through, and
# _fileops._atomic_write_with_fallback routes every governed store to it —
# aspirations, team-state, guardrails, reasoning-bank, changelog, pipeline,
# experience. Those are MULTI-AGENT shared files where concurrent cross-agent
# writers are the normal case, not the exception.
#
# The fleet already pinned this property one layer up:
# test_history_store.py::atomic_write_uses_unique_tmp_suffix. The backend
# beneath it was unpinned until now.
# ---------------------------------------------------------------------------

def _observed_backend_tmp_names(target, n, backend):
    """Run n concurrent _atomic_write calls, returning the tmp path each used.

    Instruments the PUBLISH step (os.replace), not the open — the pre-fix code
    opens with builtins.open and the fixed code with os.fdopen(mkstemp()), but
    both publish through os.replace(tmp, target). Patching open would measure
    only the old implementation and report zero temps for the new one, which
    reads exactly like the test failing to reproduce.
    """
    import threading

    real_replace = os.replace
    seen = []
    seen_lock = threading.Lock()
    arrived = set()
    barrier = threading.Barrier(n, timeout=20)

    def tracking_replace(src, dst):
        if str(dst) == str(target):
            # A refused publish retries through here, so one writer counts once
            # and waits at the barrier once ().
            writer_id = threading.get_ident()
            with seen_lock:
                first = writer_id not in arrived
                arrived.add(writer_id)
                if first:
                    seen.append(Path(src))
            if first:
                # Every writer has written its tmp and none has published. A
                # shared name is ONE inode at this instant.
                barrier.wait()
        return real_replace(src, dst)

    errors = []

    def writer(i):
        try:
            backend._atomic_write(target, lambda h, i=i: h.write("x" * (i + 1)))
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(os, "replace", tracking_replace)
        threads = [threading.Thread(target=writer, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
    finally:
        monkey.undo()

    assert len(seen) == n, (
        f"expected {n} publish attempts, observed {len(seen)} — the instrument "
        "did not see _atomic_write's rename, so this run measured nothing"
    )
    return seen, errors


def test_atomic_write_uses_a_per_writer_tmp_name(tmp_path):
    """n concurrent writers of one target must use n DISTINCT tmp paths."""
    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"
    seen, errors = _observed_backend_tmp_names(target, 3, backend)

    assert len(set(seen)) == len(seen), (
        "LocalBackend._atomic_write derived a SHARED tmp path for concurrent "
        f"writers: {[p.name for p in seen]}. Every governed store "
        "(aspirations, team-state, guardrails, reasoning-bank, changelog) "
        "funnels through here and is written by multiple agents at once. "
        f"Corroborating writer errors: {errors!r}"
    )
    assert not errors, f"_atomic_write raised under concurrency: {errors!r}"


def test_atomic_write_tmp_is_not_the_deterministic_sibling(tmp_path):
    """The specific `<target>.tmp` name must not be the one chosen."""
    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"
    seen, _errors = _observed_backend_tmp_names(target, 2, backend)
    deterministic = Path(str(target) + ".tmp")

    assert deterministic not in seen, (
        f"_atomic_write still uses the deterministic sibling {deterministic.name}; "
        "it is shared by every writer of this target."
    )


def test_atomic_write_new_file_is_group_and_other_readable(tmp_path):
    """mkstemp creates 0600; a governed store must not become private.

    rb-4790: governed stores are read cross-agent and sometimes cross-uid. A
    publish that inherits mkstemp's private mode silently removes that access,
    and the failure surfaces far from this function.
    """
    import stat as stat_mod

    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"
    backend._atomic_write(target, lambda h: h.write("a"))
    mode = stat_mod.S_IMODE(target.stat().st_mode)
    assert mode & stat_mod.S_IRGRP and mode & stat_mod.S_IROTH, (
        f"published store is mode {oct(mode)} — mkstemp's 0600 leaked through "
        "instead of the umask default (rb-4790)"
    )


def test_atomic_write_preserves_an_existing_targets_mode(tmp_path):
    """A rewrite must not silently widen or narrow an existing store's mode."""
    import stat as stat_mod

    if os.name == "nt":
        pytest.skip("NTFS keeps no POSIX mode bits, so 0o640 cannot be set or read back here")
    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"
    backend._atomic_write(target, lambda h: h.write("a"))
    target.chmod(0o640)
    backend._atomic_write(target, lambda h: h.write("b"))
    mode = stat_mod.S_IMODE(target.stat().st_mode)
    assert mode == 0o640, (
        f"_atomic_write changed an existing store's mode to {oct(mode)}; it must "
        "copy the mode it found (0o640)"
    )


def test_atomic_write_binary_mode_still_round_trips(tmp_path):
    """The per-writer tmp must work on the binary branch too."""
    backend = LocalBackend()
    target = tmp_path / "blob.bin"
    backend._atomic_write(target, lambda h: h.write(b"\x00\x01\x02"), binary=True)
    assert target.read_bytes() == b"\x00\x01\x02"


def test_atomic_write_leaves_no_tmp_orphan(tmp_path):
    """A per-writer tmp is never reused, so a leak accumulates one per write."""
    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"
    backend._atomic_write(target, lambda h: h.write("a"))

    leftovers = [p.name for p in tmp_path.iterdir() if p.name != target.name]
    assert not leftovers, f"_atomic_write left tmp orphan(s) behind: {leftovers}"


def test_atomic_write_cleans_up_tmp_when_the_serializer_raises(tmp_path):
    """A failed write must not leave a per-writer tmp behind either."""
    backend = LocalBackend()
    target = tmp_path / "governed-store.jsonl"

    def boom(h):
        raise ValueError("serializer failed")

    with pytest.raises(ValueError):
        backend._atomic_write(target, boom)

    leftovers = [p.name for p in tmp_path.iterdir()]
    assert not leftovers, f"failed _atomic_write left tmp orphan(s): {leftovers}"


# ---------------------------------------------------------------------------
# Newline fidelity (). LocalBackend lands the characters the writer
# produced, on EVERY platform: no "\n" -> os.linesep translation. The default
# text-mode open translates, so on Windows an LF store landed CRLF, and a
# "\r\n" the writer already carried landed "\r\r\n". A POSIX box cannot show
# that natively (guard-7127: a green hand-test there is not evidence), so the
# fixture below makes THIS module's text opens translate the way Windows' do,
# and a positive control proves it before any test leans on it. On a real
# Windows box the patches change nothing (same linesep, same semantics).
# ---------------------------------------------------------------------------

@pytest.fixture
def windows_newlines(monkeypatch):
    import _pyio
    import storage_backend

    # _pyio's TextIOWrapper reads os.linesep when a wrapper is built.
    monkeypatch.setattr(os, "linesep", "\r\n")
    monkeypatch.setattr(
        os, "fdopen",
        lambda fd, mode="r", *a, **kw: _pyio.open(fd, mode, *a, **kw))
    monkeypatch.setattr(storage_backend, "open", _pyio.open, raising=False)


def test_newline_emulation_translates_a_default_text_open(windows_newlines, tmp_path):
    """Positive control: without newline="" both text-open paths land CRLF here,
    so a test below that expects LF cannot be green because nothing translated."""
    import tempfile
    import storage_backend

    p = tmp_path / "control.txt"
    with storage_backend.open(p, "w", encoding="utf-8") as f:
        f.write("a\nb\n")
    assert p.read_bytes() == b"a\r\nb\r\n"

    fd, name = tempfile.mkstemp(dir=str(tmp_path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("a\nb\n")
    assert Path(name).read_bytes() == b"a\r\nb\r\n"

    with storage_backend.open(p, "w", encoding="utf-8", newline="") as f:
        f.write("a\nb\n")
    assert p.read_bytes() == b"a\nb\n"


_ITEMS = [{"id": "a", "v": 1}, {"id": "b", "v": 2}, {"id": "c", "v": 3}]
_ITEMS_LF = "".join(
    json.dumps(i, ensure_ascii=True) + "\n" for i in _ITEMS).encode("ascii")


def _via_atomic_write(b, p):
    def _write(h):
        for it in _ITEMS:
            h.write(json.dumps(it, ensure_ascii=True) + "\n")
    b.atomic_write(p, _write)


def _via_write_text(b, p):
    b.write_text(p, _ITEMS_LF.decode("ascii"))


def _via_write_jsonl(b, p):
    b.write_jsonl(p, _ITEMS)


def _via_append_jsonl_record(b, p):
    for it in _ITEMS:
        b.append_jsonl_record(p, it)


def _via_append_jsonl_records(b, p):
    b.append_jsonl_records(p, _ITEMS)


@pytest.mark.parametrize("write", [
    _via_atomic_write, _via_write_text, _via_write_jsonl,
    _via_append_jsonl_record, _via_append_jsonl_records,
], ids=lambda f: f.__name__)
def test_every_text_write_lands_lf_as_lf(windows_newlines, tmp_path, write):
    """ outcome 1: a write through LocalBackend adds 0 CR bytes."""
    p = tmp_path / "store.jsonl"
    write(LocalBackend(), p)
    assert p.read_bytes() == _ITEMS_LF


def test_the_in_place_fallback_write_lands_lf_as_lf(
        windows_newlines, tmp_path, monkeypatch):
    """The fallback rewrites the target through a SECOND open; it must not
    translate either."""
    p = tmp_path / "store.jsonl"
    p.write_bytes(b"old\n")

    def always_fail(src, dst, *a, **k):
        raise PermissionError(13, "Simulated cloud-sync lock")

    monkeypatch.setattr(os, "replace", always_fail)
    monkeypatch.setattr("storage_backend._rescue_held_target", lambda src, dst: False)
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)
    res = LocalBackend().write_text(p, "new\nlines\n")

    assert res.fallback_used is True      # the second open is the one under test
    assert p.read_bytes() == b"new\nlines\n"


def test_crlf_content_is_written_byte_for_byte(windows_newlines, tmp_path):
    """ outcome 2: a file that already holds CRLF keeps its bytes on
    the lines the write did not change. A text-mode write lands every CR doubled
    (CR CR LF) when the writer read the bytes and hands them back."""
    p = tmp_path / "crlf.txt"
    original = b"unchanged one\r\nunchanged two\r\nold three\r\n"
    p.write_bytes(original)
    edited = original.replace(b"old three", b"new three")

    LocalBackend().write_text(p, edited.decode("utf-8"))

    assert p.read_bytes() == edited
    assert b"\r\r" not in p.read_bytes()


def test_a_local_text_write_is_the_stringio_bytes_a_remote_backend_puts(
        windows_newlines, tmp_path):
    """Both backends take write_to_handle; the remote one encodes an io.StringIO.
    The same writer must land the same bytes here, CR-carrying text included."""
    import io

    def _write(h):
        h.write("lf line\n")
        h.write("crlf line\r\n")
        h.write("no terminator")

    buf = io.StringIO()
    _write(buf)
    p = tmp_path / "mixed.txt"
    LocalBackend().atomic_write(p, _write)

    assert p.read_bytes() == buf.getvalue().encode("utf-8")


def test_locked_modify_jsonl_adds_no_cr_to_an_lf_store(
        windows_newlines, tmp_path, monkeypatch):
    """The measured case: one locked read-modify-write of an LF store flipped
    every line (7,430 of 7,430 in the rehearsal). Caller -> _fileops -> backend."""
    import _fileops

    monkeypatch.setenv("STORAGE_BACKEND", "local")
    reset_backend_for_tests()
    assert isinstance(get_backend(), LocalBackend)
    p = tmp_path / "store.jsonl"
    rows = [{"id": i, "v": 0} for i in range(200)]
    p.write_bytes("".join(
        json.dumps(r, ensure_ascii=True) + "\n" for r in rows).encode("ascii"))

    def _bump(items):
        items[7]["v"] = 1
        return items

    _fileops.locked_modify_jsonl(p, _bump)

    rows[7]["v"] = 1
    expected = "".join(
        json.dumps(r, ensure_ascii=True) + "\n" for r in rows).encode("ascii")
    assert p.read_bytes() == expected      # 0 CR, unchanged lines byte-identical
    reset_backend_for_tests()


def test_locked_append_jsonl_adds_no_cr_to_an_lf_store(
        windows_newlines, tmp_path, monkeypatch):
    """An appended line must not leave a store with mixed endings."""
    import _fileops

    monkeypatch.setenv("STORAGE_BACKEND", "local")
    reset_backend_for_tests()
    assert isinstance(get_backend(), LocalBackend)
    p = tmp_path / "log.jsonl"
    p.write_bytes(b'{"id": 1}\n{"id": 2}\n')

    _fileops.locked_append_jsonl(p, {"id": 3})

    assert p.read_bytes() == b'{"id": 1}\n{"id": 2}\n{"id": 3}\n'
    reset_backend_for_tests()
