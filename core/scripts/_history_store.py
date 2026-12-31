"""Content-addressed snapshot store with binary-delta compression.

Stage 0 prototype (2026-05-22). NOT YET WIRED into save_history. See
the integration plan in conversation around fix-ballooning-history.

Design goals:
- OneDrive-safe: every storage file is write-once-immutable. Names are
  content-addressed (sha256) for blobs/patches and unique-per-write
  (timestamp + agent) for manifests. No file is ever rewritten in place.
- Pure stdlib: no git binary dep, no PyPI deps. hashlib + gzip.
- Multi-machine via OneDrive sync: two machines independently writing
  different content produce different filenames -> no conflict.
- Bounded restore latency: every Nth save forces a full blob (anchor),
  capping the patch chain length.
- Tunable freezing: vacuum can rewrite stale manifests to encoding=dropped
  to free the underlying blob/patch storage while preserving the
  audit-trail metadata forever.

Storage layout under <base_dir>/.history/:

    blobs/<hash[:2]>/<hash[2:]>.gz
        Content-addressed full snapshots. Filename = sha256(uncompressed
        content), payload = gzip(content). Idempotent: same content has
        the same filename, so duplicate writes are no-ops.

    patches/<hash[:2]>/<hash[2:]>.from.<base>.gz
        Binary delta from blob <base> to content <hash>. Payload =
        gzip(JSON): lines_v1 line opcodes, suffix_v1 an appended tail, or
        splice_v1 replaced byte ranges. Filename embeds both hashes so deltas
        between different (target, base) pairs never collide.

    snapshots/<rel-path-to-file>/<ts>_<agent>.yaml
        Per-snapshot manifest. Tiny (~250 bytes). Names sort lexically
        by timestamp; agent disambiguates within a single subsecond.

Each manifest YAML:

    hash: <sha256>           # 64 hex chars, identifies the content
    encoding: full | delta | dropped
    base: <sha256> | null    # only when encoding=delta
    size_bytes: <int>        # uncompressed size
    agent: <string>
    summary: <string>        # may be empty
    timestamp: <ISO 8601>
    chain_length: <int>      # 0 for full; N>0 for delta-chain depth

Notes:
- encoding=dropped means a vacuum pass deleted the blob/patch storage but
  left the manifest as audit-trail metadata.
- chain_length is read at save time: when prior.chain_length ==
  anchor_interval - 1, the next save MUST be a full blob (anchor).

Public API:
    save(file_path, content_bytes, base_dir, agent, summary='', anchor_interval=20)
        -> manifest_path
    restore(file_path, snapshot_id, base_dir) -> bytes
    list_snapshots(file_path, base_dir) -> list[dict]
    vacuum(base_dir, dry_run=True, metadata_only_after_days=None) -> dict
"""

import gzip
import hashlib
import io
import json
import os
import sys
import threading
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path


DEFAULT_ANCHOR_INTERVAL = 20
DEFAULT_DELTA_SAVINGS_THRESHOLD = 0.5  # delta must be < 50% of gzip'd full
DEFAULT_FULL_BLOB_MAX_SIZE = 5 * 1024 * 1024  # 5MB: no line delta above this
LINE_MATCH_PASSES = 20  # bounds one line match, in passes over both versions' lines
DEFAULT_SPLICE_MAX_FRACTION = 0.1  # a splice's new text must be < 10% of the file
BINARY_SAMPLE_BYTES = 8192  # bytes to scan for null when detecting text
MATCH_BLOCK_BYTES = 64 * 1024  # bytes compared per step when measuring a shared run
SPLICE_ANCHOR_BYTES = 4096  # unchanged block a splice looks for to split a changed span
SPLICE_MAX_SPLITS = 64  # bounds the anchor searches one splice may make
# A full blob is written at the fastest gzip level (). save() runs
# inside the store's write lock, which for the world goal store is fleet-wide:
# one re-anchor of that 43 MB store took 4.06 s at level 6 and 1.47 s at level
# 1, for 17.5 MB instead of 14.8 MB (measured 2026-11-23 on a Windows box).
# gunzip reads every level, so blobs written before this restore unchanged.
FULL_BLOB_COMPRESSLEVEL = 1
LAST_SAVED_MAX_BYTES = 256 * 1024 * 1024  # cap on the prior versions _LAST_SAVED holds


# ---------------------------------------------------------------------------
# Hashing + path helpers
# ---------------------------------------------------------------------------

def _hash(content_bytes):
    """sha256 hex digest of bytes."""
    return hashlib.sha256(content_bytes).hexdigest()


def _looks_like_text(content_bytes):
    """Heuristic: no null byte in first BINARY_SAMPLE_BYTES => probably text."""
    return b"\x00" not in content_bytes[:BINARY_SAMPLE_BYTES]


def _blob_path(base_dir, content_hash):
    return Path(base_dir) / ".history" / "blobs" / content_hash[:2] / f"{content_hash[2:]}.gz"


def _patch_path(base_dir, content_hash, base_hash):
    return Path(base_dir) / ".history" / "patches" / content_hash[:2] / f"{content_hash[2:]}.from.{base_hash}.gz"


def _manifest_dir(base_dir, file_path):
    """Dir holding manifests for file_path. file_path may be absolute or relative."""
    file_path = Path(file_path)
    base_dir = Path(base_dir)
    try:
        rel = file_path.resolve().relative_to(base_dir.resolve())
    except (ValueError, OSError):
        # file_path is already relative or doesn't share base_dir's prefix --
        # treat as relative to base_dir.
        rel = file_path
    return base_dir / ".history" / "snapshots" / str(rel)


_STAMP = "%Y-%m-%dT%H-%M-%S.%f"


def _now_iso():
    """ISO 8601 timestamp with microsecond precision (local time, FS-safe colons)."""
    return datetime.now().strftime(_STAMP)


# ---------------------------------------------------------------------------
# Atomic write (idempotent for content-addressed names)
# ---------------------------------------------------------------------------

_WINDOWS_LONG_PATH_PREFIX = "\\\\?\\"


def _windows_long_path(p):
    """Wrap an ABSOLUTE Windows path in the extended-length prefix (\\?\\),
    which bypasses the 259-char MAX_PATH limit on Win10 1607+.

    RETURN TYPE DIFFERS BY PLATFORM. Off Windows it returns `p` itself, a Path
    (the prefix is meaningless there and would break the path). On Windows it
    returns a plain str in all three branches (already prefixed, relative,
    absolute). A caller that needs a Path must wrap the result, as _unique_tmp
    does (g-115-12136).

    g-115-11691 (ZDS desktop-host, LongPathsEnabled=0): the store's real
    patch and manifest paths run 236+ chars under deep repo roots, and the tmp
    suffix pushed them past 259 so the open() raised FileNotFoundError and
    9,593 delta saves were silently dropped.

    WHAT IT COVERS TODAY: the tmp path only (_unique_tmp is the one call
    site). With the short tmp name (below) that keeps a save landing when the
    FINAL name fits under 259 and a longer tmp would not. It does NOT cover a
    FINAL name past 259: _atomic_write_bytes and _atomic_write_text call
    exists(), mkdir() and os.replace() on the unprefixed target. Measured on
    the same box (g-115-12209, 2026-10-07, LongPathsEnabled=0): a save lands
    at governed paths of 120 and 190 chars and fails at 215, 250 and 280,
    leaving no manifest. That route is open under g-115-12209.
    """
    if os.name != "nt":
        return p
    s = str(p)
    if s.startswith(_WINDOWS_LONG_PATH_PREFIX):
        return s
    if not (len(s) >= 2 and s[1] == ":"):
        return s  # relative path — the prefix is only legal on absolute ones
    return _WINDOWS_LONG_PATH_PREFIX + s


