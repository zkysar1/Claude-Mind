"""Composite layout for a whole-file-rewritten JSONL store: one head plus keyed segments ().

WHY THIS EXISTS. The world goal queue is one JSONL file that every goal mutation rewrites
whole, so the object store receives the full file (tens of MB) per change. A composite
layout stores a small HEAD and, per (aspiration, goal-id range), one SEGMENT of goals; a
mutation then PUTs the head plus the one segment it touched. Measured on the live file
(g-358-202, 2026-10-02): 223,975 B head, 89 segments at span 250, 505,289 B per mutation at the median
segment (64.5x smaller than the whole file) and 1,818,070 B at the largest (17.9x).

THE SEAM. The LOCAL file stays one legacy file. Only the remote layout changes, so every
local reader is untouched, and the merge handler still receives WHOLE joined bytes (it is
never run over a segment, so a goal that moves across a range edge cannot be misfiled).

THE FORMAT. The head is one JSON line: the format tag, the span, the md5 and size of the
JOINED legacy bytes, the aspiration records with `goals` kept in place and EMPTY, and a
manifest of segment key -> md5/bytes/goal count. A segment is the JSONL of its goals. The
join orders each aspiration's goals by plain STRING order of the goal id (the order the
merge handler emits; NUMERIC order differs, and counting inversions in it is how an earlier
draft reported 81 phantom ones) and then appends the goals the head lists under `tails`, in
the order it records. A live list is a sorted prefix plus a tail whenever a goal was added
since the last merge, because `aspirations.py` appends and only the merge sorts: 97 of 200
versions of the live key sampled across 2026-09-25 to 2026-10-03 carried a tail of 1 to 15
goals (U9), and a file whose lists are all sorted was one instant's snapshot. `split` writes
the ids after the longest ascending prefix as the head's `tails` (the key is absent when
there are none, so the head of a sorted file is unchanged), so any order is reproduced byte
for byte. A segment is the sorted bucket whatever the order, so a tail costs head bytes and
no segment.

IMMUTABLE SEGMENTS. A segment is stored under a content-addressed object name
(`segment_object_name`: key plus md5) and is never overwritten, so the head PUT (a
compare-and-swap on the head's ETag) is the ONLY commit point: a writer that dies after
some segment PUTs leaves orphans, never a head whose manifest disagrees with a stored
segment, and a reader always sees the exact objects its head names. In-place segments
under a head-only fence cannot give that: a crash between the two PUTs leaves the old
head over new segment bytes. The price is orphan objects. A content-addressed segment never
goes noncurrent, so no lifecycle rule expires it; the writer's grace-window garbage collection
deletes the names the current head no longer lists (g-358-202 outcome 6, condition C1).

THE STORED HEAD (g-358-202 U2d, outcome 6 condition C2). The head is stored PLAIN, never gzipped, and
`pad_head` blank-pads it to HEAD_MIN_BYTES: the object store inlines a small object into its per-key
metadata file beside every retained version, so a head that fell under the inline threshold would be
rewritten with all of them on each PUT (rb-12204). A store under MIN_RAW_BYTES is not worth the layout
and goes whole, as does one that is NotSplittable.

ORPHAN GC IS PLANNED HERE AND PERFORMED ELSEWHERE (g-358-202 U2e). `plan_gc` is pure: given the segment
directory's listing, the head just read and a first-seen ledger, it names the segment objects the head no
longer lists that have stayed unlisted for a whole grace window, and refuses (deletes nothing) whenever the
listing and the head cannot be trusted to agree. It deletes nothing itself. The read-only pass that feeds it is
`OwnCloudBackend.composite_gc_enumerate`; the pass that deletes from its plan is `composite_gc_apply`, behind its
own default-OFF flag (`should_gc`, OWNCLOUD_COMPOSITE_GC) and a grace floor (`gc_grace_ok`). It archives each object
to an S3 prefix outside the governed roots (`gc_archive_key`) and reads the copy back BEFORE deleting it, writes a
receipt there before the first delete, looks at the head again right before each single delete, and afterwards puts back
from the archive any deleted object the head now names (`composite_gc_restore`, which also serves a later sweep):
the writer treats a 412 on a segment PUT as 'already there', so a head can re-reference an object this pass is
about to delete.

THE ARCHIVE'S PRUNING IS PLANNED HERE TOO (g-358-202 U28). The archive holds the only copy of what a versioned delete
removed (U8) and grows by what the collector removes, so a rule owns its end. `plan_archive_prune` is pure: it names the
archive runs whose retention has passed (GC_PRUNE_AFTER_S, never shorter), whose receipt reads `done` for this store, and
none of whose objects the head still names while the store lacks them. Only a name that is a run id is ever a candidate;
`_state` and `_pruned` (a pruned run's tombstone) are skipped and any other name is reported and left alone. It
removes nothing.

THE INVARIANT. `split` proves `join(split(x)) == x` before returning, and refuses
(`NotSplittable`) anything it cannot reproduce byte-for-byte; the caller then PUTs the
whole object instead. `join` verifies every segment against the manifest and the result
against the head's md5 (`IntegrityError`), so a missing or stale segment fails loudly.

READ SIDE ALWAYS ON, WRITE SIDE FLAG-GATED (g-358-202 U2c; the gzip codec's order, readers first).
`read_whole` joins any composite head of an allowlisted store (`reads_composite`: the static
allowlist, NOT the env flag): a box whose flag is unset must still read a head that a flagged box
wrote, and an old-code reader would read a head as the whole file. `should_composite` is the WRITER
gate (default OFF, scoped to the environment-ids named in OWNCLOUD_COMPOSITE_STORES, exactly as the
gzip codec's flag is); the backend's PUT seam (OwnCloudBackend._store_put, U2d) consults it. No
environment may be named until its readers are attested.

NO I/O HERE. `read_whole` takes its two I/O steps (fetch a segment object, re-read the head) as
callables, so the backend and the raw-S3 readers share one join, one bounded retry and one fence
rule instead of keeping copies. `decode_whole` is the raw-S3 readers' one entry to it (g-358-202 U3):
the codec's decode (it drains the response body and does nothing else) and, for a head only, the
backend's own join.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import math
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple

import _owncloud_codec as _codec

FORMAT = "composite-v1"
SEGMENT_SPAN = 250
SEGMENT_DIR = ".composite"  # beside the head object; in owncloud_sync._EXCLUDE_DIRS, so never mirrored
READ_ATTEMPTS = 3
HEAD_MIN_BYTES = 256 * 1024  # the stored head is at least this. U9 measured the versioned MinIO inlining up to 16,384 B (17,408 B is not), so this is 16x the threshold and 2x the unversioned 128 KiB default; it costs 27 KB per write while the head is 235 KB, and nothing once the head is larger
MIN_RAW_BYTES = 4 * 1024 * 1024  # a store under this goes whole: its PUT is already cheap, and the head floor alone would cost more
FLAG_ENV = "OWNCLOUD_COMPOSITE_STORES"
ALLOWLIST = ("world/aspirations.jsonl",)  # the measured churn leader (): one explicit file
GC_GRACE_S = 14 * 24 * 3600  # my choice, not a measurement: at least the head key's noncurrent window (7 d on MinIO, 14 d on AWS, guard-6837), so an orphan outlives every retained head version that could name it
GC_MAX_DELETE = 2000  # measured 2026-12-25 (): orphans arrive at 4,350 a day on average and 7,706 at the peak, so the tick's 6 passes a day must collect more than that; at 500 a pass spent 19 to 87 s on archive copies and 6 to 27 s on deletes
GC_FLAG_ENV = "OWNCLOUD_COMPOSITE_GC"  # the environment ids whose orphans a DELETE pass may collect: its own flag, never implied by FLAG_ENV (a writer flag does not license deletion)
GC_ARCHIVE_DIR = "_composite-gc-archive"  # under the env prefix beside the governed roots (world, meta, agents), not inside one: the sync layer pulls only those roots, so it never mirrors an archive
FRESHEN_MARGIN_S = 24 * 3600  # my choice, not a measurement: a writer re-PUTs a segment it finds present once it is within this much of collectable, so the margin only has to exceed the time between a write's first segment PUT and its head commit; a segment is re-PUT at most once per GC_GRACE_S - FRESHEN_MARGIN_S however many writes find it
GC_MTIME_SLOP_S = 2.0  # a listing reports an object's last_modified to the millisecond and a HEAD to the second, so one unchanged object can read up to a second apart between them
_HEAD_PREFIX = ('{"composite": "%s"' % FORMAT).encode("ascii")
_SAFE_ASP = re.compile(r"^[A-Za-z0-9_.-]+$")
_NUM_TAIL = re.compile(r"-(\d+)$")
_GOAL_RANGE = re.compile(r"(?:[0-9]+|x)\Z")  # the part of a segment key after the aspiration, as `goal_token` makes it
_CENSUS_RANGE = re.compile(r"census\Z")  # the census bucket of : one content-addressed segment per aspiration
_OBJECT_NAME = re.compile(r"^[A-Za-z0-9_.-]+/(?:[0-9]+|x|census)\.[0-9a-f]{32}\.jsonl$")  # what `segment_object_name` writes for a key `split` makes; `census` is 's census bucket


class CompositeError(Exception):
    pass


class NotSplittable(CompositeError):
    """The input cannot take the composite layout; the caller PUTs the whole object."""


class IntegrityError(CompositeError):
    """The head and its segments disagree, or the bytes are not a composite head."""


class PartialRestoreError(CompositeError):
    """A restore that put SOME objects back and could not put others ( note 2b).

    `restored` names what went back, `failures` maps each name it could not to why. The caller reports both and
    keeps going: one bad copy must not keep the remaining names from being restored, forever."""

    def __init__(self, message: str, restored=None, failures=None):
        super().__init__(message)
        self.restored = list(restored or [])
        self.failures = dict(failures or {})


class SegmentMissing(CompositeError):
    """No object exists under a segment name the head lists."""


class Split(NamedTuple):
    head: bytes
    segments: Dict[str, bytes]
    manifest: Dict[str, dict]


def dumps(obj) -> str:
    # The writer's canonical form: the backend's JSONL text helper is json.dumps(it, ensure_ascii=True).
    return json.dumps(obj, ensure_ascii=True)


def is_head(data: bytes) -> bool:
    return data.startswith(_HEAD_PREFIX)


def goal_token(goal_id: str, span: int = SEGMENT_SPAN) -> str:
    m = _NUM_TAIL.search(goal_id)
    return str(int(m.group(1)) // span) if m else "x"


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _order_tail(ids: List[str]) -> List[str]:
    """The ids after the longest strictly ascending prefix of `ids`, in file order: what sorting cannot recover.
    Empty for a list in plain string order, which is every list a merge has just written."""
    for k in range(1, len(ids)):
        if ids[k - 1] > ids[k]:
            return ids[k:]
    return []


def _in_head_order(asp: Any, goals: List[dict], tail: Any) -> List[dict]:
    """`goals` in the file's order: sorted by id, then the goals the head lists as a tail, in the order it records."""
    if not tail:
        return sorted(goals, key=lambda g: g["id"])
    if not isinstance(tail, list) or any(not isinstance(i, str) for i in tail) or len(set(tail)) != len(tail):
        raise IntegrityError("%s: the head's tail is not a list of distinct ids" % asp)
    by_id = {g["id"]: g for g in goals}
    for gid in tail:
        if gid not in by_id:
            raise IntegrityError("%s: the head's tail names %s, which no segment holds" % (asp, gid))
    tailed = set(tail)
    return sorted((g for g in goals if g["id"] not in tailed), key=lambda g: g["id"]) + [by_id[i] for i in tail]


