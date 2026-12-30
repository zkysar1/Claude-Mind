#!/usr/bin/env python3
"""transcript_archive — harness-agnostic archiver for agent session transcripts.

WHY THIS EXISTS (g-328-55). Claude Code deletes every transcript modified more
than ``cleanupPeriodDays`` ago ON STARTUP — no recycle bin, no restore, no
warning. The fleet-wide mitigation (``cleanupPeriodDays=3650``) stops the
bleeding; this is the durable answer.

WHY IT IS BUILT RATHER THAN ADOPTED. Nine open-source tools were evaluated for
this goal (see g-328-55 ``progress_note``). The category is INDEX / SEARCH /
ANALYTICS: exactly 3 of 9 copy raw bytes at all, and the three largest
(agentsview 5.7k stars, cass 1.1k, Wake 729) read agent directories in place and
can never restore a deleted file byte-for-byte. An indexer is worthless against
a threat that deletes the ORIGINAL. Decisively, NOT ONE of the nine has a
configurable destination — every one hardcodes a local path or a git repo — so
the storage-backend routing requirement eliminates the entire field on its own.

TWO DESIGNS ARE REUSED (designs, not code, so no license attaches):
  * deletion detection, from DazzleML/Claude-Session-Backup (GPL-3.0): diff a
    live scan against a PERSISTED index of everything previously seen and mark
    previously-seen-but-now-absent as deleted. This is what turns the archive
    from a copy into a RECORD OF WHAT EXISTED, which is the only thing that
    makes "did we lose anything?" answerable.
  * mtime+size incremental scan, from iAmCorey/Wake (MIT): reported at ~310
    sessions / ~800 MB indexed in ~5 s — the same shape as a real fleet box
    (desktop-host measured 310 files / 763 MB), so a plain mtime diff is
    demonstrably sufficient and nothing cleverer is warranted.

RAW ONLY, NO FORMAT BINDING. Bytes are copied verbatim: no parsing, no schema,
no normalisation. Four trajectory formats exist (ADP, ATIF v1.2, UATD, Letta
trajectory-v1) serving three different JOBS; capture is format-agnostic because
raw is already on disk, and format binds at EXPORT time, never at capture.

APPEND-ONLY SEGMENTS (g-374-824). The first layout re-PUT a changed transcript
WHOLE every run: one live 3.0 GB session took 5.97 GB of PUTs a day for 0.15 GB
of growth (39x), and its replaced versions held 40.6 GB. Now a changed file whose
first ``size`` bytes still hash to the indexed sha256 (the PREFIX test,
guard-3033: growth alone does not prove an append) uploads ONLY its new bytes, as
a new immutable object beside the base, ``<archive_key>.seg-<offset>-<run>``,
which is never written again. The entry lists the pieces (``base_size`` /
``base_sha256`` plus ``segments``) and ``sha256`` stays the digest of the WHOLE
file, so verify and restore join the pieces and check each one and the whole. A
failed prefix test (a rewrite, a shrink) uploads the file whole to the base key
and starts a new segment list; the superseded segments are kept and listed, never
deleted. The size is read once at open and exactly those bytes are hashed and
stored in ONE read, so a transcript that grows during a run can no longer be
stored longer than its entry says (the first layout hashed, then re-read to
upload). The recency cost is zero: every run still archives the newest tail.

DESTINATION IS SELECTED BY THE STORAGE BACKEND — one code path, two
destinations, never two forks:
  * ``own-cloud`` -> ``s3://<bucket>/<env-id>/transcripts/<machine>/...``
    reusing the live backend's client, bucket and env-id so credentials are
    resolved exactly once, in the place that already does it. When
    ``TRANSCRIPT_S3_ENDPOINT_URL`` and ``TRANSCRIPT_S3_BUCKET`` are both set
    (g-353-13579), the same keys go to that store instead, through a backend
    built from an overlaid copy of the env: the same credentials, env-id and
    machine, another endpoint and bucket. ``resolve_transcript_store`` decides
    it, and the DR copy reads the same function.
  * ``local``     -> a directory OUTSIDE the repo working tree (default
    ``~/.mind-transcript-archive``), asserted not to be under PROJECT_ROOT.

The S3 prefix ``transcripts/`` deliberately sits under NO governed root. The
sync machinery iterates ``backend._roots`` (``agents``/``world``/``meta``) and
``owncloud_sync._EAGER_PULL_ROOTS`` is ``("world","meta")``, so archived objects
are invisible to every sweep and can never be pulled down onto a box. That is
what keeps a 763 MB archive from materialising in 13 local mirrors — and it is
why the governed-path API (``mirror_put``/``_put``) is NOT used here: ``_rel()``
raises for any path under no configured root, and transcripts live outside all
of them by construction.

*** NEVER PUTS TRANSCRIPTS IN GIT. *** One observed session file is 222 MB
against GitHub's hard 100 MB limit; the largest three on one measured box are
96/85/69 MB. They are immutable append-only blobs (git buys nothing) and are
plaintext containing everything echoed to a terminal, in a repo cloned to every
container.

Subcommands:
  scan      read-only: what WOULD be archived, what is new, what disappeared
  archive   copy new/changed transcripts, update the index, write a receipt
  verify    re-read archived objects and compare sha256 against the index
  restore   pull one archived transcript back to a chosen path
  index     print the persisted index (or one entry)
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _claude_records import project_slug, records_root, records_roots  # noqa: E402

INDEX_VERSION = 2  # 2 (): an entry may list append-only segments after its base
ARCHIVE_PREFIX = "transcripts"
DEFAULT_LOCAL_DIRNAME = ".mind-transcript-archive"
SAVE_INDEX_EVERY_S = 300  # housekeeping lane D ends a run after 30 min; what it sent must count
SEGMENT_TAG = ".seg-"
CHUNK = 1 << 20


# ---------------------------------------------------------------------------
# Harness adapters — the extensible half. Adding a harness is one entry.
# ---------------------------------------------------------------------------

class Harness:
    """One agent harness's on-disk transcript shape.

    ``roots`` are candidate directories (the first that exists wins).
    ``glob`` is applied recursively beneath it. ``rel`` of a discovered file is
    its path relative to the winning root, POSIX-normalised — which preserves
    Claude Code's per-project nesting and zak-code's flat layout without either
    adapter knowing about the other.
    """

    def __init__(self, name: str, roots: List[Path], glob: str):
        self.name = name
        self.roots = roots
        self.glob = glob

    def root(self) -> Optional[Path]:
        for r in self.roots:
            if r.is_dir():
                return r
        return None

    def discover(self) -> Iterator[Tuple[Path, str]]:
        root = self.root()
        if root is None:
            return
        for p in root.rglob(self.glob):
            try:
                if not p.is_file():
                    continue
            except OSError:
                continue
            yield p, p.relative_to(root).as_posix()


def _home() -> Path:
    # USERPROFILE first: on Windows/MSYS, HOME can point at the MSYS home while
    # both harnesses write under the Windows profile.
    for var in ("USERPROFILE", "HOME"):
        v = (os.environ.get(var) or "").strip()
        if v:
            return Path(v)
    return Path.home()


def _claude_harnesses(home: Path) -> List[Harness]:
    """One adapter per Claude Code settings folder: a seat started with a folder of its own keeps its
    records there, and the job that runs this archive does not carry that seat's environment.

    The default folder keeps the plain name, so every key written before 2026-12-28 stays as it is.
    A further folder's records go under its own name, ``claude-code.claude-<seat>/...``: the same
    relative path can exist in two folders, and the tools that free local copies go by the prefix
    ``claude-code/``, so they leave alone what they do not know.
    """
    default = records_root(home / ".claude")
    out = [Harness("claude-code", [default], "*.jsonl")]
    for root in records_roots(home):
        folder = root.parent
        if root != default:
            label = folder.name if folder.parent == home else "." + project_slug(folder).strip("-")
            out.append(Harness("claude-code" + label, [root], "*.jsonl"))
    return out


def harness_name(key: str) -> str:
    """The harness an archive key belongs to, whichever settings folder it came from."""
    return key.split("/", 1)[0].split(".", 1)[0]


def harnesses() -> List[Harness]:
    h = _home()
    return [
        *_claude_harnesses(h),
        Harness("zak-code", [h / ".zakcode" / "transcripts"], "*.jsonl"),
        # zak-code keeps a sibling session-document dir; it is small, it is the
        # join key for a transcript, and it is useless to archive one without
        # the other.
        Harness("zak-code-sessions", [h / ".zakcode" / "sessions"], "*.json"),
    ]


# ---------------------------------------------------------------------------
# Destinations — the one selection point
# ---------------------------------------------------------------------------

class _Span:
    """Exactly ``length`` bytes of an open file from its current offset, each byte
    fed to every hasher as it is read.

    NOT seekable, on purpose: the S3 managed transfer then reads it front to back,
    once, so the bytes uploaded ARE the bytes hashed. ``read(n)`` fills ``n`` before
    returning, because the transfer cuts a multipart part from every read and a
    short one would become an undersized part.
    """

    def __init__(self, fh, length: int, hashers=()):
        self.fh, self.left, self.hashers, self.count = fh, max(int(length), 0), tuple(hashers), 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, n: int = -1) -> bytes:
        want = self.left if n is None or n < 0 else min(n, self.left)
        buf = bytearray()
        while len(buf) < want:
            b = self.fh.read(want - len(buf))
            if not b:
                break
            buf += b
        out = bytes(buf)
        self.left -= len(out)
        self.count += len(out)
        for h in self.hashers:
            h.update(out)
        return out


class Destination:
    name = "abstract"
    # The store this archive lived in before it moved (resolve() sets it when
    # TRANSCRIPT_S3_* select a store of its own); index and restore read its
    # index for a key this store does not hold. None: nothing moved.
    fallback: Optional["Destination"] = None

    def put(self, local: Path, key: str) -> int:  # returns bytes written
        raise NotImplementedError

    def put_stream(self, fh, length: int, key: str, hashers=()) -> int:
        """Store the next ``length`` bytes of ``fh`` (fewer at EOF), hashing them as read."""
        raise NotImplementedError

    def get_bytes(self, key: str) -> bytes:
        raise NotImplementedError

    def iter_range(self, key: str, start: int = 0, length: Optional[int] = None) -> Iterator[bytes]:
        """Chunks of ``length`` bytes of an object from ``start`` (None: to its end)."""
        raise NotImplementedError

    def exists(self, key: str) -> bool:
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError


class LocalDestination(Destination):
    name = "local"

    def __init__(self, root: Path, project_root: Optional[Path]):
        root = root.expanduser().resolve()
        if project_root is not None:
            try:
                root.relative_to(Path(project_root).resolve())
            except ValueError:
                pass  # good: outside the working tree
            else:
                raise SystemExit(
                    "REFUSING: local archive root %s is INSIDE the repo working tree %s. "
                    "Transcripts must never reach git (g-328-55: 222MB observed files vs "
                    "GitHub's 100MB hard limit; plaintext in a repo cloned to every container). "
                    "Set TRANSCRIPT_ARCHIVE_DIR to a path outside the repo." % (root, project_root)
                )
        self.root = root

    def _p(self, key: str) -> Path:
        return self.root / key

    def put(self, local: Path, key: str) -> int:
        dest = self._p(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp-%d" % os.getpid())
        shutil.copyfile(local, tmp)
        os.replace(tmp, dest)
        return dest.stat().st_size

    def put_stream(self, fh, length: int, key: str, hashers=()) -> int:
        dest = self._p(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp-%d" % os.getpid())
        span = _Span(fh, length, hashers)
        with io.open(tmp, "wb") as out:
            for chunk in iter(lambda: span.read(CHUNK), b""):
                out.write(chunk)
        os.replace(tmp, dest)
        return span.count

    def get_bytes(self, key: str) -> bytes:
        return self._p(key).read_bytes()

    def iter_range(self, key: str, start: int = 0, length: Optional[int] = None) -> Iterator[bytes]:
        if length is not None and length <= 0:
            return
        with io.open(self._p(key), "rb") as fh:
            fh.seek(start)
            left = length
            while left is None or left > 0:
                b = fh.read(CHUNK if left is None else min(CHUNK, left))
                if not b:
                    return
                if left is not None:
                    left -= len(b)
                yield b

    def exists(self, key: str) -> bool:
        return self._p(key).is_file()

    def describe(self) -> str:
        return "local:%s" % self.root


class S3Destination(Destination):
    name = "own-cloud"

    def __init__(self, backend):
        self.s3 = backend.s3
        self.bucket = backend.bucket
        self.env_id = backend.env_id

    def _k(self, key: str) -> str:
        return "%s/%s" % (self.env_id, key)

    def put(self, local: Path, key: str) -> int:
        # upload_file is the managed transfer: it multiparts large objects
        # instead of holding a 96 MB body in memory.
        self.s3.upload_file(str(local), self.bucket, self._k(key))
        return local.stat().st_size

    def put_stream(self, fh, length: int, key: str, hashers=()) -> int:
        span = _Span(fh, length, hashers)
        self.s3.upload_fileobj(span, self.bucket, self._k(key))
        return span.count

    def get_bytes(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read()

    def iter_range(self, key: str, start: int = 0, length: Optional[int] = None) -> Iterator[bytes]:
        kw = {}
        if length is not None:
            if length <= 0:
                return
            kw["Range"] = "bytes=%d-%d" % (start, start + length - 1)
        elif start:
            kw["Range"] = "bytes=%d-" % start
        body = self.s3.get_object(Bucket=self.bucket, Key=self._k(key), **kw)["Body"]
        for chunk in body.iter_chunks(CHUNK):
            yield chunk

    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except Exception:
            return False

    def describe(self) -> str:
        return "s3://%s/%s/%s" % (self.bucket, self.env_id, ARCHIVE_PREFIX)


def resolve_transcript_store(env) -> dict:
    """Pure: which object store holds the archive, from an env MAPPING (never IO).

    ``mode`` is one of:
      * ``live``      -- neither var set: the live store, exactly as before
                         these vars existed;
      * ``dedicated`` -- both set: a store of its own (``endpoint``,
                         ``bucket``), reached with the live store's
                         credentials and env-id;
      * ``refused``   -- one set without the other, or both naming the live
                         store itself (``reason``). Unset both to mean the
                         live store.

    A refusal never falls back to the live store: a box that kept writing there
    unnoticed would regrow the store the archive was moved off. The DR copy
    reads this same function, so the writer and the copier cannot disagree on
    where the archive is.
    """
    def _get(k):
        return (env.get(k) or "").strip()

    endpoint = _get("TRANSCRIPT_S3_ENDPOINT_URL")
    bucket = _get("TRANSCRIPT_S3_BUCKET")
    if not endpoint and not bucket:
        return {"mode": "live"}
    if not (endpoint and bucket):
        missing = "TRANSCRIPT_S3_BUCKET" if endpoint else "TRANSCRIPT_S3_ENDPOINT_URL"
        return {"mode": "refused",
                "reason": missing + " is unset: set both TRANSCRIPT_S3_* or neither"}
    if (endpoint.rstrip("/") == _get("STORAGE_S3_ENDPOINT_URL").rstrip("/")
            and bucket == _get("STORAGE_S3_BUCKET")):
        return {"mode": "refused",
                "reason": "TRANSCRIPT_S3_* name the live store itself: unset both to use it"}
    return {"mode": "dedicated", "endpoint": endpoint, "bucket": bucket}


def resolve(project_root: Optional[Path] = None) -> Tuple[Destination, str]:
    """Pick the destination from the SAME backend selection everything else uses.

    Returns (destination, machine_id). Never re-derives credentials or the
    bucket — that resolution already exists in storage_backend/owncloud_backend
    and duplicating it is how two sources of truth start. A transcript store of
    its own (``resolve_transcript_store``) is built by that same factory, with
    only its endpoint and bucket overlaid.
    """
    machine = (os.environ.get("MACHINE_ID") or "").strip() or socket.gethostname()
    try:
        import storage_backend as sb
        backend = sb.get_backend()
    except Exception as exc:  # no SDK, no config, pure-local box
        backend = None
        if (os.environ.get("STORAGE_BACKEND") or "").strip() == "own-cloud":
            raise SystemExit("own-cloud selected but backend unavailable: %r" % (exc,))
    if backend is not None and getattr(backend, "name", "local") == "own-cloud":
        machine = (getattr(backend, "machine_id", "") or machine)
        # Read after get_backend(): its bootstrap loads the box's .env.local,
        # where these vars are set.
        store = resolve_transcript_store(os.environ)
        if store["mode"] == "refused":
            raise SystemExit("transcript store refused: " + store["reason"])
        if store["mode"] == "dedicated":
            # An overlaid COPY of the env, never os.environ itself, which would
            # also repoint get_backend()'s cached live backend.
            from owncloud_backend import OwnCloudBackend
            env = dict(os.environ)
            env["STORAGE_S3_ENDPOINT_URL"] = store["endpoint"]
            env["STORAGE_S3_BUCKET"] = store["bucket"]
            dest = S3Destination(OwnCloudBackend.from_env(env=env))
            # Nothing copies the live store's transcripts/ prefix across, so
            # what was archived before the move stays reachable through it.
            dest.fallback = S3Destination(backend)
            return dest, machine
        return S3Destination(backend), machine
    override = (os.environ.get("TRANSCRIPT_ARCHIVE_DIR") or "").strip()
    root = Path(override) if override else (_home() / DEFAULT_LOCAL_DIRNAME)
    return LocalDestination(root, project_root), machine


# ---------------------------------------------------------------------------
# Index — the persisted record of what existed
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def index_key(machine: str) -> str:
    return "%s/%s/_index.json" % (ARCHIVE_PREFIX, machine)


def _absent(exc: Exception) -> bool:
    """The object is not there. Any other error is a read that failed."""
    code = ((getattr(exc, "response", None) or {}).get("Error") or {}).get("Code")
    return isinstance(exc, FileNotFoundError) or str(code) in ("404", "NoSuchKey", "NotFound")


def load_index(dest: Destination, machine: str) -> dict:
    try:
        raw = dest.get_bytes(index_key(machine))
    except Exception as exc:
        if not _absent(exc):
            # The same harm as a corrupt index below: the next save would put this run's few
            # files in the place of everything that was ever archived here.
            raise SystemExit("REFUSING: index at %s could not be read (%s). Nothing was changed, "
                             "run it again." % (index_key(machine), type(exc).__name__))
        return {"version": INDEX_VERSION, "machine": machine,
                "updated_at": None, "entries": {}}
    try:
        d = json.loads(raw.decode("utf-8"))
    except Exception:
        # A corrupt index must NEVER silently become an empty one: that would
        # re-upload everything AND erase the record of what existed, which is
        # the one thing this file is for.
        raise SystemExit(
            "REFUSING: index at %s is present but unparseable. Investigate before "
            "running archive — an empty index would erase the deletion record." % index_key(machine))
    d.setdefault("entries", {})
    return d


def save_index(dest: Destination, machine: str, idx: dict, tmpdir: Path) -> None:
    idx["version"] = INDEX_VERSION
    idx["machine"] = machine
    idx["updated_at"] = _now()
    tmpdir.mkdir(parents=True, exist_ok=True)
    tmp = tmpdir / ("_index.%d.json" % os.getpid())
    tmp.write_text(json.dumps(idx, indent=1, sort_keys=True), encoding="utf-8")
    dest.put(tmp, index_key(machine))
    try:
        tmp.unlink()
    except OSError:
        pass


def pieces(entry: dict) -> List[dict]:
    """The archived objects that make up one transcript, in file order.

    Each is {key, offset, size, sha256, whole}. A v1 entry (no ``base_size``) is one
    object read WHOLE and compared with the entry's sha256, exactly as v1's own
    verify did: its writer hashed the file and then uploaded it again, so the object
    can hold more than ``size`` bytes. A v2 base is read only up to ``base_size``: a
    v1 object carried over as a base may be that longer one, and its first
    ``base_size`` bytes are what the prefix test certified.
    """
    key = entry["archive_key"]
    if entry.get("base_size") is None:
        return [{"key": key, "offset": 0, "size": int(entry.get("size") or 0),
                 "sha256": entry.get("sha256"), "whole": True}]
    out = [{"key": key, "offset": 0, "size": int(entry["base_size"]),
            "sha256": entry.get("base_sha256"), "whole": False}]
    for s in entry.get("segments") or []:
        out.append({"key": s["key"], "offset": int(s["offset"]), "size": int(s["size"]),
                    "sha256": s.get("sha256"), "whole": False})
    return out


def read_tail(dest: Destination, entry: dict, n: int) -> bytes:
    """The last ``n`` bytes of one archived transcript (all of it if shorter).

    The newest bytes live in the LAST piece: a base object's own tail is the
    session as it stood when that base was written.
    """
    parts, need = [], n
    for p in reversed(pieces(entry)):
        take = min(need, p["size"])
        if take <= 0:
            break
        parts.append(b"".join(dest.iter_range(p["key"], p["size"] - take, take)))
        need -= take
    return b"".join(reversed(parts))


def _stream(dest: Destination, entry: dict, sink=None) -> dict:
    """Read one archived transcript piece by piece, in order, checking each piece's
    offset, length and sha256 and then the whole file's sha256; ``sink`` receives
    the bytes. Holds one chunk in memory, never an object."""
    whole, total = hashlib.sha256(), 0
    ps = pieces(entry)
    for i, p in enumerate(ps):
        hp, n = hashlib.sha256(), 0
        for chunk in dest.iter_range(p["key"], 0, None if p["whole"] else p["size"]):
            hp.update(chunk)
            whole.update(chunk)
            n += len(chunk)
            if sink is not None:
                sink.write(chunk)
        if (p["offset"] != total or hp.hexdigest() != p["sha256"]
                or (not p["whole"] and n != p["size"])):
            return {"ok": False, "piece": i, "piece_key": p["key"], "bytes": total + n,
                    "expected": p["sha256"], "actual": hp.hexdigest()}
        total += n
    got = whole.hexdigest()
    return {"ok": got == entry.get("sha256"), "pieces": len(ps), "bytes": total,
            "expected": entry.get("sha256"), "actual": got}


# ---------------------------------------------------------------------------
# The scan / archive core
# ---------------------------------------------------------------------------

def scan() -> Dict[str, dict]:
    """Every transcript currently on disk, keyed <harness>/<relpath>."""
    live: Dict[str, dict] = {}
    for h in harnesses():
        for path, rel in h.discover():
            try:
                st = path.stat()
            except OSError:
                continue
            live["%s/%s" % (h.name, rel)] = {
                "path": str(path), "size": st.st_size, "mtime": st.st_mtime,
            }
    return live


def _unchanged(entry: dict, cur: dict) -> bool:
    # mtime+size is the Wake discriminator. A transcript is append-only, so a
    # changed file always changes size; mtime alone would be enough and size is
    # the cheap second signal.
    return (entry.get("archived_at")
            and entry.get("size") == cur["size"]
            and abs(float(entry.get("mtime") or -1) - cur["mtime"]) < 1e-6)


def _transfer_estimate(entry: Optional[dict], cur: dict) -> int:
    """Bytes the next run should upload for one new or changed file: its growth when
    it only grew (the run's prefix test decides), else all of it."""
    if not entry or not entry.get("archived_at"):
        return cur["size"]
    grow = cur["size"] - int(entry.get("size") or 0)
    return grow if grow >= 0 else cur["size"]


def _archive_one(dest: Destination, src: Path, key: str, prev: dict, stamp: str) -> dict:
    """Archive one new or changed transcript; return its new index fields plus
    ``mode`` (new / append / touch / rewrite) and ``sent`` (bytes uploaded).

    ONE read of the file does it all. The size is taken once, at open. The first
    ``prev['size']`` bytes are hashed and compared with the indexed sha256 (the
    prefix test); on a match only the bytes after them are uploaded, as a new
    segment, while the same read finishes the whole-file digest. A new file, a
    shrink, or a prefix that no longer matches is uploaded whole to the base key.
    """
    with io.open(src, "rb") as fh:
        st = os.fstat(fh.fileno())
        size, old = st.st_size, int(prev.get("size") or 0)
        h = hashlib.sha256()
        if prev.get("archived_at") and prev.get("sha256") and 0 < old <= size:
            span = _Span(fh, old, (h,))
            while span.read(CHUNK):
                pass
            if span.count == old and h.hexdigest() == prev["sha256"]:
                v1 = prev.get("base_size") is None
                segs = [dict(s) for s in prev.get("segments") or []]
                sent, mode = 0, "touch"
                if size > old:
                    hs = hashlib.sha256()
                    seg_key = "%s%s%013d-%s" % (key, SEGMENT_TAG, old, stamp)
                    sent = dest.put_stream(fh, size - old, seg_key, (h, hs))
                    segs.append({"offset": old, "size": sent, "key": seg_key,
                                 "sha256": hs.hexdigest()})
                    mode = "append"
                return {"mode": mode, "sent": sent, "size": old + sent,
                        "mtime": st.st_mtime, "sha256": h.hexdigest(),
                        "base_size": old if v1 else int(prev["base_size"]),
                        "base_sha256": prev["sha256"] if v1 else prev.get("base_sha256"),
                        "segments": segs, "superseded": []}
            fh.seek(0)
            h = hashlib.sha256()
        sent = dest.put_stream(fh, size, key, (h,))
        return {"mode": "rewrite" if prev.get("archived_at") else "new", "sent": sent,
                "size": sent, "mtime": st.st_mtime, "sha256": h.hexdigest(),
                "base_size": sent, "base_sha256": h.hexdigest(), "segments": [],
                "superseded": [dict(s) for s in prev.get("segments") or []]}


def do_scan(dest: Destination, machine: str, as_json: bool) -> int:
    live = scan()
    idx = load_index(dest, machine)
    entries = idx["entries"]
    new, changed, unchanged = [], [], []
    for k, cur in live.items():
        e = entries.get(k)
        if e is None:
            new.append(k)
        elif _unchanged(e, cur):
            unchanged.append(k)
        else:
            changed.append(k)
    vanished = [k for k, e in entries.items()
                if k not in live and not e.get("deleted_at")]
    total_new_bytes = sum(_transfer_estimate(entries.get(k), live[k]) for k in new + changed)
    out = {
        "destination": dest.describe(), "machine": machine,
        "live_files": len(live),
        "live_bytes": sum(v["size"] for v in live.values()),
        "indexed": len(entries),
        "new": len(new), "changed": len(changed), "unchanged": len(unchanged),
        "would_transfer_bytes": total_new_bytes,
        "newly_vanished": len(vanished),
        "vanished_sample": vanished[:10],
        "by_harness": {},
    }
    for h in harnesses():
        pfx = h.name + "/"
        sel = {k: v for k, v in live.items() if k.startswith(pfx)}
        r = h.root()
        out["by_harness"][h.name] = {
            "root": str(r) if r else None,
            "files": len(sel), "bytes": sum(v["size"] for v in sel.values()),
        }
    print(json.dumps(out, indent=1) if as_json else _fmt_scan(out))
    return 0


def _fmt_scan(o: dict) -> str:
    L = ["destination : %s" % o["destination"],
         "machine     : %s" % o["machine"],
         "live        : %d files, %.1f MB" % (o["live_files"], o["live_bytes"] / 1048576.0),
         "indexed     : %d" % o["indexed"],
         "new         : %d   changed: %d   unchanged: %d" % (o["new"], o["changed"], o["unchanged"]),
         "to transfer : %.1f MB" % (o["would_transfer_bytes"] / 1048576.0),
         "vanished    : %d newly absent since last scan" % o["newly_vanished"]]
    for name, d in o["by_harness"].items():
        L.append("  %-18s %5d files  %8.1f MB  root=%s"
                 % (name, d["files"], d["bytes"] / 1048576.0, d["root"]))
    return "\n".join(L)


def do_archive(dest: Destination, machine: str, tmpdir: Path,
               limit_bytes: Optional[int], dry_run: bool, as_json: bool) -> int:
    started = _now()
    t0 = time.time()
    live = scan()
    idx = load_index(dest, machine)
    entries = idx["entries"]

    todo: List[Tuple[str, dict]] = []
    unchanged = 0
    for k, cur in live.items():
        e = entries.get(k)
        if e is not None and _unchanged(e, cur):
            unchanged += 1
            e.update(last_seen=started, deleted_at=None)
            continue
        todo.append((k, cur))
    todo.sort(key=lambda kv: kv[1]["size"])  # small files first: partial runs still help

    archived, failed, sent_bytes = [], [], 0
    saved_at = t0
    by_mode = {"new": 0, "append": 0, "touch": 0, "rewrite": 0}
    stamp = started.replace(":", "").replace("-", "")
    for k, cur in todo:
        if limit_bytes is not None and sent_bytes >= limit_bytes:
            break
        src = Path(cur["path"])
        key = "%s/%s/%s" % (ARCHIVE_PREFIX, machine, k)
        prev = entries.get(k) or {}
        if dry_run:
            archived.append(k)
            sent_bytes += _transfer_estimate(prev, cur)
            continue
        try:
            r = _archive_one(dest, src, key, prev, stamp)
        except Exception as exc:
            failed.append({"key": k, "error": "%s: %s" % (type(exc).__name__, exc)})
            continue
        entries[k] = {
            "size": r["size"], "mtime": r["mtime"], "sha256": r["sha256"],
            "archive_key": key, "base_size": r["base_size"],
            "base_sha256": r["base_sha256"], "segments": r["segments"],
            "archived_at": _now(),
            "first_seen": prev.get("first_seen") or started,
            "last_seen": started, "deleted_at": None,
            "harness": harness_name(k),
        }
        superseded = list(prev.get("superseded_segments") or []) + r["superseded"]
        if superseded:
            entries[k]["superseded_segments"] = superseded
        by_mode[r["mode"]] += 1
        archived.append(k)
        sent_bytes += r["sent"]
        if time.time() - saved_at >= SAVE_INDEX_EVERY_S:
            try:
                save_index(dest, machine, idx, tmpdir)
                saved_at = time.time()
            except Exception as exc:  # the store is away for a moment: again after the next file
                print("transcript-archive: index not saved yet (%s)" % type(exc).__name__, file=sys.stderr)

    # --- deletion detection (the DazzleML design) --------------------------
    newly_deleted = []
    for k, e in entries.items():
        if k not in live and not e.get("deleted_at"):
            e["deleted_at"] = started
            newly_deleted.append(k)

    receipt = {
        "receipt_version": 1, "event": "transcript-archive",
        "machine": machine, "destination": dest.describe(),
        "started_at": started, "finished_at": _now(),
        "elapsed_seconds": round(time.time() - t0, 2),
        "dry_run": dry_run,
        "live_files": len(live), "live_bytes": sum(v["size"] for v in live.values()),
        "archived_count": len(archived), "archived_bytes": sent_bytes,
        "by_mode": by_mode,
        "unchanged_skipped": unchanged,
        "failed_count": len(failed), "failures": failed[:20],
        "newly_deleted_detected": len(newly_deleted),
        "newly_deleted_sample": newly_deleted[:20],
        "index_total_entries": len(entries),
        "by_harness": {h.name: sum(1 for k in archived if k.startswith(h.name + "/"))
                       for h in harnesses()},
        "restore": ("py -3 core/scripts/transcript_archive.py restore --key '<key>' "
                    "--out <path>   # verifies sha256 against the index"),
        "restore_warning": ("Do NOT restore into the live harness directory. Claude Code "
                            "owns that tree and a restored file can be re-deleted at the "
                            "next startup. Restore to a scratch path and copy deliberately."),
    }

    if not dry_run:
        save_index(dest, machine, idx, tmpdir)
        tmpdir.mkdir(parents=True, exist_ok=True)
        rp = tmpdir / ("RECEIPT-%d.json" % os.getpid())
        rp.write_text(json.dumps(receipt, indent=1, sort_keys=True), encoding="utf-8")
        dest.put(rp, "%s/%s/receipts/RECEIPT-%s.json"
                 % (ARCHIVE_PREFIX, machine, started.replace(":", "").replace("-", "")))
        try:
            rp.unlink()
        except OSError:
            pass

    print(json.dumps(receipt, indent=1) if as_json else _fmt_receipt(receipt))
    return 1 if failed else 0


def _fmt_receipt(r: dict) -> str:
    return "\n".join([
        "%s transcript-archive %s" % ("[DRY-RUN]" if r["dry_run"] else "[ARCHIVED]", r["machine"]),
        "  destination : %s" % r["destination"],
        "  archived    : %d files, %.1f MB" % (r["archived_count"], r["archived_bytes"] / 1048576.0),
        "  modes       : %s" % ", ".join("%s %d" % kv for kv in r["by_mode"].items()),
        "  skipped     : %d unchanged" % r["unchanged_skipped"],
        "  deleted     : %d newly detected as gone from disk" % r["newly_deleted_detected"],
        "  failed      : %d" % r["failed_count"],
        "  index       : %d total entries" % r["index_total_entries"],
        "  elapsed     : %ss" % r["elapsed_seconds"],
    ])


def do_verify(dest: Destination, machine: str, sample: int, as_json: bool) -> int:
    idx = load_index(dest, machine)
    live_entries = [(k, e) for k, e in idx["entries"].items() if e.get("archive_key")]
    live_entries.sort(key=lambda kv: kv[1].get("size", 0))
    if sample > 0:
        live_entries = live_entries[:sample]
    ok, bad, missing, n_pieces = 0, [], [], 0
    for k, e in live_entries:
        try:
            r = _stream(dest, e)
        except Exception as exc:
            missing.append({"key": k, "error": str(exc)[:120]})
            continue
        if r["ok"]:
            ok += 1
            n_pieces += r["pieces"]
        else:
            bad.append({"key": k, "expected": r["expected"], "actual": r["actual"],
                        "piece_key": r.get("piece_key")})
    out = {"checked": len(live_entries), "ok": ok, "mismatched": len(bad),
           "unreadable": len(missing), "pieces_verified": n_pieces,
           "mismatches": bad[:10], "missing": missing[:10]}
    print(json.dumps(out, indent=1) if as_json else
          "verified %d/%d  mismatched=%d unreadable=%d"
          % (ok, len(live_entries), len(bad), len(missing)))
    return 0 if (not bad and not missing) else 1


def do_restore(dest: Destination, machine: str, key: str, out: Path) -> int:
    idx = load_index(dest, machine)
    e = idx["entries"].get(key)
    src = dest
    if e is None and dest.fallback is not None:
        src = dest.fallback
        e = load_index(src, machine)["entries"].get(key)
    if e is None:
        raise SystemExit("no index entry for %r (use `index` to list)" % key)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise SystemExit("REFUSING to clobber existing %s — choose another --out" % out)
    # Stream the pieces into a sibling and move it into place only once every
    # digest matched: a refused restore leaves nothing at --out.
    part = out.with_name(out.name + ".partial-%d" % os.getpid())
    try:
        with io.open(part, "xb") as fh:
            r = _stream(src, e, fh)
        if not r["ok"]:
            raise SystemExit("REFUSING to write: sha256 mismatch (index %s, archive %s)"
                             % (r["expected"], r["actual"]))
        if out.exists():
            raise SystemExit("REFUSING to clobber existing %s — choose another --out" % out)
        os.replace(part, out)
    finally:
        try:
            part.unlink()
        except OSError:
            pass
    print(json.dumps({"restored": str(out), "bytes": r["bytes"], "sha256": r["actual"],
                      "source_key": e["archive_key"], "pieces": r["pieces"],
                      "original_path_hint": key,
                      "warning": "Do NOT copy this into the live harness tree; "
                                 "the harness owns that directory and may re-delete it."},
                     indent=1))
    return 0


def do_index(dest: Destination, machine: str, key: Optional[str], deleted_only: bool) -> int:
    idx = load_index(dest, machine)
    ents = idx["entries"]
    if dest.fallback is not None:
        ents = {**load_index(dest.fallback, machine)["entries"], **ents}
    if key:
        print(json.dumps(ents.get(key, {}), indent=1))
        return 0
    if deleted_only:
        ents = {k: v for k, v in ents.items() if v.get("deleted_at")}
    keys = sorted(ents)
    # The listing is capped, so say so IN THE OUTPUT. A consumer grepping
    # `keys` for a harness that sorts after the cap gets a clean, wrong
    # absence -- measured while writing this: `grep '"zak-code/'` returned 0
    # against 741 archived zak-code files, because 200 claude-code keys sort
    # first. `count` was right the whole time; nothing said the two disagreed.
    print(json.dumps({"machine": idx.get("machine"), "updated_at": idx.get("updated_at"),
                      "count": len(ents), "keys_listed": min(len(keys), 200),
                      "keys_truncated": len(keys) > 200,
                      "keys": keys[:200]}, indent=1))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command",
                    choices=["scan", "archive", "verify", "restore", "index"])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="archive: report what would transfer; write nothing")
    ap.add_argument("--max-bytes", type=int, default=None,
                    help="archive: stop after roughly this many bytes (staged first runs)")
    ap.add_argument("--sample", type=int, default=5,
                    help="verify: check the N smallest archived objects (0 = all)")
    ap.add_argument("--key", default=None, help="restore/index: the <harness>/<relpath> key")
    ap.add_argument("--out", default=None, help="restore: destination path")
    ap.add_argument("--deleted", action="store_true", help="index: only entries seen deleted")
    ap.add_argument("--tmpdir", default=None,
                    help="staging dir for the index/receipt (default: system temp)")
    a = ap.parse_args(argv)

    project_root = Path(__file__).resolve().parent.parent.parent
    dest, machine = resolve(project_root)
    import tempfile
    tmpdir = Path(a.tmpdir) if a.tmpdir else Path(tempfile.gettempdir()) / "transcript-archive"

    if a.command == "scan":
        return do_scan(dest, machine, a.json)
    if a.command == "archive":
        return do_archive(dest, machine, tmpdir, a.max_bytes, a.dry_run, a.json)
    if a.command == "verify":
        return do_verify(dest, machine, a.sample, a.json)
    if a.command == "restore":
        if not a.key or not a.out:
            raise SystemExit("restore requires --key and --out")
        return do_restore(dest, machine, a.key, Path(a.out))
    if a.command == "index":
        return do_index(dest, machine, a.key, a.deleted)
    return 2


if __name__ == "__main__":
    sys.exit(main())