def _unique_tmp(target):
    """Return a unique-per-writer .tmp Path for target.

    The tmp lives in the target's OWN directory with a short name
    (.<16 hex>.tmp, 21 chars) — NOT the target's name plus a suffix.
    g-115-11691: the old scheme appended 26-27 chars to an already-deep
    content-addressed name, pushing patch temp paths past the 259-char
    Windows MAX_PATH while the final names still fit; 9,593 saves failed
    on the tmp open alone. A short name in the same directory keeps the
    tmp path SHORT (same directory, short leaf) and is still unique per
    writer (random hex), so the concurrent-writer dedup race the suffix
    exists for is still defended against.
    """
    name = f".{os.urandom(8).hex()}.tmp"
    # Path(), not the bare wrapper: on Windows _windows_long_path returns a str, and every
    # caller calls .write_bytes()/.write_text()/.unlink() on the result ().
    return Path(_windows_long_path(target.parent / name))


def _atomic_write_bytes(target, content_bytes):
    """Write bytes atomically via unique .tmp + os.replace. Idempotent: if
    target already exists, skip (content-addressed names guarantee identical
    bytes).
    """
    target = Path(target)
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(target)
    try:
        tmp.write_bytes(content_bytes)
        os.replace(str(tmp), str(target))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _atomic_write_text(target, text):
    """Write text atomically via unique .tmp + os.replace.

    Manifest filenames are unique by construction (ts + agent), but the
    .tmp suffix is still randomized as defense-in-depth: a same-agent
    same-microsecond race would otherwise collide on the .tmp.
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(target)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(target))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# gzip helpers
# ---------------------------------------------------------------------------

def _gzip_bytes(content_bytes, compresslevel=6):
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=compresslevel, mtime=0) as gz:
        gz.write(content_bytes)
    return buf.getvalue()


def _gunzip_bytes(gzipped_bytes):
    return gzip.decompress(gzipped_bytes)


# ---------------------------------------------------------------------------
# Delta encode / decode (line-based opcodes, serialized as gzip'd JSON)
# ---------------------------------------------------------------------------

def _encode_suffix(base_bytes, current_bytes):
    """Pure-append fast path: if current_bytes is base_bytes with a tail
    appended, encode ONLY the tail.

    Returns:
        bytes: gzip'd JSON {"format": "suffix_v1", "suffix": <tail text>}.
        None: not an append, or the tail/base is not valid UTF-8.

    O(n) (one startswith + one tail decode), and carries NO size cap — this is
    what lets a store that has outgrown DEFAULT_FULL_BLOB_MAX_SIZE still save
    cheaply when the edit was an append (g-115-11650: every >5MB save wrote a
    whole-file gzip, e.g.
    5.42 MB average over 2,550 saves of one 5.8 MB file). A suffix is always
    smaller than the full content, so the savings-threshold check the
    line delta uses is unnecessary here (and would force a full-content
    gzip — the exact cost this path exists to avoid).
    """
    if len(current_bytes) < len(base_bytes):
        return None
    if not current_bytes.startswith(base_bytes):
        return None
    try:
        base_bytes.decode("utf-8")
        tail = current_bytes[len(base_bytes):].decode("utf-8")
    except UnicodeDecodeError:
        return None
    obj = {"format": "suffix_v1", "suffix": tail}
    return _gzip_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _shared_run(a, a_lo, a_hi, b, b_lo, b_hi, from_end=False):
    """How many bytes a[a_lo:a_hi] and b[b_lo:b_hi] share at their start (or,
    from_end, at their end). Compares MATCH_BLOCK_BYTES slices, then bisects
    the first slice that differs, so no step copies more than one block."""
    def seg(x, lo, hi, i, j):  # bytes i..j of x[lo:hi], from its start or end
        return x[hi - j:hi - i] if from_end else x[lo + i:lo + j]
    limit = min(a_hi - a_lo, b_hi - b_lo)
    n = 0
    while (n + MATCH_BLOCK_BYTES <= limit
           and seg(a, a_lo, a_hi, n, n + MATCH_BLOCK_BYTES)
           == seg(b, b_lo, b_hi, n, n + MATCH_BLOCK_BYTES)):
        n += MATCH_BLOCK_BYTES
    lo, hi = n, min(n + MATCH_BLOCK_BYTES, limit)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if seg(a, a_lo, a_hi, n, mid) == seg(b, b_lo, b_hi, n, mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def _encode_splice(base_bytes, current_bytes):
    """In-place edit fast path for a file over DEFAULT_FULL_BLOB_MAX_SIZE:
    encode ONLY the bytes the edit replaced.

    Trims the bytes both versions share at the start and end of the changed
    span, then looks inside it for an unchanged SPLICE_ANCHOR_BYTES block (at
    its middle, else a quarter in from either end) and repeats on each side of
    it, up to SPLICE_MAX_SPLITS times. So a write that changes several distant
    places, even inside one long line, stores only those places. Each span
    starts and ends on a UTF-8 character boundary.

    Returns:
        bytes: gzip'd JSON {"format": "splice_v1", "edits": [[start, end,
            text], ...]}: base_bytes[start:end] becomes text, in base order.
        None: the new text is not valid UTF-8, or adds up to
            DEFAULT_SPLICE_MAX_FRACTION of current_bytes or more (a wide
            rewrite, where a full blob costs about as much to write and keeps
            the restore chain short).

    O(n), no line match (g-115-13524): a >5MB in-place edit used to store a
    whole-file gzip (the world goal store, 39 MB, cost 4.4 s per save).
    Raises ValueError when the delta does not rebuild current_bytes; save()
    logs it and writes a full blob instead.
    """
    base, cur = base_bytes, current_bytes
    edits, text_bytes, splits = [], 0, 0
    todo = [(0, len(base), 0, len(cur))]  # (base span, current span) pairs
    while todo:  # left span popped first, so edits come out in base order
        b_lo, b_hi, c_lo, c_hi = todo.pop()
        p = _shared_run(base, b_lo, b_hi, cur, c_lo, c_hi)
        b_lo, c_lo = b_lo + p, c_lo + p
        s = _shared_run(base, b_lo, b_hi, cur, c_lo, c_hi, from_end=True)
        b_hi, c_hi = b_hi - s, c_hi - s
        if b_lo == b_hi and c_lo == c_hi:
            continue
        anchor = -1
        if splits < SPLICE_MAX_SPLITS and c_hi - c_lo >= 2 * SPLICE_ANCHOR_BYTES:
            quarter = (c_hi - c_lo) // 4
            for at in (c_lo + 2 * quarter, c_lo + quarter, c_hi - quarter - SPLICE_ANCHOR_BYTES):
                anchor = base.find(cur[at:at + SPLICE_ANCHOR_BYTES], b_lo, b_hi)
                if anchor != -1:
                    break
        if anchor != -1:
            splits += 1
            todo.append((anchor + SPLICE_ANCHOR_BYTES, b_hi, at + SPLICE_ANCHOR_BYTES, c_hi))
            todo.append((b_lo, anchor, c_lo, at))
            continue
        # Shared bytes surround every span, so widening it keeps the rebuild exact.
        while 0 < c_lo < len(cur) and (cur[c_lo] & 0xC0) == 0x80:
            b_lo, c_lo = b_lo - 1, c_lo - 1  # do not start inside a multi-byte character
        while c_hi < len(cur) and (cur[c_hi] & 0xC0) == 0x80:
            b_hi, c_hi = b_hi + 1, c_hi + 1  # nor end inside one
        text_bytes += c_hi - c_lo
        if text_bytes >= len(cur) * DEFAULT_SPLICE_MAX_FRACTION:
            return None
        try:
            edits.append([b_lo, b_hi, cur[c_lo:c_hi].decode("utf-8")])
        except UnicodeDecodeError:
            return None
    obj = {"format": "splice_v1", "edits": edits}
    delta = _gzip_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))
    if _apply_delta(base_bytes, delta) != current_bytes:
        raise ValueError("splice_v1 delta does not rebuild the new content")
    return delta


def _longest_rising(pairs):
    """The longest subsequence of (i, j) pairs, given in i order, whose j rises too."""
    ends = []  # ends[k]: the lowest j that ends a rising run of k + 1 pairs
    last = []  # last[k]: the index in pairs of that end
    back = []  # back[n]: the index of the pair before pair n in its run, or None
    for n, (_, j) in enumerate(pairs):
        k = bisect_left(ends, j)
        back.append(last[k - 1] if k else None)
        ends[k:k + 1] = [j]
        last[k:k + 1] = [n]
    run, n = [], last[-1] if last else None
    while n is not None:
        run.append(pairs[n])
        n = back[n]
    return run[::-1]


def _line_opcodes(a, b):
    """Opcodes, in difflib's shape, that turn line list a into line list b.

    difflib's matcher visits every pair of equal lines. A YAML index repeats the
    same few lines tens of thousands of times, so one write of the 4 MB tree index
    spent 12 to 44 s there, inside that store's fleet-wide lock (measured
    2026-12-22, g-353-13677). This is a patience match instead: the lines that
    occur once on each side, in an order both sides share, anchor it; the equal
    lines around an anchor join it; and each gap between two anchors is matched
    again on its own, where more lines are unique. The same writes took 0.05 to
    0.16 s and stored deltas of the same size.

    The opcodes always rebuild b, but they are not always the shortest: a gap with
    no line to anchor on, or one reached after LINE_MATCH_PASSES passes over both
    versions, is stored as a replace.
    """
    blocks, gaps = [], [(0, len(a), 0, len(b))]  # blocks: (at in a, at in b, equal lines)
    budget = LINE_MATCH_PASSES * (len(a) + len(b))
    while gaps:
        a_lo, a_hi, b_lo, b_hi = gaps.pop()
        head = 0
        while a_lo + head < a_hi and b_lo + head < b_hi and a[a_lo + head] == b[b_lo + head]:
            head += 1
        if head:
            blocks.append((a_lo, b_lo, head))
            a_lo, b_lo = a_lo + head, b_lo + head
        tail = 0
        while (a_hi - tail > a_lo and b_hi - tail > b_lo
               and a[a_hi - tail - 1] == b[b_hi - tail - 1]):
            tail += 1
        if tail:
            a_hi, b_hi = a_hi - tail, b_hi - tail
            blocks.append((a_hi, b_hi, tail))
        if a_lo == a_hi or b_lo == b_hi:
            continue
        budget -= a_hi - a_lo + b_hi - b_lo
        if budget < 0:
            continue
        in_a, in_b = Counter(a[a_lo:a_hi]), Counter(b[b_lo:b_hi])
        at_b = {b[j]: j for j in range(b_lo, b_hi) if in_b[b[j]] == 1}
        anchors = _longest_rising([(i, at_b[a[i]]) for i in range(a_lo, a_hi)
                                   if in_a[a[i]] == 1 and a[i] in at_b])
        if not anchors:
            continue
        for i, j in anchors:
            blocks.append((i, j, 1))
            gaps.append((a_lo, i, b_lo, j))
            a_lo, b_lo = i + 1, j + 1
        gaps.append((a_lo, a_hi, b_lo, b_hi))

    opcodes, i, j = [], 0, 0  # i, j: the end of the last block written
    for a_at, b_at, n in sorted(blocks) + [(len(a), len(b), 0)]:
        if i < a_at or j < b_at:
            op = "insert" if i == a_at else "delete" if j == b_at else "replace"
            opcodes.append((op, i, a_at, j, b_at))
        elif opcodes:  # this block starts where the last one ended: one equal run
            _, a_at, _, b_at, _ = opcodes.pop()
            n += i - a_at
        if n:
            opcodes.append(("equal", a_at, a_at + n, b_at, b_at + n))
        i, j = a_at + n, b_at + n
    return opcodes


def _encode_delta(base_bytes, current_bytes):
    """Compute a line-based delta from base_bytes to current_bytes.

    Returns:
        bytes: gzip'd JSON encoding the opcodes + inserted line blocks.
        None: delta encoding not applicable (binary, decode error, etc.)
    Raises ValueError when the delta does not rebuild current_bytes; save()
    logs it and writes a full blob instead.
    """
    if not _looks_like_text(base_bytes) or not _looks_like_text(current_bytes):
        return None
    try:
        base_text = base_bytes.decode("utf-8")
        current_text = current_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None

    base_lines = base_text.splitlines(keepends=True)
    current_lines = current_text.splitlines(keepends=True)

    opcodes = _line_opcodes(base_lines, current_lines)

    inserts = []
    op_list = []
    for op, i1, i2, j1, j2 in opcodes:
        op_list.append([op, i1, i2, j1, j2])
        if op in ("insert", "replace"):
            inserts.append(current_lines[j1:j2])

    delta_obj = {
        "format": "lines_v1",
        "opcodes": op_list,
        "inserts": inserts,
    }
    delta = _gzip_bytes(json.dumps(delta_obj, ensure_ascii=False).encode("utf-8"))
    if _apply_delta(base_bytes, delta) != current_bytes:
        raise ValueError("lines_v1 delta does not rebuild the new content")
    return delta


def _apply_delta(base_bytes, delta_bytes):
    """Apply a gzip'd-JSON delta to base_bytes; return reconstructed bytes.

    Three formats: lines_v1 (line opcodes, the line match), suffix_v1
    (pure-append tail) and splice_v1 (replaced byte ranges); the last two are
    the size-cap-free fast paths."""
    delta_json = _gunzip_bytes(delta_bytes).decode("utf-8")
    delta = json.loads(delta_json)
    if delta.get("format") == "suffix_v1":
        return base_bytes + str(delta.get("suffix", "")).encode("utf-8")
    if delta.get("format") == "splice_v1":
        parts, pos = [], 0
        for start, end, text in delta["edits"]:
            parts += [base_bytes[pos:start], text.encode("utf-8")]
            pos = end
        parts.append(base_bytes[pos:])
        return b"".join(parts)
    if delta.get("format") != "lines_v1":
        raise ValueError(f"Unknown delta format: {delta.get('format')!r}")

    base_text = base_bytes.decode("utf-8")
    base_lines = base_text.splitlines(keepends=True)

    result_lines = []
    insert_idx = 0
    for op, i1, i2, j1, j2 in delta["opcodes"]:
        if op == "equal":
            result_lines.extend(base_lines[i1:i2])
        elif op == "delete":
            pass
        elif op in ("insert", "replace"):
            result_lines.extend(delta["inserts"][insert_idx])
            insert_idx += 1
        else:
            raise ValueError(f"Unknown opcode: {op!r}")
    return "".join(result_lines).encode("utf-8")


# ---------------------------------------------------------------------------
# Manifest helpers (tiny flat YAML; no PyYAML dep)
# ---------------------------------------------------------------------------

_MANIFEST_KEYS = ("hash", "encoding", "base", "size_bytes",
                  "agent", "summary", "timestamp", "chain_length")


def _manifest_names(mdir):
    """Names of the manifests in mdir, unordered.

    os.scandir, not iterdir() + Path.is_file(): a DirEntry carries the file
    type from the directory read itself, so the listing makes no stat per
    manifest. save() runs this inside the store write lock, which for the world
    goal store is fleet-wide, and manifests are never pruned there. Measured
    2026-11-23 on a Windows box, 20,489 manifests: 3.4 s with a stat each (about
    50 s under load), 0.12 s from the directory entries, same list (g-115-14262).
    """
    try:
        with os.scandir(mdir) as entries:
            return [e.name for e in entries
                    if e.name.endswith(".yaml") and e.is_file()]
    except (FileNotFoundError, NotADirectoryError):
        return []


def _list_manifest_files(base_dir, file_path):
    """Return manifest files for file_path, newest-first by lex sort on name."""
    mdir = _manifest_dir(base_dir, file_path)
    return [mdir / n for n in sorted(_manifest_names(mdir), reverse=True)]


def _newest_manifest(base_dir, file_path):
    """The first of _list_manifest_files(), or None, without building the list.

    save() needs only this one. Making a Path per manifest and sorting the Paths
    was 40% of the samples inside long goal-store lock holds on one fleet box and
    45% on another (2026-12-22, g-353-13677); taking the highest name costs about
    a thirtieth of that.
    """
    mdir = _manifest_dir(base_dir, file_path)
    name = max(_manifest_names(mdir), default=None)
    return mdir / name if name else None


def _read_manifest(manifest_path):
    """Parse a manifest YAML file into a dict. Fixed-schema, line-based parser."""
    result = {}
    for line in Path(manifest_path).read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value == "null" or value == "":
            result[key] = None
            continue
        if value.lstrip("-").isdigit():
            result[key] = int(value)
            continue
        if value.startswith('"') and value.endswith('"'):
            result[key] = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            continue
        result[key] = value
    return result


def _serialize_manifest(data):
    """Serialize a manifest dict to flat YAML text. Single source of truth
    for the manifest wire format, shared by fresh writes and vacuum-drop
    rewrites so the two paths can't drift on schema changes."""
    lines = []
    for key in _MANIFEST_KEYS:
        value = data.get(key)
        if value is None:
            lines.append(f"{key}: null")
        elif isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif isinstance(value, int):
            lines.append(f"{key}: {value}")
        else:
            text = str(value)
            if any(c in text for c in ':#\n"'):
                escaped = text.replace("\\", "\\\\").replace('"', '\\"')
                lines.append(f'{key}: "{escaped}"')
            else:
                lines.append(f"{key}: {text}")
    return "\n".join(lines) + "\n"