# --- The fast path (, ) ---------------------------------------------------------------
# `split` and `join` used to re-derive everything from the bytes on every call: `split` parses every goal,
# re-serializes it, then proves its round trip with a `join` that parses and re-serializes every goal again.
# One write calls `split` twice (the refresh's `plan_refresh` over the local file, the write's `plan_write`
# over the new bytes) and, after a peer's write, `join` once. Measured 2026-11-23 on a 42.5 MB queue of
# 5,253 goals: split 2.09 s, plan_refresh 2.21 s, plan_write 2.12 s, join 1.07 s, about 5.4 s of CPU per
# write inside the store's write lock, which every writer in the fleet waits on. Almost all of it re-derives
# what the process already knew: a write changes one aspiration line, a refresh fetches a segment or two.
#
# So the fast path keeps what it derived, keyed by the md5 of the bytes it was derived from:
#   _LINES     (line md5, span) -> the parts of one canonical record line (its shell, goal texts, segments)
#   _SEGMENTS  segment md5 -> the (goal id, goal text) pairs that segment body holds, and the body itself, so a
#              body this process cut or verified is recognized by identity and never hashed again
#   _CARRIED   (file md5, span) -> the segments `split` cut that whole file into (what plan_refresh needs)
# A cached value is a pure function of the bytes its key digests, so a hit cannot be stale.
#
# THE EQUIVALENCE RULE. The fast path returns only on the happy path and only after the slow path's own
# integrity checks (each segment's md5 against the manifest, the joined md5, the round trip). On ANY anomaly
# it returns None and the slow path runs, so every refusal and every error message is the slow path's, byte
# for byte. OWNCLOUD_COMPOSITE_CACHE_MB=0 turns the fast path off; unset, the caches may hold CACHE_DEFAULT_MB.
CACHE_ENV = "OWNCLOUD_COMPOSITE_CACHE_MB"
CACHE_DEFAULT_MB = 256  # my value, not a measurement: 5/8 for lines, 3/8 for segments; one full set of the 42.5 MB queue is charged about 84 MB to each, and the two share those bytes
_CARRIED_MAX = 4
_cache_lock = threading.Lock()
_LINES: "OrderedDict[Tuple[str, int], _Line]" = OrderedDict()
_SEGMENTS: "OrderedDict[str, Tuple[Tuple[Tuple[str, str], ...], int]]" = OrderedDict()
_CARRIED: "OrderedDict[Tuple[str, int], Dict[str, bytes]]" = OrderedDict()
_cache_cost = {"lines": 0, "segments": 0}
_SENTINEL = "\x00composite-goals-" + uuid.uuid4().hex  # stands in for a record's goals while its shell is serialized
_SENTINEL_JSON = json.dumps(_SENTINEL, ensure_ascii=True)
# : stands in for a record's archived_census while its shell is serialized, so the census rides in its
# own content-addressed segment instead of in every head. The census keeps its KEY in place in the head record (the
# marker occupies it) so the joined bytes stay byte-exact.
# FIXED, never per-process: the 2026-12-25 outages came from a uuid4().hex marker STORED in the head, which only the
# writing process could read back. A constant every process and every restart computes the same way, so the head a
# box writes is readable by every other box running this code. It still only reaches the store once
# OWNCLOUD_COMPOSITE_LAYOUTS names segment:census (see `census_layout_on`): until then `split` keeps the census in
# the head exactly as today, so no reader anywhere meets a shape it does not know.
_CENSUS_MARKER = "\x00composite-census-v1"
_CENSUS_MARKER_JSON = json.dumps(_CENSUS_MARKER, ensure_ascii=True)
CENSUS_TOKEN = "census"  # the segment key bucket holding an aspiration's census: "<asp>/census"
PARTS_ENV = "OWNCLOUD_COMPOSITE_LAYOUTS"  # the shared switch, named in .claude/settings.json (same name the layout guard reads)


def census_layout_on(env: Optional[Mapping[str, str]] = None) -> bool:
    """Is the census part switched on for THIS process? True only when OWNCLOUD_COMPOSITE_LAYOUTS names
    `segment:census`. The writer half of g-374-17839: readers accept both shapes always, the writer emits the new
    one only under this name. Pure: an env mapping may be passed for tests."""
    raw = os.environ.get(PARTS_ENV, "") if env is None else env.get(PARTS_ENV, "")
    return "segment:" + CENSUS_TOKEN in {part.strip() for part in raw.split(",")}


class _Line(NamedTuple):
    asp: Optional[str]                              # the aspiration id; None for a record without goals
    shell: str                                      # dumps of the record with goals emptied (the head's copy)
    goals: Tuple[Tuple[str, str], ...]              # (goal id, goal text) in file order
    tail: Tuple[str, ...]                           # what _order_tail gives for those ids
    segments: Tuple[Tuple[str, bytes, str, int], ...]  # (key, body, md5, goal count), keys in sorted order
    census: Optional[dict] = None                  # the record's archived_census (); None when absent
    cost: int = 0                                  # bytes this entry holds, roughly (LAST field: the cache
                                                   # recovers cost from [-1], so nothing may follow it)


def _cache_budget() -> int:
    raw = os.environ.get(CACHE_ENV, "").strip()
    try:
        mb = float(raw) if raw else float(CACHE_DEFAULT_MB)
    except ValueError:
        mb = float(CACHE_DEFAULT_MB)
    return int(mb * 1024 * 1024) if mb > 0 else 0


def _cache_put(cache: OrderedDict, slot: str, key, value, cost: int, budget: int) -> None:
    with _cache_lock:
        old = cache.pop(key, None)
        if old is not None:
            _cache_cost[slot] -= old[-1]
        cache[key] = value
        _cache_cost[slot] += cost
        while _cache_cost[slot] > budget and len(cache) > 1:
            _key, evicted = cache.popitem(last=False)
            _cache_cost[slot] -= evicted[-1]


def _cache_get(cache: OrderedDict, key):
    with _cache_lock:
        value = cache.get(key)
        if value is not None:
            cache.move_to_end(key)
        return value


def clear_caches() -> None:
    """Drop everything the fast path holds (tests; an operator who suspects it)."""
    with _cache_lock:
        _LINES.clear()
        _SEGMENTS.clear()
        _CARRIED.clear()
        _cache_cost["lines"] = _cache_cost["segments"] = 0


def _lines_budget() -> int:
    return _cache_budget() * 5 // 8


def _segments_budget() -> int:
    return _cache_budget() * 3 // 8


