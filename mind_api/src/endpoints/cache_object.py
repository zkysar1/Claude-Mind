"""GET /v1/cache/object — LAN-shared, content-addressed S3 object cache.

WHY THIS EXISTS
---------------
Every box in the fleet is on-prem, so every S3 read is INTERNET egress
(usage type ``USE2-DataTransfer-Out-Bytes``). Measured 2026-09-01 (g-115-7967,
Cost Explorer, settled days): **143.29 GB/day, ~$12.90/day**. The bulk of it is
amplification, not volume: ~16 boxes each independently download the SAME
changed ``world/`` object. ``OwnCloudBackend._refresh`` already avoids the GET
when nothing changed (TTL fast-path, then the ETag fence), so the GETs that DO
fire are exactly the ones every box must make — N downloads of one object.

This endpoint collapses that N to 1. One box holds a copy per (key, ETag) and
serves it over the LAN; the other readers take it from there instead of S3.

WHY IT IS SAFE — CONTENT ADDRESSING, NOT VALIDATION
---------------------------------------------------
The caller has ALREADY done ``head_object`` and holds the S3-authoritative
ETag before it asks us anything (``_refresh`` HEADs, compares its fence, and
only then reaches the GET). So the request names a specific content hash that
the CALLER verified against S3 microseconds earlier. This cache therefore does
NOT validate, re-HEAD, or decide freshness — it is a pure content-addressed
blob store keyed on (key, etag). A hit is byte-equivalent to what
``get_object`` would have returned, by construction.

That is a deliberately stronger contract than "cache validates by HEAD". It
removes the whole class guard-3970 warns about (a fallback chain manufacturing
a plausible-but-wrong value that then reads as data): we can only ever return
bytes stored under the exact ETag asked for, so there is no "close enough"
body to return. The two failure axes are handled in OPPOSITE directions,
on purpose:

  * validation ambiguity  -> FAIL CLOSED (report a miss; never guess a body)
  * transport failure     -> FAIL OPEN   (caller falls through to direct S3)

The caller owns the fail-open half (``OwnCloudBackend._cache_fetch`` swallows
everything and returns None). This module owns the fail-closed half.

WHAT IS SERVED
--------------
The DECODED plaintext — the exact bytes ``_refresh`` writes to the local
mirror. Decoding is a pure function of the raw object (``_owncloud_codec``
reads Body + ContentEncoding + Metadata), so (key, etag) -> plaintext is
well-defined and every reader gets an identical answer.

WRITES ARE NOT AFFECTED. This is a read-side cache only: the fencing /
If-Match PUT path (rb-2639) never consults it.

EXPOSURE
--------
This serves object bytes, so it is only as safe as the daemon's bind. The
daemon binds 127.0.0.1 by default and a non-loopback bind is already
fail-closed behind ``MIND_API_TOKEN`` (FR-5, ``server.py``). Nothing here
loosens that; the LAN deployment is exactly the FR-5 "one canonical daemon"
case that mechanism was built for.
"""
from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from ..agent_paths import assert_not_cruft
from ..server import Response

# --- tunables ---------------------------------------------------------------
# Cap the on-disk cache. A measured world mirror is 17-25 GB (three boxes,
# 2026-09-01), but this holds only objects in active rotation, so the cap is
# far below that and evicts oldest-first.
_MAX_BYTES = int(os.environ.get("MIND_API_CACHE_MAX_BYTES", str(4 * 1024 * 1024 * 1024)))
# Refuse to cache a single object larger than this (streaming it would pin RAM).
_MAX_OBJECT_BYTES = int(os.environ.get("MIND_API_CACHE_MAX_OBJECT_BYTES", str(256 * 1024 * 1024)))

_LOCK = threading.Lock()

# The eviction walk (a listing + stat of every entry) is single-flight and throttled,
# never once per store. At the cap EVERY miss used to start one, and under fleet
# traffic (hundreds of GETs a minute) the walks piled up: each holds a list of
# every entry, so threads, RSS and GIL contention climbed together until requests
# took minutes (; py-spy 2026-10-26: 90 of 92 stalled threads were in
# this walk, on a 37k-file tree that costs 1.5 s to walk).
_EVICT_MIN_INTERVAL_S = 30.0
_EVICT_LOCK = threading.Lock()  # try-lock only: a caller that loses the race returns, never waits
_evict_last_start = float("-inf")  # time.monotonic() of the last walk start; written under _EVICT_LOCK