def _write_manifest(manifest_path, data):
    """Serialize manifest dict to YAML and atomic-write to manifest_path.

    Used for both fresh writes (new snapshot) and vacuum-drop rewrites
    (encoding=dropped). The serializer is shared via _serialize_manifest;
    no second serializer can drift from this one.
    """
    _atomic_write_text(manifest_path, _serialize_manifest(data))


# ---------------------------------------------------------------------------
# Public API: save
# ---------------------------------------------------------------------------

# The bytes this process last saved for each file (). To encode a
# delta, save() needs the prior version's bytes, and rebuilding them gunzips the
# anchor and replays up to anchor_interval - 1 patches: 1.51 s for the 43 MB goal
# store at chain length 19, inside its write lock (measured 2026-11-23). When the
# newest manifest is the one this process wrote, its hash is the cached one, and
# that version's own storage file is still on disk, the cached bytes ARE the
# prior version, so the rebuild is skipped. Bytes are immutable, so no caller can
# alter an entry once it is stored.
_LAST_SAVED = {}  # str(manifest dir) -> (manifest name, content hash, bytes)
_LAST_SAVED_LOCK = threading.Lock()


def _remember_saved(base_dir, file_path, manifest_path, content_hash, content_bytes):
    key = str(_manifest_dir(base_dir, file_path))
    with _LAST_SAVED_LOCK:
        _LAST_SAVED.pop(key, None)
        if len(content_bytes) > LAST_SAVED_MAX_BYTES:
            return
        # Insertion order is the eviction order: the least recently saved goes first.
        _LAST_SAVED[key] = (Path(manifest_path).name, content_hash, content_bytes)
        total = sum(len(entry[2]) for entry in _LAST_SAVED.values())
        for k in list(_LAST_SAVED):
            if total <= LAST_SAVED_MAX_BYTES:
                break
            total -= len(_LAST_SAVED.pop(k)[2])


