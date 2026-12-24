"""Pluggable storage backend seam (remote-storage cutover — step s1).

The single low-level I/O + locking + record-store abstraction that ``_fileops``
and the daemon endpoints will route through once the cloud cutover lands. This
module is ADDITIVE in s1: nothing imports it yet. The later steps wire it in:

  - s2: ``_fileops`` low-level ops (``acquire_lock``, ``_atomic_write_with_fallback``,
    raw ``open``) are replaced by calls to the active backend. The transient
    duplication between this file and ``_fileops`` collapses at that point.
  - s3: ``OwnCloudBackend`` (a remote object store for whole-file stores + a
    remote record store for the per-goal aspirations table + a remote lock
    table) and the public-commons HTTP backend seam are added.

Design (see ``mind_api/docs/lodestar-own-cloud-architecture.md`` s0 decisions):

  * The backend takes ABSOLUTE filesystem paths (``str | os.PathLike``) — the
    same path type ``_fileops`` uses today — so the s2 wiring is a drop-in.
    Cloud backends map an absolute path to ``(base_dir, relative key)``
    internally via the same ``resolve_base_dir`` logic ``_fileops`` already has.
  * ``read_text``/``read_bytes`` return content; ``ensure_local`` returns a real
    local ``Path`` (needed by ``retrieve.py``'s module-global swap and the mtime
    caches). Cloud backends implement ``ensure_local`` by materialising the
    object to a local cache file. ``read_*`` carries ``force_fresh`` so a read
    INSIDE a write-lock can bypass a cloud read cache (the "lock acquisition
    implies cache invalidation" invariant that closes the lost-update window).
  * The record-level JSONL methods (``read_jsonl``/``write_jsonl``/
    ``append_jsonl_record``/``modify_jsonl``) are the bridge between whole-file
    backends (Local, a remote object store) and per-record backends (a remote
    record store for the hot aspirations store). ``LocalBackend`` implements
    them via whole-file I/O,
    byte-identical to ``_fileops`` today: ``json.dumps(item, ensure_ascii=True)
    + "\\n"`` per record, written with ``newline=""`` so no OS newline
    translation applies: the bytes on disk are the characters written, LF on
    every platform (g-115-15299; ``OwnCloudBackend`` gets the same bytes by
    encoding an ``io.StringIO``).

``LocalBackend`` reimplements the low-level ops self-contained (it does NOT
import ``_fileops``) to avoid an import cycle — ``_fileops`` imports THIS module
in s2. The retry/fallback numbers mirror ``_fileops._atomic_write_with_fallback``
(g-285-03) and the lock algorithm mirrors ``_fileops.acquire_lock``; both are
kept in sync until s2 collapses the duplication. History snapshots, changelog
append, surrogate validation, and JSONL post-write recovery remain orchestration
in ``_fileops`` — the backend is the raw storage layer beneath them.
"""
from __future__ import annotations

import contextvars
import json
import os
import random
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import (Callable, List, NamedTuple, Optional, Protocol, Union,
                    runtime_checkable)

PathLike = Union[str, os.PathLike]


# ---------------------------------------------------------------------------
# Multi-tenant customer dimension (T-b/T-c, )
# ---------------------------------------------------------------------------
# The unit of isolation/billing is the CUSTOMER (the daemon's ctx.tenant); an
# env-id is a world WITHIN a customer. OwnCloudBackend prepends a leading
# ``<customer>/`` segment to every storage key so one shared bucket/table
# isolates many customers by key-prefix (+ IAM prefix-conditions, owner-gated).
#
# customer == "default" (the single-tenant baseline this deployment runs today)
# yields NO customer segment, so keys are BYTE-IDENTICAL to the legacy
# env-id-only scheme — the live data needs no move (back-compat invariant).
#
# Lives HERE (the cloud-SDK-free abstract seam), not in owncloud_backend, so the
# daemon (server.py) can set/reset it per request WITHOUT importing the cloud
# backend — server.py must stay importable on a LocalBackend-only host. Held in
# a ``contextvars.ContextVar`` (NOT a singleton attr) so concurrent requests for
# distinct customers each observe their own value with zero key bleed; contextvars
# propagate across both threads and asyncio tasks. LocalBackend ignores it (one
# local tree); only OwnCloudBackend consults it.
_DEFAULT_CUSTOMER = "default"
_current_customer: "contextvars.ContextVar[str]" = contextvars.ContextVar(
    "ayoai_storage_customer", default=_DEFAULT_CUSTOMER)


def set_customer(customer: Optional[str]) -> "contextvars.Token":
    """Set the active customer for the current context (the daemon request
    handler). Returns a token for :func:`reset_customer` in a ``finally``. A
    falsy/blank value resets to the default (single-tenant) baseline. A value
    containing ``/`` is rejected — it would corrupt key-prefix segmentation and
    could escape the customer's IAM-conditioned prefix."""
    c = (customer or _DEFAULT_CUSTOMER).strip().strip("/")
    if not c:
        c = _DEFAULT_CUSTOMER
    if "/" in c:
        raise ValueError(f"customer {customer!r} must not contain '/'")
    return _current_customer.set(c)


def reset_customer(token: "contextvars.Token") -> None:
    """Restore the customer the context held before the matching set_customer."""
    _current_customer.reset(token)


def current_customer() -> str:
    """The customer active in the current context (the default baseline if unset
    — i.e. every CLI invocation and every single-tenant request)."""
    return _current_customer.get()


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------

class FileStat:
    """Backend-neutral file metadata.

    ``version`` is the optimistic-concurrency token: ``str(st_mtime_ns)`` for
    the local backend, an object version token (ETag) for a remote backend. ``mtime_ns`` is 0 for
    non-filesystem backends (callers that special-case mtime must tolerate 0).

    ``plain_md5`` (g-358-11) is the writer-recorded md5 of the PLAINTEXT
    content for a remote object stored transport-encoded (gzip), read from
    object metadata; None for plain objects and for the local backend. When a
    remote object is encoded its ``version`` (ETag) digests the COMPRESSED
    bytes, so "is local byte-identical to remote?" must compare against
    ``plain_md5`` — see ``_owncloud_codec.content_matches``. ``size`` is the
    stored (possibly compressed) size for a remote backend.
    """

    __slots__ = ("version", "size", "mtime_ns", "plain_md5")

    def __init__(self, version: str, size: int, mtime_ns: int = 0,
                 plain_md5=None):
        self.version = version
        self.size = size
        self.mtime_ns = mtime_ns
        self.plain_md5 = plain_md5

    def __repr__(self) -> str:
        return (f"FileStat(version={self.version!r}, size={self.size}, "
                f"mtime_ns={self.mtime_ns}, plain_md5={self.plain_md5!r})")


class WriteResult:
    """Result of a write. ``version`` is the post-write concurrency token
    (``str(st_mtime_ns)`` locally). ``fallback_used`` is True when the atomic
    ``os.replace`` path was exhausted and the in-place rewrite fired.
    ``retry_count`` / ``wall_clock_ms`` / ``error_class`` / ``error_msg`` carry
    the contention data ``_fileops`` records as telemetry — it no longer owns
    the retry loop, so the backend reports what happened for it to log."""

    __slots__ = ("version", "fallback_used", "retry_count", "wall_clock_ms",
                 "error_class", "error_msg")

    def __init__(self, version: str = "", fallback_used: bool = False,
                 retry_count: int = 0, wall_clock_ms: int = 0,
                 error_class: Optional[str] = None, error_msg: str = ""):
        self.version = version
        self.fallback_used = fallback_used
        self.retry_count = retry_count
        self.wall_clock_ms = wall_clock_ms
        self.error_class = error_class
        self.error_msg = error_msg

    def __repr__(self) -> str:
        return (f"WriteResult(version={self.version!r}, "
                f"fallback_used={self.fallback_used}, "
                f"retry_count={self.retry_count})")


