"""History-aware value redaction for the content-addressed snapshot store ().

A secret that reached a tracked file also reached that file's version history,
and the store defeats the obvious redactions:

  * A blob's name is the sha256 of its content, so a blob cannot be edited in
    place: the edit changes the name, and every manifest and every delta that
    named the old hash is stranded.
  * A delta is a set of byte-range edits on its base, so a literal scan of
    patches/ reads 0 for a value the patch never wrote: inherited from the base,
    or assembled across the edit boundary (guard-7989).

So the value is FOUND by restoring every snapshot through the store's own
read path, and REMOVED by rewriting the content-hash graph:

  1. Census.   Resolve every snapshot (memoised). A hash whose restored bytes
               hold the value is TAINTED. An untainted delta whose base is
               tainted is a DEPENDENT: its bytes are unchanged but its patch is
               offset-encoded against the old base, so it must be re-based.
  2. Re-store. Each tainted version is redacted (value -> <redacted:len=N>) and
               stored under the sha256 of the redacted bytes, as a full blob if
               it was one, else as a delta from its (re-stored) base, encoded by
               the store's own encoders. Each new file is read back and
               rebuilt before anything else happens. Dependents get a new patch
               on the new base. Write-once: nothing is modified in place.
  3. Swap.     Every manifest naming a tainted hash, or a tainted base, is
               rewritten to the new hash / base / size / chain length
               (atomically, mtime kept so retention does not see a fresh file).
               The old manifest texts are journalled in memory for a rollback.
  4. Verify.   With the superseded files hidden, every affected snapshot is
               restored again and must hash to its manifest and hold no value.
               A failure rolls the manifests back and deletes nothing.
  5. Delete.   Only then are the superseded blobs and patches removed. They are
               never archived: an unredacted archive of a credential recreates
               the exposure (guard-3225), so the redacted version is the archive.
  6. Audit.    A second full census, and a decompressing scan of every file
               under .history. Unreferenced unit files that still hold the value
               are deleted; anything else is reported, never ignored.

Counts only. The value is held in memory and used to size the marker and to
find copies; nothing printed, logged or raised carries it, a prefix, or a
fragment (guard-1270). The CLI (history.py redact) reads it from stdin only.

It does not take the writers' locks. A save racing steps 3-5 is caught by the
named-manifest check before deletion (nothing is deleted, ok is false) and by
the audit; re-run until it reports clean.
"""

import collections
import gzip
import json
import os
import re
import zlib
from pathlib import Path

import _history_store as hs

MIN_VALUE_BYTES = 16     # a shorter "value" would rewrite unrelated content
MAX_VALUE_BYTES = 4096   # a longer one is a file piped by mistake, not a value
LEAK_WINDOW = 12         # output is refused if it carries any 12-byte window of the value
DEFAULT_CACHE_BYTES = 1 << 30
_HASH_RE = re.compile(r"[0-9a-f]{64}")


class RedactionError(Exception):
    """The request or the store cannot be redacted safely. Never carries the value."""


# ---------------------------------------------------------------------------
# The value
# ---------------------------------------------------------------------------

def marker_for(value):
    """The corpus-wide redaction marker: <redacted:len=N>, N the value's length."""
    return b"<redacted:len=%d>" % len(value)


def check_value(value):
    """Return value (bytes) if it is safe to search for, else raise RedactionError."""
    if not isinstance(value, (bytes, bytearray)):
        raise RedactionError("the value must be bytes")
    value = bytes(value)
    if len(value) < MIN_VALUE_BYTES:
        raise RedactionError(
            f"the value is shorter than {MIN_VALUE_BYTES} bytes: refusing, a short "
            f"value would rewrite unrelated content")
    if len(value) > MAX_VALUE_BYTES:
        raise RedactionError(
            f"the value is longer than {MAX_VALUE_BYTES} bytes: that is a file, not a value")
    if b"\n" in value or b"\r" in value:
        raise RedactionError(
            "the value holds a line break: expected one line (a stray blank line "
            "would make the search find nothing and read as clean)")
    if value in marker_for(value):
        raise RedactionError("the value is part of its own redaction marker")
    return value


def value_from_stdin(raw):
    """The value from the bytes read off stdin: ONE trailing line break dropped."""
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    return check_value(raw)