def _remembered_prior(base_dir, file_path, newest_manifest_path, prior_manifest):
    """The prior version's bytes if this process saved them, else None."""
    with _LAST_SAVED_LOCK:
        entry = _LAST_SAVED.get(str(_manifest_dir(base_dir, file_path)))
    if entry is None:
        return None
    name, content_hash, content_bytes = entry
    prior_hash = prior_manifest.get("hash")
    if name != newest_manifest_path.name or content_hash != prior_hash:
        return None
    if prior_manifest.get("encoding") == "full":
        storage = _blob_path(base_dir, prior_hash)
    else:
        storage = _patch_path(base_dir, prior_hash, prior_manifest.get("base"))
    return content_bytes if storage.exists() else None


def save(file_path, content_bytes, base_dir, agent, summary="",
         anchor_interval=DEFAULT_ANCHOR_INTERVAL, timestamp=None):
    """Save a snapshot of content_bytes for file_path.

    Writes a content-addressed blob OR patch + a unique-named manifest.
    All file writes are write-once-immutable (idempotent on retry).

    `timestamp` names the manifest and stamps it (a `_now_iso()` string); left
    None it is the moment of this call. A caller that writes the snapshot AFTER
    the moment it read the bytes (the deferred writer in _fileops, g-115-15190)
    passes that earlier moment, so the manifest sorts where its content belongs
    and not where a queue delivered it.

    Returns the manifest file Path that was written.
    """
    content_hash = _hash(content_bytes)

    # Find immediately-prior snapshot, if any.
    newest = _newest_manifest(base_dir, file_path)
    prior_manifest = _read_manifest(newest) if newest else None

    # Fast path: identical content to prior. Skip blob/patch write; just
    # add a new manifest pointing at the same storage. ONLY when the prior's
    # storage is still reconstructable (encoding full/delta): a prior whose
    # manifest was rewritten to encoding=dropped by a metadata-only vacuum no
    # longer points at existing storage — inheriting that encoding would
    # publish a fresh manifest whose restore() raises, while history-save
    # still exits 0 (: 115/171 newest manifests dropped on a fleet box).
    # A dropped prior falls through to the encode path below, where the same
    # encoding check makes can_try_delta false and the save writes a fresh
    # full blob — the pre-vacuum content is re-anchored, restore works again.
    if (prior_manifest is not None
            and prior_manifest.get("hash") == content_hash
            and prior_manifest.get("encoding") in ("full", "delta")):
        manifest_path = _write_new_manifest(
            base_dir, file_path, agent, summary, content_bytes,
            content_hash=content_hash,
            encoding=prior_manifest.get("encoding", "full"),
            base_hash=prior_manifest.get("base"),
            chain_length=prior_manifest.get("chain_length", 0),
            timestamp=timestamp,
        )
        _remember_saved(base_dir, file_path, manifest_path, content_hash, content_bytes)
        return manifest_path

    # Revert path (): content that already has storage (a file that
    # returned to bytes it held before) needs only a manifest. Writing a second
    # patch for a hash that is already rebuildable gives the target two patches
    # whose chains can lead back through each other. The existing storage is
    # trusted only if it resolves now.
    reused = _existing_storage(base_dir, content_hash)
    if reused is not None:
        try:
            _resolve_chain(content_hash, base_dir)
        except Exception:
            reused = None
    if reused is not None:
        encoding, base_hash = reused
        chain_length = 0
        if encoding == "delta":
            # Keep the chain bound honest: take the length an earlier manifest
            # of this hash recorded, else force the next save to re-anchor.
            chain_length = anchor_interval - 1
            for m_path in _list_manifest_files(base_dir, file_path):
                m = _read_manifest(m_path)
                if m.get("hash") == content_hash and m.get("encoding") == "delta":
                    chain_length = m.get("chain_length", chain_length)
                    break
        manifest_path = _write_new_manifest(
            base_dir, file_path, agent, summary, content_bytes,
            content_hash=content_hash, encoding=encoding,
            base_hash=base_hash, chain_length=chain_length,
            timestamp=timestamp,
        )
        _remember_saved(base_dir, file_path, manifest_path, content_hash, content_bytes)
        return manifest_path

    # Decide encoding: full or delta?
    encoding = "full"
    base_hash = None
    chain_length = 0
    delta_bytes = None

    # A delta is only worth attempting when the prior's storage is still
    # reconstructable (full/delta) and the chain is below the anchor limit.
    # The SIZE cap applies ONLY to the whole-file line delta below, NOT to the
    # O(n) fast paths: an append stores just its tail and an in-place edit just
    # the bytes it replaced, so a store that has outgrown
    # DEFAULT_FULL_BLOB_MAX_SIZE still saves cheaply ( — every >5MB
    # save was a whole-file gzip). A >5MB edit that rewrites a wide share of
    # the file still lands a full blob; every path restores byte-exact (the o2
    # regression control).
    can_try_delta = (
        prior_manifest is not None
        and prior_manifest.get("encoding") in ("full", "delta")
        and prior_manifest.get("chain_length", 0) < anchor_interval - 1
    )
    if can_try_delta:
        try:
            prior_content = _remembered_prior(base_dir, file_path, newest, prior_manifest)
            if prior_content is None:
                prior_content = _resolve_chain(prior_manifest["hash"], base_dir)
            # (1) Pure-append fast path: content = prior + tail. O(n), no cap.
            suffix = _encode_suffix(prior_content, content_bytes)
            if suffix is not None:
                encoding = "delta"
                base_hash = prior_manifest["hash"]
                chain_length = prior_manifest.get("chain_length", 0) + 1
                delta_bytes = suffix
            # (2) General line delta, but only while under the size cap: matching
            # every line of a larger file costs more than the splice in (3).
            elif len(content_bytes) <= DEFAULT_FULL_BLOB_MAX_SIZE:
                candidate = _encode_delta(prior_content, content_bytes)
                if candidate is not None:
                    full_gz_size = len(_gzip_bytes(content_bytes))
                    if len(candidate) < full_gz_size * DEFAULT_DELTA_SAVINGS_THRESHOLD:
                        encoding = "delta"
                        base_hash = prior_manifest["hash"]
                        chain_length = prior_manifest.get("chain_length", 0) + 1
                        delta_bytes = candidate
            # (3) Over the cap, an in-place edit stores only what it replaced.
            else:
                splice = _encode_splice(prior_content, content_bytes)
                if splice is not None:
                    encoding = "delta"
                    base_hash = prior_manifest["hash"]
                    chain_length = prior_manifest.get("chain_length", 0) + 1
                    delta_bytes = splice
        except Exception as e:
            # Fall back to full blob, but log so silent regressions in
            # _encode_delta / _resolve_chain don't degrade the new store
            # unnoticed (storage would grow like the old gzip tree if
            # every save silently fell back).
            print(
                f"[_history_store] delta-attempt failed for {file_path}: "
                f"{type(e).__name__}: {e} — falling back to full encoding",
                file=sys.stderr,
            )
            encoding = "full"

    # Write storage (idempotent). If the DELTA write raises (the 
    # mode: an OS error opening the temp patch path, e.g. a path-length
    # limit), do NOT lose the snapshot — fall back to a full blob so the save
    # still records ok=true with a restorable snapshot (o5). Only if the full
    # write ALSO raises do we give up and re-raise: that is an honest
    # ok=false (no snapshot is even physically possible), which the telemetry
    # layer records. (Catching only OSError keeps a genuine encode/manifest
    # bug from being papered over by a "successful" full fallback.)
    try:
        if encoding == "full":
            _atomic_write_bytes(_blob_path(base_dir, content_hash),
                                _gzip_bytes(content_bytes, FULL_BLOB_COMPRESSLEVEL))
        else:
            _atomic_write_bytes(_patch_path(base_dir, content_hash, base_hash),
                                delta_bytes)
    except OSError as e:
        if encoding == "full":
            raise  # the full write itself failed — no snapshot is possible
        print(
            f"[_history_store] delta write failed for {file_path}: "
            f"{type(e).__name__}: {e} — falling back to a full snapshot",
            file=sys.stderr,
        )
        encoding = "full"
        base_hash = None
        chain_length = 0
        delta_bytes = None
        _atomic_write_bytes(_blob_path(base_dir, content_hash),
                            _gzip_bytes(content_bytes, FULL_BLOB_COMPRESSLEVEL))

    manifest_path = _write_new_manifest(
        base_dir, file_path, agent, summary, content_bytes,
        content_hash=content_hash, encoding=encoding,
        base_hash=base_hash, chain_length=chain_length,
        timestamp=timestamp,
    )
    _remember_saved(base_dir, file_path, manifest_path, content_hash, content_bytes)
    return manifest_path


