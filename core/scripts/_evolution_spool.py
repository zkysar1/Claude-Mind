"""Machine-local spool for script_edit evolution rows ().

The PostToolUse evolution-record hook appended each row straight to the shared
stream: one whole-object PUT of a multi-MB file per edit, inside a 15 s hook
budget. When that PUT could not finish (WAN degradation, 2026-09-24,
g-115-10832) the hook was killed and the row was lost for good, because
script_edit has no git backfill.

Now the hook only appends one line to a spool under mind_api/state/ (gitignored,
never synced). flush() rotates the spool aside, appends its rows with ONE locked
batch write, and removes the rotated file only after that write returned. A
failed or killed flush keeps the rows; its retry skips any revision_id the
stream already holds (the identity coordination_merge.merge_evolution_stream
unions on).

Only script_edit is spooled. The completion flow (guard-544) takes the stream's
last line right after a self / program / skill / rule edit, where a spooled row
is not yet, so an older stub would answer for it; those rows are git-backfillable.
The skill stream is still drained, for skill rows spooled before 2026-12-05.

Flushers: the hook itself (detached, once rows have waited a minute), the worker
cycle preamble and iteration-close (evolution-spool-flush.sh).
evolution-complete.py flushes before it calls a revision_id missing, and
evolution-git-sweep.py counts spooled rows as captured.

CLI: _evolution_spool.py flush <world_dir>
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SPOOLED_KINDS = ("script_edit",)
# Streams a flush drains and readers check; skill rows only from before 2026-12-05.
SPOOLED_STREAMS = ("skill-evolution.jsonl", "script-evolution.jsonl")
# The hook starts a background flush once the oldest spooled row is this old, so
# a box with no loop ticks (an assistant session) still drains, and an edit
# burst costs one PUT instead of one per edit.
HOOK_FLUSH_AGE_SECONDS = 60


def _spool_root() -> Path:
    override = os.environ.get("EVOLUTION_SPOOL_DIR")
    if override:
        return Path(override)
    root = os.environ.get("PROJECT_ROOT") or str(Path(__file__).resolve().parents[2])
    return Path(root) / "mind_api" / "state" / "evolution-spool"


def spool_path(stream_path) -> Path:
    """One spool per (world, stream): two worlds on a box never share one."""
    stream_path = Path(stream_path)
    world = os.path.normcase(os.path.realpath(str(stream_path.parent)))
    world_key = hashlib.sha1(world.encode("utf-8")).hexdigest()[:8]
    return _spool_root() / world_key / (stream_path.stem + ".spool.jsonl")


def _flushing_path(spool: Path) -> Path:
    return spool.with_name(spool.name + ".flushing")


def _lock_path(spool: Path) -> Path:
    return spool.with_name(spool.name + ".lock")


def _append_lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".append-lock")


def _os_lock(path: Path, wait: bool):
    """An open fd holding an exclusive OS lock on `path`, or None when `wait` is
    False and another holder has it. The OS drops the lock when its holder dies,
    so a slow flush is never taken over and a killed one blocks nobody. The lock
    file is never unlinked: that would let two processes lock two inodes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if os.name == "nt":
            import msvcrt
            # LK_LOCK retries for about 10 s, then raises.
            msvcrt.locking(fd, msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        if wait:
            raise
        return None
    return fd


def _os_unlock(fd) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def _refusal(stream_path, row) -> str | None:
    """Why a direct append would refuse this row (surrogate / owner-PII gates),
    or None. A refused row inside a batch would fail the whole batch forever."""
    from _fileops import _owner_pii_check_append, _validate_no_surrogates

    try:
        _validate_no_surrogates(row, stream_path)
        _owner_pii_check_append(Path(stream_path), (row,), "evolution_spool")
    except ValueError as exc:
        return str(exc)
    return None


def _append_line(path: Path, row) -> None:
    """One O_APPEND write of one JSON line. The leading newline ends a torn
    predecessor, so a writer that died mid-line costs its own row only
    (rb-11203). The append lock serialises writers with each other (Windows
    emulates O_APPEND as seek-then-write) and with flush()'s rename. A short
    write raises, so the caller keeps its sidecar."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = ("\n" + json.dumps(row, ensure_ascii=True) + "\n").encode("ascii")
    lock = _os_lock(_append_lock_path(path), wait=True)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            written = os.write(fd, data)
        finally:
            os.close(fd)
    finally:
        _os_unlock(lock)
    if written != len(data):
        raise OSError(f"short write to {path}: {written} of {len(data)} bytes")


def append(stream_path, entry) -> None:
    """Hot path: no network and no distributed lock. Raises ValueError for a row
    the direct append would have refused, so the caller keeps its sidecar."""
    reason = _refusal(stream_path, entry)
    if reason:
        raise ValueError(reason)
    _append_line(spool_path(stream_path), entry)


def _read_from(path: Path, offset: int) -> tuple:
    """(rows on the complete lines past byte `offset`, the new offset). Torn or
    blank lines are dropped."""
    try:
        with path.open("rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n") + 1
    rows = []
    for line in data[:end].decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows, offset + end


def _read_rows(path: Path) -> list:
    return _read_from(path, 0)[0]


def pending(stream_path) -> list:
    """Rows written on this box that the stream may not hold yet.

    The spool is read BEFORE the rotated file: a flush renames one onto the
    other, so this order sees a row at least once, never zero times. A caller
    that also reads the stream reads this first, for the same reason."""
    spool = spool_path(stream_path)
    newer = _read_rows(spool)
    return _read_rows(_flushing_path(spool)) + newer


def is_pending(world_dir, revision_id) -> bool:
    """True when this box has the row spooled."""
    return any(
        row.get("revision_id") == revision_id
        for name in SPOOLED_STREAMS
        for row in pending(Path(world_dir) / name)
    )


def _stream_revision_ids(stream_path: Path) -> set:
    from _fileops import get_backend

    try:
        raw = get_backend().read_bytes(stream_path, force_fresh=True)
    except FileNotFoundError:
        return set()
    ids = set()
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            rid = json.loads(line).get("revision_id")
        except (ValueError, AttributeError):
            continue
        if rid:
            ids.add(rid)
    return ids


def _drain_one(stream_path: Path, rotated: Path, retry: bool) -> int:
    from _fileops import locked_append_jsonl_many

    landed, offset = 0, 0
    # A hook that opened the spool just before the rename can still write into
    # the rotated file, so read on until it stops growing before unlinking it
    # (gate-firings-flush.py step 7).
    while True:
        rows, offset = _read_from(rotated, offset)
        if not rows:
            break
        if retry:
            # An earlier attempt may have landed before it was killed.
            held = _stream_revision_ids(stream_path)
            rows = [r for r in rows if r.get("revision_id") not in held]
        accepted = []
        for row in rows:
            if _refusal(stream_path, row):
                # Set aside, never deleted: <spool>.rejected stays for a reader.
                _append_line(rotated.with_name(rotated.name[: -len(".flushing")] + ".rejected"), row)
            else:
                accepted.append(row)
        if accepted:
            locked_append_jsonl_many(stream_path, accepted)
            landed += len(accepted)
    rotated.unlink()
    return landed


def flush(stream_path) -> int:
    """Land every spooled row once. Returns the number appended; raises when the
    write fails, leaving the rows on disk for the next flush."""
    stream_path = Path(stream_path)
    spool = spool_path(stream_path)
    rotated = _flushing_path(spool)
    if not spool.exists() and not rotated.exists():
        return 0
    lock = _os_lock(_lock_path(spool), wait=False)  # one flusher per spool
    if lock is None:
        return 0
    try:
        landed = 0
        if rotated.exists():
            landed += _drain_one(stream_path, rotated, retry=True)
        if spool.exists():
            append_lock = _os_lock(_append_lock_path(spool), wait=True)
            try:
                os.replace(str(spool), str(rotated))
            finally:
                _os_unlock(append_lock)
            landed += _drain_one(stream_path, rotated, retry=False)
        return landed
    finally:
        _os_unlock(lock)


def flush_world(world_dir) -> dict:
    """Flush both spooled streams of a world; one stream's failure never blocks
    the other."""
    result = {}
    for name in SPOOLED_STREAMS:
        try:
            result[name] = flush(Path(world_dir) / name)
        except Exception as exc:  # rows stay spooled
            result[name] = f"error: {type(exc).__name__}: {exc}"[:200]
    return result


def flush_until_landed(world_dir, revision_id, wait_seconds=60):
    """Flush until this box no longer spools `revision_id`, waiting out a flush
    another process is running. Returns None once it left the spool, else why it
    is still there. A failed write ends the wait."""
    deadline = time.monotonic() + wait_seconds
    while True:
        result = flush_world(world_dir)
        if not is_pending(world_dir, revision_id):
            return None
        errors = [v for v in result.values() if isinstance(v, str)]
        if errors:
            return errors[0]
        if time.monotonic() >= deadline:
            return f"another flush still held the spool after {wait_seconds} s"
        time.sleep(1)


def _oldest_age_seconds(stream_path) -> float:
    spool = spool_path(stream_path)
    for path in (_flushing_path(spool), spool):
        for row in _read_rows(path):  # a torn line costs its row, not the age
            try:
                then = datetime.strptime(str(row.get("ts"))[:19], "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                continue
            # Same clock as the writer: row ts is datetime.now() in the hook.
            return (datetime.now() - then).total_seconds()
    return 0.0


def _flush_running(spool: Path) -> bool:
    lock = _os_lock(_lock_path(spool), wait=False)
    if lock is None:
        return True
    _os_unlock(lock)
    return False


def maybe_flush_in_background(world_dir, stream_path, agent=None) -> bool:
    """Called by the hook after append(): start a detached flush once rows have
    waited long enough. The hook never waits on it."""
    if _oldest_age_seconds(stream_path) < HOOK_FLUSH_AGE_SECONDS:
        return False
    if _flush_running(spool_path(stream_path)):
        return False
    env = dict(os.environ)
    if agent:
        env.setdefault("MIND_AGENT", agent)
    # Windows ignores start_new_session (the _shared_tick.py spawn shape).
    detach = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
              if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "flush", str(world_dir)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        close_fds=True,
        **detach,
    )
    return True


def main(argv) -> int:
    if len(argv) != 2 or argv[0] != "flush":
        print("usage: _evolution_spool.py flush <world_dir>", file=sys.stderr)
        return 2
    result = flush_world(argv[1])
    print(json.dumps(result))
    return 1 if any(isinstance(v, str) for v in result.values()) else 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main(sys.argv[1:]))