def describe_value(value):
    """A shape label, so the reader can confirm identity without seeing the value."""
    if re.fullmatch(rb"[0-9]+", value):
        return "digits"
    if re.fullmatch(rb"[0-9a-f]+", value):
        return "hex-lower"
    if re.fullmatch(rb"[a-z0-9]+", value):
        return "lower36"
    if re.fullmatch(rb"[A-Za-z0-9]+", value):
        return "alnum"
    if all(32 <= b < 127 for b in value):
        return "printable"
    return "other"


def _needles(value):
    """The value, plus its JSON-escaped spelling when that differs (a patch file
    is JSON text, so a value with a quote or backslash is stored escaped)."""
    needles = [value]
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError:
        return needles
    escaped = json.dumps(text, ensure_ascii=False)[1:-1].encode("utf-8")
    if escaped != value:
        needles.append(escaped)
    return needles


def _holds(data, needles):
    return any(n in data for n in needles)


def _redact_bytes(data, value, marker):
    """data with every copy of the value replaced; refuses if a copy survives."""
    out = data
    for _ in range(8):  # a replacement that joins its neighbours into a new copy needs another pass
        if value not in out:
            return out
        out = out.replace(value, marker)
    raise RedactionError("a copy of the value survives repeated replacement")


def output_is_safe(text, value):
    """False when text carries any LEAK_WINDOW-byte window of the value."""
    data = text.encode("utf-8", "replace")
    for i in range(0, len(value) - LEAK_WINDOW + 1):
        if value[i:i + LEAK_WINDOW] in data:
            return False
    return True


# ---------------------------------------------------------------------------
# Reading the store (names first, bytes only when a version is resolved)
# ---------------------------------------------------------------------------

def _is_hash(s):
    return bool(_HASH_RE.fullmatch(s))


def _scan_units(base_dir, hidden=frozenset()):
    """(blob hashes, {target hash: sorted bases}) from file NAMES only.
    hidden holds unit keys to leave out, to see the store without them."""
    hist = Path(base_dir) / ".history"
    blobs, patches = set(), {}
    broot = hist / "blobs"
    if broot.is_dir():
        for sub in os.scandir(broot):
            if not sub.is_dir():
                continue
            for f in os.scandir(sub.path):
                if f.name.endswith(".gz"):
                    h = sub.name + f.name[:-3]
                    if _is_hash(h) and ("full", h, None) not in hidden:
                        blobs.add(h)
    proot = hist / "patches"
    if proot.is_dir():
        for sub in os.scandir(proot):
            if not sub.is_dir():
                continue
            for f in os.scandir(sub.path):
                if not f.name.endswith(".gz"):
                    continue
                head, sep, base = f.name[:-3].partition(".from.")
                h = sub.name + head
                if sep and _is_hash(h) and _is_hash(base) and ("delta", h, base) not in hidden:
                    patches.setdefault(h, []).append(base)
    for bases in patches.values():
        bases.sort()
    return blobs, patches


def _unit_path(base_dir, key):
    kind, h, base = key
    return hs._blob_path(base_dir, h) if kind == "full" else hs._patch_path(base_dir, h, base)


def _unit_key_from_path(history_dir, path):
    """('full', hash, None) or ('delta', hash, base) for a blobs/ or patches/ file."""
    try:
        parts = Path(path).relative_to(history_dir).parts
    except ValueError:
        return None
    if len(parts) != 3 or not parts[2].endswith(".gz"):
        return None
    if parts[0] == "blobs":
        h = parts[1] + parts[2][:-3]
        return ("full", h, None) if _is_hash(h) else None
    if parts[0] == "patches":
        head, sep, base = parts[2][:-3].partition(".from.")
        h = parts[1] + head
        if sep and _is_hash(h) and _is_hash(base):
            return ("delta", h, base)
    return None


def _load_manifests(history_dir):
    """[(path, manifest dict)] in directory-then-name (chronological) order.
    Refuses on a corrupt manifest, as vacuum does: its units would be misjudged."""
    root = history_dir / "snapshots"
    out, corrupt = [], 0
    if root.is_dir():
        for path in sorted(hs._iter_manifest_files(root), key=str):
            try:
                m = hs._read_manifest(path)
            except (OSError, UnicodeDecodeError):
                corrupt += 1
                continue
            enc = m.get("encoding")
            if (enc not in ("full", "delta", "dropped")
                    or (enc in ("full", "delta") and not m.get("hash"))
                    or (enc == "delta" and not m.get("base"))):
                corrupt += 1
                continue
            out.append((path, m))
    if corrupt:
        raise RedactionError(
            f"{corrupt} corrupt manifest(s): refusing, their units would be treated as "
            f"orphans (fix them first, as vacuum requires)")
    return out


