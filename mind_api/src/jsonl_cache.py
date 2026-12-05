"""mtime-based cache for JSONL reads.

Files below `SMALL_FILE_BYTES` skip the cache — direct read is already
microsecond-scale and the cache machinery is pure overhead. For bigger files
(aspirations.jsonl is ~1.7 MB), the cache amortises parse cost across calls.

Cache invariant: cache hit ⇒ file mtime unchanged since the cached read.
On every request we stat the file. If mtime changed, we reload. Concurrent
reloads are serialised per file via a per-file lock; only the first thread
reads from disk, the rest pick up the freshly-parsed list.

The cache does NOT track writes by other processes outside the daemon —
the fallback-to-direct-python path can write while the daemon is reading.
The stat check catches that on the next request.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SMALL_FILE_BYTES = 10 * 1024  # below this, skip the cache entirely

# A child id whose JSON form is the id itself between quotes: nothing in it is
# escaped, so every line holding that record holds those bytes.
_PLAIN_ID = re.compile(r"[A-Za-z0-9_.:-]+")
_JSON_SPACE = re.compile(r"[ \t\n\r]*")


class _Entry:
    __slots__ = ("mtime_ns", "size", "data", "lock")

    def __init__(self) -> None:
        self.mtime_ns: int = -1
        self.size: int = -1
        self.data: List[Dict[str, Any]] = []
        self.lock = threading.Lock()


class JsonlCache:
    """Per-file mtime-keyed cache. Thread-safe.

    Designed for read-heavy workloads. The daemon's writes invalidate the
    cache implicitly by updating the file mtime; the next read sees the new
    mtime and reloads.
    """

    def __init__(self) -> None:
        self._entries: Dict[Path, _Entry] = {}
        self._table_lock = threading.Lock()

    def get(self, path: Path) -> List[Dict[str, Any]]:
        """Return a parsed JSONL list for `path`, reloading if mtime changed.

        WARNING: the returned list and its dicts are the SHARED cache copy.
        Do not mutate them (no .append, .sort, dict[k]=v). Wrap in list(...)
        or copy.deepcopy first if you need to modify, or use a list
        comprehension to filter/transform into a new list.

        Returns [] if the file is missing. Skips the cache for small files.
        Parse errors on individual lines are tolerated (log to stderr, drop
        the line) so a single partial-write doesn't kill the read — matches
        aspirations.py's read_jsonl_with_recovery semantics, just without the
        history snapshot recovery (that lives in _fileops.py and is invoked
        on the fallback path).
        """
        # s5 (lodestar own-cloud): materialize from the active backend BEFORE
        # the stat, so the mtime-keyed cache invariant holds under own-cloud.
        # ensure_local() does a TTL-throttled HeadObject and downloads a changed
        # S3 object into the local cache, bumping its mtime so the reload logic
        # below fires (correcting the doc's H3 "no change needed" — nothing else
        # pulls the object in before this stat). Identity/no-op on the default
        # LocalBackend (zero added I/O); function-local import so module-load
        # order can't break it. Covers BOTH the small-file direct read and the
        # cached read since it precedes the size branch.
        from storage_backend import get_backend
        get_backend().ensure_local(path)
        try:
            st = path.stat()
        except FileNotFoundError:
            return []

        if st.st_size < SMALL_FILE_BYTES:
            return self._read_uncached(path)

        with self._table_lock:
            entry = self._entries.get(path)
            if entry is None:
                entry = _Entry()
                self._entries[path] = entry

        # Per-file lock — concurrent reads of the same file serialise, but
        # reads of different files don't block each other.
        with entry.lock:
            if entry.mtime_ns == st.st_mtime_ns and entry.size == st.st_size:
                return entry.data
            entry.data = self._read_uncached(path)
            entry.mtime_ns = st.st_mtime_ns
            entry.size = st.st_size
            return entry.data

    def find_child(self, path: Path, list_key: str,
                   child_id: str) -> Optional[List[Dict[str, Any]]]:
        """`get()` for a caller that wants one child record from the lists.

        A current cache entry (and a small file) comes back as `get()` would
        return it. A cold or changed file is NOT re-parsed whole: its lines are
        walked one child at a time, and only the records holding `child_id`
        come back, each with its `list_key` list cut to the matching children.
        Peak memory follows the longest such line plus one child, not the whole
        parsed file. Such a walk leaves the cache as it was, so lookups repeated
        before something reads the file whole walk it again.

        Returns None when the file cannot be read that way (an id JSON would
        escape, or a line the walk cannot follow): the caller then uses
        `get()`. The SHARED-copy warning on `get()` applies here too.
        """
        from storage_backend import get_backend
        get_backend().ensure_local(path)
        try:
            st = path.stat()
        except FileNotFoundError:
            return []

        if st.st_size < SMALL_FILE_BYTES:
            return self._read_uncached(path)
        if not _PLAIN_ID.fullmatch(child_id):
            return None

        with self._table_lock:
            entry = self._entries.get(path)
            if entry is None:
                entry = _Entry()
                self._entries[path] = entry

        # Under the per-file lock, so walks and re-parses of one file take turns
        # and their peak memory does not stack.
        with entry.lock:
            if entry.mtime_ns == st.st_mtime_ns and entry.size == st.st_size:
                return entry.data
            return _walk_for_child(path, list_key, child_id)

    def invalidate(self, path: Path) -> None:
        """Force the next read of `path` to reload from disk."""
        with self._table_lock:
            entry = self._entries.get(path)
        if entry is None:
            return
        with entry.lock:
            entry.mtime_ns = -1
            entry.size = -1

    def clear(self) -> None:
        with self._table_lock:
            self._entries.clear()

    @staticmethod
    def _read_uncached(path: Path) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as f:
                for lineno, raw in enumerate(f, 1):
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        items.append(json.loads(raw))
                    except json.JSONDecodeError as e:
                        print(
                            f"[jsonl_cache] {path}:{lineno} parse error: {e}",
                            file=sys.stderr,
                        )
        except FileNotFoundError:
            return []
        return items


def _walk_for_child(path: Path, list_key: str,
                    child_id: str) -> Optional[List[Dict[str, Any]]]:
    """The records of `path` that hold `child_id`, each cut to that child, or
    None when a line cannot be walked (see `JsonlCache.find_child`)."""
    needle = f'"{child_id}"'.encode("ascii")
    # Skips lines that only mention the id (a reference list, another field).
    keyed = re.compile(rb'"id"\s*:\s*' + re.escape(needle))
    found: List[Dict[str, Any]] = []
    try:
        with path.open("rb") as f:
            for raw in f:
                if needle not in raw or not keyed.search(raw):
                    continue  # not even decoded: it cannot hold the child
                line = raw.decode("utf-8")
                del raw
                record = _narrow_line(line, list_key, child_id)
                if record is not None:
                    found.append(record)
    except FileNotFoundError:
        return []
    except (ValueError, AttributeError):  # bad JSON or bytes, or a non-object child
        return None
    return found


def _narrow_line(line: str, list_key: str,
                 child_id: str) -> Optional[Dict[str, Any]]:
    """The JSON object on `line` with its `list_key` array cut to the children
    whose "id" is `child_id`; None when none is. Each child is decoded on its
    own, so one that does not match is freed before the next is built.

    This only steps over the object's and the array's punctuation (g-374-84):
    every key, value and child is decoded by `json`. Raises ValueError for
    anything but one object whose `list_key` is an array.
    """
    decode = json.JSONDecoder().raw_decode

    def skip(i: int) -> int:
        return _JSON_SPACE.match(line, i).end()

    def take(i: int, allowed: str) -> str:
        char = line[i:i + 1]
        if not char or char not in allowed:
            raise ValueError(f"expected one of {allowed!r} at column {i + 1}")
        return char

    def after_comma(i: int, closer: str) -> int:
        i = skip(i + 1)
        if line[i:i + 1] == closer:
            raise ValueError(f"trailing comma at column {i}")
        return i

    record: Dict[str, Any] = {}
    hits: List[Any] = []
    i = skip(0)
    take(i, "{")
    i = skip(i + 1)
    while line[i:i + 1] != "}":
        take(i, '"')
        key, i = decode(line, i)
        i = skip(i)
        take(i, ":")
        i = skip(i + 1)
        if key == list_key:
            take(i, "[")
            hits = []
            i = skip(i + 1)
            while line[i:i + 1] != "]":
                child, i = decode(line, i)
                if child.get("id") == child_id:
                    hits.append(child)
                i = skip(i)
                if take(i, ",]") == ",":
                    i = after_comma(i, "]")
            i += 1
        else:
            record[key], i = decode(line, i)
        i = skip(i)
        if take(i, ",}") == ",":
            i = after_comma(i, "}")
    if skip(i + 1) != len(line):
        raise ValueError("trailing data after the object")
    if not hits:
        return None
    record[list_key] = hits
    return record


_GLOBAL_CACHE = JsonlCache()


def cache() -> JsonlCache:
    """Module-singleton cache. Endpoints use this for read paths."""
    return _GLOBAL_CACHE