def _assemble(shell: dict, texts: List[str], census: Optional[dict] = None) -> Optional[str]:
    """The record line dumps(shell with these goals) gives, from the goals' own texts: the shell is serialized
    with a sentinel where its goals belong and the texts are spliced in, so no goal is parsed or re-dumped.
    Equal to the slow path's line because a nested value serializes exactly as it does alone (no indent,
    default separators). None if the sentinel does not appear exactly once. The pieces are joined once, so
    the line is copied once (pairwise concatenation copied a 24 MB line four times).

    `census` (g-374-17839) replaces a sentinel the shell already carries at archived_census with the census's
    canonical dumps, so the census rides in its own segment while the joined line stays byte-exact. None keeps
    the marker, which is what a shell without a census carries. The census must serialize exactly as it does
    alone (a nested value), so the round trip proves it."""
    obj = dict(shell)
    obj["goals"] = _SENTINEL
    text = dumps(obj)
    if text.count(_SENTINEL_JSON) != 1:
        return None
    if census is not None:
        marker = _CENSUS_MARKER_JSON
        if text.count(marker) != 1:
            return None
        at = text.find(marker)
        census_text = dumps(census)
        text = text[:at] + census_text + text[at + len(marker):]
    at = text.find(_SENTINEL_JSON)
    pieces = [text[:at], "["]
    for n, piece in enumerate(texts):
        if n:
            pieces.append(", ")
        pieces.append(piece)
    pieces.append("]")
    pieces.append(text[at + len(_SENTINEL_JSON):])
    return "".join(pieces)


def _ordered(entries: List[Tuple[str, str]], tail: Any) -> Optional[List[Tuple[str, str]]]:
    """`_in_head_order` over (goal id, text) pairs: the same sort, the same tail, the same last-wins id map.
    None wherever `_in_head_order` would raise."""
    if not tail:
        return sorted(entries, key=lambda e: e[0])
    if not isinstance(tail, list) or any(not isinstance(i, str) for i in tail) or len(set(tail)) != len(tail):
        return None
    by_id = {}
    for entry in entries:
        by_id[entry[0]] = entry
    if any(gid not in by_id for gid in tail):
        return None
    tailed = set(tail)
    return sorted((e for e in entries if e[0] not in tailed), key=lambda e: e[0]) + [by_id[i] for i in tail]


def _line_record(asp: str, shell: str, goals: Tuple[Tuple[str, str], ...], span: int,
                 census: Optional[dict] = None) -> Optional[_Line]:
    """The parts `split` cuts one aspiration line into, from its goals in file order. None where `split`
    would refuse (a goal id repeated in a bucket) or where ordering the goals by `join`'s rule would not give
    the file order back.

    `census` (g-374-17839) rides in the shell as a fixed marker (see `_CENSUS_MARKER`) and in a segment keyed
    `<asp>/census` whose body is the census's canonical dumps plus a newline; with it absent the shell carries
    nothing and no census segment is cut. The census is never part of the goal ordering: it is one value, not a
    list, so no tail check applies to it."""
    buckets: Dict[str, Dict[str, str]] = {}
    for gid, text in goals:
        bucket = buckets.setdefault("%s/%s" % (asp, goal_token(gid, span)), {})
        if gid in bucket:
            return None
        bucket[gid] = text
    tail = tuple(_order_tail([gid for gid, _text in goals]))
    if _ordered(list(goals), list(tail)) != list(goals):
        return None
    segments = []
    held = 0
    for key in sorted(buckets):
        items = tuple(sorted(buckets[key].items()))
        body = "".join(text + "\n" for _gid, text in items).encode("ascii")
        md5 = _md5(body)
        known = _cache_get(_SEGMENTS, md5)
        if known is not None and known[1] == body:
            body = known[1]  # one object per body, so `_known_md5` recognizes it wherever it is passed
        else:
            _cache_put(_SEGMENTS, "segments", md5, (items, body, 2 * len(body)), 2 * len(body), _segments_budget())
        segments.append((key, body, md5, len(items)))
        held += len(body)
    if census is not None:
        body = (dumps(census) + "\n").encode("ascii")
        md5 = _md5(body)
        known = _cache_get(_SEGMENTS, md5)
        if known is not None and known[1] == body:
            body = known[1]  # one object per body, so `_known_md5` recognizes it wherever it is passed
        else:
            _cache_put(_SEGMENTS, "segments", md5, ((), body, 2 * len(body)), 2 * len(body), _segments_budget())
        segments.append(("%s/%s" % (asp, CENSUS_TOKEN), body, md5, 0))
        held += len(body)
    segments.sort(key=lambda entry: entry[0])
    return _Line(asp, shell, goals, tail, tuple(segments), census, held * 2 + len(shell))


def _parse_line(bline: bytes, span: int) -> Optional[_Line]:
    """One record line, parsed once: None for anything `split` would refuse or could not reproduce exactly."""
    try:
        text = bline.decode("utf-8")
        obj = json.loads(text)
    except ValueError:  # UnicodeDecodeError is a ValueError
        return None
    if not isinstance(obj, dict):
        return None
    if "goals" not in obj:
        shell = dumps(obj)
        return _Line(None, shell, (), (), (), None, len(shell)) if shell == text else None
    asp = obj.get("id")
    if not isinstance(asp, str) or not _SAFE_ASP.match(asp) or not isinstance(obj["goals"], list):
        return None
    goals = []
    for g in obj["goals"]:
        gid = g.get("id") if isinstance(g, dict) else None
        if not isinstance(gid, str):
            return None
        goals.append((gid, dumps(g)))
    obj["goals"] = []
    # : under the flag the census rides in its own segment behind the fixed marker, so it never
    # rides in the head. Without the flag, or without a census, the line is cut exactly as before: the census
    # stays in the shell, no marker, no census segment.
    census = None
    if census_layout_on() and "archived_census" in obj:
        census = obj.pop("archived_census")
        if not isinstance(census, dict):
            return None
        obj["archived_census"] = _CENSUS_MARKER
    shell = dumps(obj)
    if _assemble(obj, [t for _gid, t in goals], census) != text:  # not the canonical form: split refuses its round trip
        return None
    return _line_record(asp, shell, tuple(goals), span, census)


def _line_parts(bline, span: int) -> Optional[_Line]:
    """`bline` is one record line without its newline: bytes, or a memoryview over the file, which is copied
    only when this process has never cut that line."""
    key = (_md5(bline), span)
    part = _cache_get(_LINES, key)
    if part is None:
        part = _parse_line(bytes(bline), span)
        if part is not None:
            _cache_put(_LINES, "lines", key, part, part.cost, _lines_budget())
    return part


def _remember_carried(raw_md5: str, span: int, segments: Mapping[str, bytes]) -> None:
    with _cache_lock:
        _CARRIED[(raw_md5, span)] = dict(segments)
        _CARRIED.move_to_end((raw_md5, span))
        while len(_CARRIED) > _CARRIED_MAX:
            _CARRIED.popitem(last=False)


def _split_fast(raw: bytes, span: int) -> Optional[Split]:
    """`split` from cached line parts: only a line whose bytes this process has not cut before is parsed. The
    lines are read through a memoryview, so the file is not copied into one object per line (90 ms here)."""
    if _cache_budget() <= 0 or is_head(raw) or (raw and not raw.endswith(b"\n")):
        return None
    parts = []
    seen = set()
    view = memoryview(raw)
    start = 0
    while start < len(raw):
        end = raw.index(b"\n", start)  # the last line ends with one: checked above
        part = _line_parts(view[start:end], span)
        if part is None:
            return None
        if part.asp is not None:
            if part.asp in seen:
                return None
            seen.add(part.asp)
        parts.append(part)
        start = end + 1
    segments: Dict[str, bytes] = {}
    manifest: Dict[str, dict] = {}
    tails: Dict[str, List[str]] = {}
    for part in parts:
        for key, body, md5, count in part.segments:
            segments[key] = body
            manifest[key] = {"md5": md5, "bytes": len(body), "goals": count}
        if part.tail:
            tails[part.asp] = list(part.tail)
    keys = sorted(segments)
    segments = {k: segments[k] for k in keys}
    manifest = {k: manifest[k] for k in keys}
    joined = _md5(raw)
    doc = {"composite": FORMAT, "span": span, "joined_md5": joined, "joined_bytes": len(raw),
           "aspirations": [json.loads(part.shell) for part in parts], "segments": manifest}
    if tails:
        doc["tails"] = tails
    head = (dumps(doc) + "\n").encode("ascii")
    # The round trip, as the slow path proves it, minus the digests: these segments are the bytes this process
    # just hashed into the manifest, and the join is compared with `raw` itself, which its md5 only stands for.
    if _join_fast(head, segments, remember=False, verify=False) != raw:
        return None
    _remember_carried(joined, span, segments)
    return Split(head, segments, manifest)


def _segment_entries(md5: str, body: bytes) -> Optional[Tuple[Tuple[str, str], ...]]:
    """The (goal id, goal text) pairs of one segment body whose md5 the caller has checked. A text is taken
    as it stands only when it is already the canonical dumps of its goal, which every body `split` writes is."""
    held = _cache_get(_SEGMENTS, md5)
    if held is not None:
        return held[0]
    entries = []
    for line in body.decode("utf-8").split("\n")[:-1]:
        goal = json.loads(line)
        gid = goal.get("id") if isinstance(goal, dict) else None
        if not isinstance(gid, str) or dumps(goal) != line:
            return None
        entries.append((gid, line))
    entries = tuple(entries)
    _cache_put(_SEGMENTS, "segments", md5, (entries, body, 2 * len(body)), 2 * len(body), _segments_budget())
    return entries


def _known_md5(body: bytes, md5: Any) -> bool:
    """True when `body` is the very object `_SEGMENTS` holds under `md5`: its digest was taken when it was
    stored and bytes cannot change, so the digest need not be taken again. An equal but distinct object, or
    any md5 that is not a string, answers False and is hashed exactly as before."""
    if not isinstance(md5, str) or _cache_budget() <= 0:
        return False
    held = _cache_get(_SEGMENTS, md5)
    return held is not None and held[1] is body