class _Resolver:
    """Memoising mirror of _history_store._resolve_chain: the same candidate order
    and the same hash check on a multi-patch target, but each version is rebuilt
    once and kept (bounded by cache_bytes) so a chain of snapshots costs one patch
    each. units records which unit rebuilt each hash, bases before dependents;
    tainted records whether the rebuilt bytes hold the value."""

    def __init__(self, base_dir, value, cache_bytes, hidden=frozenset()):
        self.base_dir = Path(base_dir)
        self.value = value
        self.blobs, self.patches = _scan_units(self.base_dir, hidden)
        self.units = {}
        self.tainted = {}
        self._lru = collections.OrderedDict()
        self._lru_bytes = 0
        self._budget = cache_bytes

    def content(self, h, _path=()):
        data = self._lru.get(h)
        if data is not None:
            self._lru.move_to_end(h)
            return data
        data, unit = self._build(h, _path)
        self.units[h] = unit
        self.tainted[h] = self.value in data
        self._lru[h] = data
        self._lru_bytes += len(data)
        while self._lru_bytes > self._budget and len(self._lru) > 1:
            _, old = self._lru.popitem(last=False)
            self._lru_bytes -= len(old)
        return data

    def _build(self, h, path):
        if h in path:
            raise ValueError(f"cycle at {h[:8]}")
        if h in self.blobs:
            return hs._gunzip_bytes(hs._blob_path(self.base_dir, h).read_bytes()), ("full", None)
        bases = self.patches.get(h)
        if not bases:
            raise FileNotFoundError(f"no blob or patch for {h[:8]}")
        last = None
        for b in bases:
            try:
                rebuilt = hs._apply_delta(
                    self.content(b, path + (h,)),
                    hs._patch_path(self.base_dir, h, b).read_bytes())
            except Exception as e:  # noqa: BLE001 -- a bad candidate is skipped, as in _resolve_chain
                if len(bases) == 1:
                    raise
                last = e
                continue
            if len(bases) > 1 and hs._hash(rebuilt) != h:
                last = ValueError(f"a patch for {h[:8]} rebuilds the wrong bytes")
                continue
            return rebuilt, ("delta", b)
        raise last


def _census(resolver, manifests, *, only=None, verify=None, names=None, root=None):
    """Restore each full/delta manifest's version through resolver; count the ones
    holding the value. only limits it to manifests whose hash is in that set;
    verify is a set of hashes whose rebuilt bytes must also hash to their name;
    names, a list, collects (tracked file, manifest name) of each holder, the
    file relative to root (the snapshots directory)."""
    stats = {"restorable": 0, "unrestorable": 0, "with_value": 0, "hash_mismatch": 0}
    checked = set()
    for path, m in manifests:
        if m["encoding"] not in ("full", "delta"):
            continue
        h = m["hash"]
        if only is not None and h not in only:
            continue
        try:
            data = resolver.content(h)
        except Exception:  # noqa: BLE001 -- counted, never hidden
            stats["unrestorable"] += 1
            continue
        stats["restorable"] += 1
        if resolver.tainted[h]:
            stats["with_value"] += 1
            if names is not None:
                names.append((path.parent.relative_to(root).as_posix(), path.name))
        if verify is not None and h in verify and h not in checked:
            checked.add(h)
            if hs._hash(data) != h:
                stats["hash_mismatch"] += 1
    return stats


def _scan_files(history_dir, needles):
    """Decompressing scan of every file under .history: (files read, unreadable,
    [paths holding any needle])."""
    scanned, unreadable, hits = 0, 0, []
    for root, _dirs, files in os.walk(history_dir):
        for name in files:
            path = Path(root) / name
            try:
                data = path.read_bytes()
                if name.endswith(".gz"):
                    data = gzip.decompress(data)
            except (OSError, EOFError, zlib.error, gzip.BadGzipFile):
                unreadable += 1
                continue
            scanned += 1
            if _holds(data, needles):
                hits.append(path)
    return scanned, unreadable, hits


# ---------------------------------------------------------------------------
# Re-storing the redacted versions
# ---------------------------------------------------------------------------

def _depths(units):
    """Delta-chain depth of each resolved version (units lists bases first)."""
    depth = {}
    for h, (kind, base) in units.items():
        depth[h] = 0 if kind == "full" else depth[base] + 1
    return depth


