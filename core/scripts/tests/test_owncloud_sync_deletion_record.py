"""The sync honors world/deletions.jsonl (tree-conservation plan, Phase 3 item 3).

A store-absent world file used to read as "new local content -> push", so any box
still holding a copy of a file deleted on purpose pushed it back (guard-7748). These
tests pin the two halves that replace that: the push lane withholds a recorded
file's stale copy, and the pull sweep drops copies the record proves archived. Each
withhold case has a control showing the same file pushes when nothing records it,
so a check that blocked everything could not pass. The reader is _deletion_record.py;
the push tests and the pull_sweep test drive it through owncloud_sync, so they pin the
wiring as well.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import owncloud_sync as ocs  # noqa: E402
import _deletion_record as dr  # noqa: E402
from storage_backend import FileStat  # noqa: E402

A = "knowledge/tree/a.md"
DELETED_AT = "2026-01-01T00:00:00"
BEFORE_DELETE = 1767139200  # 2025-12-31T00:00:00Z
STALE = b"the archived bytes\n"


def _md5(b):
    return hashlib.md5(b).hexdigest()


class Backend:
    """The store as a dict keyed by str(path); local files are real files."""

    def __init__(self, world, meta):
        self._roots = [(world, "world"), (meta, "meta")]
        self.s3, self.puts, self.stats_calls = {}, [], 0

    def stat(self, path):
        self.stats_calls += 1
        b = self.s3.get(str(path))
        return None if b is None else FileStat(version='"' + _md5(b) + '"',
                                                size=len(b), mtime_ns=0)

    def mirror_put(self, path, content, *, expected_version=None, local_is_source=False):
        self.s3[str(path)] = content
        self.puts.append(str(path))

    def list_objects(self, path):
        prefix = str(path).replace("\\", "/").rstrip("/") + "/"
        return sorted((k.replace("\\", "/")[len(prefix):], '"' + _md5(b) + '"', len(b))
                      for k, b in self.s3.items()
                      if k.replace("\\", "/").startswith(prefix))


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    for var in ("MACHINE_MULTI", "OWNERSHIP_STALE_SECONDS", "STORAGE_BACKEND"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(ocs, "_SWEEP_STATS_LOG", tmp_path / "sweep-stats.jsonl")
    monkeypatch.setattr(dr, "_CACHE", {"key": None, "rows": {}})


@pytest.fixture()
def box(tmp_path):
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    return world, Backend(world, meta)


def _record(world, *rows):
    (world / "deletions.jsonl").write_text(
        "".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in rows),
        encoding="utf-8")


def _delete_row(path=A, md5=None, ts=DELETED_AT, op="delete"):
    return {"id": f"del-{op}-{path}", "ts": ts, "op": op, "path": path,
            "md5": md5 or _md5(STALE)}


def _local(world, rel=A, data=STALE, mtime=None):
    p = world.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


def _push(be, p, dry_run=False):
    stats = {"would_push": 0, "pushed": 0, "push_paths": [], "conflicts": 0}
    ocs._sync_one(be, p, dry_run=dry_run, stats=stats)
    return stats


# --- the record -------------------------------------------------------------
def test_newest_row_wins_and_a_restore_lifts_the_delete(box):
    world, be = box
    _record(world, _delete_row(), _delete_row(op="restore", ts="2026-02-01T00:00:00"),
            _delete_row(path="b.md"), "not json\n", {"op": "delete"})
    rows, err = dr.rows(be)
    assert err is None
    assert rows[A]["op"] == "restore" and rows["b.md"]["op"] == "delete"
    assert set(rows) == {A, "b.md"}


def test_on_a_tied_ts_the_later_row_wins():
    """ts has one-second resolution, so a restore written in the same second as its
    delete must still lift it. Every reader shares newest(), world-delete --check too."""
    delete, restore = _delete_row(), _delete_row(op="restore")
    assert dr.newest([delete, restore])[A]["op"] == "restore"
    assert dr.newest([restore, delete])[A]["op"] == "delete"
    assert dr.newest([{"ts": DELETED_AT}, "not a row", None, delete]) == {A: delete}


def test_an_absent_record_is_empty_and_an_unreadable_one_is_reported(box):
    world, be = box
    assert dr.rows(be) == ({}, None)
    (world / "deletions.jsonl").mkdir()          # stat works, read fails
    rows, err = dr.rows(be)
    assert rows == {} and isinstance(err, OSError)
    p = _local(world)
    stats = _push(be, p)
    assert be.puts == [str(p)] and stats["deletion_record_unreadable"] == 1


# --- the push lane ----------------------------------------------------------
def test_a_stale_copy_of_a_deleted_file_is_not_pushed(box):
    world, be = box
    _record(world, _delete_row())
    p = _local(world)
    stats = _push(be, p, dry_run=True)
    assert stats["would_push"] == 0 and stats["deletion_withheld"] == 1
    stats = _push(be, p)
    assert be.puts == [] and stats["deletion_withheld_paths"] == [str(p)]
    assert p.exists(), "the push lane never drops a file"


def test_control_the_same_file_pushes_when_nothing_records_it(box):
    world, be = box
    _record(world, _delete_row(path="knowledge/tree/other.md"))
    p = _local(world)
    _push(be, p)
    assert be.puts == [str(p)]


def test_new_content_written_after_the_delete_is_pushed(box):
    world, be = box
    _record(world, _delete_row())
    p = _local(world, data=b"written after the delete\n")   # mtime = now
    stats = _push(be, p)
    assert be.puts == [str(p)] and stats["deleted_path_recreated"] == 1


def test_an_older_variant_is_neither_pushed_nor_dropped(box):
    world, be = box
    _record(world, _delete_row())
    p = _local(world, data=b"an edit that never reached the store\n", mtime=BEFORE_DELETE)
    stats = _push(be, p)
    assert be.puts == [] and stats["deletion_local_differs"] == 1 and p.exists()


def test_a_restore_row_lets_the_file_push_again(box):
    world, be = box
    _record(world, _delete_row(), _delete_row(op="restore", ts="2026-02-01T00:00:00"))
    p = _local(world)
    _push(be, p)
    assert be.puts == [str(p)]


def test_only_world_paths_are_governed_by_the_record(box, tmp_path):
    world, be = box
    _record(world, _delete_row())
    p = _local(tmp_path / "meta")                 # same relative path, other root
    _push(be, p)
    assert be.puts == [str(p)]


def test_the_real_time_hook_lane_withholds_too(box):
    world, be = box
    _record(world, _delete_row())
    p = _local(world)
    out = {}
    assert ocs.sync_file(be, p, dry_run=False, stats_out=out) == 0
    assert be.puts == [] and out["deletion_withheld"] == 1


def test_a_present_store_copy_is_never_judged_by_the_record(box):
    world, be = box
    _record(world, _delete_row())
    p = _local(world, data=b"local edit\n")
    be.s3[str(p)] = b"store bytes\n"              # in the store: ordinary sync rules
    stats = _push(be, p)
    assert "deletion_withheld" not in stats and "deleted_path_recreated" not in stats


# --- the pull side ----------------------------------------------------------
def _clear(be, manifest=None, dry_run=False):
    stats = {"errors": 0}
    manifest = {} if manifest is None else manifest
    dr.clear_copies(be, stats, manifest, dry_run=dry_run, record_error=ocs._record_error)
    return stats, manifest


def test_gated_off_the_pull_side_only_counts(box, monkeypatch):
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", False)
    _record(world, _delete_row())
    p = _local(world)
    stats, manifest = _clear(be, {f"world/{A}": {"mtime": 1, "md5": _md5(STALE)}})
    assert stats["deletion_copy_would_clear"] == 1 and p.exists()
    assert f"world/{A}" in manifest


def test_gated_on_the_pull_side_drops_an_archived_copy(box, monkeypatch):
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    _record(world, _delete_row())
    p = _local(world)
    stats, manifest = _clear(be, {f"world/{A}": {"mtime": 1, "md5": _md5(STALE)}})
    assert not p.exists() and stats["deletion_copy_cleared_paths"] == [str(p)]
    assert f"world/{A}" not in manifest


def test_the_shipped_default_drops_an_archived_copy(box):
    """No monkeypatch: the constant as committed (). Reverting the flip turns this red."""
    world, be = box
    _record(world, _delete_row())
    p = _local(world)
    stats, manifest = _clear(be, {f"world/{A}": {"mtime": 1, "md5": _md5(STALE)}})
    assert not p.exists() and stats["deletion_copy_cleared_paths"] == [str(p)]
    assert f"world/{A}" not in manifest


def test_a_dry_run_only_counts_even_with_the_flag_on(box, monkeypatch):
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    _record(world, _delete_row())
    p = _local(world)
    stats, manifest = _clear(be, {f"world/{A}": {"mtime": 1, "md5": _md5(STALE)}}, dry_run=True)
    assert stats["deletion_copy_would_clear"] == 1 and "deletion_copy_cleared" not in stats
    assert p.exists() and f"world/{A}" in manifest


def test_the_pull_side_keeps_every_copy_it_cannot_prove(box, monkeypatch):
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    _record(world, _delete_row(), _delete_row(path="knowledge/tree/back.md"))
    differs = _local(world, data=b"not what was archived\n")
    back = _local(world, rel="knowledge/tree/back.md")
    be.s3[str(back)] = STALE                      # someone re-created it
    stats, _ = _clear(be)
    assert differs.exists() and back.exists()
    assert stats["deletion_copy_differs"] == 1 and stats["deletion_path_back_in_store"] == 1


def test_a_copy_this_box_does_not_hold_costs_no_store_call(box):
    world, be = box
    _record(world, _delete_row())
    _clear(be)
    assert be.stats_calls == 0


def test_a_row_that_escapes_the_world_root_never_steers_an_unlink(box, tmp_path, monkeypatch):
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    outside = tmp_path / "outside.md"
    outside.write_bytes(STALE)
    _record(world, _delete_row(path="../outside.md"))
    _clear(be)
    assert outside.exists() and be.stats_calls == 0


def test_pull_sweep_runs_the_pass_for_world_only(box, monkeypatch):
    world, be = box
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    committed = []
    monkeypatch.setattr(ocs, "_load_pass_manifest",
                        lambda *a, **k: {f"world/{A}": {"mtime": 1, "md5": _md5(STALE)}})
    monkeypatch.setattr(ocs, "_commit_manifest", lambda new, base: committed.append(new))
    monkeypatch.setattr(ocs, "_save_pull_errors", lambda stats: None)
    _record(world, _delete_row())
    p = _local(world)
    ocs.pull_sweep(be, only_root="meta")
    assert p.exists(), "a meta-only pull must not run the world pass"
    stats = ocs.pull_sweep(be)
    assert not p.exists() and stats["deletion_copy_cleared"] == 1
    assert f"world/{A}" not in committed[-1]
    assert "deletion-copy-cleared 1" in dr.summary(stats)


def test_the_summary_names_only_nonzero_counters():
    assert dr.summary({"deletion_withheld": 2, "deletion_withheld_paths": ["x"],
                       "deletion_withheld_paths_truncated": 3,
                       "deletion_copy_cleared": 0, "pushed": 5}) == "deletion-withheld 2"
    assert dr.summary({"pushed": 1}) is None


# --- : colon-named paths on POSIX ----------------------------------

def test_posix_colon_named_row_clears_the_copy(box, monkeypatch):
    """A colon in a non-first path segment is a legal file-name character on POSIX.
    A delete row for a colon-named file clears its byte-identical copy when the
    store holds no object."""
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    colon_rel = "knowledge/tree/notes:final.md"
    _record(world, _delete_row(path=colon_rel))
    p = _local(world, rel=colon_rel)
    stats, manifest = _clear(be, {f"world/{colon_rel}": {"mtime": 1, "md5": _md5(STALE)}})
    assert not p.exists(), "colon-named copy must be cleared on POSIX"
    assert stats.get("deletion_copy_cleared", 0) == 1
    assert f"world/{colon_rel}" not in manifest


def test_posix_colon_named_row_kept_when_md5_differs(box, monkeypatch):
    """A colon-named copy that differs from the archived bytes is NOT cleared
    (same rule as any other path: the copy-differs lane handles it)."""
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    colon_rel = "knowledge/tree/draft:v2.md"
    _record(world, _delete_row(path=colon_rel))
    p = _local(world, rel=colon_rel, data=b"edited after the delete\n")
    stats, manifest = _clear(be)
    assert p.exists(), "colon-named copy with different md5 must be kept"
    assert stats.get("deletion_copy_differs", 0) == 1


def test_posix_colon_named_row_kept_when_store_holds_object(box, monkeypatch):
    """A colon-named copy is NOT cleared when the store still holds an object
    at that path (someone re-created it)."""
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    colon_rel = "knowledge/tree/archive:old.md"
    _record(world, _delete_row(path=colon_rel))
    p = _local(world, rel=colon_rel)
    be.s3[str(p)] = STALE
    stats, manifest = _clear(be)
    assert p.exists(), "colon-named copy must be kept when store holds an object"
    assert stats.get("deletion_path_back_in_store", 0) == 1


def test_posix_drive_letter_first_segment_is_still_refused(box, monkeypatch):
    """A drive-letter-shaped first segment (e.g. 'C:foo') is refused on POSIX
    too: the drive-letter defense applies regardless of platform."""
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    drive_rel = "C:outside.md"
    outside = world / "C:outside.md"
    outside.write_bytes(STALE)
    _record(world, _delete_row(path=drive_rel))
    stats, manifest = _clear(be)
    assert outside.exists(), "drive-letter first segment must never steer an unlink"
    assert be.stats_calls == 0


def test_posix_colon_free_row_still_clears_control(box, monkeypatch):
    """Control: a colon-free path on POSIX still clears (the fix does not
    regress the normal case)."""
    world, be = box
    monkeypatch.setattr(dr, "CLEARS_COPIES", True)
    _record(world, _delete_row(path="knowledge/tree/normal.md"))
    p = _local(world, rel="knowledge/tree/normal.md")
    stats, manifest = _clear(be, {f"world/knowledge/tree/normal.md": {"mtime": 1, "md5": _md5(STALE)}})
    assert not p.exists()
    assert stats.get("deletion_copy_cleared", 0) == 1