# And it runs only when the cap is passed, which is counted, not walked for: the bytes
# the last walk left, plus what was stored and less what was purged since it began
# (). Throttled alone, it ran without pause on the box that serves the fleet:
# 83,113 files and 227,134 emptied key folders took longer than the interval, a tenth of
# the CPU of all 24 daemons (measured 2026-12-28). It evicts to _EVICT_TO of the cap, so
# the next walk is a tenth of the cap away and not one store.
_EVICT_TO = 0.9
_net_stored = 0  # bytes stored less bytes purged since the process started; written under _LOCK
_walked = None   # (root, bytes the last walk left, _net_stored when it began); None: a walk is owed

# Counters. guard-3992: a cache whose effectiveness is measured later must
# expose its own coverage, or a zero is indistinguishable from "never ran".
_STATS = {
    "hits": 0, "misses_fetched": 0, "misses_unfetchable": 0,
    "bad_request": 0, "bytes_served": 0, "bytes_fetched": 0,
    "evictions": 0, "evict_walks": 0, "evict_skipped": 0, "started_at": time.time(),
    # : superseded-version reclaim. Entries are addressed by
    # (key, etag), so every write to a high-churn key mints a NEW entry and
    # strands the old one — dead by construction, because a caller only ever
    # asks for the etag its own S3 HEAD just returned. Nothing reclaimed those
    # but LRU, so they competed with live entries for the cap. Counted
    # separately from `evictions` on purpose: eviction means "the cap was too
    # small", purge means "this was garbage", and folding them would make the
    # cap-thrash diagnosis unreadable (guard-3992 — a counter that cannot
    # distinguish two causes reports neither).
    "superseded_purged": 0, "superseded_bytes_reclaimed": 0,
}

_ETAG_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def _cache_root(ctx) -> Path:
    """Machine-local cache home. ``mind_api/state/`` is gitignored and already
    holds per-daemon runtime files, so this adds no new top-level entry under
    any governed root (L1 gate) and never syncs anywhere."""
    root = Path(ctx.paths.project_root) / "mind_api" / "state" / "object-cache"
    #  tripwire: a non-absolute project_root would silently mirror a
    # whole tree under cwd instead of failing. Loud refusal beats a shadow tree.
    assert_not_cruft(root, "mkdir (object-cache root)")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _normalise_etag(etag: str) -> str:
    """S3 ETags arrive quoted (``"abc123"``) and sometimes URL-escaped. Strip to
    a stable filesystem-safe token. Multipart ETags (``<md5>-<n>``) survive
    intact — they are still a valid content identity for OUR purposes because
    we only ever compare for EQUALITY against the caller's HEAD."""
    return _ETAG_SAFE.sub("", (etag or "").strip().strip('"'))


def _entry_path(root: Path, key: str, etag: str) -> Path:
    # Hash the key: S3 keys contain '/' and can exceed filesystem name limits.
    kh = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return root / kh[:2] / kh / _normalise_etag(etag)


def _evict_if_oversize(root: Path) -> None:
    """Start an eviction walk if the cap is passed, unless one is running or one
    started recently.

    Called from every store, so doing nothing must be cheap: a sum, a clock comparison
    and a non-blocking lock attempt, no filesystem I/O. The lock is a try-lock, so
    a thread that loses the race returns at once and nobody queues behind a walk
    (the guard-1965 hazard is waiters blocked across I/O). The cap is therefore
    enforced to within _EVICT_MIN_INTERVAL_S of stored bytes, not exactly; each
    walk still evicts back under _MAX_BYTES. `evict_walks` / `evict_skipped` make
    the throttle's coverage readable (guard-3992)."""
    global _evict_last_start
    w = _walked
    due = w is None or w[0] != root or w[1] + _net_stored - w[2] > _MAX_BYTES
    if (due and time.monotonic() - _evict_last_start >= _EVICT_MIN_INTERVAL_S
            and _EVICT_LOCK.acquire(blocking=False)):
        try:
            now = time.monotonic()
            if now - _evict_last_start >= _EVICT_MIN_INTERVAL_S:
                _evict_last_start = now
                with _LOCK:
                    _STATS["evict_walks"] += 1
                _evict_walk(root)
                return
        finally:
            _EVICT_LOCK.release()
    with _LOCK:
        _STATS["evict_skipped"] += 1