def _join_fast(head: bytes, segments: Mapping[str, bytes], remember: bool = True,
               verify: bool = True) -> Optional[bytes]:
    """`join` without parsing or re-serializing a goal: segment entries come from the cache (or are parsed
    once), each record line is assembled from its shell and its goals' texts, and the result must match the
    head's joined md5. With `remember`, the lines it assembles are kept for the next `split`. With `verify`
    off, no digest is taken: only `split` passes that, for segments it has just cut and hashed itself, and it
    compares the result with the bytes it split."""
    if _cache_budget() <= 0:
        return None
    try:
        doc = _parse_head(head)
        manifest = doc["segments"]
        tails = doc.get("tails", {})
        if not isinstance(tails, dict):
            return None
        held = {shell.get("id") for shell in doc["aspirations"] if "goals" in shell}
        if any(asp not in held for asp in tails):
            return None
        span = doc.get("span", SEGMENT_SPAN)
        keys_of: Dict[str, List[str]] = {}
        for key in manifest:
            keys_of.setdefault(key.split("/", 1)[0], []).append(key)
        lines: List[bytes] = []
        pending = []
        for shell in doc["aspirations"]:
            if "goals" not in shell:
                lines.append(dumps(shell).encode("ascii"))
                continue
            # : under the flag the census rides behind the fixed marker in its own segment; the
            # marker is restored here and the census segment is skipped below (it holds no goals).
            census = None
            if shell.get("archived_census") == _CENSUS_MARKER:
                census_key = "%s/%s" % (shell.get("id"), CENSUS_TOKEN)
                body = segments.get(census_key)
                if body is None:
                    return None
                md5 = manifest[census_key]["md5"]
                if verify and not _known_md5(body, md5) and _md5(body) != md5:
                    return None
                census_lines = body.decode("utf-8").split("\n")[:-1]
                if len(census_lines) != 1 or dumps(json.loads(census_lines[0])) != census_lines[0]:
                    return None  # not the canonical form the writer cut: the slow path decides
                census = json.loads(census_lines[0])
            entries: List[Tuple[str, str]] = []
            for key in keys_of.get(shell.get("id"), ()):
                if _CENSUS_RANGE.match(key.rpartition("/")[2]):
                    continue  # the census segment is not a goal bucket
                body = segments.get(key)
                if body is None:
                    return None
                md5 = manifest[key]["md5"]
                if verify and not _known_md5(body, md5) and _md5(body) != md5:
                    return None
                got = _segment_entries(md5, body)
                if got is None:
                    return None
                entries.extend(got)
            ordered = _ordered(entries, tails.get(shell.get("id")))
            if ordered is None:
                return None
            text = _assemble(shell, [t for _gid, t in ordered], census)
            if text is None:
                return None
            line = text.encode("ascii")
            lines.append(line)
            pending.append((line, shell, ordered, census))
        lines.append(b"")  # the file's last newline, in the same join: one copy of the file, not two
        raw = b"\n".join(lines)
        if verify and _md5(raw) != doc["joined_md5"]:
            return None
    except Exception:  # noqa: BLE001 - any surprise means: let the slow path decide, and raise its own error
        return None
    if remember and isinstance(span, int) and span > 0:
        for line, shell, ordered, census in pending:
            key = (_md5(line), span)
            if _cache_get(_LINES, key) is None and isinstance(shell.get("id"), str):
                part = _line_record(shell["id"], dumps(shell), tuple(ordered), span, census)
                if part is not None:
                    _cache_put(_LINES, "lines", key, part, part.cost, _lines_budget())
    return raw


def split(raw: bytes, span: int = SEGMENT_SPAN) -> Split:
    return _split_fast(raw, span) or _split_slow(raw, span)


def _split_slow(raw: bytes, span: int = SEGMENT_SPAN) -> Split:
    if is_head(raw):
        raise NotSplittable("input is already a composite head")
    if raw and not raw.endswith(b"\n"):
        raise NotSplittable("no trailing newline")
    try:
        lines = raw.decode("utf-8").split("\n")[:-1]
    except UnicodeDecodeError as exc:
        raise NotSplittable("not UTF-8: %s" % exc)
    shells: List[dict] = []
    buckets: Dict[str, Dict[str, dict]] = {}
    tails: Dict[str, List[str]] = {}
    censuses: Dict[str, dict] = {}  # : asp -> census, for the segments cut below
    seen = set()
    for n, line in enumerate(lines, 1):
        try:
            obj = json.loads(line)
        except ValueError:
            raise NotSplittable("line %d is not JSON" % n)
        if not isinstance(obj, dict):
            raise NotSplittable("line %d is not an object" % n)
        if "goals" in obj:
            asp = obj.get("id")
            if not isinstance(asp, str) or not _SAFE_ASP.match(asp):
                raise NotSplittable("line %d: aspiration id unusable as a segment key" % n)
            if asp in seen:
                raise NotSplittable("duplicate aspiration id %s" % asp)
            seen.add(asp)
            if not isinstance(obj["goals"], list):
                raise NotSplittable("%s: goals is not a list" % asp)
            goals, obj["goals"] = obj["goals"], []
            # : under the flag the census rides in its own segment behind the fixed marker, so it
            # never rides in the head. Without the flag, or without a census, the census stays in the shell.
            census = None
            if census_layout_on() and "archived_census" in obj:
                census = obj.pop("archived_census")
                if not isinstance(census, dict):
                    raise NotSplittable("%s: archived_census is not an object" % asp)
                censuses[asp] = census
                obj["archived_census"] = _CENSUS_MARKER
            ids: List[str] = []
            for g in goals:
                gid = g.get("id") if isinstance(g, dict) else None
                if not isinstance(gid, str):
                    raise NotSplittable("%s: a goal has no string id" % asp)
                bucket = buckets.setdefault("%s/%s" % (asp, goal_token(gid, span)), {})
                if gid in bucket:
                    raise NotSplittable("%s: duplicate goal id %s" % (asp, gid))
                bucket[gid] = g
                ids.append(gid)
            tail = _order_tail(ids)
            if tail:
                tails[asp] = tail
        shells.append(obj)
    segments: Dict[str, bytes] = {}
    manifest: Dict[str, dict] = {}
    for key in sorted(buckets):
        body = "".join(dumps(g) + "\n" for _gid, g in sorted(buckets[key].items())).encode("ascii")
        segments[key] = body
        manifest[key] = {"md5": _md5(body), "bytes": len(body), "goals": len(buckets[key])}
    if census_layout_on():
        for asp, census in sorted(censuses.items()):
            census_key = "%s/%s" % (asp, CENSUS_TOKEN)
            body = (dumps(census) + "\n").encode("ascii")
            segments[census_key] = body
            manifest[census_key] = {"md5": _md5(body), "bytes": len(body), "goals": 0}
    doc = {"composite": FORMAT, "span": span, "joined_md5": _md5(raw), "joined_bytes": len(raw),
           "aspirations": shells, "segments": manifest}
    if tails:
        doc["tails"] = tails
    head = (dumps(doc) + "\n").encode("ascii")
    try:
        rebuilt = join(head, segments)
    except IntegrityError as exc:
        raise NotSplittable("round trip failed: %s" % exc)
    if rebuilt != raw:
        raise NotSplittable("round trip differs from the input")
    return Split(head, segments, manifest)


def _parse_head(head: bytes) -> dict:
    if not is_head(head):
        raise IntegrityError("not a composite head")
    try:
        doc = json.loads(head.decode("utf-8"))
    except ValueError as exc:
        raise IntegrityError("head is not JSON: %s" % exc)
    for field in ("aspirations", "segments", "joined_md5"):
        if field not in doc:
            raise IntegrityError("head has no %s" % field)
    # A part this code cannot place would end in a bare KeyError far from its cause (): name it here.
    # `census` is 's known kind: one content-addressed segment per aspiration behind the fixed marker.
    unknown = sorted(key for key in doc["segments"]
                     if not (_GOAL_RANGE.match(key.rpartition("/")[2])
                             or _CENSUS_RANGE.match(key.rpartition("/")[2])))
    if unknown:
        raise IntegrityError("the head has %d segments of a kind this reader does not know, first %s: a newer or "
                             "uncommitted layout wrote it" % (len(unknown), unknown[0]))
    return doc


def join(head: bytes, segments: Mapping[str, bytes]) -> bytes:
    raw = _join_fast(head, segments)
    return raw if raw is not None else _join_slow(head, segments)