def _reencode(base_bytes, current_bytes):
    """A delta from base_bytes to current_bytes under save()'s own policy
    (suffix, else line diff under the size cap when it beats half a full gzip,
    else splice over it), or None when a full blob is the right store. The
    result is rebuilt before it is returned."""
    try:
        delta = hs._encode_suffix(base_bytes, current_bytes)
        if delta is None:
            if len(current_bytes) <= hs.DEFAULT_FULL_BLOB_MAX_SIZE:
                cand = hs._encode_delta(base_bytes, current_bytes)
                if cand is not None and len(cand) < (
                        len(hs._gzip_bytes(current_bytes)) * hs.DEFAULT_DELTA_SAVINGS_THRESHOLD):
                    delta = cand
            else:
                delta = hs._encode_splice(base_bytes, current_bytes)
        if delta is not None and hs._apply_delta(base_bytes, delta) != current_bytes:
            return None
        return delta
    except Exception:  # noqa: BLE001 -- any encoder refusal means "store it full"
        return None


def _store_unit(base_dir, key, payload):
    """Write one unit (write-once: an existing file of that name is kept); the
    bytes newly written."""
    path = _unit_path(base_dir, key)
    existed = path.exists()
    hs._atomic_write_bytes(path, payload)
    return 0 if existed else len(payload)


def _check_unit_on_disk(base_dir, key, target, base_bytes, value):
    """Read the unit back from disk, rebuild it, and require the target's own
    hash and no copy of the value."""
    raw = _unit_path(base_dir, key).read_bytes()
    data = hs._gunzip_bytes(raw) if key[0] == "full" else hs._apply_delta(base_bytes, raw)
    if hs._hash(data) != target or value in data:
        raise RedactionError(f"a new unit for {target[:8]} did not read back as expected")


def _rewrite_nodes(base_dir, resolver, tainted, dependents, value, marker):
    """Store the redacted version of each tainted node and a new patch for each
    dependent, bases first. Returns (new hash by old hash, unit assigned to each
    hash of the new graph, size by new hash, unit keys written, bytes written).

    Untouched nodes keep their unit. A tainted node's redacted bytes can equal a
    node that already exists (a later snapshot taken after a live redaction):
    the first assignment of a hash wins, and no node is ever given a base that
    was not assigned before it, so the new graph cannot loop."""
    units = resolver.units
    anchor = hs.DEFAULT_ANCHOR_INTERVAL
    old_depth = _depths(units)
    assigned, new_hash, size_new, written = {}, {}, {}, []
    bytes_written = 0
    for h, (kind, base) in units.items():
        if h not in tainted and h not in dependents:
            assigned[h] = {"kind": kind, "base": base, "depth": old_depth[h]}
    for h, (kind, base) in units.items():
        if h not in tainted and h not in dependents:
            continue
        old = resolver.content(h)
        if hs._hash(old) != h:
            raise RedactionError(
                "a stored version does not rebuild to its own hash: refusing to rewrite it")
        if h in tainted:
            new = _redact_bytes(old, value, marker)
            target = hs._hash(new)
            new_hash[h] = target
        else:
            new, target = old, h
        size_new[target] = len(new)
        if target in assigned:
            continue
        payload, base_new, key, depth = None, None, None, 0
        if kind == "delta":
            nb = new_hash[base] if base in tainted else base
            base_old = resolver.content(base)
            base_new = _redact_bytes(base_old, value, marker) if base in tainted else base_old
            depth = assigned[nb]["depth"] + 1
            if depth < anchor:
                payload = _reencode(base_new, new)
            if payload is not None:
                key = ("delta", target, nb)
        if payload is None:
            payload = hs._gzip_bytes(new, hs.FULL_BLOB_COMPRESSLEVEL)
            key, depth = ("full", target, None), 0
        bytes_written += _store_unit(base_dir, key, payload)
        _check_unit_on_disk(base_dir, key, target, base_new, value)
        assigned[target] = {"kind": key[0], "base": key[2], "depth": depth}
        written.append(key)
    return new_hash, assigned, size_new, written, bytes_written