def _existing_storage(base_dir, content_hash):
    """(encoding, base_hash) of storage already written for content_hash, or None."""
    if _blob_path(base_dir, content_hash).exists():
        return ("full", None)
    patches_dir = Path(base_dir) / ".history" / "patches" / content_hash[:2]
    if patches_dir.is_dir():
        prefix = f"{content_hash[2:]}.from."
        for p in sorted(patches_dir.iterdir(), key=lambda q: q.name):
            if p.name.startswith(prefix) and p.name.endswith(".gz"):
                return ("delta", p.name[len(prefix):-len(".gz")])
    return None


def _write_new_manifest(base_dir, file_path, agent, summary, content_bytes,
                        *, content_hash, encoding, base_hash, chain_length,
                        timestamp=None):
    """Write a uniquely-named manifest. Returns the manifest Path."""
    timestamp = timestamp or _now_iso()
    manifest_path = _manifest_dir(base_dir, file_path) / f"{timestamp}_{agent}.yaml"
    while manifest_path.exists():  # two saves within one step of the clock (16 ms on Windows): keep both, in order
        timestamp = (datetime.strptime(timestamp, _STAMP) + timedelta(microseconds=1)).strftime(_STAMP)
        manifest_path = manifest_path.with_name(f"{timestamp}_{agent}.yaml")
    _write_manifest(manifest_path, {
        "hash": content_hash,
        "encoding": encoding,
        "base": base_hash,
        "size_bytes": len(content_bytes),
        "agent": agent,
        "summary": summary,
        "timestamp": timestamp,
        "chain_length": chain_length,
    })
    return manifest_path


# ---------------------------------------------------------------------------
# Public API: restore
# ---------------------------------------------------------------------------

def restore(file_path, snapshot_id, base_dir):
    """Reconstruct content of file_path at snapshot_id (manifest filename).

    Returns the reconstructed bytes. Raises FileNotFoundError if snapshot_id
    is unknown, ValueError if the manifest has encoding=dropped.
    """
    manifest_path = _manifest_dir(base_dir, file_path) / snapshot_id
    if not manifest_path.exists():
        raise FileNotFoundError(f"Snapshot not found: {manifest_path}")
    manifest = _read_manifest(manifest_path)
    if manifest.get("encoding") == "dropped":
        raise ValueError(f"Snapshot {snapshot_id!r} content was vacuumed (metadata-only)")
    return _resolve_chain(manifest["hash"], base_dir)


def _resolve_chain(content_hash, base_dir, _seen=None):
    """Walk back to the closest full blob, then apply patches forward.

    _seen is a defense against accidental cycles (malformed patches that
    reference themselves transitively). Should never trigger in practice
    because content-addressed names cannot cycle.
    """
    if _seen is None:
        _seen = set()
    if content_hash in _seen:
        raise ValueError(f"Cycle detected resolving chain at {content_hash[:8]}")
    _seen.add(content_hash)

    blob = _blob_path(base_dir, content_hash)
    if blob.exists():
        return _gunzip_bytes(blob.read_bytes())

    patches_dir = Path(base_dir) / ".history" / "patches" / content_hash[:2]
    if not patches_dir.exists():
        raise FileNotFoundError(f"No blob or patch for hash {content_hash[:8]}")

    target_prefix = f"{content_hash[2:]}.from."
    candidates = sorted(
        (p for p in patches_dir.iterdir()
         if p.name.startswith(target_prefix) and p.name.endswith(".gz")),
        key=lambda p: p.name,
    )
    # A target can carry more than one patch (a version the file returned to,
    # saved before save() reused existing storage, ). The first
    # candidate may lead back through a cycle or a missing base, so try each
    # and let the rebuilt bytes' sha256 pick among them. A lone patch keeps
    # the old path: no fallback to hide behind and no extra hash of a large
    # store on every restore.
    last_exc = None
    for patch_file in candidates:
        # Filename: <62chars>.from.<64chars>.gz
        base_hash = patch_file.name[len(target_prefix):-len(".gz")]
        try:
            base_content = _resolve_chain(base_hash, base_dir, _seen=set(_seen))
            rebuilt = _apply_delta(base_content, patch_file.read_bytes())
        except Exception as e:
            if len(candidates) == 1:
                raise
            last_exc = e
            continue
        if len(candidates) > 1 and _hash(rebuilt) != content_hash:
            last_exc = ValueError(
                f"Patch {patch_file.name[:12]} for {content_hash[:8]} "
                f"rebuilds the wrong bytes")
            continue
        return rebuilt

    if last_exc is not None:
        raise last_exc
    raise FileNotFoundError(f"No reachable blob or patch for hash {content_hash[:8]}")