class ReplaceOutcome(NamedTuple):
    """What replace_with_retry did. ``retry_count`` is the number of failed
    attempts before success, or ``max_retries`` when exhausted; ``last_err`` is
    the most recent retried error (None on a clean first attempt)."""
    ok: bool
    retry_count: int
    wall_clock_ms: int
    last_err: Optional[BaseException]


# ---------------------------------------------------------------------------
# Windows: rescue a replace that a holder blocks ()
# ---------------------------------------------------------------------------
# os.replace is MoveFileExW, which fails with WinError 5 while ANY handle to the
# target is open, even a handle opened WITH FILE_SHARE_DELETE. A POSIX-semantics
# rename (SetFileInformationByHandle, class FileRenameInfoEx, flags
# replace-if-exists | POSIX semantics) unlinks the target's name at once and
# succeeds whenever every holder opened with FILE_SHARE_DELETE; each holder keeps
# reading the old bytes. The  probe on a Windows box, 20 trials per
# cell: with a Git-Bash `tail -f` or a CreateFileW share-all handle on the
# target, os.replace 0/20 and this rename 20/20. A Python open() holder (no
# delete sharing) blocks both, so the retry schedule in replace_with_retry stays.
# The names below keep their Win32 spelling so a grep for them finds this block
# and no other.
_FileRenameInfoEx = 22
_FILE_RENAME_FLAG_REPLACE_IF_EXISTS = 0x1
_FILE_RENAME_FLAG_POSIX_SEMANTICS = 0x2
_DELETE = 0x00010000
_FILE_READ_ATTRIBUTES = 0x0080
_FILE_SHARE_ALL = 0x7                       # read | write | delete
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000  # rename a link itself, as os.replace does
_INVALID_HANDLE_VALUE = (1 << (8 * struct.calcsize("P"))) - 1
_win32_dll = None


def _win32():
    """kernel32 with the three prototypes this module calls, declared once. Lazy:
    ctypes costs import time in every CLI, and only a held target needs it. The
    prototypes are load-bearing on a 64-bit process, where ctypes' default int
    return would truncate a handle."""
    global _win32_dll
    if _win32_dll is None:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ptr, dword = ctypes.c_void_p, ctypes.c_uint32
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, dword, dword, ptr, dword,
                                    dword, ptr]
        k32.CreateFileW.restype = ptr
        k32.SetFileInformationByHandle.argtypes = [ptr, ctypes.c_int, ptr, dword]
        k32.SetFileInformationByHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ptr]
        k32.CloseHandle.restype = ctypes.c_int
        _win32_dll = k32  # published only once every prototype is set
    return _win32_dll


def _rename_info_ex(dst: str) -> bytes:
    """The FILE_RENAME_INFO buffer for ``FileRenameInfoEx``: Flags, RootDirectory
    (NULL, so ``dst`` must be absolute), FileNameLength in BYTES with no
    terminator, then the UTF-16-LE name. Native alignment puts the name at byte
    20 in a 64-bit process and byte 12 in a 32-bit one, as the C struct does.
    Four NULs close it: the terminator, plus the two bytes the C struct pads
    after FileName[1]. The buffer is then exactly ``sizeof(FILE_RENAME_INFO) +
    FileNameLength``, the size a C caller passes."""
    name = dst.encode("utf-16-le", "surrogatepass")
    flags = _FILE_RENAME_FLAG_REPLACE_IF_EXISTS | _FILE_RENAME_FLAG_POSIX_SEMANTICS
    return struct.pack("@IPI", flags, 0, len(name)) + name + b"\0\0\0\0"


def _nt_posix_rename(src: str, dst: str) -> None:
    """Rename ``src`` over ``dst`` with POSIX semantics. Windows only.

    Returns None when the rename happened. Every failure is an exception, so
    success can never be read out of a zero error code: OSError (with winerror)
    when Windows refuses, anything else for a defect in this layer.
    """
    import ctypes
    k32 = _win32()
    # DELETE is the access a rename needs on the source handle; the share mask
    # lets other holders of the same file coexist with this handle.
    handle = k32.CreateFileW(
        src, _DELETE | _FILE_READ_ATTRIBUTES, _FILE_SHARE_ALL, None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT, None)
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = _rename_info_ex(os.path.abspath(dst))
        if not k32.SetFileInformationByHandle(handle, _FileRenameInfoEx, buf,
                                              len(buf)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)


def _rescue_held_target(src: str, dst: str) -> bool:
    """True when a POSIX-semantics rename moved ``src`` over ``dst``. Windows only.

    Never raises. A refusal from Windows is the ordinary "a holder did not share
    delete" outcome, and os.replace has just reported that same blockage. Any
    other exception is a defect in this layer: it is printed, and the caller is
    still left exactly where os.replace left it, so a broken rescue is never
    worse than no rescue.
    """
    if os.name != "nt":
        return False
    try:
        _nt_posix_rename(src, dst)
    except OSError:
        return False
    except Exception as e:
        try:
            print(f"_atomic_write posix-rename defect: {type(e).__name__}: {e} "
                  f"target={Path(dst).name}", file=sys.stderr)
        except Exception:
            pass  # a dead stderr must not turn a rescue defect into a raise
        return False
    return True


def replace_with_retry(src: PathLike, dst: PathLike, *, max_retries: int = 10,
                       retry_on: tuple = (OSError,)) -> ReplaceOutcome:
    """``os.replace(src, dst)`` under the shared contention schedule ():
    exponential backoff + jitter, cap 5 s per wait, ~16.7 s total at the
    default 10 attempts, with a stderr line per retry.

    The ONE copy of the retry numbers (guard-472). LocalBackend._atomic_write
    and the own-cloud local-mirror writers (owncloud_backend._atomic_write_local,
    owncloud_sync's runtime-file writer) all call this; each caller decides what
    exhaustion means. LocalBackend falls back to an in-place rewrite. The mirror
    writers raise instead, because a mirror write must stay atomic (g-115-6054).

    Why the mirror writers need it (g-115-7257): on Windows os.replace raises
    PermissionError [WinError 5] while another handle holds the target open, and
    any concurrent reader is such a handle, so an atomic replace stops being
    prompt. POSIX never fails this way.

    On Windows a failed attempt gets one rescue before it counts (g-115-13641): a
    POSIX-semantics rename of src over dst. It succeeds when every holder opened
    the target with FILE_SHARE_DELETE (a Git-Bash tail, a search process left
    running after its parent was killed), so such a holder no longer costs the
    ~17 s of retries. A holder that did not share delete still blocks both calls
    (Python's open() never passes that flag) and the retries run as before.

    An error outside ``retry_on`` propagates at once. An error inside it is
    never raised: it is returned in ``last_err`` for the caller to act on. That
    error is always os.replace's own, rescue or not.
    """
    last_err = None
    start_ms = time.monotonic() * 1000.0
    for attempt in range(max_retries):
        try:
            try:
                os.replace(str(src), str(dst))
            except PermissionError:
                # DO-NOT-TOUCH (, rb-720). The rescue runs only AFTER
                # os.replace failed, never instead of it: the POSIX rename costs
                # more when nothing holds the target (p50 1.74 vs 1.50 ms, p95
                # 18.1 vs 14.0 ms, N=200, the goal's measurement) and every write
                # would pay that, and a defect in it would then break every write
                # instead of only the ones that were failing anyway. The error a
                # refused rescue leaves is os.replace's own, so the caller's
                # retry_on matches exactly as before; no Win32 code is mapped to
                # an exception here. There is no process-wide "API unsupported"
                # memo either: the rescue only runs on an attempt that is about to
                # sleep >= 50 ms, so a volume without the API costs one failed
                # open and ioctl per attempt, and a memo would also be wrong for
                # a process that writes to two volumes. ReplaceFileW is no
                # substitute (rb-806).
                if not _rescue_held_target(str(src), str(dst)):
                    raise
            return ReplaceOutcome(True, attempt,
                                  int(time.monotonic() * 1000.0 - start_ms),
                                  last_err)
        except retry_on as e:
            last_err = e
            if attempt == max_retries - 1:
                break
            wait = min(0.05 * (2 ** attempt) + random.uniform(0, 0.1), 5.0)
            print(f"_atomic_write retry {attempt + 1}/{max_retries}: {e} "
                  f"(waiting {wait:.2f}s) target={Path(dst).name}",
                  file=sys.stderr)
            time.sleep(wait)
    return ReplaceOutcome(False, max_retries,
                          int(time.monotonic() * 1000.0 - start_ms), last_err)