def _manifest_changes(manifests, tainted, dependents, new_hash, assigned, size_new, value):
    """[(path, new manifest dict)] for every manifest naming a tainted hash, or a
    tainted base, and for every summary holding the value."""
    marker_text = marker_for(value).decode("ascii")
    try:
        value_text = value.decode("utf-8")
    except UnicodeDecodeError:
        value_text = None
    changes = []
    for path, m in manifests:
        nm, touched = dict(m), False
        if m["encoding"] in ("full", "delta"):
            h = m["hash"]
            if h in tainted or h in dependents or m.get("base") in tainted:
                t = new_hash.get(h, h)
                a = assigned[t]
                nm["hash"], nm["encoding"] = t, a["kind"]
                nm["base"] = a["base"] if a["kind"] == "delta" else None
                nm["chain_length"] = a["depth"]
                if h in tainted:
                    nm["size_bytes"] = size_new[t]
                touched = True
        if value_text and isinstance(nm.get("summary"), str) and value_text in nm["summary"]:
            nm["summary"] = nm["summary"].replace(value_text, marker_text)
            touched = True
        if touched:
            changes.append((path, nm))
    return changes


def _swap_manifests(changes):
    """Rewrite each manifest atomically, its mtime kept (retention reads it);
    returns a journal of the old texts. A failure restores what was swapped."""
    journal = []
    try:
        for path, nm in changes:
            st = path.stat()
            old = path.read_bytes()
            hs._write_manifest(path, nm)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            journal.append((path, old, st.st_atime_ns, st.st_mtime_ns))
    except BaseException:
        _rollback(journal)
        raise
    return journal


def _rollback(journal):
    for path, old, atime_ns, mtime_ns in reversed(journal):
        tmp = hs._unique_tmp(path)
        tmp.write_bytes(old)
        os.replace(str(tmp), str(path))
        os.utime(path, ns=(atime_ns, mtime_ns))


# ---------------------------------------------------------------------------
# The public entry point
# ---------------------------------------------------------------------------

def _rewrite_and_swap(base_dir, history_dir, manifests, resolver, tainted, dependents,
                      value, marker, cache_bytes):
    """Steps 2-5: re-store the tainted and dependent versions, swap the manifests,
    verify with the superseded files hidden, then delete them. {"counts": ...,
    "verify": the new hashes whose restore the audit must also hash-check}."""
    new_hash, assigned, size_new, written, bytes_written = {}, {}, {}, [], 0
    superseded, verify = set(), None
    if tainted:
        new_hash, assigned, size_new, written, bytes_written = _rewrite_nodes(
            base_dir, resolver, tainted, dependents, value, marker)
        blobs, patches = _scan_units(base_dir)
        stored = set(written)
        for t in tainted | dependents:
            if t in blobs and ("full", t, None) not in stored:
                superseded.add(("full", t, None))
            for b in patches.get(t, ()):
                if ("delta", t, b) not in stored:
                    superseded.add(("delta", t, b))
        affected = {}  # a version is affected when its chain passes through a tainted one
        for h, (kind, base) in resolver.units.items():
            affected[h] = h in tainted or (kind == "delta" and affected[base])
        verify = {new_hash.get(h, h) for h, hit in affected.items() if hit}
    changes = _manifest_changes(manifests, tainted, dependents, new_hash, assigned,
                                size_new, value)
    journal = _swap_manifests(changes)
    try:
        if tainted:
            seen = _census(_Resolver(base_dir, value, cache_bytes, hidden=superseded),
                           _load_manifests(history_dir), only=verify, verify=verify)
            if seen["with_value"] or seen["hash_mismatch"] or seen["unrestorable"]:
                raise RedactionError(
                    f"verification before deletion failed (with value {seen['with_value']}, "
                    f"hash mismatches {seen['hash_mismatch']}, unrestorable "
                    f"{seen['unrestorable']}): manifests rolled back, nothing deleted")
    except BaseException:
        _rollback(journal)
        raise
    raced = sum(1 for _p, m in _load_manifests(history_dir)
                if m["encoding"] in ("full", "delta")
                and (m["hash"] in tainted or m.get("base") in tainted))
    deleted = freed = 0
    if tainted and not raced:
        for key in sorted(superseded, key=str):
            path = _unit_path(base_dir, key)
            try:
                size = path.stat().st_size
                path.unlink()
            except FileNotFoundError:
                continue
            deleted += 1
            freed += size
    return {"verify": verify, "counts": {
        "units_written_full": sum(1 for k in written if k[0] == "full"),
        "units_written_delta": sum(1 for k in written if k[0] == "delta"),
        "bytes_written": bytes_written, "manifests_rewritten": len(changes),
        "manifests_still_naming_old_versions": raced,
        "files_deleted": deleted, "bytes_freed": freed}}