# ---------------------------------------------------------------------------
# Public API: list
# ---------------------------------------------------------------------------

def list_snapshots(file_path, base_dir):
    """Return snapshots for file_path, newest-first.

    Each entry: {snapshot_id, timestamp, agent, summary, encoding, size_bytes}.
    """
    out = []
    for manifest_path in _list_manifest_files(base_dir, file_path):
        m = _read_manifest(manifest_path)
        out.append({
            "snapshot_id": manifest_path.name,
            "timestamp": m.get("timestamp"),
            "agent": m.get("agent"),
            "summary": m.get("summary"),
            "encoding": m.get("encoding"),
            "size_bytes": m.get("size_bytes"),
        })
    return out


# ---------------------------------------------------------------------------
# Public API: vacuum
# ---------------------------------------------------------------------------

def _iter_manifest_files(snapshots_root):
    """Yield manifest FILES under snapshots_root, skipping directories.

    A source file whose NAME ends in .yaml (e.g. a team-state shard
    `team-state/agents/zeta.yaml`, or `infra-health.yaml`) has a manifest
    DIRECTORY that also ends in .yaml
    (`.history/snapshots/team-state/agents/zeta.yaml/`). `rglob("*.yaml")`
    matches that directory as well as the manifest files inside it; reading the
    directory as a manifest raises "Is a directory", and vacuum Phase 2a's
    fail-safe then classifies it as a corrupt manifest and ABORTS the entire
    vacuum — reclaiming nothing (g-115-2789-a: 12 such .yaml-named source dirs
    on the live store made vacuum abort with corrupt_manifests_detected while
    ~4G of orphan blobs accumulated). A directory is never a manifest; skipping
    non-files here is the fix.
    """
    for m_path in snapshots_root.rglob("*.yaml"):
        if m_path.is_file():
            yield m_path


def vacuum(base_dir, dry_run=True, metadata_only_after_days=None):
    """Walk manifests, identify reachable blobs/patches, delete orphans.

    If metadata_only_after_days is given, manifests older than that whose
    encoding is full/delta are rewritten to encoding=dropped before the
    reachability scan, freeing their underlying storage.

    Returns dict with counts: manifests_dropped, blobs_deleted,
    patches_deleted, bytes_freed.
    """
    base_dir = Path(base_dir)
    history_dir = base_dir / ".history"
    result = {"manifests_dropped": 0, "blobs_deleted": 0,
              "patches_deleted": 0, "bytes_freed": 0}
    if not history_dir.exists():
        return result

    snapshots_root = history_dir / "snapshots"

    # Phase 1: optionally rewrite stale manifests to encoding=dropped.
    if metadata_only_after_days is not None and snapshots_root.exists():
        cutoff = datetime.now().timestamp() - metadata_only_after_days * 86400
        for m_path in _iter_manifest_files(snapshots_root):
            try:
                if m_path.stat().st_mtime > cutoff:
                    continue
                m = _read_manifest(m_path)
                if m.get("encoding") not in ("full", "delta"):
                    continue
                if not dry_run:
                    m["encoding"] = "dropped"
                    m["base"] = None
                    _write_manifest(m_path, m)
                result["manifests_dropped"] += 1
            except OSError:
                continue

    # Phase 2a: validate all manifests BEFORE marking anything reachable.
    # A corrupt manifest (unknown encoding, missing hash/base) would
    # silently fall through the encoding switch below, its blobs/patches
    # would not be added to the reachable set, and Phase 3/4 would delete
    # them as orphans — silently destroying real snapshot content.
    # Fail-safe: refuse to vacuum until corrupt manifests are fixed.
    result["aborted"] = None
    result["corrupt_manifests"] = []
    if snapshots_root.exists():
        for m_path in _iter_manifest_files(snapshots_root):
            try:
                m = _read_manifest(m_path)
            except OSError as e:
                result["corrupt_manifests"].append(
                    (str(m_path), f"OSError: {e}"))
                continue
            enc = m.get("encoding")
            if enc not in ("full", "delta", "dropped"):
                result["corrupt_manifests"].append(
                    (str(m_path), f"unknown encoding={enc!r}"))
                continue
            if enc in ("full", "delta") and not m.get("hash"):
                result["corrupt_manifests"].append(
                    (str(m_path), "missing hash"))
                continue
            if enc == "delta" and not m.get("base"):
                result["corrupt_manifests"].append(
                    (str(m_path), "missing base"))
                continue
    if result["corrupt_manifests"]:
        result["aborted"] = "corrupt_manifests_detected"
        print(
            f"[_history_store.vacuum] ABORTED: "
            f"{len(result['corrupt_manifests'])} corrupt manifest(s) "
            f"detected — refusing to delete anything until they are "
            f"fixed (otherwise their referenced blobs/patches would be "
            f"silently treated as orphans and deleted):",
            file=sys.stderr,
        )
        for p, reason in result["corrupt_manifests"][:10]:
            print(f"  {p}: {reason}", file=sys.stderr)
        return result

    # Phase 2b: collect reachable blob/patch identifiers. Safe to assume
    # well-formed manifests now (Phase 2a refused to proceed otherwise).
    reachable_blobs = set()
    reachable_patches = set()  # set of (target_hash, base_hash)
    if snapshots_root.exists():
        for m_path in _iter_manifest_files(snapshots_root):
            try:
                m = _read_manifest(m_path)
            except OSError:
                continue  # Unreachable: Phase 2a would have aborted.
            enc = m.get("encoding")
            if enc == "full":
                reachable_blobs.add(m["hash"])
            elif enc == "delta":
                reachable_patches.add((m["hash"], m["base"]))
                _mark_chain_reachable(m["base"], base_dir,
                                      reachable_blobs, reachable_patches)
            # encoding=dropped: nothing to mark.

    # Phase 3: delete unreachable blobs.
    blobs_root = history_dir / "blobs"
    if blobs_root.exists():
        for blob_file in blobs_root.rglob("*.gz"):
            # Reconstruct hash from parent-dir + stem (strip .gz)
            blob_hash = blob_file.parent.name + blob_file.name[:-len(".gz")]
            if blob_hash in reachable_blobs:
                continue
            try:
                result["bytes_freed"] += blob_file.stat().st_size
                if not dry_run:
                    blob_file.unlink()
                result["blobs_deleted"] += 1
            except OSError:
                continue

    # Phase 4: delete unreachable patches.
    patches_root = history_dir / "patches"
    if patches_root.exists():
        for patch_file in patches_root.rglob("*.gz"):
            stem = patch_file.name[:-len(".gz")]
            if ".from." not in stem:
                continue
            target_part, _, base_hash = stem.partition(".from.")
            target_hash = patch_file.parent.name + target_part
            if (target_hash, base_hash) in reachable_patches:
                continue
            try:
                result["bytes_freed"] += patch_file.stat().st_size
                if not dry_run:
                    patch_file.unlink()
                result["patches_deleted"] += 1
            except OSError:
                continue

    return result


def _mark_chain_reachable(content_hash, base_dir, reachable_blobs, reachable_patches, _seen=None):
    """Mark all blobs/patches required to reconstruct content_hash."""
    if _seen is None:
        _seen = set()
    if content_hash in _seen:
        return
    _seen.add(content_hash)

    if _blob_path(base_dir, content_hash).exists():
        reachable_blobs.add(content_hash)
        return

    patches_dir = Path(base_dir) / ".history" / "patches" / content_hash[:2]
    if not patches_dir.exists():
        return  # orphan; nothing to mark
    target_prefix = f"{content_hash[2:]}.from."
    for patch_file in patches_dir.iterdir():
        if not patch_file.name.startswith(target_prefix):
            continue
        if not patch_file.name.endswith(".gz"):
            continue
        base_hash = patch_file.name[len(target_prefix):-len(".gz")]
        reachable_patches.add((content_hash, base_hash))
        _mark_chain_reachable(base_hash, base_dir,
                              reachable_blobs, reachable_patches, _seen=_seen)
        return  # one patch path is enough