def _join_slow(head: bytes, segments: Mapping[str, bytes]) -> bytes:
    doc = _parse_head(head)
    manifest = doc["segments"]
    tails = doc.get("tails", {})
    if not isinstance(tails, dict):
        raise IntegrityError("the head's tails is not an object")
    held = {shell.get("id") for shell in doc["aspirations"] if "goals" in shell}
    for asp in tails:
        if asp not in held:
            raise IntegrityError("the head lists a tail for %s, an aspiration it does not hold" % asp)
    keys_of: Dict[str, List[str]] = {}
    for key in manifest:
        keys_of.setdefault(key.split("/", 1)[0], []).append(key)
    used_census: set = set()  # census keys the records consumed; an unconsumed one is a shape this code cannot join
    out = []
    for shell in doc["aspirations"]:
        obj = dict(shell)
        if "goals" not in obj:
            out.append(dumps(obj) + "\n")
            continue
        # : the census rides behind the fixed marker in its own segment, so it is restored here and
        # never read out of the goal buckets (a census segment holds no goals; its manifest count is 0).
        census = None
        if obj.get("archived_census") == _CENSUS_MARKER:
            census_key = "%s/%s" % (obj.get("id"), CENSUS_TOKEN)
            used_census.add(census_key)
            census_body = segments.get(census_key)
            if census_body is None:
                raise IntegrityError("segment %s is missing" % census_key)
            if _md5(census_body) != manifest[census_key]["md5"]:
                raise IntegrityError("segment %s does not match the head's manifest" % census_key)
            census_lines = census_body.decode("utf-8").split("\n")[:-1]
            if len(census_lines) != 1:
                raise IntegrityError("segment %s holds %d lines, expected 1" % (census_key, len(census_lines)))
            census = json.loads(census_lines[0])
            if not isinstance(census, dict):
                raise IntegrityError("segment %s does not hold a census object" % census_key)
            obj["archived_census"] = census
        goals = []
        for key in keys_of.get(obj.get("id"), ()):
            if _CENSUS_RANGE.match(key.rpartition("/")[2]):
                continue  # the census segment is not a goal bucket
            body = segments.get(key)
            if body is None:
                raise IntegrityError("segment %s is missing" % key)
            if _md5(body) != manifest[key]["md5"]:
                raise IntegrityError("segment %s does not match the head's manifest" % key)
            goals.extend(json.loads(ln) for ln in body.decode("utf-8").split("\n")[:-1])
        obj["goals"] = _in_head_order(obj.get("id"), goals, tails.get(obj.get("id")))
        out.append(dumps(obj) + "\n")
    # : a census segment no record claims is a shape this code cannot join (the writer used a
    # marker or field this reader does not know): name the part, not a digest mismatch far from its cause.
    unused = sorted(key for key in manifest
                    if _CENSUS_RANGE.match(key.rpartition("/")[2]) and key not in used_census)
    if unused:
        raise IntegrityError("the head has %d census segments no record of this head claims, first %s: a newer "
                             "or uncommitted layout wrote it" % (len(unused), unused[0]))
    raw = "".join(out).encode("ascii")
    if _md5(raw) != doc["joined_md5"]:
        raise IntegrityError("joined bytes do not match the head's md5")
    return raw


class Put(NamedTuple):
    head: bytes
    segments: Dict[str, bytes]  # object name -> body, only objects the old head does not already name


class Refresh(NamedTuple):
    fetch: Dict[str, str]    # logical key -> object name to GET
    reuse: Dict[str, bytes]  # logical key -> bytes the local file already carries


def segment_object_name(key: str, md5: str) -> str:
    return "%s.%s.jsonl" % (key, md5)


def head_object_names(head: bytes) -> frozenset:
    """The segment object names a composite `head` lists: the objects the layout needs. Raises IntegrityError for
    a body that is not a head; a manifest of the wrong shape raises KeyError, TypeError or AttributeError, which
    a caller reading an untrusted head catches with it."""
    return frozenset(segment_object_name(k, m["md5"]) for k, m in _parse_head(head)["segments"].items())


def plan_write(old_head: Optional[bytes], raw: bytes, span: int = SEGMENT_SPAN) -> Put:
    """What one write PUTs: the new head plus only the segment objects the old head does not
    already name. Raises NotSplittable, and the caller then PUTs the whole object. An old head the
    layout cannot read names nothing a write may skip: every segment is PUT, create-only, and the new
    head replaces it. Defense in depth: the one caller holds only heads it wrote or the reader validated
    (`plan_refresh` rejects a manifest `head_object_names` rejects), so no path reaches this today."""
    new = split(raw, span)
    try:
        held = head_object_names(old_head) if old_head and is_head(old_head) else frozenset()
    except (IntegrityError, KeyError, TypeError, AttributeError):
        held = frozenset()
    puts = {segment_object_name(k, m["md5"]): new.segments[k] for k, m in new.manifest.items()}
    return Put(new.head, {n: b for n, b in puts.items() if n not in held})


def pad_head(head: bytes, floor: Optional[int] = None) -> bytes:
    """The head as it is stored: blank-padded after its JSON to `floor` bytes (HEAD_MIN_BYTES by
    default), never shortened. The blanks are inert: `_parse_head` reads the head with json.loads."""
    floor = HEAD_MIN_BYTES if floor is None else floor
    if len(head) >= floor:
        return head
    return head.rstrip(b"\n") + b" " * (floor - len(head)) + b"\n"


def plan_refresh(local_raw: Optional[bytes], remote_head: bytes, local_md5: Optional[str] = None) -> Refresh:
    """What a reader must GET to turn its local file into the file `remote_head` describes:
    every segment whose md5 the local file does not already carry.

    `local_md5` (g-378-13964) is the md5 of `local_raw` when the caller has just taken it, so the file is not
    hashed a second time. It only picks which carried split to look in: every segment taken from it is
    still checked against the head's manifest below, so a hint that names other bytes costs a fetch and
    can never put a wrong segment in the join."""
    doc = _parse_head(remote_head)
    have: Dict[str, bytes] = {}
    if local_raw:
        span = doc.get("span", SEGMENT_SPAN)
        carried = None
        if _cache_budget() > 0:
            carried = _cache_get(_CARRIED, (local_md5 if isinstance(local_md5, str) else _md5(local_raw), span))
        if carried is not None:
            have = carried  # what `split` cut these exact bytes into, kept when it did
        else:
            try:
                have = split(local_raw, span).segments
            except NotSplittable:
                have = {}
    fetch: Dict[str, str] = {}
    reuse: Dict[str, bytes] = {}
    for key, meta in doc["segments"].items():
        body = have.get(key)
        if body is not None and (_known_md5(body, meta["md5"]) or _md5(body) == meta["md5"]):
            reuse[key] = body
        else:
            fetch[key] = segment_object_name(key, meta["md5"])
    return Refresh(fetch, reuse)


def segment_s3_key(head_key: str, object_name: str) -> str:
    """The S3 key of a segment object, for the store whose head object is at `head_key`: a dot
    directory beside the head, `<dir>/.composite/<head basename>/<object name>`. The directory is
    in the sync layer's _EXCLUDE_DIRS, so the pull sweep never mirrors a segment as a file."""
    head_dir, _, base = head_key.rpartition("/")
    return "/".join(([head_dir] if head_dir else []) + [SEGMENT_DIR, base, object_name])


def reads_composite(rel: str, allowlist=ALLOWLIST) -> bool:
    """Reader gate: `rel` (the backend's env-scoped logical path) is on the composite allowlist.
    Deliberately NOT env-flagged (module docstring): a flag read here would leave a box whose flag
    is unset reading a head that a flagged box wrote as if it were the file."""
    return _codec.rel_allowlisted(rel, allowlist)


def joined_md5(head: bytes) -> Optional[str]:
    """The md5 `head` names for the file it joins to, None when the head cannot be read. `join` returns bytes
    only after proving their md5 equals this, so for the bytes `read_whole` joined from `head` it IS their md5
    (g-378-13964: the baseline stamp takes it instead of hashing the whole file again)."""
    try:
        md5 = _parse_head(head)["joined_md5"]
    except Exception:  # noqa: BLE001 - an unreadable head names no md5
        return None
    return md5 if isinstance(md5, str) else None


def read_whole(head: bytes, etag: Any, fetch_segment: Callable[[str], bytes],
               reread_head: Callable[[], Tuple[bytes, Any]], *, local_raw: Optional[bytes] = None,
               local_md5: Optional[str] = None, attempts: int = READ_ATTEMPTS) -> Tuple[bytes, Any]:
    """Turn a composite `head` the caller already read (with its `etag`) into the whole legacy file.

    Returns (raw, etag); a body that is not a head is returned unchanged. `fetch_segment(name)`
    returns the DECODED bytes of the segment object `name` and raises SegmentMissing when it is
    absent; `reread_head()` returns a fresh (decoded body of the head key, etag). A segment the local
    file already carries (md5 equal to the head's manifest) is reused, never fetched.

    A missing or mismatching segment means the head moved on under the reader (a writer committed
    and its garbage collection removed the superseded names) or an object is corrupt. So the head is
    re-read before each retry, up to `attempts` joins, and IntegrityError follows: never a partial
    file. If a re-read finds the whole-object layout again (the writer was switched off), that whole
    file is returned as it is.

    THE RETURNED ETAG IS THE FENCE TOKEN (g-358-202): it belongs to the head the bytes were joined from, so after
    a re-read it is the NEWER head's. Bytes older than their token would let a conditional write over
    a newer head succeed (a lost update); bytes newer than their token only make that write fail and
    retry."""
    if not is_head(head):
        return head, etag
    failure: Exception = IntegrityError("no join attempted")
    for attempt in range(attempts):
        if attempt:
            head, etag = reread_head()
            if not is_head(head):
                return head, etag
        try:
            plan = plan_refresh(local_raw, head, local_md5)
            fetched = {key: fetch_segment(name) for key, name in plan.fetch.items()}
            return join(head, {**plan.reuse, **fetched}), etag
        except (SegmentMissing, IntegrityError) as exc:
            failure = exc
    raise IntegrityError("composite head unreadable after %d joins: %s" % (attempts, failure))