def redact_store(base_dir, value, *, apply=False, list_names=False,
                 cache_bytes=DEFAULT_CACHE_BYTES):
    """Find every copy of value in <base_dir>/.history and, with apply, remove it.

    Returns a report of COUNTS (and, with list_names, the holding snapshots'
    manifest names): never the value. Raises RedactionError when the request or
    the store cannot be handled safely; nothing is deleted before the new
    versions have been rebuilt, swapped in and verified."""
    value = check_value(value)
    marker = marker_for(value)
    needles = _needles(value)
    base_dir = Path(base_dir)
    history_dir = base_dir / ".history"
    report = {"base_dir": str(base_dir), "mode": "apply" if apply else "dry-run",
              "value_length": len(value), "value_class": describe_value(value)}
    if not history_dir.is_dir():
        report.update({"store": "absent", "ok": True})
        return report

    manifests = _load_manifests(history_dir)
    by_enc = collections.Counter(m["encoding"] for _p, m in manifests)
    report["manifests"] = {"total": len(manifests), "full": by_enc["full"],
                           "delta": by_enc["delta"], "dropped": by_enc["dropped"]}

    resolver = _Resolver(base_dir, value, cache_bytes)
    names = [] if list_names else None
    before = _census(resolver, manifests, names=names, root=history_dir / "snapshots")
    tainted = {h for h, t in resolver.tainted.items() if t}
    dependents = {h for h, (kind, base) in resolver.units.items()
                  if h not in tainted and kind == "delta" and base in tainted}
    report["before"] = {
        "snapshots_restorable": before["restorable"],
        "snapshots_unrestorable": before["unrestorable"],
        "snapshots_with_value": before["with_value"],
        "versions_with_value": len(tainted),
        "versions_with_value_full": sum(1 for h in tainted if resolver.units[h][0] == "full"),
        "versions_with_value_delta": sum(1 for h in tainted if resolver.units[h][0] == "delta"),
        "versions_to_rebase": len(dependents),
    }
    scanned, unreadable, hits = _scan_files(history_dir, needles)
    report["before"].update({"files_scanned": scanned, "files_unreadable": unreadable,
                             "files_with_value": len(hits)})
    if list_names:
        report["snapshot_names"] = names
    if not apply:
        report["ok"] = True
        return report

    done = _rewrite_and_swap(base_dir, history_dir, manifests, resolver, tainted,
                             dependents, value, marker, cache_bytes)
    report["rewrite"] = done["counts"]
    raced = done["counts"]["manifests_still_naming_old_versions"]

    # Audit: a second full census on fresh state, then every file under .history.
    final = _Resolver(base_dir, value, cache_bytes)
    after = _census(final, _load_manifests(history_dir), verify=done["verify"])
    used = {("full", h, None) if kind == "full" else ("delta", h, base)
            for h, (kind, base) in final.units.items()}
    scanned2, unreadable2, hits2 = _scan_files(history_dir, needles)
    orphans_deleted, residual = 0, 0
    for path in hits2:
        key = _unit_key_from_path(history_dir, path)
        if key is not None and key not in used and not raced:
            try:
                path.unlink()
                orphans_deleted += 1
                continue
            except OSError:
                pass
        residual += 1
    report["rewrite"]["orphan_files_with_value_deleted"] = orphans_deleted
    report["after"] = {
        "snapshots_restorable": after["restorable"],
        "snapshots_unrestorable": after["unrestorable"],
        "snapshots_with_value": after["with_value"],
        "hash_mismatches": after["hash_mismatch"],
        "files_scanned": scanned2, "files_unreadable": unreadable2,
        "files_with_value": residual,
    }
    report["ok"] = (after["with_value"] == 0 and after["hash_mismatch"] == 0 and residual == 0
                    and after["unrestorable"] <= before["unrestorable"] and raced == 0)
    return report


def format_report(report):
    """The report as 'key: value' lines (nested one level), counts only."""
    lines = []
    for key, val in report.items():
        if key == "snapshot_names":
            lines.append(f"snapshots holding the value ({len(val)}):")
            lines.extend(f"  {d}/{n}" for d, n in val)
        elif isinstance(val, dict):
            lines.append(f"{key}:")
            lines.extend(f"  {k}: {v}" for k, v in val.items())
        else:
            lines.append(f"{key}: {val}")
    return "\n".join(lines)
