"""The sync manifest's append-only journal (2026-11-23; the manifest half of ).

Measured 2026-11-23 on the busiest box: every backend write re-read and re-saved the whole manifest
(154,569 entries, 30 MB), 0.4 to 0.6 saves a second, 11 to 19 MB/s of fsynced writes onto the disk
the object store shares, and twice per world goal write inside the fleet lock (the refresh stamp and
the put stamp). A writer now appends the entries it changed to owncloud-sync-manifest.journal; a
reader sees the base, then the journal in order; the journal folds into the base past
_JOURNAL_FOLD_BYTES.

Pinned:
  1. an append leaves the base untouched and the loaders and the peek return the entry, with or
     without a base file
  2. a null line removes an entry
  3. past the threshold the journal folds: the base holds every entry and the journal is short again
  4. a cut-short last line is skipped, and the next append starts on a new line
  5. a bad middle line raises in the strict loader and is skipped by the lenient one
  6. a fold that lands between the journal read and the base read is read again, never answered
     with an older value
  7. a commit appends only the entries it changed, and leaves the base as it was
  8. _save_manifest empties the journal: the manifest becomes exactly what was saved
  9. a crash between a fold's base write and its journal swap replays to the same manifest
 10. a line appended over a base that was rewritten since (by a writer that predates the journal)
     no longer applies, and neither does a line with no base tag
 11. the backend's per-write stamp appends one line and rewrites nothing
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import owncloud_sync as ocs  # noqa: E402


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.setattr(ocs, "_MANIFEST_PEEK", None)
    monkeypatch.setattr(ocs, "_FOLD_FAILED_AT", 0.0)
    assert str(ocs._manifest_path()).startswith(str(tmp_path))  # guard-7706


def E(n):
    return {"mtime": n, "md5": f"{n:032x}"}


def _ident(p: Path):
    st = p.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns


def _append(changes):
    with ocs._manifest_lock():
        ocs._append_manifest_changes(changes)


def _journal_records():
    """The journal's {k, v} records, without each line's base tag."""
    text = ocs._journal_path().read_text(encoding="utf-8")
    return [{"k": r["k"], "v": r["v"]} for r in map(json.loads, filter(None, text.splitlines()))]


def _line(k, v):
    """A journal line appended over the base as it is now."""
    return json.dumps({"k": k, "v": v, "b": ocs._base_tag(ocs._file_ident(ocs._manifest_path()))})


def test_an_append_leaves_the_base_alone_and_is_read_back():
    ocs._save_manifest({"world/a.md": E(1), "world/b.md": E(2)})
    before = _ident(ocs._manifest_path())
    assert ocs._manifest_peek("world/a.md") == E(1)  # the peek cache now holds E(1)

    _append({"world/a.md": E(3)})

    assert _ident(ocs._manifest_path()) == before, "an append rewrote the base"
    assert _journal_records() == [{"k": "world/a.md", "v": E(3)}]
    want = {"world/a.md": E(3), "world/b.md": E(2)}
    assert ocs._load_manifest_strict() == want
    assert ocs._load_manifest() == want
    assert ocs._manifest_peek("world/a.md") == E(3)


def test_a_journal_without_a_base_is_the_manifest(tmp_path):
    assert not ocs._manifest_path().exists()
    with pytest.raises(FileNotFoundError):
        ocs._manifest_peek("world/a.md")  # nothing at all: unknown, not "no entry"
    _append({"world/a.md": E(1)})
    assert not ocs._manifest_path().exists()
    assert ocs._load_manifest_strict() == {"world/a.md": E(1)}
    assert ocs._manifest_peek("world/a.md") == E(1)


def test_a_null_line_removes_the_entry():
    ocs._save_manifest({"world/a.md": E(1), "world/b.md": E(2)})
    _append({"world/a.md": None})
    assert ocs._load_manifest_strict() == {"world/b.md": E(2)}


def test_the_journal_folds_into_the_base_past_the_threshold(monkeypatch):
    monkeypatch.setattr(ocs, "_JOURNAL_FOLD_BYTES", 400)
    base = {f"world/f{i}.md": E(i) for i in range(3)}
    ocs._save_manifest(base)
    want = dict(base)
    for i in range(12):
        _append({f"world/g{i}.md": E(100 + i)})
        want[f"world/g{i}.md"] = E(100 + i)

    assert ocs._journal_path().stat().st_size < 400, "the journal never folded"
    on_disk = json.loads(ocs._manifest_path().read_text(encoding="utf-8"))
    assert set(on_disk) > set(base), "the fold did not write the journal into the base"
    assert ocs._load_manifest_strict() == want


def test_a_cut_short_last_line_is_skipped_and_the_next_append_starts_a_new_line():
    ocs._save_manifest({})
    ocs._journal_path().write_text(
        _line("world/a.md", {"md5": "a"}) + "\n" + _line("world/b.md", {"md5": "b"})[:30],
        encoding="utf-8")
    assert ocs._load_manifest_strict() == {"world/a.md": {"md5": "a"}}

    _append({"world/c.md": {"md5": "c"}})

    assert ocs._load_manifest_strict() == {"world/a.md": {"md5": "a"},
                                           "world/c.md": {"md5": "c"}}


def test_a_bad_middle_line_raises_strict_and_is_skipped_lenient():
    ocs._save_manifest({"world/a.md": E(1)})
    ocs._journal_path().write_text(
        "not json\n" + _line("world/b.md", {"md5": "b"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ocs._load_manifest_strict()
    assert ocs._load_manifest() == {"world/a.md": E(1), "world/b.md": {"md5": "b"}}


def test_a_fold_between_the_journal_read_and_the_base_read_is_read_again(monkeypatch):
    k = "world/k.md"
    ocs._save_manifest({k: E(1)})
    _append({k: E(2)})
    real = Path.read_text
    fired = []

    def read_then_two_folds(self, *a, **kw):
        out = real(self, *a, **kw)
        if self == ocs._journal_path() and not fired:
            fired.append(out)
            with ocs._manifest_lock():  # another writer, between this reader's two reads
                ocs._fold_manifest_journal()           # base k=2, journal empty
                ocs._append_manifest_changes({k: E(3)})
                ocs._fold_manifest_journal()           # base k=3, journal empty
        return out

    monkeypatch.setattr(Path, "read_text", read_then_two_folds)
    got = ocs._load_manifest_strict()[k]
    assert fired, "the fold never ran between the reads"
    assert got == E(3), "the journal read before the folds was replayed over the newer base"


def test_a_commit_appends_only_what_it_changed():
    k1, k2, k3 = "world/x.md", "world/y.md", "world/z.md"
    base = {k1: E(1), k2: E(1), k3: E(1)}
    ocs._save_manifest(base)
    before = _ident(ocs._manifest_path())
    new = {k1: E(2), k2: E(1)}  # k1 moved, k2 untouched, k3 removed

    ocs._commit_manifest(new, base)

    assert _ident(ocs._manifest_path()) == before, "a commit rewrote the base"
    assert sorted(_journal_records(), key=lambda r: r["k"]) == [
        {"k": k1, "v": E(2)}, {"k": k3, "v": None}]
    assert ocs._load_manifest_strict() == {k1: E(2), k2: E(1)}


def test_save_manifest_empties_the_journal():
    ocs._save_manifest({"world/a.md": E(1)})
    _append({"world/b.md": E(2)})

    ocs._save_manifest({"world/c.md": E(3)})

    assert ocs._journal_path().stat().st_size == 0
    assert ocs._load_manifest_strict() == {"world/c.md": E(3)}


def test_a_crash_between_the_fold_write_and_the_journal_swap_changes_nothing():
    k, k2 = "world/a.md", "world/b.md"
    ocs._save_manifest({k: E(1)})
    _append({k: E(2)})
    _append({k2: E(3)})
    _append({k: None})
    view = ocs._load_manifest_strict()
    assert view == {k2: E(3)}
    # the fold's first write, without its second (the journal swap)
    ocs._write_runtime_file(ocs._manifest_path(), json.dumps(view))
    assert ocs._load_manifest_strict() == view


def test_a_line_over_a_base_since_rewritten_no_longer_applies():
    k = "world/a.md"
    ocs._save_manifest({k: E(1)})
    _append({k: E(3)})
    # a writer without the journal (the code before it) rewrites the base and never reads the journal
    ocs._write_runtime_file(ocs._manifest_path(), json.dumps({k: E(2)}))
    assert ocs._load_manifest_strict() == {k: E(2)}, "a line replayed over a newer base"
    _append({"world/b.md": E(4)})  # a line over the current base applies
    assert ocs._load_manifest_strict() == {k: E(2), "world/b.md": E(4)}
    # a line with no base tag (written before the tag existed) never applies
    with open(ocs._journal_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps({"k": k, "v": E(9)}) + "\n")
    assert ocs._load_manifest_strict()[k] == E(2)


def test_the_backend_stamp_appends_one_line_and_rewrites_nothing(monkeypatch):
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from owncloud_backend import OwnCloudBackend

    class _Be:
        def _rel(self, path):
            return "world/notes/a.md"

        def _baseline_entry(self, path, body, etag, record_mtime, md5=None):
            return {"mtime": 7, "md5": hashlib.md5(body).hexdigest()}

        def _capture_merge_base(self, path, body):
            pass

    ocs._save_manifest({"world/other.md": E(1)})
    before = _ident(ocs._manifest_path())
    monkeypatch.setattr(ocs, "_save_manifest",
                        lambda m: pytest.fail("the stamp re-saved the whole manifest"))

    OwnCloudBackend._stamp_manifest_baseline(_Be(), "unused", b"body v1\n")

    assert _ident(ocs._manifest_path()) == before
    entry = {"mtime": 7, "md5": hashlib.md5(b"body v1\n").hexdigest()}
    assert _journal_records() == [{"k": "world/notes/a.md", "v": entry}]
    assert ocs._load_manifest_strict() == {"world/other.md": E(1), "world/notes/a.md": entry}