# ---------------------------------------------------------------------------
# The protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class StorageBackend(Protocol):
    """Every backend resolves an absolute filesystem path to its own coordinate
    space. ``name`` identifies the backend for diagnostics and telemetry."""

    name: str

    #: The exception type a write may raise when an optimistic-concurrency
    #: fence (e.g. an S3 If-Match) rejects the PUT because the object moved
    #: since the in-lock read. Callers catch this to re-run the
    #: read-modify-write. Backends that cannot conflict (LocalBackend) set it
    #: to an empty tuple so ``except backend.conflict_error`` matches nothing.
    conflict_error: "type[BaseException] | tuple[type[BaseException], ...]"
    #:  twin of conflict_error for the STRUCTURAL non-ownership case.
    #: Empty tuple on backends that cannot raise it, so
    #: ``except backend.no_claim_error`` / isinstance matches nothing there.
    no_claim_error: "type[BaseException] | tuple[type[BaseException], ...]" = ()

    # --- reads -------------------------------------------------------------
    def read_bytes(self, path: PathLike, *, force_fresh: bool = False) -> bytes: ...
    def read_text(self, path: PathLike, encoding: str = "utf-8",
                  *, force_fresh: bool = False) -> str: ...
    # Pure read of the STORE's current content, straight to memory — never
    # mutates the local mirror (no download-into-cache, no fence/cache-stamp
    # updates) and never falls back to local bytes when local and store have
    # both diverged. This is the diagnostic-read primitive: read_* with
    # force_fresh routes through the cache-refresh path, which on a remote
    # backend WRITES the fetched object into the local cache (the rb-3128
    # read-side clobber) and in the both-diverged no_clobber state returns
    # the LOCAL content. Raises FileNotFoundError when absent in the store.
    def read_authoritative_bytes(self, path: PathLike) -> bytes: ...
    def exists(self, path: PathLike) -> bool: ...
    def stat(self, path: PathLike) -> Optional[FileStat]: ...
    def list_dir(self, path: PathLike) -> List[str]: ...
    def ensure_local(self, path: PathLike) -> Path: ...
    # Force the local cache current with the remote source-of-truth WITHOUT
    # reading the content (a true no-op for LocalBackend — the local file IS
    # the truth). Call this after acquiring a lock and before a raw in-lock
    # read, so a read-modify-write starts from the latest remote state. For a
    # remote-only file it materializes the local cache, so the subsequent
    # raw read sees it.
    def refresh(self, path: PathLike) -> None: ...

    # Warm the freshness cache for EVERY object under `path` from a bulk
    # listing, so the reads that follow can skip their per-file remote
    # freshness probe. Purely an optimization with one hard invariant: it may
    # only ever REDUCE remote requests, never change what a read returns. A
    # backend warms an entry only where the listing PROVES the local copy is
    # current; every uncertain case (no local copy, an opaque version token,
    # an encoded object) is left alone so the normal per-file path runs.
    # Returns a stats dict for measurement; callers must treat it as advisory
    # and must never require it to have warmed anything. No-op for
    # LocalBackend, where a read has no per-file remote cost to save.
    def prefetch(self, path: PathLike) -> dict: ...

    # --- writes ------------------------------------------------------------
    def write_text(self, path: PathLike, content: str,
                   encoding: str = "utf-8") -> WriteResult: ...
    def write_bytes(self, path: PathLike, content: bytes) -> WriteResult: ...
    def atomic_write(self, target: PathLike, write_to_handle,
                     *, max_retries: int = 10) -> WriteResult: ...

    # --- deletes -----------------------------------------------------------
    # Remove `path` from EVERY lane this backend owns, then VERIFY it is gone
    # from all of them before returning. On a remote backend that is two
    # independent operations — the store object and the local mirror — and
    # neither implies the other (guard-1493). Each half fails silently in its
    # own direction: a local-only unlink is re-materialized by read-through on
    # the next read, and a store-only delete leaves a file that still reads
    # present on disk. Worse, each single-lane check is TRUTHFUL, so a caller
    # that chains the pair by hand and verifies the lane it happened to call
    # gets a green reading over a surviving file. This method owns the chain
    # and both read-backs, which is what makes that failure unreachable from
    # the outside: callers MUST NOT hand-roll it.
    # Returns True when something was removed, False when the path was already
    # absent from every lane — idempotent, so a second call is a no-op rather
    # than an error. Raises OSError if ANY lane still reports the path present
    # afterwards; it never returns True over a partial delete.
    # NOT an archive, and not a substitute for one. `archive-before-delete.md`
    # still governs the CALLER: enumerate, verify the recovery layers, copy
    # outside the blast radius, verify the copy, and only then call this.
    def delete(self, path: PathLike) -> bool: ...

    # --- locking (operates on the LITERAL lock-file path the caller passes) -
    def acquire_lock(self, lock_path: PathLike, timeout: int = 10,
                     stale_seconds: int = 30) -> None: ...
    def release_lock(self, lock_path: PathLike) -> None: ...

    # --- record-level JSONL (whole-file locally, per-record remotely) ---
    def read_jsonl(self, path: PathLike) -> List[dict]: ...
    def write_jsonl(self, path: PathLike, items: List[dict]) -> WriteResult: ...
    def append_jsonl_record(self, path: PathLike, record: dict) -> WriteResult: ...
    def append_jsonl_records(self, path: PathLike,
                             records: List[dict]) -> WriteResult: ...
    def modify_jsonl(self, path: PathLike,
                     modifier_fn: Callable[[List[dict]], Optional[List[dict]]],
                     *, initial: Optional[List[dict]] = None) -> List[dict]: ...


# ---------------------------------------------------------------------------
# Local filesystem backend
# ---------------------------------------------------------------------------