def _entries(root: Path, prune: bool = False):
    """((mtime, size, path) of the files under root, True when that is all of them).
    An error skips what it names; only a name that vanished meanwhile is no gap.

    With prune, a folder that holds nothing is removed: eviction empties a key's folder,
    and every later walk would list it again. A store that loses its new folder to this
    keeps nothing (`_store` is fail-quiet), which costs one more miss."""
    found, errors = [], []
    for folder, _dirs, files in os.walk(root, topdown=False, onerror=errors.append):
        for name in files:
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except OSError as e:
                errors.append(e)
                continue
            found.append((st.st_mtime, st.st_size, path))
        if prune and not files and folder != str(root):
            try:
                os.rmdir(folder)  # the OS refuses one that holds something
            except OSError:
                pass
    return found, all(isinstance(e, FileNotFoundError) for e in errors)


def _evict_walk(root: Path) -> None:
    """Oldest-first eviction to _EVICT_TO of _MAX_BYTES if the tree is over it, and the
    size `_evict_if_oversize` counts on from here. The total of a walk that could not read everything
    is too low to count on, so it counts as what a full cache is evicted to. The next walk then
    comes a tenth of the cap later, not at the next chance: one folder that nobody can read
    would cost a walk every interval for ever.

    Fail-quiet toward NOT evicting: an OSError here must never fail a request
    that is otherwise serviceable."""
    global _walked
    began = _net_stored  # before the listing: what is stored during it is counted on top
    entries, whole = _entries(root, prune=True)
    total = sum(size for _mtime, size, _path in entries)
    evicted = 0
    if total > _MAX_BYTES:
        entries.sort(key=lambda t: t[0])
        for _mtime, size, path in entries:
            if total <= _MAX_BYTES * _EVICT_TO:
                break
            try:
                os.unlink(path)
                total -= size
                evicted += 1
            except OSError:
                continue
    _walked = (root, total if whole else _MAX_BYTES * _EVICT_TO, began)
    if evicted:
        # Counter flush. `evictions` was the ONE _STATS mutation of eight
        # that ran unlocked, so it lost updates under concurrent misses --
        # and it is precisely the field that diagnoses cap-thrash (an
        # evict->refetch loop turns this cache from an egress SAVER into an
        # amplifier), which is what guard-3992 in the module docstring asks
        # these counters to make visible.
        # The lock is taken for the counter ONLY, never across the
        # listing+stat+unlink walk above: holding a mutex across filesystem
        # I/O is the guard-1965 hazard, and it is the same line the sibling
        # WM fix () drew when it kept store I/O outside wm_lock.
        with _LOCK:
            _STATS["evictions"] += evicted


