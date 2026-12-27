"""The deletion record's sync-side reader (tree-conservation plan, Phase 3 item 3).

world/deletions.jsonl holds one row per deliberate delete, written by world-delete.sh
only after the file was archived offsite and read back, and after the row itself was
read back from the store. "S3 absent -> new local content -> push" cannot tell such a
delete from a new file, so any box still holding a copy pushed it back (guard-7748).
owncloud_sync consults this module at two points: before pushing a store-absent file
(withhold_push) and after the pull sweep's LIST, which only visits objects the store
holds (clear_copies).

WHY A MODULE OF ITS OWN. store-cutover-check --store deletion_record proves a box safe
partly by asking whether its owncloud_sync.py still CALLS withhold_push. Its predicate
matches `name(` anywhere outside a comment, a definition included, so with the def in
the same file a reverted call would still read as routed (guard-6244). Here the sync
module holds only the calls.

CLEARS_COPIES gates the one destructive half (rb-4904): while it is off, clear_copies
only COUNTS the copies it would drop. It was flipped on after a positive control showed
that count naming exactly the copies a delete left (g-115-13445, 2026-10-31); set it
False to return to counting only.
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _long_path import long_path  # noqa: E402

CLEARS_COPIES = True
RECORD = "deletions.jsonl"
_PATHS_CAP = 40
# : the clear_copies colon guard is posture-aware. A colon in a
# recorded path re-roots a join on a Windows posture (a drive letter); on POSIX
# a colon is a legal file-name character, so only the drive-letter SHAPE (a colon
# in the first segment) refuses there.
_WINDOWS = sys.platform.startswith("win")
_CACHE = {"key": None, "rows": {}}
_CACHE_LOCK = threading.Lock()


def _stderr(msg):
    print(msg, file=sys.stderr)


def _world_root(be):
    """The backend's world root. A backend that declares no governed roots has no
    world root, so nothing it holds is recorded (the sync's own test doubles)."""
    for root, prefix in getattr(be, "_roots", ()):
        if prefix == "world":
            return Path(root)
    return None


def _agents_root(be):
    """The backend's agents root (). A backend that declares no agents
    root has none, so nothing under agents/ is recorded (the sync's own test
    doubles). Same shape as _world_root; the record it reads is the SAME
    deletions.jsonl, but a row's `path` is then an agents-root-relative path
    ("alpha/journal/x.jsonl"), not a world-relative one."""
    for root, prefix in getattr(be, "_roots", ()):
        if prefix == "agents":
            return Path(root)
    return None


def note(stats: dict, key: str, full) -> None:
    """Count one record-lane outcome AND name its file, bounded like the sync's errors."""
    stats[key] = stats.get(key, 0) + 1
    paths = stats.setdefault(f"{key}_paths", [])
    if len(paths) < _PATHS_CAP:
        paths.append(str(full))
    else:
        stats[f"{key}_paths_truncated"] = stats.get(f"{key}_paths_truncated", 0) + 1


def summary(stats: dict):
    """One line naming every non-zero record-lane counter, or None."""
    parts = [f"{k.replace('_', '-')} {v}" for k, v in sorted(stats.items())
             if k.startswith(("deletion_", "deleted_path_")) and type(v) is int
             and v and not k.endswith("_truncated")]
    return ", ".join(parts) or None


def world_rel(be, full):
    """`full` relative to the world root as a posix string, or None outside it."""
    root = _world_root(be)
    if root is None:
        return None
    for a, b in ((Path(full), root), (Path(full).resolve(), root.resolve())):
        try:
            return a.relative_to(b).as_posix()
        except ValueError:
            continue
    return None


def agents_rel(be, full):
    """`full` relative to the agents root as a posix string ("alpha/journal/x.jsonl"),
    or None outside it (g-399-06)."""
    root = _agents_root(be)
    if root is None:
        return None
    for a, b in ((Path(full), root), (Path(full).resolve(), root.resolve())):
        try:
            return a.relative_to(b).as_posix()
        except ValueError:
            continue
    return None


def agent_rows(be):
    """rows_at() for the backend's agents root (), as rows(be) does for
    world: ({agents-rel path: newest row}, error). A backend with no agents root
    has no record (the sync's own test doubles)."""
    root = _agents_root(be)
    if root is None:
        return {}, None
    return rows_at(root)


def _deleted_agent_path(be, full, stats: dict, log):
    """The agents record's newest row for `full` when that row is a delete, else
    None (g-399-06). Mirrors _deleted_on_purpose: an unreadable record counts as
    deletion_record_unreadable and behaves as empty (a stale copy may be pulled,
    the pre-record behavior); a row that is not a delete (e.g. a restore) does not
    govern the path."""
    rel = agents_rel(be, full)
    if rel is None:
        return None
    found, err = agent_rows(be)
    if err is not None:
        stats["deletion_record_unreadable"] = stats.get("deletion_record_unreadable", 0) + 1
        log(f"[agent-scheduled-pull] WARN: deletion record unreadable ({err}); "
            f"syncing as if it were empty: {full}")
        return None
    row = found.get(rel)
    return row if row is not None and row.get("op") == "delete" else None


def newest(parsed) -> dict:
    """{world-rel path: newest row} over parsed record rows, in file order.

    Newest is the latest `ts`, and on a tie the later row (the merge keeps rows in ts
    order), so a newer "restore" row lifts a delete. One rule for every reader: the sync
    reads this box's copy through rows(), and world-delete --check reads the store's."""
    out = {}
    for row in parsed:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            continue
        prev = out.get(row["path"])
        if prev is None or str(row.get("ts", "")) >= str(prev.get("ts", "")):
            out[row["path"]] = row
    return out


def _newest_of(text: str) -> dict:
    """newest() over the record's text; a line that is not JSON is skipped."""
    parsed = []
    for line in text.splitlines():
        try:
            parsed.append(json.loads(line))
        except ValueError:
            continue
    return newest(parsed)


def rows_at(root):
    """({world-rel path: newest row}, error) from the record under world root `root`.

    newest() decides which row wins. Cached on the file's (mtime, size). An absent
    record is empty, and the sync then behaves exactly as it did before the record
    existed; an unreadable one is empty too, but it comes back with its error so the
    caller counts it instead of going blind."""
    p = long_path(Path(root) / RECORD)
    try:
        st = p.stat()
    except FileNotFoundError:
        return {}, None
    except OSError as e:
        return {}, e
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if _CACHE["key"] == key:
            return _CACHE["rows"], None
    try:
        text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return {}, e
    out = _newest_of(text)
    with _CACHE_LOCK:
        _CACHE.update(key=key, rows=out)
    return out, None


def rows(be):
    """rows_at() for the backend's world root. A backend that declares no world root
    has no record (the sync's own test doubles)."""
    root = _world_root(be)
    if root is None:
        return {}, None
    return rows_at(root)


def redirect_note(world_root, rel: str, tool: str):
    """What a hook tells the model before `tool` touches world/`rel` when the record's
    newest row for it is a delete, else None. The record replaces the retirement stub
    that used to sit at an old path and point onward; this is that pointer.

    Hooks are one-shot processes, so rows_at()'s cache never helps them: a substring
    test on the raw record skips the parse for every path the record does not name.
    The successor is offered as the place to go only when it is on this box (rb-2687).
    Never raises: both callers are hooks, which fail open."""
    try:
        root = Path(world_root)
        text = long_path(root / RECORD).read_text(encoding="utf-8")
        if rel not in text:
            return None
        row = _newest_of(text).get(rel)
        if not isinstance(row, dict) or row.get("op") != "delete":
            return None
        goal = f"; goal {row['goal']}" if row.get("goal") else ""
        note = (f"DELETED ON PURPOSE: world/{rel} was deleted as {row.get('id')} at "
                f"{row.get('ts')}Z by {row.get('by')} ({row.get('reason')}{goal}).")
        succ = str(row.get("successor") or "")
        succ = succ[len("world/"):] if succ.startswith("world/") else succ
        if succ and long_path(root / succ).exists():
            note += f" Its content lives on at world/{succ}: use that path."
        elif succ:
            note += (f" Its recorded successor world/{succ} is not on this box either: search "
                     f"the tree for the subject before concluding the content is gone.")
        else:
            note += " No successor was recorded: the content was retired, not moved."
        arch = row.get("archive") or {}
        note += (f" The deleted bytes are archived at {arch.get('locator')} (md5 "
                 f"{arch.get('md5') or row.get('md5')}); `bash core/scripts/world-delete.sh "
                 f"--restore {rel} --from-archive --reason \"<why>\" --apply` brings them back.")
        if tool == "Read":
            return note + " A copy at this path, if this box still holds one, is stale: do not cite it."
        return note + (" Writing here re-creates a path the fleet deleted. If you followed an "
                       "old link, write to the successor. If this path must exist again, run "
                       "`world-delete.sh --restore` for it first (without --from-archive to keep "
                       "new content), or the daily census reports it as DELETED BUT PRESENT.")
    except Exception:  # noqa: BLE001 - a hook fails open
        return None


def _deleted_on_purpose(be, full, stats: dict, log):
    """The record's newest row for `full` when that row is a delete, else None."""
    rel = world_rel(be, full)
    if rel is None:
        return None
    found, err = rows(be)
    if err is not None:
        stats["deletion_record_unreadable"] = stats.get("deletion_record_unreadable", 0) + 1
        log(f"[sync] WARN: deletion record unreadable ({err}); syncing as if it were "
            f"empty: {full}")
        return None
    row = found.get(rel)
    return row if row is not None and row.get("op") == "delete" else None


def withhold_push(be, full, io_path, local_md5: str, stats: dict, *, log=_stderr) -> bool:
    """True when a store-absent file must NOT be pushed, because the record says its
    store copy was deleted on purpose:

      local == the archived bytes (row md5) .... stale copy -> withhold
      local differs, written after the delete .. new content -> push + WARN
      local differs, older than the delete ..... a variant the archive does not hold
          -> withhold + report: pushing resurrects the file, and dropping it loses
          bytes nothing archived, so it stays where it is

    New content wins because withholding it would keep a genuine write off every
    other box with no error anywhere; a resurrected copy is loud (the WARN) and is
    deleted again by re-running world-delete.

    Both records are consulted (g-399-14): a file under the world root is judged by
    the world record's agents-root-relative path, one under the agents root by the
    agents record. A path outside both roots is governed by neither. World first so
    a mis-keyed row in one record cannot withhold a file the other does not name."""
    row = _deleted_on_purpose(be, full, stats, log)
    if row is None:
        row = _deleted_agent_path(be, full, stats, log)
    if row is None:
        return False
    if local_md5 == row.get("md5"):
        note(stats, "deletion_withheld", full)
        return True
    try:
        written = io_path.stat().st_mtime
        deleted = datetime.strptime(str(row.get("ts")), "%Y-%m-%dT%H:%M:%S") \
            .replace(tzinfo=timezone.utc).timestamp()
    except (OSError, ValueError):
        written = deleted = None
    if written is not None and written > deleted:
        note(stats, "deleted_path_recreated", full)
        log(f"[sync] WARN: pushing new content at a path deleted on purpose "
            f"({row.get('id')} at {row.get('ts')}Z); if this is a stale copy someone "
            f"edited, world-delete it again: {full}")
        return False
    note(stats, "deletion_local_differs", full)
    log(f"[sync] skip (deleted on purpose as {row.get('id')}; this copy is not the "
        f"archived one and predates the delete, so it is neither pushed nor dropped): "
        f"{full}")
    return True


def clear_copies(be, stats: dict, manifest: dict, *, dry_run: bool, record_error,
                 log=_stderr) -> None:
    """The pull-side half: drop this box's copy of a file deleted on purpose, but only
    when the copy is byte-identical to what was archived (the row's md5) AND the store
    still holds no object. An object back in the store means someone re-created the
    path, and the record no longer governs it; a copy that differs is the push lane's
    case, never dropped here. `record_error(stats, path, exc, phase=...)` is the sync's
    error counter, so a failure here counts exactly like any other sync error.

    A row whose file this box does not hold costs one stat and no HEAD, so the pass is
    free once every box has dropped its copies. While CLEARS_COPIES is off it only
    counts what it would drop.

    BOTH records are visited (g-399-14): world-root rows clear a world-root copy,
    agents-root rows an agents-root copy. A record whose root is not on this backend
    is empty, so the pass is a no-op on a box that has no agents root, exactly as it
    is a no-op for a world record on a box that has no world root."""
    for root, found, err, manifest_prefix in (
            (_world_root(be), *rows(be), "world/"),
            (_agents_root(be), *agent_rows(be), "agents/")):
        if err is not None:
            stats["deletion_record_unreadable"] = stats.get("deletion_record_unreadable", 0) + 1
            log(f"[pull-sweep] WARN: deletion record unreadable ({err}); no copies cleared")
            continue
        if root is None:
            continue
        _clear_copies_root(be, stats, manifest, found, root, manifest_prefix,
                           dry_run=dry_run, record_error=record_error, log=log)


def _clear_copies_root(be, stats, manifest, found, root, manifest_prefix, *,
                       dry_run, record_error, log=_stderr) -> None:
    """One record's half of clear_copies: rows keyed root-relatively, copies under
    `root`, manifest keys under `manifest_prefix`. The body is unchanged from the
    original clear_copies (g-399-14 only moved it out so both records share it)."""
    for rel, row in found.items():
        if row.get("op") != "delete":
            continue
        parts = rel.split("/")
        # the writer normalizes every path it records; a row that is not a clean
        # root-relative path never steers an unlink.
        # : the colon test is posture-aware. On Windows, a colon re-roots
        # a join (a drive letter), so refuse any colon. On POSIX, a colon is a legal
        # file-name character, so only the drive-letter SHAPE (colon in the first
        # segment) refuses; colons deeper in the path are safe.
        _colon_bad = (
            (":" in parts[0]) if not _WINDOWS else (":" in rel)
        )
        if "\\" in rel or _colon_bad or any(s in ("", ".", "..") for s in parts):
            continue
        full = root.joinpath(*parts)
        io = long_path(full)
        if not io.is_file():
            continue
        try:
            local_md5 = hashlib.md5(io.read_bytes()).hexdigest()
        except OSError as e:
            record_error(stats, full, e, phase="deletion-read-local")
            continue
        if local_md5 != row.get("md5"):
            note(stats, "deletion_copy_differs", full)
            continue
        try:
            st = be.stat(full)
        except Exception as e:  # noqa: BLE001 — network/credential issue -> count + go on
            record_error(stats, full, e, phase="deletion-stat")
            continue
        if st is not None:
            note(stats, "deletion_path_back_in_store", full)
            continue
        if dry_run or not CLEARS_COPIES:
            note(stats, "deletion_copy_would_clear", full)
            continue
        try:
            io.unlink()
        except OSError as e:
            record_error(stats, full, e, phase="deletion-unlink")
            continue
        manifest.pop(f"{manifest_prefix}{rel}", None)
        note(stats, "deletion_copy_cleared", full)