class LocalBackend:
    """Storage on the local filesystem (disk or a cloud-synced folder). The default backend
    and the only one needed for the 100%-local user — no account, no cloud
    calls. Byte-compatible with ``_fileops`` so s2 can route ``_fileops``
    through it without churning any on-disk file."""

    name = "local"

    #: No optimistic-concurrency fence — a single-filesystem write cannot 412 —
    #: so the conflict type is the empty tuple: ``except backend.conflict_error``
    #: in _fileops' RMW retry then matches nothing and the retry wrapper is a
    #: transparent single pass (zero added I/O on the default local path).
    #: See StorageBackend.conflict_error and OwnCloudBackend.conflict_error.
    conflict_error: tuple = ()
    #: : LocalBackend has no ownership concept — never raises.
    no_claim_error: tuple = ()

    # --- locking: operates on the LITERAL lock-file path the caller passes,
    #     byte-for-byte identical to the legacy _fileops.acquire_lock /
    #     release_lock it replaces. The lock_path = resource.with_suffix(".lock")
    #     derivation stays in _fileops's callers. A cloud backend maps the same
    #     lock_path onto a remote lock-table key. ----------------------------
    @staticmethod
    def _holder_id() -> str:
        """Identity written into the lock file at acquire and compared at
        release (g-115-8536). pid:native-thread-id distinguishes every real
        contender topology — cross-process (script invocations) and
        cross-thread (the daemon's request threads) — and is stable across a
        single acquire→release span. Deliberately NOT a random token: one
        thread cannot occupy two critical sections on the same path at once,
        so pid:tid answers the release-ownership question unambiguously and
        statelessly (no token map to leak or race)."""
        import threading
        return f"{os.getpid()}:{threading.get_native_id()}"

    def acquire_lock(self, lock_path: PathLike, timeout: int = 10,
                     stale_seconds: int = 30) -> None:
        lock_path = Path(lock_path)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        start = time.time()
        refused = None
        while True:
            try:
                # O_CREAT | O_EXCL is atomic create-if-absent. Never replace
                # with exists()+write (TOCTOU race).
                fd = os.open(str(lock_path),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, self._holder_id().encode("utf-8"))
                os.close(fd)
                return
            except (FileExistsError, PermissionError) as e:
                # POSIX surfaces a held lock as FileExistsError; Windows can
                # surface ERROR_SHARING_VIOLATION as PermissionError. Treat
                # both as "held, retry".
                try:
                    age = time.time() - lock_path.stat().st_mtime
                    if age > stale_seconds:
                        # Stale-break instrumentation (): this branch
                        # DESTROYS another writer's mutual exclusion — the holder
                        # still believes it owns the lock, so both proceed and the
                        # loser's read-modify-write silently vanishes (last writer
                        # wins). It fired with ZERO trace until 2026-09-01, which
                        # made the lost-update class unmeasurable from history.
                        # One stderr line on the RARE branch only; the happy path
                        # is untouched, and diagnostics must never break acquisition.
                        try:
                            holder = lock_path.read_text(errors="replace").strip()[:32]
                        except OSError:
                            holder = "?"
                        try:
                            sys.stderr.write(
                                f"[lock-stale-break] path={lock_path} age={age:.1f}s "
                                f"stale_seconds={stale_seconds} holder_pid={holder} "
                                f"breaker_pid={os.getpid()}\n")
                        except Exception:
                            pass
                        lock_path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    # No lock file to wait on. After FileExistsError the holder
                    # released between our create and our stat: retry at once.
                    # After PermissionError the create itself was refused with
                    # nothing there (a read-only runtime dir, a deny-create ACL,
                    # or a Windows delete still pending): wait below. Both pass
                    # the timeout check; a bare `continue` here spun at full CPU
                    # forever on a refused create ().
                    if isinstance(e, PermissionError):
                        refused = e
                    elif time.time() - start <= timeout:
                        continue
                if time.time() - start > timeout:
                    why = f" (create refused: {refused})" if refused else ""
                    raise TimeoutError(f"Could not acquire lock: {lock_path}{why}")
                time.sleep(0.1)

    def release_lock(self, lock_path: PathLike) -> None:
        # Holder-checked release () — the LocalBackend twin of
        # OwnCloudBackend's ConditionExpression="holder = :me". Until
        # 2026-09-01 this was an unconditional unlink, so a stale-broken
        # victim's release DELETED THE THIEF'S LOCK and let a third writer
        # straight in (pinned by test_lock_stale_break_g115_8536.py). The
        # compare-then-unlink below is not atomic, but the residual race
        # requires the lock to be BOTH ours and stale-broken within the
        # microseconds between read and unlink — strictly narrower than the
        # unconditional clobber it replaces. This closes the third-writer
        # door only; the lost-update race itself is still open (remedy gated
        # on measured [lock-stale-break] frequency).
        lock_path = Path(lock_path)
        try:
            content = lock_path.read_text(errors="replace").strip()
        except FileNotFoundError:
            return                  # already released (or broken + released)
        except OSError:
            return                  # unreadable: leak-then-stale-break beats clobber
        if content and content != self._holder_id():
            # VICTIM side: a peer stale-broke us mid-critical-section and now
            # holds the lock. Do NOT delete their lock; our own RMW may
            # already be a lost update. Mirrors owncloud_backend's release
            # cond-fail diagnostic. Legacy bare-pid content (a hold that
            # straddled a code upgrade) also lands here and self-heals via
            # the next stale-break; empty content (holder crashed between
            # create and write) is unattributable and falls through to the
            # unlink, preserving the old cleanup behavior.
            try:
                sys.stderr.write(
                    f"[lock-stale-break] victim=self path={lock_path} "
                    f"held_by={content[:64]} our_id={self._holder_id()} — "
                    f"peer stole the lock mid-work; skipping release, our "
                    f"RMW may be a lost update (g-115-8536)\n")
            except Exception:
                pass
            return
        lock_path.unlink(missing_ok=True)

    # --- reads -------------------------------------------------------------
    def read_bytes(self, path: PathLike, *, force_fresh: bool = False) -> bytes:
        return Path(path).read_bytes()

    def read_text(self, path: PathLike, encoding: str = "utf-8",
                  *, force_fresh: bool = False) -> str:
        return Path(path).read_text(encoding=encoding)

    def read_authoritative_bytes(self, path: PathLike) -> bytes:
        # The local file IS the store — a plain read is already authoritative
        # and mutation-free.
        return Path(path).read_bytes()

    def exists(self, path: PathLike) -> bool:
        return Path(path).exists()

    def stat(self, path: PathLike) -> Optional[FileStat]:
        try:
            st = Path(path).stat()
        except FileNotFoundError:
            return None
        return FileStat(version=str(st.st_mtime_ns), size=st.st_size,
                        mtime_ns=st.st_mtime_ns)

    def list_dir(self, path: PathLike) -> List[str]:
        p = Path(path)
        if not p.exists():
            return []
        return sorted(os.listdir(p))

    def ensure_local(self, path: PathLike) -> Path:
        # The local backend's files already ARE local — identity.
        return Path(path)

    def refresh(self, path: PathLike) -> None:
        # No-op: the local file IS the source of truth, so there is nothing to
        # pull. Importantly this reads NOTHING — callers insert refresh() before
        # an in-lock read, and on the local (default) path that must add zero I/O.
        return None

    def prefetch(self, path: PathLike) -> dict:
        # No-op for the same reason refresh() is: a local read issues no remote
        # freshness probe, so there is no per-file cost for a bulk listing to
        # amortize. Deliberately walks NOTHING — a stat sweep here would add
        # real I/O to the default path to optimize a cost that does not exist.
        # The zero counts are honest ("nothing needed warming"), not a failure.
        return {"backend": "local", "listed": 0, "warmed": 0, "skipped": 0,
                "reason": "local backend — reads have no per-file remote cost"}

    # --- atomic write: byte-for-byte identical to the legacy
    #     _fileops._atomic_write_with_fallback it replaces (tmp-write +
    #     os.replace with the  retry schedule + jitter + stderr
    #     diagnostics + in-place fallback). Telemetry recording and the
    #     post-write JSONL canary stay in _fileops orchestration; this method
    #     returns the contention DATA (retry_count / wall_clock_ms /
    #     fallback_used / error_*) for _fileops to log. write_to_handle is
    #     called once for the tmp write and again on the fallback rewrite, so
    #     it must be idempotent. Does NOT mkdir the parent — the caller does
    #     (matches _fileops; a missing parent must surface, not be silently
    #     created). ----------------------------------------------------------
    @staticmethod
    def _version(target: Path) -> str:
        try:
            return str(target.stat().st_mtime_ns)
        except OSError:
            return ""

    def _atomic_write(self, target: PathLike, write_to_handle, *,
                      binary: bool = False, encoding: str = "utf-8",
                      max_retries: int = 10) -> WriteResult:
        target = Path(target)
        # PER-WRITER tmp name (, porting  D3).
        #
        # This was `Path(str(target) + ".tmp")`, justified as "single-writer is
        # guaranteed by the caller's lock, so two writers cannot collide here."
        # That proposition now has a MEASURED counterexample: all 8 wm.py write
        # call sites were lock-protected and a 13.9 MB file was spliced anyway,
        # the suite log carrying a FileExistsError from the lock itself. The
        # locks here are ADVISORY with a staleness break, so they can fail to
        # exclude; a per-writer name cannot. Every governed store — aspirations,
        # team-state, guardrails, reasoning-bank, changelog, pipeline,
        # experience — funnels through this function, and those are written by
        # several agents at once as the normal case.
        #
        # Mode is copied from the existing target (or defaulted through the
        # umask) because mkstemp creates 0600, which would otherwise silently
        # make a cross-agent store unreadable to a cross-uid reader (rb-4790).
        try:
            file_mode = stat.S_IMODE(target.stat().st_mode)
        except (FileNotFoundError, OSError):
            umask = os.umask(0)
            os.umask(umask)
            file_mode = 0o666 & ~umask
        mode = "wb" if binary else "w"
        # newline="": no OS newline translation. The default (None) turns every
        # "\n" the writer emits into os.linesep, so on Windows an LF store lands
        # CRLF, and a "\r\n" the writer already carries lands "\r\r\n"
        # (, guard-7127, rb-100346). OwnCloudBackend.atomic_write
        # encodes an io.StringIO, so this keeps both backends byte-identical.
        open_kw = {} if binary else {"encoding": encoding, "newline": ""}
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=target.name + ".", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            try:
                f = os.fdopen(fd, mode, **open_kw)
            except BaseException:
                #  DEFECT 2: if fdopen itself raises, the raw mkstemp
                # fd is never reclaimed — reachable because `encoding` is a
                # public parameter (an unknown codec makes fdopen raise
                # LookupError), and in the long-lived ThreadingHTTPServer daemon
                # that is a descriptor leak, not merely a file leak. Reclaim the
                # descriptor, then re-raise into the handler below (unlinks the
                # path; the fd is already closed so unlink is all that remains).
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            try:
                with f:
                    write_to_handle(f)
                os.chmod(tmp, file_mode)
            except BaseException:
                # Never leak a per-writer temp ( DEFECT 1): the
                # sibling port in the same change — wm_write._write_wm — already
                # catches BaseException for this identical cleanup, and its
                # written rationale is the right one: a leaked per-writer temp
                # is not reused and would accumulate one orphan per failed
                # write. KeyboardInterrupt and SystemExit derive from
                # BaseException, not Exception, so `except Exception` here let a
                # Ctrl-C or sys.exit() mid-write leak the temp permanently.
                # Every governed store funnels through this function.
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
        except BaseException:
            # Safety net for anything raised outside the inner handler (e.g.
            # the fdopen branch's own re-raise after closing the fd): the temp
            # must not survive a failed write under any exception class.
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

        retry_start_ms = time.monotonic() * 1000.0
        outcome = replace_with_retry(tmp, target, max_retries=max_retries)
        last_err = outcome.last_err
        if outcome.ok:
            return WriteResult(
                version=self._version(target),
                fallback_used=False,
                retry_count=outcome.retry_count,
                wall_clock_ms=outcome.wall_clock_ms,
                error_class=(type(last_err).__name__ if last_err else None),
                error_msg=(str(last_err) if last_err else ""),
            )

        # Retries exhausted — in-place truncate-rewrite. A cloud-synced folder's
        # reparse point tolerates write-through but can refuse rename; that is
        # the whole reason this fallback exists. Crash-atomicity is sacrificed;
        # the caller's lock + the post-write JSONL canary in _fileops cover it.
        print(f"_atomic_write FALLBACK to in-place rewrite after "
              f"{max_retries} replace attempts: {last_err} target={target.name}",
              file=sys.stderr)
        try:
            with open(target, mode, **open_kw) as live:
                write_to_handle(live)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return WriteResult(
            version=self._version(target),
            fallback_used=True,
            retry_count=max_retries,
            wall_clock_ms=int(time.monotonic() * 1000.0 - retry_start_ms),
            error_class=(type(last_err).__name__ if last_err else None),
            error_msg=str(last_err),
        )

    # --- writes ------------------------------------------------------------
    def atomic_write(self, target: PathLike, write_to_handle, *,
                     max_retries: int = 10) -> WriteResult:
        """Text-mode durable write — the canonical op _fileops routes through.
        ``write_to_handle(handle)`` writes the FULL content; what it writes is
        what lands (``newline=""``: no OS newline translation). The caller is
        responsible for the parent dir and (where needed) the lock."""
        return self._atomic_write(target, write_to_handle, binary=False,
                                  max_retries=max_retries)

    def write_text(self, path: PathLike, content: str,
                   encoding: str = "utf-8") -> WriteResult:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return self._atomic_write(
            p, lambda h: h.write(content), binary=False, encoding=encoding)

    def write_bytes(self, path: PathLike, content: bytes) -> WriteResult:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        return self._atomic_write(p, lambda h: h.write(content), binary=True)

    # --- deletes -----------------------------------------------------------
    def delete(self, path: PathLike) -> bool:
        """Remove the file, then read back that it is gone. See the
        ``StorageBackend.delete`` contract.

        LocalBackend owns exactly ONE lane, so the two-lane hazard the
        contract describes cannot arise here — but the read-back still runs,
        because a caller must get the same verified answer from whichever
        backend it happens to hold. The asymmetry worth knowing is the other
        direction: there is no versioning under this backend, so a local
        delete is FINAL, where a remote backend's store side leaves a delete
        marker with recoverable noncurrent versions behind it.

        Directories are not removed — a caller that empties one prunes it
        itself, bottom-up and only when genuinely empty (guard-1493 step 4)."""
        p = Path(path)
        existed = p.exists()
        if existed:
            p.unlink(missing_ok=True)
        if p.exists():
            raise OSError(f"delete incomplete for {p}: still present locally")
        return existed

    # --- record-level JSONL (whole-file; byte-identical to _fileops) --------
    def read_jsonl(self, path: PathLike) -> List[dict]:
        """Parse a JSONL file into records. Blank lines skipped. This is the
        common-case read; severe-corruption recovery (.history restore) remains
        in ``_fileops.read_jsonl_with_recovery`` and is layered above the
        backend, not duplicated here."""
        p = Path(path)
        if not p.exists():
            return []
        out: List[dict] = []
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out

    @staticmethod
    def _jsonl_text(items: List[dict]) -> str:
        # Exact match for _fileops: ensure_ascii=True, newline-terminated.
        return "".join(json.dumps(it, ensure_ascii=True) + "\n" for it in items)

    def write_jsonl(self, path: PathLike, items: List[dict]) -> WriteResult:
        return self.write_text(path, self._jsonl_text(items))

    def append_jsonl_record(self, path: PathLike, record: dict) -> WriteResult:
        # No retry loop — mirrors _fileops.locked_append_jsonl (retrying an
        # append risks a duplicate record). Caller holds the lock.
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        # newline="": an appended line is LF on every OS (see _atomic_write).
        with open(p, "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(record, ensure_ascii=True) + "\n")
        st = p.stat()
        return WriteResult(version=str(st.st_mtime_ns), fallback_used=False)

    def append_jsonl_records(self, path: PathLike,
                             records: List[dict]) -> WriteResult:
        """Append N records in ONE open(). Byte-identical to N successive
        append_jsonl_record calls — _jsonl_text is the same serialiser
        write_jsonl uses, so each record is its own newline-terminated line.
        That per-line shape is the whole point: guard-5469 measured what
        happens when a LIST reaches a per-record append path (one JSON array
        on one line, valid JSON, wrong shape, no error, and the fleet merge
        crashes on it). Caller holds the lock; no retry loop, same as the
        singular form. Empty list is a no-op that still reports a version."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if records:
            with open(p, "a", encoding="utf-8", newline="") as f:
                f.write(self._jsonl_text(records))
        st = p.stat() if p.exists() else None
        return WriteResult(version=str(st.st_mtime_ns) if st else "0",
                           fallback_used=False)

    def modify_jsonl(self, path: PathLike,
                     modifier_fn: Callable[[List[dict]], Optional[List[dict]]],
                     *, initial: Optional[List[dict]] = None) -> List[dict]:
        """Whole-file read-modify-write. The CALLER is responsible for holding
        the lock across this call (same contract as ``_fileops`` orchestration);
        the backend does not re-acquire it. ``modifier_fn`` may mutate in place
        and return the list, build a new list, or return None (== the input)."""
        p = Path(path)
        items = self.read_jsonl(p) if p.exists() else (
            list(initial) if initial is not None else [])
        result = modifier_fn(items)
        if result is None:
            result = items
        self.write_jsonl(p, result)
        return result


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------

_ACTIVE_BACKEND: Optional[StorageBackend] = None


# Registry key (in core/config/environments/<env-id>.yaml) -> env var.
#
# MUST stay identical to mind_api/src/__main__.py::_REGISTRY_KEY_TO_ENV. The
# daemon cannot import this module at its derivation point — core/scripts
# reaches sys.path only later, inside _start_owncloud_sync_thread (called well
# after _apply_environment_registry) — so the two copies are held in lockstep by
# test_storage_backend_registry_fallback.py::test_mapping_matches_daemon rather
# than by a shared import. Changing one without the other fails that test.
REGISTRY_KEY_TO_ENV = {
    "backend": "STORAGE_BACKEND",
    "bucket": "STORAGE_S3_BUCKET",
    "sessions_table": "STORAGE_DDB_SESSIONS_TABLE",
    "lock_table": "STORAGE_DDB_LOCK_TABLE",
    "region": "AWS_DEFAULT_REGION",
}


def require_environment_id(env=None) -> str:
    """The deployment's ENVIRONMENT_ID, or a loud RuntimeError when it is unset or blank.

    For the sites where the value NAMES a world's key space (an object-key prefix,
    a runner-claim namespace): a default there does not fail and does not run
    degraded, it addresses whichever world the default names. The old default at
    those sites was a REAL world id, so a deployment that merely OMITTED the
    variable read and wrote that world's keys (the 2026-07-09 collision truncated
    a queue the same way). Sites that only LABEL a record, or that treat "unset"
    as the legacy N-var mode (``_apply_registry_defaults``), keep their own
    handling and must not call this: it never returns a default. Defined in this
    dependency-free seam so the local-backend claim arm can use it without
    importing the cloud backend (communication-clarity.md rule 5: fail visibly,
    no silent fallback).
    """
    env = os.environ if env is None else env
    env_id = (env.get("ENVIRONMENT_ID") or "").strip()
    if not env_id:
        raise RuntimeError(
            "require_environment_id: ENVIRONMENT_ID is not set (or is blank). It "
            "names the world whose object keys this process reads and writes, and "
            "there is no safe default: a fallback to a real world id would silently "
            "address THAT world's store. Set ENVIRONMENT_ID=<this deployment's world "
            "id> in .env.local (the id of a file under core/config/environments/).")
    return env_id


def _warn_registry_unresolved(env_id: str, reg_file: Path, why: str) -> None:
    """Announce a registry-derivation miss on stderr ().

    Fail-open stays fail-open — every caller still returns normally. What
    changes is that the miss is no longer SILENT. A config-presence failure
    here is indistinguishable in its effect from a deliberate
    ``STORAGE_BACKEND=local`` pin: both leave the var unset, and
    ``get_backend()``'s ``os.environ.get("STORAGE_BACKEND", "local")`` then
    selects LocalBackend with ``errors=0`` on every downstream surface. That
    is lane A of ``_bootstrap_env_defaults``' docstring, and it has burned
    this fleet twice — the gate-firings franken-copy (a month of
    local-tail rot), and the 2026-07-26 flip where 28 of 49 daemon starts came
    up local-only inside one 12-minute restart storm, stranding ~8 encodings.

    Only reachable when ENVIRONMENT_ID is SET (the caller returns earlier in
    legacy N-var mode), so a purely local box never sees this line.
    """
    print(
        f"[storage-backend] WARNING: ENVIRONMENT_ID={env_id!r} is set but the "
        f"storage env could not be derived from {reg_file} ({why}). STORAGE_* "
        "was NOT filled from the registry; the backend now falls back to the "
        "ambient value, which is LocalBackend when STORAGE_BACKEND is unset. "
        "If this box is meant to be own-cloud, writes are landing LOCAL-ONLY.",
        file=sys.stderr,
    )


def _apply_registry_defaults(root: Path) -> None:
    """Derive storage env vars from the environment registry ().

    Closes a daemon-vs-CLI split that made the registry migration unsafe. The
    daemon derives STORAGE_* from ``ENVIRONMENT_ID`` +
    ``core/config/environments/<id>.yaml`` in ``_apply_environment_registry``;
    nothing on the bare-subprocess lane did. So a box configured the
    registry-native way — ENVIRONMENT_ID only, which is exactly what the
    daemon's own DEPRECATION warning instructs ("remove them from .env.local
    and keep ONLY ENVIRONMENT_ID") — got a correct daemon and a CLI that
    silently resolved to LocalBackend. That is lane A of
    ``_bootstrap_env_defaults``' docstring, reached by following the system's
    own migration advice.

    Observed on a fleet box: g-115-2158 removed precisely the five registry-derived
    keys on 2026-07-14; every bare subprocess on that box read LocalBackend for
    11 days until the keys were restored by hand on 2026-07-25.

    ``setdefault`` throughout, so an explicit launch-env value still wins —
    same "explicit wins" contract as the ``.env.local`` pass and the daemon's
    own derivation, which keeps the guard-955 ``STORAGE_BACKEND=local``
    test-runner pin authoritative.

    FAIL-OPEN, unlike the daemon's fail-loud counterpart. ``get_backend()`` is
    reached from never-raises callers (``_gate_log.log``); raising here would
    convert a config gap into dropped records. A typo'd ENVIRONMENT_ID is
    already caught loudly at daemon startup, so nothing is silently swallowed
    that is not reported elsewhere.
    """
    env_id = os.environ.get("ENVIRONMENT_ID", "").strip()
    if not env_id:
        return  # legacy N-var mode — registry not in play
    reg_file = root / "core" / "config" / "environments" / f"{env_id}.yaml"
    if env_id != Path(env_id).name or env_id in (".", ".."):
        # A path-shaped id (probed: "../environments/real") would load and APPLY
        # another environment's registry; the daemon refuses exactly this rather
        # than mix state across environments (). Fail open, never apply.
        _warn_registry_unresolved(
            env_id, reg_file, "ENVIRONMENT_ID is path-shaped, not a bare id; "
            "no registry was read")
        return
    try:
        if not reg_file.is_file():
            _warn_registry_unresolved(
                env_id, reg_file, "the registry file does not exist")
            return
        from _yaml_load import safe_load as _safe_load  # lazy — libyaml first, pure-Python on refusal
        data = _safe_load(reg_file.read_text(encoding="utf-8")) or {}
    except Exception as e:
        # Absent/unreadable/malformed registry: the daemon raises here, we must
        # not. Guarded INSIDE the function rather than relying on the caller's
        # wrapper, so the fail-open contract holds for every future call site.
        _warn_registry_unresolved(
            env_id, reg_file, f"{type(e).__name__}: {e}")
        return
    if not isinstance(data, dict):
        # Third silent exit, and the one easiest to miss: this file PARSED
        # cleanly, so neither guard above fires — yet nothing is derived.
        _warn_registry_unresolved(
            env_id, reg_file,
            f"it parsed as {type(data).__name__}, not a YAML mapping")
        return
    for reg_key, env_key in REGISTRY_KEY_TO_ENV.items():
        val = data.get(reg_key)
        if val is None or str(val).strip() == "":
            continue  # registry omits this key (a local backend has no bucket)
        os.environ.setdefault(env_key, str(val).strip())
    if not os.environ.get("STORAGE_BACKEND", "").strip():
        # FOURTH silent path — and the only one that fires no `return` at all:
        # control falls off the end of the loop having matched zero keys, so an
        # exit-by-exit audit of this function does not see it. Two inputs reach
        # it, both PROBED: an EMPTY registry (safe_load -> None, which the
        # `or {}` above launders into a valid-looking empty mapping that clears
        # the isinstance guard), and a mapping that simply omits `backend`.
        # Either way STORAGE_BACKEND stays unset and get_backend() selects
        # LocalBackend — the exact class this instrumentation exists to kill.
        #
        # Deliberately a POST-CONDITION ("is the backend still unresolved?") and
        # NOT "did the registry carry a backend key?": when STORAGE_BACKEND was
        # already pinned explicitly — the guard-955 test-runner pin, or any
        # deliberate override — the setdefault above is a CORRECT no-op and this
        # must stay silent. Checking the registry's contents instead would
        # false-fire on every pinned run.
        _warn_registry_unresolved(
            env_id, reg_file, "it supplied no usable `backend` key")


def _bootstrap_env_defaults(root: Optional[Path] = None) -> None:
    """Best-effort env self-resolution for BARE subprocesses ().

    A hook- or shell-spawned Python that reaches ``get_backend()`` without the
    box's sourced environment degrades in one of two silent lanes:

      A. ``STORAGE_BACKEND`` absent  -> LocalBackend -> local-only appends that
         S3 never sees (the gate-firings franken-copy: a month of
         local-tail rot behind the authoritative store).
      B. ``STORAGE_BACKEND=own-cloud`` ambient but bucket/roots/creds absent ->
         ``OwnCloudBackend.from_env()`` raises -> never-raises callers
         (``_gate_log.log``) swallow -> the record is DROPPED entirely.

    Both lanes are configuration-presence failures on a box whose canonical
    config already exists at ``PROJECT_ROOT/.env.local``. Fill the gaps from
    that file via ``os.environ.setdefault`` — EXPLICIT env always wins, so the
    guard-955 ``STORAGE_BACKEND=local`` test-runner pin and any deliberate
    override are untouched — then default the governed-root vars from
    ``_paths`` so ``_resolve_root_map()`` can build the world/meta map.

    Best-effort by design: every step is wrapped; a missing .env.local (fresh
    local-only clone) or an unresolvable ``_paths`` leaves env exactly as it
    was and ``get_backend()`` behaves as before. ``from_env()``'s fail-closed
    guards still apply to whatever env results — this fills gaps, it never
    weakens validation. Skipped under pytest (tests monkeypatch env and must
    not inherit production config) unless ``ENV_BOOTSTRAP_ALLOW_PYTEST`` is
    set. The pytest signal is ``pytest in sys.modules``, NOT just
    PYTEST_CURRENT_TEST: the env var is absent during COLLECTION, and a
    collection-time (module-import) ``get_backend()`` call that bootstrapped
    would side-load production bucket/creds into the suite process env — after
    which any test monkeypatching only ``STORAGE_BACKEND=own-cloud`` builds a
    REAL production backend instead of getting from_env()'s expected raise,
    and the cached instance poisons later tests (observed 2026-07-16: one
    leaked backend broke 3 unrelated tests in the full-suite run while the
    baseline was clean). ``root`` parameter is a test seam only.
    """
    if ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")) \
            and not os.environ.get("ENV_BOOTSTRAP_ALLOW_PYTEST"):
        return
    try:
        import re
        env_local = (root or Path(__file__).resolve().parents[2]) / ".env.local"
        if env_local.exists():
            # Real shell/dotenv name class — an uppercase-only class SILENTLY
            # SKIPS a lowercase key rather than erroring, so the var never
            # reaches os.environ and the caller sees an unset value it can see
            # plainly in the file (). setdefault below means widening
            # can only ADD vars the file already declares, never clobber. Second
            # of three copies: see core/scripts/env.py and core/scripts/_paths.py.
            key_re = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
            for line in env_local.read_text(
                    encoding="utf-8", errors="replace").splitlines():
                m = key_re.match(line.strip())
                if not m:
                    continue
                k, v = m.group(1), m.group(2).strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                os.environ.setdefault(k, v)
    except Exception:
        pass
    try:
        # : fill any storage var .env.local did not supply from the
        # environment registry, so a registry-native box (ENVIRONMENT_ID only)
        # resolves the same backend here as it does in the daemon. Runs AFTER
        # the .env.local pass because that is where ENVIRONMENT_ID comes from.
        _apply_registry_defaults(root or Path(__file__).resolve().parents[2])
    except Exception:
        pass
    try:
        # Governed roots for _resolve_root_map (not in .env.local — resolved
        # per-agent by _paths from local-paths.conf). Lazy import: only when a
        # root var is actually missing, so pure-local processes never pay it.
        if not (os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH")) \
                or not (os.environ.get("MIND_META") or os.environ.get("META_PATH")):
            from _paths import META_DIR, WORLD_DIR
            # None = a home that is still being set up. str(None) would make "None" the world of
            # this process for good: the daemon runs before the first setup has made the folders,
            # and then refused every later request ("world root <home>/None does not exist").
            if WORLD_DIR is not None:
                os.environ.setdefault("MIND_WORLD", str(WORLD_DIR))
            if META_DIR is not None:
                os.environ.setdefault("MIND_META", str(META_DIR))
    except Exception:
        pass


_SWALLOWED_BACKEND_ERRORS: set = set()


def note_swallowed_backend_error(op: str, path, exc: BaseException) -> None:
    """Announce a backend failure that a fail-open call site is about to swallow.

    THE SWALLOW IS CORRECT AND STAYS. Ten sites across ``core/scripts`` and
    ``mind_api/src`` wrap ``ensure_local``/``refresh`` in a bare
    ``except Exception: pass`` because the call is a best-effort materialize
    ahead of an ``exists()`` / ``is_file()`` / read gate — and every one of those
    gates guards a WRITE. Crashing there is worse than answering conservatively,
    so none of them may be converted to a raise.

    What was wrong is that the failure was RECORDED NOWHERE. Each of those
    idioms exists to fix one specific own-cloud bug: an S3-only ``world/config``
    overlay read as absent (the g-115-1279 config-404 class), a synced
    team-state re-created and clobbered on a fresh box, a tree-node body read as
    empty so the concept index builds degraded. When the backend is broken the
    ``except`` fires, the site degrades to exactly the local-only answer the
    idiom was written to prevent, and the restored bug is byte-indistinguishable
    from healthy operation. The fix that silenced the symptom is then the thing
    hiding its return.

    CALL-SITE SHAPE — the reporting call is itself wrapped::

        except Exception as e:
            try:  # report, never raise
                from storage_backend import note_swallowed_backend_error
                note_swallowed_backend_error("ensure_local", p, e)
            except Exception:
                pass

    The inner ``try`` is load-bearing, not ceremony. Every one of those sites
    imports ``get_backend`` INSIDE the guarded block, so on the benign "bare
    subprocess without daemon env" path the IMPORT is what failed and this
    helper is unbound too — an unguarded call would raise ``NameError`` and turn
    a fail-open site fail-closed, a strictly worse defect than the silence.
    It also keeps that benign path silent, which is correct: there is no backend
    to have failed.

    Deduplicated on ``(op, exception class)`` for the life of the process.
    ``tree_match.parse_front_matter`` is the per-node reader behind the concept
    index, so an unconditional line would emit one per tree node (~1246 on this
    deployment) and bury its own signal. The first occurrence names a concrete
    path; identical repeats are suppressed, and the suppression is announced so
    a reader never mistakes one line for one failure.

    NEVER RAISES — not on a malformed ``path``, not on an ``exc`` whose
    ``__str__`` throws. (g-306-218)
    """
    try:
        key = (op, type(exc).__name__)
        if key in _SWALLOWED_BACKEND_ERRORS:
            return
        _SWALLOWED_BACKEND_ERRORS.add(key)
        print(
            f"[storage-backend] WARNING: {op}({path}) failed and was SWALLOWED: "
            f"{type(exc).__name__}: {exc}. The caller now falls back to whatever "
            "the local filesystem already held, so a stale or absent local copy "
            "is being treated as the truth. Further identical "
            f"{op}/{type(exc).__name__} failures are suppressed this process.",
            file=sys.stderr,
        )
    except Exception:
        pass


def ensure_local_before_append(path, *, op: str = "ensure_local") -> Optional[str]:
    """Materialize an S3-only file locally BEFORE a raw ``open(path, "a")``.

    An append does not read the file, so nothing else on a raw-append path will
    ever pull it. On an own-cloud box whose mirror is behind S3 the append then
    extends a STALE base, and the bytes S3 already holds past that offset are
    what the next sync has to reconcile. Measured on ``meta-log.jsonl``
    (g-115-3534): the daemon appended at byte 1,307,327 while the local mirror
    was 1,306,073 — 1,254 bytes behind.

    FAIL-OPEN, and that direction is the whole point. ``OwnCloudBackend._refresh``
    bare-``raise``s any non-404 ``ClientError``, so an S3 throttle, outage, or
    expired credential would turn a *durability* improvement into a 500 that
    LOSES the record — strictly worse than the pre-fix behavior, which always
    landed the append locally and let the sync sweep carry it up. An audit log
    must not become less durable than it was.

    Returns ``None`` when the materialize succeeded, or a short
    ``"ExcType: message"`` string when it failed and the caller is about to
    append onto a possibly-stale mirror. A caller that owns a response body
    SHOULD surface that string (the ``stale_base`` field, per guard-1661: a
    write path's success response must carry evidence the caller can check
    without a second read). A caller with no response body may ignore it — the
    stderr diagnostic from ``note_swallowed_backend_error`` still fires.

    NEVER RAISES. The nested report-guard is load-bearing for the same reason
    ``note_swallowed_backend_error`` documents: on the benign "bare subprocess
    without daemon env" path the backend import is what failed.
    """
    try:
        get_backend().ensure_local(path)
        return None
    except Exception as e:  # noqa: BLE001 — durability beats precision here
        try:  # report, never raise
            note_swallowed_backend_error(op, path, e)
        except Exception:
            pass
        try:
            return "{}: {}".format(type(e).__name__, e)[:200]
        except Exception:
            return "unrepresentable backend error"


def get_backend() -> StorageBackend:
    """Return the process-wide active storage backend.

    Selected by ``STORAGE_BACKEND`` (``local`` default). ``own-cloud``
    routes to the own-cloud object/record backend (s3). Unknown values raise —
    no silent fallback to local (that would recreate the split-brain the cutover
    exists to remove).
    """
    global _ACTIVE_BACKEND
    if _ACTIVE_BACKEND is None:
        _bootstrap_env_defaults()  # : bare-subprocess env self-heal
        kind = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
        if kind in ("", "local", "local-files"):
            _ACTIVE_BACKEND = LocalBackend()
        elif kind == "own-cloud":
            # Lazy import: keeps this module domain-free and avoids forcing the
            # cloud SDK onto 100%-local users. owncloud_backend lives in
            # core/scripts (Layer-1) so this import does not cross the boundary.
            from owncloud_backend import OwnCloudBackend
            _ACTIVE_BACKEND = OwnCloudBackend.from_env()
        else:
            raise NotImplementedError(
                f"STORAGE_BACKEND={kind!r} is not available yet — "
                "'local' (s1) and 'own-cloud' (s3) are implemented. The "
                "lodestar-hosted commons backend lands later."
            )
    return _ACTIVE_BACKEND


def reset_backend_for_tests() -> None:
    """Clear the cached backend (test isolation only)."""
    global _ACTIVE_BACKEND
    _ACTIVE_BACKEND = None
    # The swallow-diagnostic dedup is per-process, so without this a second test
    # case in the same process would see its warning suppressed by the first and
    # read as "no diagnostic emitted" ().
    _SWALLOWED_BACKEND_ERRORS.clear()