# ---------------------------------------------------------------------------
# Archive-before-delete: enumerate / delete split (-b)
# ---------------------------------------------------------------------------
#
# vacuum() above is the legacy single-shot path (walk -> unlink), kept
# byte-for-byte for its 25 passing tests. The archive-before-delete wrapper
# (history_vacuum_archive.py) needs the delete set enumerated FIRST so it can
# archive + verify the exact payloads before any unlink (archive-before-delete.md,
# rb-2859). These two functions provide that split and MUST stay behaviorally
# consistent with vacuum(apply=True): enumerate_vacuum_targets() + then
# delete_vacuum_targets() must free the SAME blobs/patches vacuum(apply=True)
# would (asserted by test_enumerate_delete_matches_vacuum). They deliberately
# reuse the SAME reachability helpers (_iter_manifest_files, _read_manifest,
# _mark_chain_reachable) — the Phase-2a abort-on-corrupt invariant (Decision 2
# of the -a design) is preserved here and MUST NOT be relaxed.


def _would_retention_drop(m, m_path, cutoff):
    """True if manifest `m` would be retention-dropped: stale + full/delta.

    cutoff is an epoch-seconds threshold (mtime < cutoff => stale), or None
    when metadata_only_after_days was not requested (nothing is dropped).
    """
    if cutoff is None:
        return False
    try:
        if m_path.stat().st_mtime > cutoff:
            return False
    except OSError:
        return False
    return m.get("encoding") in ("full", "delta")


def enumerate_vacuum_targets(base_dir, metadata_only_after_days=None):
    """ENUMERATE step of archive-before-delete: return exactly what a
    subsequent delete_vacuum_targets() will destroy, WITHOUT mutating anything.

    Mirrors vacuum()'s reachability proof (including the load-bearing Phase-2a
    abort-on-corrupt) but COLLECTS the orphan payloads + retention drop-manifests
    into a structured enumeration instead of unlinking. The caller archives +
    verifies the enumerated payloads, then calls delete_vacuum_targets() to
    perform the unlink+rewrite. Splitting enumerate/delete is what makes the
    archive-before-delete guarantee exact: the bytes archived are the bytes
    deleted (no second walk, no TOCTOU when both run under the per-box lock).

    The post-retention-drop orphan set is computed by excluding the
    to-be-dropped manifests from the reachable set — identical to what
    vacuum(apply=True, metadata_only_after_days=N) produces after it rewrites
    those manifests to encoding=dropped, but achieved without mutating them.
    Content-shared blobs stay safe: a blob a stale manifest references is still
    marked reachable if ANY surviving manifest also references it.

    Returns dict:
      aborted:           None | "corrupt_manifests_detected"
      corrupt_manifests: [(path, reason), ...]
      orphan_blobs:      [{"hash","path","size_bytes"}, ...]
      orphan_patches:    [{"target_hash","base_hash","path","size_bytes"}, ...]
      drop_manifests:    [{"path","hash","encoding"}, ...]   # retention rewrites
      bytes_freed:       int   # sum of orphan payload sizes (pre-delete, accurate)
    """
    base_dir = Path(base_dir)
    history_dir = base_dir / ".history"
    out = {"aborted": None, "corrupt_manifests": [],
           "orphan_blobs": [], "orphan_patches": [],
           "drop_manifests": [], "bytes_freed": 0}
    if not history_dir.exists():
        return out
    snapshots_root = history_dir / "snapshots"

    cutoff = None
    if metadata_only_after_days is not None:
        cutoff = datetime.now().timestamp() - metadata_only_after_days * 86400

    # Phase 2a: validate ALL manifests first — abort on ANY corrupt one.
    # Identical invariant to vacuum(); MUST NOT be relaxed (Decision 2).
    if snapshots_root.exists():
        for m_path in _iter_manifest_files(snapshots_root):
            try:
                m = _read_manifest(m_path)
            except OSError as e:
                out["corrupt_manifests"].append((str(m_path), f"OSError: {e}"))
                continue
            enc = m.get("encoding")
            if enc not in ("full", "delta", "dropped"):
                out["corrupt_manifests"].append(
                    (str(m_path), f"unknown encoding={enc!r}"))
                continue
            if enc in ("full", "delta") and not m.get("hash"):
                out["corrupt_manifests"].append((str(m_path), "missing hash"))
                continue
            if enc == "delta" and not m.get("base"):
                out["corrupt_manifests"].append((str(m_path), "missing base"))
                continue
    if out["corrupt_manifests"]:
        out["aborted"] = "corrupt_manifests_detected"
        return out

    # Phase 2b: reachable set from SURVIVING manifests only (all live manifests
    # EXCEPT the retention-drop set). Excluding the to-drop manifests here is
    # equivalent to vacuum() rewriting them to encoding=dropped first.
    reachable_blobs = set()
    reachable_patches = set()  # set of (target_hash, base_hash)
    if snapshots_root.exists():
        for m_path in _iter_manifest_files(snapshots_root):
            try:
                m = _read_manifest(m_path)
            except OSError:
                continue  # Unreachable: Phase 2a would have aborted.
            if _would_retention_drop(m, m_path, cutoff):
                out["drop_manifests"].append(
                    {"path": str(m_path), "hash": m.get("hash"),
                     "encoding": m.get("encoding")})
                continue  # excluded from the surviving/reachable set
            enc = m.get("encoding")
            if enc == "full":
                reachable_blobs.add(m["hash"])
            elif enc == "delta":
                reachable_patches.add((m["hash"], m["base"]))
                _mark_chain_reachable(m["base"], base_dir,
                                      reachable_blobs, reachable_patches)
            # encoding=dropped: nothing to mark.

    # Phase 3: enumerate unreachable blobs.
    blobs_root = history_dir / "blobs"
    if blobs_root.exists():
        for blob_file in blobs_root.rglob("*.gz"):
            blob_hash = blob_file.parent.name + blob_file.name[:-len(".gz")]
            if blob_hash in reachable_blobs:
                continue
            try:
                size = blob_file.stat().st_size
            except OSError:
                continue
            out["orphan_blobs"].append(
                {"hash": blob_hash, "path": str(blob_file), "size_bytes": size})
            out["bytes_freed"] += size

    # Phase 4: enumerate unreachable patches.
    patches_root = history_dir / "patches"
    if patches_root.exists():
        for patch_file in patches_root.rglob("*.gz"):
            stem = patch_file.name[:-len(".gz")]
            if ".from." not in stem:
                continue
            target_part, _, base_hash = stem.partition(".from.")
            target_hash = patch_file.parent.name + target_part
            if (target_hash, base_hash) in reachable_patches:
                continue
            try:
                size = patch_file.stat().st_size
            except OSError:
                continue
            out["orphan_patches"].append(
                {"target_hash": target_hash, "base_hash": base_hash,
                 "path": str(patch_file), "size_bytes": size})
            out["bytes_freed"] += size

    return out


def delete_vacuum_targets(base_dir, targets):
    """DELETE step of archive-before-delete: unlink the enumerated orphan
    payloads and rewrite the enumerated drop-manifests to encoding=dropped.

    MUST be called only AFTER the caller has archived + verified every payload
    in `targets` (archive-before-delete.md ordering). This function performs no
    archiving and no verification — it assumes the caller upheld the ordering.
    Retention drop-manifests are rewritten to encoding=dropped (metadata —
    timestamp/agent/summary/hash — is preserved; only the reconstructable
    payload is freed, and that payload is an orphan blob/patch archived above).

    Returns dict: manifests_dropped, blobs_deleted, patches_deleted, bytes_freed.
    """
    base_dir = Path(base_dir)
    result = {"manifests_dropped": 0, "blobs_deleted": 0,
              "patches_deleted": 0, "bytes_freed": 0}
    for dm in targets.get("drop_manifests", []):
        try:
            m_path = Path(dm["path"])
            m = _read_manifest(m_path)
            m["encoding"] = "dropped"
            m["base"] = None
            _write_manifest(m_path, m)
            result["manifests_dropped"] += 1
        except OSError:
            continue
    for ob in targets.get("orphan_blobs", []):
        try:
            p = Path(ob["path"])
            sz = p.stat().st_size
            p.unlink()
            result["blobs_deleted"] += 1
            result["bytes_freed"] += sz
        except OSError:
            continue
    for op in targets.get("orphan_patches", []):
        try:
            p = Path(op["path"])
            sz = p.stat().st_size
            p.unlink()
            result["patches_deleted"] += 1
            result["bytes_freed"] += sz
        except OSError:
            continue
    return result