class GcPlan(NamedTuple):
    delete: List[str]         # object names (relative to the store's segment directory), oldest orphan first
    ledger: Dict[str, float]  # name -> epoch first seen unreferenced, for every name still unreferenced
    refused: List[str]        # why this pass must delete nothing; empty when it may proceed
    unknown: List[str]        # listed names that are not a segment object name: never deleted, reported
    counts: Dict[str, int]


class GcEnumeration(NamedTuple):
    plan: GcPlan
    head_etag: Any          # ETag of the head `plan` was computed against; None when no head was read
    items: Dict[str, dict]  # for each name in plan.delete: size, last_modified (epoch), etag, first_seen


class GcApplied(NamedTuple):
    stopped: Optional[str]    # why the pass did not run to the end (a refusal, or where it was abandoned); None when it did
    plan: Optional[GcPlan]    # the plan the pass acted on; None when it stopped before planning
    ledger: Dict[str, float]  # the first-seen ledger for the caller to persist for the next pass
    run_id: Optional[str]     # names the archive run and its receipt; None when nothing was archived
    deleted: List[str]        # names deleted AND read back absent
    restored: List[str]       # deleted names the post-check found the head naming again, put back from the archive
    skipped: Dict[str, str]   # name -> why an object the plan named was kept


class VersionDelete(NamedTuple):
    order: List[str]        # version ids a delete pass removes for one orphan, in this order; empty when `keep` is set
    keep: Optional[str]     # why the orphan is kept instead ('rewritten-since-listing', 'version-bytes-not-archived'); None when it may go


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def plan_gc(listing, head: bytes, ledger: Mapping[str, float], now: float,
            grace_s: float = GC_GRACE_S, max_delete: int = GC_MAX_DELETE, also_named=frozenset()) -> GcPlan:
    """Which segment objects one garbage-collection pass may delete. PURE: no I/O, no clock.

    `listing` is (name, last_modified epoch, size) for every object under the store's segment directory,
    names relative to it; `head` is the head object as read for this pass; `ledger` maps a name to the epoch
    an earlier pass first saw it unreferenced; `now` is the pass's epoch. `also_named` holds the names a LATER read
    of the head names: each counts as named. They need no listed check, as a part written during the listing can be
    missing from it (g-374-18143).

    An object is deleted only when ALL hold: it is not named by `head` or in `also_named`; its name is exactly what
    `segment_object_name` writes (anything else is never touched, only reported); and it has been unreferenced
    for `grace_s`. The clock is max(first sighting in the ledger, the object's own last_modified), so an old
    object first seen today waits a full window and a young one never rides an old ledger entry. A name that
    is referenced again, or gone from the listing, leaves the ledger, so a re-referenced name starts over.
    The oldest orphans go first, at most `max_delete`.

    A pass that cannot trust its inputs deletes NOTHING and leaves the ledger as it found it. It refuses when
    the current object is not a composite head (an orphan is only defined against a head), when the head cannot
    be read, when the head names a segment the listing does not show (a truncated listing, or a head newer than
    the listing: the orphan set is then unreliable), when the head names no segments yet objects exist, and
    when `grace_s` is negative or not a number. A last_modified that is not a finite number counts as 'now' on
    every pass, so that object is never old enough to delete, and it is counted in `undated` so a pass whose
    orphans never age is visible rather than silent.

    WHAT THE GRACE DOES AND DOES NOT COVER. It protects a writer that has PUT its segments and not yet
    committed its head, and it keeps an orphan alive past every retained head version that could name it
    (point-in-time recovery). It does not close two windows, both for the delete pass to handle: a head that
    commits after the pass's last re-read of it and re-references an orphan the writer found present (the writer
    re-PUTs such an object once `needs_freshen`, and the delete pass skips one `moved_since_listing`, so what is
    left is the gap between that last check and the delete call, which `composite_gc_restore` repairs), and a
    name that flips referenced and unreferenced between two passes, which then keeps its old clock."""
    seen: Dict[str, Tuple[float, int]] = {}
    undated = set()
    for name, modified, size in listing:
        if not _finite(modified):
            undated.add(name)
            modified = now
        if name not in seen or modified > seen[name][0]:
            seen[name] = (modified, size)
    refused: List[str] = []
    referenced = set()
    if not _finite(grace_s) or grace_s < 0:
        refused.append("grace-invalid")
    if not is_head(head):
        refused.append("not-a-head")
    else:
        try:
            referenced = head_object_names(head)
        except (IntegrityError, KeyError, TypeError, AttributeError) as exc:
            refused.append("head-unreadable: %s" % exc)
    if not refused:
        unlisted = referenced - seen.keys()
        if unlisted:
            refused.append("head-names-unlisted-segments: %d" % len(unlisted))
        if seen and not referenced:
            refused.append("head-names-no-segments")
        referenced = referenced | (frozenset(also_named) & seen.keys())
    if refused:
        return GcPlan([], dict(ledger), refused, [], {"listed": len(seen)})
    unknown: List[str] = []
    orphans: Dict[str, Tuple[float, int]] = {}  # name -> (the clock's start, size)
    kept: Dict[str, float] = {}
    for name in sorted(seen):
        if name in referenced:
            continue
        if not _OBJECT_NAME.match(name):
            unknown.append(name)
            continue
        modified, size = seen[name]
        first = ledger.get(name)
        if not _finite(first):
            first = now
        kept[name] = first
        orphans[name] = (max(first, modified), size)
    aged = sorted((n for n, (since, _size) in orphans.items() if now - since >= grace_s),
                  key=lambda n: (orphans[n][0], n))
    delete = aged[:max(0, max_delete)]
    counts = {"listed": len(seen), "referenced": len(referenced), "unknown": len(unknown),
              "orphans": len(orphans), "orphan_bytes": sum(s for _t, s in orphans.values()),
              "undated": len(undated & orphans.keys()), "aged": len(aged), "deletable": len(delete),
              "deletable_bytes": sum(orphans[n][1] for n in delete)}
    return GcPlan(delete, kept, [], unknown, counts)


def needs_freshen(last_modified, now: float, grace_s: float = GC_GRACE_S, margin_s: float = FRESHEN_MARGIN_S) -> bool:
    """Should a writer that found the segment object last modified at `last_modified` already present PUT it again?
    True once it is within `margin_s` of the age the delete pass collects at (`grace_s`). PURE. An undated object is
    never collected (`plan_gc` counts it as 'now'), so it is never freshened."""
    return _finite(last_modified) and now - last_modified >= grace_s - margin_s


def moved_since_listing(listed, current) -> bool:
    """Has an object been re-written since a listing reported its last_modified as `listed`, judged from the
    `current` one a HEAD returned just before the delete? True when `current` is later by more than GC_MTIME_SLOP_S,
    and also when either value is not a finite number: the re-check fails closed, as the planner never deletes an
    undated object. PURE."""
    return not _finite(listed) or not _finite(current) or current > listed + GC_MTIME_SLOP_S


def plan_version_delete(versions, listed_last_modified, head_version_id, archived_etag) -> VersionDelete:
    """What a delete pass may remove from a VERSIONED store for one orphan, judged from the chain of versions and delete
    markers it listed (g-358-202 U8). PURE: no I/O, no clock.

    A key delete on a versioned store only hides the object behind a delete marker, and it names the KEY, so it also
    hides a version a writer put after the listing (the freshen of an old segment). Deleting the versions the listing
    named, by id, closes that gap exactly: a version the listing never saw is not on the list, so it survives.

    `versions` is the chain as listed, newest first: one dict per version or delete marker with `version_id`,
    `is_latest`, `marker`, `etag` (None on a marker) and `last_modified` (epoch). `listed_last_modified` is the object's
    last_modified in the listing the plan was made from, `head_version_id` the VersionId a HEAD returned just before the
    delete, `archived_etag` the ETag of the bytes the pass archived.

    The orphan is KEPT as 'rewritten-since-listing' when the chain has no single latest version to check against (or a
    version without an id), when that version is later than the plan's listing by more than the slop (a freshen between
    the two listings), and when the HEAD's VersionId is not the listed latest (a freshen since). It is kept as
    'version-bytes-not-archived' when any listed version is not byte-identical to the archived one (its ETag differs):
    the archive holds the current version only, so deleting another would destroy bytes that have no copy. An
    unreadable value keeps the orphan, as `moved_since_listing` does.

    Otherwise `order` is EVERY listed entry's version id, the noncurrent ones first (oldest first) and the latest last:
    deleting only the latest brings the older version back as current (measured live, U7), and ending on the latest means
    a failure part way leaves the object itself present."""
    if any(not v.get("version_id") for v in versions):
        return VersionDelete([], "rewritten-since-listing")
    latest = [v for v in versions if v.get("is_latest")]
    if len(latest) != 1 or latest[0].get("marker"):
        return VersionDelete([], "rewritten-since-listing")
    top = latest[0]
    if head_version_id != top["version_id"] or moved_since_listing(listed_last_modified, top.get("last_modified")):
        return VersionDelete([], "rewritten-since-listing")
    if any(not v.get("marker") and v.get("etag") != archived_etag for v in versions):
        return VersionDelete([], "version-bytes-not-archived")
    return VersionDelete([v["version_id"] for v in reversed(versions) if v is not top] + [top["version_id"]], None)