def _fetch_from_s3(key: str, etag: str, project_root: Path) -> Optional[bytes]:
    """Fetch + decode exactly this key, and return the plaintext ONLY if the
    object's live ETag still equals the one the caller asked for.

    The ETag equality check is the fail-closed half: if S3 moved between the
    caller's HEAD and ours, the caller wants the version IT verified, and we
    do not have it. Returning the newer body would hand back bytes whose ETag
    the caller never validated — silently substituting a different object for
    the one requested. Report a miss instead and let the caller fetch."""
    scripts_dir = str(Path(project_root) / "core" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        from storage_backend import get_backend
        from _owncloud_codec import decode_response
    except Exception:
        return None
    try:
        backend = get_backend()
    except Exception:
        return None
    s3 = getattr(backend, "s3", None)
    bucket = getattr(backend, "bucket", None)
    if s3 is None or not bucket:
        return None  # LocalBackend or an un-configured remote — nothing to serve
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
    except Exception:
        return None
    live_etag = _normalise_etag(obj.get("ETag") or "")
    if live_etag != _normalise_etag(etag):
        return None  # moved under us — fail closed, never substitute
    try:
        body = decode_response(obj, key=key)
    except Exception:
        return None
    if body is None or len(body) > _MAX_OBJECT_BYTES:
        return None
    return body


def _purge_superseded(dest: Path) -> None:
    """Drop every OTHER etag of this key; `dest` is the one just written.

    `dest.parent` is the key's own sha256 directory, so its only co-tenants are
    other etags OF THE SAME KEY. Those are dead by construction: a caller passes
    the etag its own S3 HEAD just returned, so it can never ask for a superseded
    one, and on any miss the client falls through to S3 anyway (the fail-open
    contract). Measured on a fleet box 2026-09-07 before this existed: 89 distinct
    keys occupying 592 entries, 95.4% of 4.38 GB held by superseded versions —
    `world/aspirations.jsonl` alone kept 130 copies for 3.68 GB, 84% of the whole
    cache. That is why the hit ratio sat at 0.60 with 1,290 evictions in 2.42h:
    the cap was not too small for the working set, it was full of garbage.

    Safe against a concurrent reader: POSIX keeps an unlinked file alive for any
    already-open descriptor, so a `read_bytes()` in flight completes from its fd.
    Safe against a concurrent writer for a different etag: worst case that entry
    is re-fetched once, which is the same cost as the miss it would otherwise
    have been. Fail-quiet throughout — a purge failure must never fail a request
    that was already served correctly.

    `.tmp*` siblings are skipped: another thread may be about to publish one,
    and deleting its staging file would turn a correct write into a silent loss.
    """
    global _net_stored
    purged = 0
    reclaimed = 0
    try:
        for p in dest.parent.iterdir():
            if p.name == dest.name or ".tmp" in p.name:
                continue
            try:
                size = p.stat().st_size
                p.unlink()
            except OSError:
                continue
            purged += 1
            reclaimed += size
    except OSError:
        return
    if purged:
        with _LOCK:
            _STATS["superseded_purged"] += purged
            _STATS["superseded_bytes_reclaimed"] += reclaimed
            _net_stored -= reclaimed


def _store(root: Path, key: str, etag: str, body: bytes) -> None:
    """Write the entry atomically. Fail-quiet: a cache that cannot persist
    still served a correct body this request.

    Many callers miss a new version at the same moment, all in this process, so each
    writer stages under a name of its own. Under one shared name a writer published the
    file another had just opened anew, and until that one had written it all, every hit
    was a body cut short under a right etag (28 of 600 in a trial, g-353-13867). The
    first entry stands and link() refuses the next, so a version is counted once."""
    global _net_stored
    dest = _entry_path(root, key, etag)
    tmp = None
    try:
        assert_not_cruft(dest.parent, "mkdir (object-cache entry)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=dest.name + ".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            return
        except OSError:
            os.replace(tmp, dest)  # a file system without hard links
    except OSError:
        return
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    with _LOCK:
        _net_stored += len(body)
    # Reclaim BEFORE the cap check: purging garbage is free and often removes
    # the pressure entirely, so evicting live entries first would be backwards.
    _purge_superseded(dest)
    _evict_if_oversize(root)


def cache_object(ctx) -> Response:
    key = (ctx.query.get("key") or "").strip()
    etag = (ctx.query.get("etag") or "").strip()
    if not key or not etag or not _normalise_etag(etag):
        with _LOCK:
            _STATS["bad_request"] += 1
        return Response.error(400, "bad_request",
                              "both 'key' and 'etag' are required")

    root = _cache_root(ctx)
    entry = _entry_path(root, key, etag)

    # --- hit -----------------------------------------------------------
    try:
        if entry.is_file():
            body = entry.read_bytes()
            try:
                os.utime(entry, None)  # LRU touch; best-effort
            except OSError:
                pass
            with _LOCK:
                _STATS["hits"] += 1
                _STATS["bytes_served"] += len(body)
            return Response(200, body, "application/octet-stream")
    except OSError:
        pass  # unreadable entry -> treat as a miss, never as an error

    # --- miss: fetch once, serve, keep for the next reader ---------------
    body = _fetch_from_s3(key, etag, Path(ctx.paths.project_root))
    if body is None:
        with _LOCK:
            _STATS["misses_unfetchable"] += 1
        return Response.error(404, "not_cached",
                              "no entry for this (key, etag) and it could not "
                              "be fetched — caller should read S3 directly")
    _store(root, key, etag, body)
    with _LOCK:
        _STATS["misses_fetched"] += 1
        _STATS["bytes_fetched"] += len(body)
        _STATS["bytes_served"] += len(body)
    return Response(200, body, "application/octet-stream")


def cache_stats(ctx) -> Response:
    with _LOCK:
        s = dict(_STATS)
    served = s["hits"] + s["misses_fetched"]
    s["requests_served"] = served
    # The number the whole feature exists to move: bytes callers got from the
    # LAN instead of S3. Reported explicitly so a later effectiveness
    # measurement reads a real figure rather than inferring one (guard-3992).
    s["bytes_saved_vs_direct_s3"] = s["bytes_served"] - s["bytes_fetched"]
    s["hit_ratio"] = round(s["hits"] / served, 4) if served else None
    s["uptime_s"] = round(time.time() - s["started_at"], 1)
    s["max_bytes"] = _MAX_BYTES
    try:
        entries, _whole = _entries(_cache_root(ctx))
        s["entries"] = len(entries)
        s["bytes_on_disk"] = sum(size for _mtime, size, _path in entries)
    except OSError:
        s["entries"] = None
        s["bytes_on_disk"] = None
    return Response.json(s)


def register(routes) -> None:
    routes[("GET", "/v1/cache/object")] = cache_object
    routes[("GET", "/v1/cache/stats")] = cache_stats