# ---------------------------------------------------------------------------
# Legacy per-file-dir drain () — a SEPARATE store from the CAS vacuum
# above. enumerate_vacuum_targets() covers ONLY the content-addressed store
# (.history/{snapshots,blobs,patches}) via a reachability proof. The frozen
# pre-2026-07-16 legacy per-file dirs (copy-on-write timestamped snapshots, one
# dir per tracked file: aspirations.jsonl/, knowledge/, board/, ...) have NO
# manifest/blob/patch model and NO reachability, so they are enumerated +
# archived PATH-PRESERVINGLY, NOT folded into the reachability walk (that would
# violate enumerate_vacuum_targets()'s contract). See
# world/knowledge/tree/system/history-store-gc-cadence.md "Legacy per-file-dir
# drain gap". Gated OFF by default (history_vacuum.drain_legacy_dirs) — see
# history_vacuum_archive.run_legacy_drain().
# ---------------------------------------------------------------------------

# The content-addressed-store dirs the CAS vacuum owns; everything ELSE under
# .history/ (except operational dotfiles) is legacy. MUST stay in sync with the
# dirs enumerate_vacuum_targets() walks (snapshots_root/blobs_root/patches_root)
# — if the CAS store ever adds a top-level dir, add it here too, or the legacy
# drain would misclassify it. The OFF-by-default drain gate + the mandatory
# pre-flip dry-run enumeration review are the backstops for this sync contract.
_NEW_STORE_DIRS = ("snapshots", "blobs", "patches")


def _append_legacy_file(f, history_dir, out):
    """Add one legacy file to the enumeration (path-preserving rel_path)."""
    try:
        size = f.stat().st_size
    except OSError:
        return
    rel = f.relative_to(history_dir).as_posix()
    out["legacy_files"].append(
        {"rel_path": rel, "path": str(f), "size_bytes": size})
    out["bytes_freed"] += size


def enumerate_legacy_dir_targets(base_dir):
    """ENUMERATE the frozen legacy per-file .history dirs for archive-before-delete.

    READ-ONLY — mutates nothing. Enumerates every file under the legacy entries
    so history_vacuum_archive.run_legacy_drain() can archive + verify them to the
    durable graveyard BEFORE delete_legacy_targets() unlinks them
    (archive-before-delete.md ordering; rb-2859 single-copy-store caution).

    Legacy entries = top-level DIRECTORIES of .history/ that are NEITHER a
    content-addressed-store dir (_NEW_STORE_DIRS) NOR an operational dotfile
    (.vacuum-last-run, .vacuum.lock, ...). A top-level FILE is never one: that is
    where learning-routing-repair.py keeps the undo rows of its repairs, and it
    still writes there. Items are PATH-PRESERVING: rel_path is
    relative to .history/, because legacy files are NOT content-addressed and a
    restore must land at the historical path (not a hash-derived path). Symlinks
    are skipped (never archive/delete a symlink target outside the tree).

    Returns dict:
      legacy_files: [{"rel_path","path","size_bytes"}, ...]  # rel to .history/
      entries:      [<top-level legacy entry name>, ...]     # for dry-run review
      bytes_freed:  int
    """
    base_dir = Path(base_dir)
    history_dir = base_dir / ".history"
    out = {"legacy_files": [], "entries": [], "bytes_freed": 0}
    if not history_dir.exists():
        return out
    for entry in sorted(history_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name in _NEW_STORE_DIRS:
            continue  # CAS store — owned by enumerate_vacuum_targets()
        if name.startswith("."):
            continue  # operational dotfiles (.vacuum-last-run, .vacuum.lock)
        if entry.is_symlink():
            continue  # never follow a symlink out of the .history tree
        if not entry.is_dir():
            continue  # another tool's log, not a tracked file's old versions
        out["entries"].append(name)
        for f in entry.rglob("*"):
            if f.is_symlink() or not f.is_file():
                continue
            _append_legacy_file(f, history_dir, out)
    return out


def delete_legacy_targets(base_dir, targets):
    """DELETE step for the legacy-dir drain: unlink the enumerated legacy files,
    then prune now-empty legacy dirs bottom-up.

    MUST be called only AFTER the caller archived + verified every file in
    targets["legacy_files"] (archive-before-delete.md ordering). Performs no
    archiving/verification. Never removes .history/ itself or a CAS store dir —
    it only prunes empty dirs UNDER the enumerated legacy top-level entries.

    Returns dict: files_deleted, dirs_pruned, bytes_freed.
    """
    base_dir = Path(base_dir)
    history_dir = base_dir / ".history"
    result = {"files_deleted": 0, "dirs_pruned": 0, "bytes_freed": 0}
    for lf in targets.get("legacy_files", []):
        try:
            p = Path(lf["path"])
            sz = p.stat().st_size
            p.unlink()
            result["files_deleted"] += 1
            result["bytes_freed"] += sz
        except OSError:
            continue
    # Prune now-empty dirs under each legacy top-level entry, deepest-first, then
    # the top-level entry itself. Guarded to never touch .history/ or a CAS dir.
    for name in targets.get("entries", []):
        if name in _NEW_STORE_DIRS or name.startswith("."):
            continue  # defense-in-depth: never prune a CAS/operational entry
        top = history_dir / name
        if not top.exists() or not top.is_dir():
            continue  # already gone — nothing to prune
        subdirs = [p for p in top.rglob("*") if p.is_dir() and not p.is_symlink()]
        for d in sorted(subdirs, key=lambda p: len(p.parts), reverse=True):
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    result["dirs_pruned"] += 1
            except OSError:
                continue
        try:
            if top.is_dir() and not any(top.iterdir()):
                top.rmdir()
                result["dirs_pruned"] += 1
        except OSError:
            pass
    return result


# ---------------------------------------------------------------------------
# Tiny CLI for ad-hoc poking
# ---------------------------------------------------------------------------

def main():
    import argparse
    parser = argparse.ArgumentParser(description="CAS-delta history store (Stage 0)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    list_p = sub.add_parser("list", help="List snapshots for a file")
    list_p.add_argument("file")
    list_p.add_argument("--base-dir", required=True)

    vacuum_p = sub.add_parser("vacuum", help="Identify (and optionally delete) orphan storage")
    vacuum_p.add_argument("--base-dir", required=True)
    vacuum_p.add_argument("--apply", action="store_true",
                          help="Actually delete (default: dry-run)")
    vacuum_p.add_argument("--metadata-only-after-days", type=int, default=None)

    args = parser.parse_args()

    if args.cmd == "list":
        for s in list_snapshots(args.file, args.base_dir):
            print(f"  {s['snapshot_id']}  {s['timestamp']}  by {s['agent']}  "
                  f"({s['encoding']}, {s['size_bytes']} bytes)")
            if s.get("summary"):
                print(f"      {s['summary']}")
    elif args.cmd == "vacuum":
        r = vacuum(args.base_dir, dry_run=not args.apply,
                   metadata_only_after_days=args.metadata_only_after_days)
        verb = "would delete" if not args.apply else "deleted"
        print(f"manifests dropped: {r['manifests_dropped']}")
        print(f"blobs {verb}: {r['blobs_deleted']}")
        print(f"patches {verb}: {r['patches_deleted']}")
        print(f"bytes {('would be ' if not args.apply else '')}freed: {r['bytes_freed']:,}")


if __name__ == "__main__":
    main()