def decode_whole(be, key: str, obj) -> bytes:
    """The WHOLE legacy bytes of one `get_object` response, for a reader that bypasses the backend's
    mirror (g-358-202 U3): the codec's decode and, only when the decoded body is a composite head,
    the backend's join (`be.join_composite`, which applies the reader gate and the bounded retry).
    Any other body comes back as the codec decoded it and `be` is never touched, so a reader of a
    plain store behaves exactly as it did before the layout.

    WHY A RAW READER NEEDS IT. Under the layout the object at the store's key is a small head, and
    parsed as the whole file it carries no goal and no claim. Callers keep their own broad `except`
    around this call: a join that cannot complete (IntegrityError, a segment that stays missing) is
    the 'authoritative read unavailable' they already handle, and never a partial file."""
    body = _codec.decode_response(obj, key=key)
    if not is_head(body):
        return body
    return be.join_composite(key, body, obj.get("ETag"))


def should_composite(rel: str, env_id: Optional[str], env: Optional[dict] = None,
                     allowlist=ALLOWLIST) -> bool:
    """Writer gate: the deployment's `env_id` is named by OWNCLOUD_COMPOSITE_STORES AND `rel`
    (the backend's env-scoped logical path) is on the allowlist. Never true by default, and
    independent of the gzip flag: readers attested for one layout are not attested for the other."""
    return _codec.env_enabled(env_id, env, FLAG_ENV) and _codec.rel_allowlisted(rel, allowlist)


def should_gc(rel: str, env_id: Optional[str], env: Optional[dict] = None, allowlist=ALLOWLIST) -> bool:
    """Delete-pass gate: the deployment's `env_id` is named by OWNCLOUD_COMPOSITE_GC AND `rel` is on the
    allowlist. Never true by default, and independent of the writer flag in BOTH directions: naming an
    environment for the writer does not license deleting, and the box that sweeps needs only this one. It is
    named LAST, not first (U15; this sentence said the opposite until then): an observe pass runs on either
    flag, nothing is collectable until an orphan is GC_GRACE_S old, and the tick passes no --apply, so this
    flag is the second of the two switches that arm deletion. Order and reasons: core/config/rationale/
    aspirations-store-segmentation.md, "The tick and the flip checklist (U15)"."""
    return _codec.env_enabled(env_id, env, GC_FLAG_ENV) and _codec.rel_allowlisted(rel, allowlist)


def gc_grace_ok(grace_s) -> bool:
    """A delete pass may use a grace window only when it is at least GC_GRACE_S. The planner takes any
    non-negative window so a dry pass can preview a shorter one; DELETING under a shorter one could remove a
    segment that a retained head version still names."""
    return _finite(grace_s) and grace_s >= GC_GRACE_S


def gc_run_id(now: float, names) -> str:
    """Names one delete pass: its UTC start second and a digest of the exact set it will delete, so an archive,
    its receipt and the delete list can be matched to one run and to nothing else (guard-5276)."""
    return "%s-%s" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)),
                      _md5("\n".join(sorted(names)).encode("utf-8"))[:8])


def gc_archive_key(env_root: str, run_id: str, rel: str, name: str) -> str:
    """The S3 key an orphan is archived to: `<env root>_composite-gc-archive/<run id>/objects/<store>/<name>`.
    `env_root` is the customer and environment prefix with its trailing slash."""
    return "%s%s/%s/objects/%s/%s" % (env_root, GC_ARCHIVE_DIR, run_id, rel, name)


def gc_receipt_key(env_root: str, run_id: str) -> str:
    """The archive run's receipt: a top-level RECEIPT.json of the run, never inside the store it describes."""
    return "%s%s/%s/RECEIPT.json" % (env_root, GC_ARCHIVE_DIR, run_id)


GC_STATE_DIR = "_state"  # under GC_ARCHIVE_DIR, beside the run directories: the scheduled pass's two documents per store ( U14). A run id starts with a digit, so the names never collide; anything that lists the archive to prune it must skip this one
GC_STATE_DOCS = ("state", "ledger")  # 'state': the pass's cadence stamp and the recent runs awaiting their late restore; 'ledger': the first-seen ledger `plan_gc` takes and returns


def gc_state_key(env_root: str, rel: str, doc: str) -> str:
    """The S3 key of one scheduled-pass document of the store `rel`: `<env root>_composite-gc-archive/_state/<store>/<doc>.json`.
    `doc` is one of GC_STATE_DOCS; anything else is a ValueError, never a key."""
    if doc not in GC_STATE_DOCS:
        raise ValueError("unknown composite GC state document %r (expected one of %s)" % (doc, ", ".join(GC_STATE_DOCS)))
    return "%s%s/%s/%s/%s.json" % (env_root, GC_ARCHIVE_DIR, GC_STATE_DIR, rel, doc)


_RUN_ID = re.compile(r"^(\d{8}T\d{6}Z)-[0-9a-f]{8}$")  # what `gc_run_id` writes


def gc_run_time(run_id: str) -> Optional[float]:
    """The epoch a run id names (the UTC second `gc_run_id` stamped), or None for anything that is not a run id: the `_state`
    directory, a stray name. The scheduled pass lists the archive and keeps the runs this puts inside its trust window."""
    m = _RUN_ID.match(run_id)
    return float(calendar.timegm(time.strptime(m.group(1), "%Y%m%dT%H%M%SZ"))) if m else None


GC_PRUNED_DIR = "_pruned"  # under GC_ARCHIVE_DIR, beside the run directories and GC_STATE_DIR: where a pruned run's receipt is kept as its tombstone ( U28). It starts with an underscore, so it never collides with a run id, and a lister of the archive skips it exactly as it skips GC_STATE_DIR
GC_ARCHIVE_RESERVED = (GC_STATE_DIR, GC_PRUNED_DIR)  # the top-level names under GC_ARCHIVE_DIR that are not run directories: never candidates, never reported


GC_PRUNE_AFTER_S = 14 * 24 * 3600  # my choice, not a measurement: how long an archive run stays after its delete pass, and the shortest window a pass may use. It equals GC_GRACE_S, so an orphan stays recoverable as long after its delete as it waited for it. A head that names a missing object fails every read of it loudly (`join`), so a defect shows at the next read, not a month later
GC_PRUNE_MAX_RUNS = 12  # my value, not a measurement: archive runs one prune pass may remove, so a pass stays bounded and its enumeration reviewable (a run holds at most GC_MAX_DELETE objects). A delete pass every 4 h adds at most 6 runs a day, so 12 is twice a day's growth: one prune pass a day keeps pace and one per tick drains a backlog


class PrunePlan(NamedTuple):
    prune: List[str]       # run ids a prune pass may remove, oldest first
    kept: Dict[str, str]   # run id -> why it stays: every run id the listing showed that `prune` lacks
    refused: List[str]     # why this pass must remove nothing; empty when it may proceed
    unknown: List[str]     # listed names that are neither a run id nor in GC_ARCHIVE_RESERVED: never touched, reported
    counts: Dict[str, int]
    items: Dict[str, dict]  # for each run id in `prune`: objects, bytes, age_s, as its receipt describes the run


def plan_archive_prune(listing, receipts: Mapping[str, Any], needed, now: float, store: str,
                       prune_after_s: float = GC_PRUNE_AFTER_S, max_runs: int = GC_PRUNE_MAX_RUNS) -> PrunePlan:
    """Which archive runs one prune pass may remove. PURE: no I/O, no clock.

    `listing` is every top-level name under the archive directory (the run directories, GC_STATE_DIR, GC_PRUNED_DIR);
    `receipts` maps a run id to its parsed RECEIPT.json, or to None where it is missing or unreadable (the caller
    reads the receipts of runs at least `prune_after_s` old; a younger run is kept without one); `needed` is the
    set of segment names the current head names and the store lacks, the only objects `composite_gc_restore` could
    still take from an archive, or None when the caller could not read it; `store` is the store whose runs this
    pass may remove.

    A run is removed only when ALL hold: its name is a run id (`gc_run_time`: the GC_ARCHIVE_RESERVED names are
    skipped and any other name is reported in `unknown` and left alone, so a pruner that shares the archive directory
    with the scheduled pass's documents and its own tombstones never touches them); it is at least `prune_after_s`
    old; its receipt is a format-1 archive
    receipt for this run and this store whose status is `done` and whose objects are all records; and none of its
    objects is in `needed`. Every other run stays, with the reason in `kept`: 'inside-retention', 'no-receipt' (a run
    directory without a receipt deleted nothing, but nothing here proves it, so a person looks),
    'receipt-not-recognized', 'other-store', 'status-not-done' (a run that stopped half way holds the
    only copy of what it did delete), 'receipt-malformed', 'head-needs-archived-object', 'over-cap'. The oldest runs
    go first, at most `max_runs`.

    A pass that cannot trust its inputs removes NOTHING. It refuses when `now` is not a finite number, when
    `prune_after_s` is not a finite number or is under GC_PRUNE_AFTER_S (the window is a floor, so a shorter one cannot
    even be previewed here), and when `needed` is None (without it nothing shows that the archive is not what a restore
    is waiting for).

    WHAT THIS DOES NOT COVER (g-358-202). The plan says a run MAY be removed, not that its objects are still there and still what
    the receipt says. That is the delete pass's own re-check against the listing, each object's size and md5, and the
    recovery layer a versioned bucket gives a delete: none of them is read here. The rule and its reasons:
    core/config/rationale/aspirations-store-segmentation.md, "The archive pruning rule (U28)"."""
    refused: List[str] = []
    if not _finite(now):
        refused.append("now-invalid")
    if not _finite(prune_after_s) or prune_after_s < GC_PRUNE_AFTER_S:
        refused.append("retention-below-floor")
    if needed is None:
        refused.append("needed-unknown")
    names = sorted(set(listing))
    runs = [n for n in names if gc_run_time(n) is not None]
    unknown = [n for n in names if n not in GC_ARCHIVE_RESERVED and gc_run_time(n) is None]
    counts = {"listed": len(names), "runs": len(runs), "reserved": sum(n in GC_ARCHIVE_RESERVED for n in names),
              "unknown": len(unknown)}
    if refused:
        return PrunePlan([], {}, refused, unknown, counts, {})
    wanted = set(needed)
    kept: Dict[str, str] = {}
    eligible: List[Tuple[float, str, int, int]] = []  # (run time, run id, objects, bytes)
    for run_id in runs:
        when = gc_run_time(run_id)
        receipt = receipts.get(run_id)
        if now - when < prune_after_s:
            kept[run_id] = "inside-retention"
        elif not isinstance(receipt, dict):
            kept[run_id] = "no-receipt"
        elif (receipt.get("kind"), receipt.get("format"), receipt.get("run_id")) != ("composite-gc-archive", 1, run_id):
            kept[run_id] = "receipt-not-recognized"
        elif receipt.get("store") != store:
            kept[run_id] = "other-store"
        elif receipt.get("status") != "done":
            kept[run_id] = "status-not-done"
        elif not isinstance(receipt.get("objects"), dict) or not all(isinstance(r, dict) for r in receipt["objects"].values()):
            kept[run_id] = "receipt-malformed"
        elif wanted.intersection(receipt["objects"]):
            kept[run_id] = "head-needs-archived-object"
        else:
            objects = receipt["objects"]
            eligible.append((when, run_id, len(objects), sum(r["size"] for r in objects.values() if _finite(r.get("size")))))
    eligible.sort()
    take = eligible[:max(0, max_runs)]
    for _when, run_id, _n, _b in eligible[len(take):]:
        kept[run_id] = "over-cap"
    counts.update(eligible=len(eligible), prunable=len(take), prunable_objects=sum(n for _w, _r, n, _b in take),
                  prunable_bytes=sum(b for _w, _r, _n, b in take))
    return PrunePlan([run_id for _w, run_id, _n, _b in take], kept, [], unknown, counts,
                     {run_id: {"objects": n, "bytes": b, "age_s": int(now - when)} for when, run_id, n, b in take})


GC_PRUNE_FLAG_ENV = "OWNCLOUD_COMPOSITE_GC_PRUNE"  # the environment ids whose archive a prune pass may remove runs from ( U30): its own flag, never implied by GC_FLAG_ENV (a flag that licenses deleting orphans does not license deleting their archive, as the writer flag does not license deleting)
GC_PRUNE_CONTROL_DIR = "_prune-control"  # under GC_STATE_DIR: where the control a prune pass runs before its first removal writes its throwaway sentinel. A store path starts with world/, meta/ or agents/, so the name never collides with a store's own documents
_CONTROL_TOKEN = re.compile(r"[0-9a-f]{32}")  # matched with fullmatch: `$` would also pass a token followed by a newline


def should_prune_archive(rel: str, env_id: Optional[str], env: Optional[dict] = None, allowlist=ALLOWLIST) -> bool:
    """Archive-prune gate: the deployment's `env_id` is named by OWNCLOUD_COMPOSITE_GC_PRUNE AND `rel` is on the allowlist.
    Never true by default and independent of the other two flags in BOTH directions: the box that prunes needs only this
    one, and naming an environment for the writer or for orphan collection licenses no removal of an archive run. Read-only
    enumeration and the control need no flag at all (`composite_gc_prune_enumerate`, `composite_gc_prune_control`): the
    control is what has to run BEFORE this one is set (guard-1301)."""
    return _codec.env_enabled(env_id, env, GC_PRUNE_FLAG_ENV) and _codec.rel_allowlisted(rel, allowlist)


def gc_run_prefix(env_root: str, run_id: str) -> str:
    """The S3 prefix every key of one archive run sits under: `<env root>_composite-gc-archive/<run id>/`. A name that is not
    a run id is a ValueError, never a prefix, so a listing or a delete built from it cannot leave the run's directory."""
    if not isinstance(run_id, str) or gc_run_time(run_id) is None:
        raise ValueError("%r is not an archive run id" % (run_id,))
    return "%s%s/%s/" % (env_root, GC_ARCHIVE_DIR, run_id)


def gc_pruned_key(env_root: str, run_id: str) -> str:
    """A pruned run's tombstone: `<env root>_composite-gc-archive/_pruned/<run id>/RECEIPT.json`, beside the run directories
    (GC_PRUNED_DIR), so a run in a listing is by definition not yet pruned."""
    if not isinstance(run_id, str) or gc_run_time(run_id) is None:
        raise ValueError("%r is not an archive run id" % (run_id,))
    return "%s%s/%s/%s/RECEIPT.json" % (env_root, GC_ARCHIVE_DIR, GC_PRUNED_DIR, run_id)


def gc_prune_control_key(env_root: str, token: str) -> str:
    """The control's throwaway sentinel: `<env root>_composite-gc-archive/_state/_prune-control/<token>`, never inside a run.
    `token` is 32 lower-case hex characters; anything else is a ValueError, so a caller cannot aim the control at a key it
    did not make up."""
    if not isinstance(token, str) or not _CONTROL_TOKEN.fullmatch(token):
        raise ValueError("%r is not a prune control token" % (token,))
    return "%s%s/%s/%s/%s" % (env_root, GC_ARCHIVE_DIR, GC_STATE_DIR, GC_PRUNE_CONTROL_DIR, token)


class RunRemoval(NamedTuple):
    delete: List[str]      # archive keys of the run a prune pass may remove, sorted; the run's RECEIPT.json is not among them (it goes last, after the tombstone)
    gone: List[str]        # keys the receipt names and the run's prefix lacks: already removed, which is the state asked for
    keep: Optional[str]    # why the whole run stays; None when it may go


def plan_run_removal(run_id: str, receipt: Any, listing: Mapping[str, int], env_root: str) -> RunRemoval:
    """What a prune pass may remove from ONE run `plan_archive_prune` named, scoped by the receipt and never by the directory
    (guard-6946). PURE: no I/O. `listing` maps every key under the run's prefix (`gc_run_prefix`) to its size.

    A key goes only when the run's receipt names it as an archived object's `archive_key` AND the run's listing holds it at
    the receipt's size. The run STAYS, with the reason, when: the receipt's object records are not all `archive_key` and an
    integer `size` ('receipt-malformed'); a record names a key outside this run's `objects/` directory
    ('receipt-names-foreign-key': a receipt must never point a delete elsewhere); the run's RECEIPT.json is not in the
    listing ('receipt-not-listed': another pass took it); the listing holds a key that is neither the receipt nor one it
    names ('foreign-key-in-run': something else lives there and a person looks); or a listed object's size differs from the
    receipt's ('archive-size-differs': it is no longer what the receipt says it archived). A key the receipt names and the
    listing lacks is `gone`: an earlier pass that died half way already removed it, and finishing it is the point."""
    prefix = gc_run_prefix(env_root, run_id)
    receipt_key = gc_receipt_key(env_root, run_id)
    objects = receipt.get("objects") if isinstance(receipt, dict) else None
    if not isinstance(objects, dict):
        return RunRemoval([], [], "receipt-malformed")
    named: Dict[str, int] = {}
    for rec in objects.values():
        key = rec.get("archive_key") if isinstance(rec, dict) else None
        size = rec.get("size") if isinstance(rec, dict) else None
        if not isinstance(key, str) or not isinstance(size, int) or isinstance(size, bool):
            return RunRemoval([], [], "receipt-malformed")
        if not key.startswith(prefix + "objects/"):
            return RunRemoval([], [], "receipt-names-foreign-key")
        named[key] = size
    if receipt_key not in listing:
        return RunRemoval([], [], "receipt-not-listed")
    if any(k != receipt_key and k not in named for k in listing):
        return RunRemoval([], [], "foreign-key-in-run")
    if any(listing[k] != size for k, size in named.items() if k in listing):
        return RunRemoval([], [], "archive-size-differs")
    return RunRemoval(sorted(k for k in named if k in listing), sorted(k for k in named if k not in listing), None)


class PruneEnumeration(NamedTuple):
    plan: PrunePlan
    runs: Dict[str, RunRemoval]  # for each run id in plan.prune: what a pass may remove from it, or why that run stays
    needed_why: Optional[str]    # why the head's needed set could not be read ('head-missing', ...); None when it was


class PruneControl(NamedTuple):
    ok: bool
    failed: Optional[str]        # why the control stopped the pass; None when ok
    evidence: Dict[str, Any]     # the sentinel's key, size, md5 and the version ids the control saw; JSON-native, it goes into every tombstone of the pass


class PruneApplied(NamedTuple):
    stopped: Optional[str]       # why the pass did not run to the end; None when it did
    plan: Optional[PrunePlan]    # the plan the pass acted on; None when it stopped before planning
    control: Optional[PruneControl]
    pruned: List[str]            # run ids removed: objects gone and read back absent, tombstone written and read back, receipt removed and read back absent
    skipped: Dict[str, str]      # run id -> why a planned run was kept
