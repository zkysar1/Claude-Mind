""": sweep()'s walk takes one lstat per file and builds each manifest key from the
walk's own strings, where it called is_symlink(), stat() and relative_to() per file before.
Pinned on the real sweep() against FakeBackend:

  * each key the sweep records is the key OwnCloudBackend._rel() gives the same path, which
    is the key the backend's own manifest stamp writes: at a root's top level, at depth, and
    on a path past the 260-character Win32 limit;
  * the mtime it records is the file's own, so a second pass skips every unchanged file,
    the long one included;
  * a file that vanishes between the listing and its lstat is still scanned and handed to
    _sync_one, and gets no manifest entry (it has no mtime);
  * a symlink is neither scanned nor synced (needs the privilege to make one; skipped
    without it).

g-378-18700: a pass with ``listing`` takes "unchanged" from the folder listing, which on Windows
costs no call per file. Pinned below: the listing walk yields what os.walk yields, and each
file's own mtime; such a pass asks no unchanged file and treats every other one as before;
what a listing has not caught up with yet is found by the pass that asks every file; and the
one compiled exclusion pattern says what one fnmatch call per glob said.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import owncloud_sync as _mod  # noqa: E402
from _long_path import long_path  # noqa: E402
from owncloud_backend import OwnCloudBackend  # noqa: E402
from test_owncloud_sync import FakeBackend  # noqa: E402

def _long_file(world):
    """A file whose directory os.walk can list (200 characters, under long_path's 240) and
    whose own path passes 260: on Windows without long paths, only stat'able via long_path."""
    d = world / ("d" * max(1, 199 - len(str(world))))
    return d / ("n" * (275 - len(str(d))) + ".md")


@pytest.fixture(autouse=True)
def _single_machine(tmp_path, monkeypatch):
    """Own-all, single-machine sweep (as test_owncloud_sync's autouse fixture sets it),
    with the manifest in a tmp RUNTIME_DIR."""
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    monkeypatch.delenv("OWNERSHIP_STALE_SECONDS", raising=False)
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))


def _tree(tmp_path):
    world, meta, agents = tmp_path / "world", tmp_path / "meta", tmp_path / "agents"
    files = [
        (world / "top.md", b"top"),
        (world / "knowledge" / "a" / "node.md", b"node"),
        (_long_file(world), b"long"),
        (meta / "evolution-log.jsonl", b"strat\n"),
        (agents / "alpha" / "self.md", b"identity"),
    ]
    for i, (p, body) in enumerate(files):
        long_path(p.parent).mkdir(parents=True, exist_ok=True)
        long_path(p).write_bytes(body)
        t = 1_700_000_000_000_000_000 + i * 1_000_000_000  # distinct, and not the ctime
        os.utime(long_path(p), ns=(t, t))
    return [(world, "world"), (meta, "meta"), (agents, "agents")], [p for p, _ in files]


def _manifest(tmp_path):
    from _manifest_read import read_manifest
    return read_manifest(tmp_path / "rt" / "owncloud-sync-manifest.json")


def test_keys_are_the_backends_and_mtimes_the_files_own(tmp_path):
    roots, files = _tree(tmp_path)
    assert len(str(files[2].parent)) < 240 < 260 < len(str(files[2]))
    _mod.sweep(FakeBackend(roots), only_root=None, dry_run=False, use_manifest=True, full=True)
    backend = SimpleNamespace(_roots=roots)
    expected = {OwnCloudBackend._rel(backend, p): os.stat(long_path(p)).st_mtime_ns for p in files}
    assert {k: v["mtime"] for k, v in _manifest(tmp_path).items()} == expected
    assert {"world/top.md", "world/knowledge/a/node.md", "meta/evolution-log.jsonl",
            "agents/alpha/self.md"} <= set(expected)


def test_a_second_pass_skips_every_unchanged_file_the_long_one_included(tmp_path):
    roots, files = _tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    be.puts.clear()
    stats = _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    assert be.puts == []
    assert stats["scanned"] == stats["skipped_unchanged"] == len(files)


def test_a_file_gone_before_its_lstat_is_scanned_and_synced_without_an_mtime(tmp_path, monkeypatch):
    roots, files = _tree(tmp_path)
    world = roots[0][0]
    real_walk = os.walk

    def walk_listing_a_ghost(top, *a, **k):
        for dirpath, dirnames, filenames in real_walk(top, *a, **k):
            if Path(dirpath) == world:
                filenames = filenames + ["ghost.md"]
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(_mod.os, "walk", walk_listing_a_ghost)
    synced = []
    monkeypatch.setattr(_mod, "_sync_one", lambda be, full, **kw: synced.append(full) or "0" * 32)
    stats = _mod.sweep(FakeBackend(roots), only_root=None, dry_run=False, use_manifest=True, full=True)
    assert world / "ghost.md" in synced
    assert stats["scanned"] == len(files) + 1
    assert "world/ghost.md" not in _manifest(tmp_path)


def test_a_symlink_is_neither_scanned_nor_synced(tmp_path):
    roots, files = _tree(tmp_path)
    link = roots[0][0] / "link.md"
    try:
        os.symlink(files[0], link)
    except OSError as e:  # Windows without the symlink privilege: WinError 1314
        pytest.skip(f"cannot create a symlink here: {e}")
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    assert str(link) not in be.puts
    assert stats["scanned"] == len(files)


# --- a pass that takes "unchanged" from the folder listing ------------------------------------------

def _asked(monkeypatch, files):
    """The files of ``files`` the sweep asks for an lstat, in order (os.walk's own lstat of each folder left out)."""
    names, asked, real = {p.name for p in files}, [], os.lstat

    def lstat(path, *a, **k):
        if os.path.basename(path) in names:
            asked.append(os.path.basename(path))
        return real(path, *a, **k)

    monkeypatch.setattr(_mod.os, "lstat", lstat)
    return asked


def _synced_once(tmp_path):
    roots, files = _tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    be.puts.clear()
    return be, roots, files


@pytest.mark.parametrize("listing", [False, True])
def test_only_a_pass_without_the_listing_asks_an_unchanged_file(tmp_path, monkeypatch, listing):
    be, _, files = _synced_once(tmp_path)
    asked = _asked(monkeypatch, files)
    stats = _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False, listing=listing)
    assert sorted(asked) == ([] if listing else sorted(p.name for p in files))
    assert be.puts == [] and stats["listing"] is listing and stats["pass_cpu_s"] >= 0
    assert stats["scanned"] == stats["skipped_unchanged"] == len(files)


def test_a_listing_pass_syncs_a_changed_and_a_new_file_on_their_own_mtimes(tmp_path, monkeypatch):
    be, roots, files = _synced_once(tmp_path)
    new = files[1].with_name("new.md")
    for p, body in ((files[1], b"node, edited"), (new, b"new")):
        p.write_bytes(body)
        os.utime(p, ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
    asked = _asked(monkeypatch, files + [new])
    stats = _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False, listing=True)
    assert set(asked) == {files[1].name, "new.md"}, "an unchanged file was asked, or one of the two was not"
    assert stats["scanned"] == len(files) + 1 and stats["skipped_unchanged"] == len(files) - 1
    entries = _manifest(tmp_path)
    for key, body in (("world/knowledge/a/node.md", b"node, edited"), ("world/knowledge/a/new.md", b"new")):
        assert entries[key] == {"mtime": 1_800_000_000_000_000_000, "md5": hashlib.md5(body).hexdigest()}


def test_a_full_pass_asks_every_file_whatever_it_was_told(tmp_path, monkeypatch):
    be, _, files = _synced_once(tmp_path)
    asked = _asked(monkeypatch, files)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True, listing=True)
    assert set(asked) >= {p.name for p in files}


def test_what_the_listing_has_not_caught_up_with_is_found_by_the_pass_that_asks(tmp_path, monkeypatch):
    """Windows writes a new mtime into the folder entry once the writer has closed the file. Until then the listing
    gives the old one, so a listing pass skips the file; the next pass that asks every file does not."""
    be, _, files = _synced_once(tmp_path)
    old = os.stat(files[0]).st_mtime_ns
    files[0].write_bytes(b"top, edited")
    os.utime(files[0], ns=(1_800_000_000_000_000_000, 1_800_000_000_000_000_000))
    real = _mod._walk

    def behind(root, listing):
        for folder, dirnames, filenames, listed in real(root, listing):
            if files[0].name in listed:
                listed[files[0].name] = old
            yield folder, dirnames, filenames, listed

    monkeypatch.setattr(_mod, "_walk", behind)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False, listing=True)
    assert _manifest(tmp_path)["world/top.md"]["mtime"] == old
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    assert _manifest(tmp_path)["world/top.md"] == {
        "mtime": 1_800_000_000_000_000_000, "md5": hashlib.md5(b"top, edited").hexdigest()}


def test_a_pass_that_asks_every_file_is_not_told_as_a_listing_pass(tmp_path, monkeypatch):
    roots, _ = _tree(tmp_path)
    monkeypatch.setattr(_mod, "_sync_one", lambda be, full, **kw: "0" * 32)
    told = [_mod.sweep(FakeBackend(roots), only_root=None, dry_run=False, use_manifest=True, full=full, listing=listing)["listing"]
            for full, listing in ((True, True), (False, True), (True, False), (False, False))]
    assert told == [False, True, False, False]


def test_a_file_the_listing_named_and_that_is_gone_is_scanned_and_synced_without_an_mtime(tmp_path, monkeypatch):
    roots, files = _tree(tmp_path)
    world = roots[0][0]
    real_walk = _mod._walk

    def walk_naming_a_ghost(root, listing):
        for folder, dirnames, filenames, listed in real_walk(root, listing):
            if Path(folder) == world:
                filenames = filenames + ["ghost.md"]
            yield folder, dirnames, filenames, listed

    monkeypatch.setattr(_mod, "_walk", walk_naming_a_ghost)
    synced = []
    monkeypatch.setattr(_mod, "_sync_one", lambda be, full, **kw: synced.append(full) or "0" * 32)
    stats = _mod.sweep(FakeBackend(roots), only_root=None, dry_run=False, use_manifest=True, full=False, listing=True)
    assert world / "ghost.md" in synced
    assert stats["scanned"] == len(files) + 1
    assert "world/ghost.md" not in _manifest(tmp_path)


class _GoneOnStat:
    """A folder entry whose file cannot be asked for its details (it went away after the listing named it)."""

    def __init__(self, entry):
        self._entry = entry

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def stat(self, **kw):
        raise FileNotFoundError(2, "gone", self._entry.path)


class _OneGone:
    """A folder listing in which top.md cannot be asked."""

    def __init__(self, entries):
        self._entries = entries

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._entries.close()

    def close(self):
        self._entries.close()

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self._entries)
        return _GoneOnStat(entry) if entry.name == "top.md" else entry


def test_an_entry_that_cannot_be_asked_keeps_its_name_and_its_folder_and_has_no_listed_mtime(tmp_path, monkeypatch):
    roots, files = _tree(tmp_path)
    world = roots[0][0]
    real = os.scandir

    def scandir(path="."):
        entries = real(path)
        if not isinstance(path, (str, os.PathLike)) or Path(path) != world:  # the cleanup lists by descriptor on POSIX
            return entries
        return _OneGone(entries)

    monkeypatch.setattr(os, "scandir", scandir)
    seen = {folder: (filenames, listed) for folder, _, filenames, listed in _mod._walk(world, True)}
    filenames, listed = seen[str(world)]
    assert "top.md" in filenames and "top.md" not in listed
    assert len(seen) > 1 and all(set(listed) == set(filenames) for folder, (filenames, listed) in seen.items() if folder != str(world))


def _link_dir(link, target):
    """A link to a folder: a junction on Windows (no privilege needed), a symlink elsewhere."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


def _pruned(walk):
    for folder, dirnames, filenames in walk:
        yield folder, list(dirnames), filenames
        dirnames[:] = [d for d in dirnames if d != "pruned"]


def test_the_listing_walk_yields_what_os_walk_yields_and_each_files_own_mtime(tmp_path, monkeypatch):
    roots, files = _tree(tmp_path)
    world = roots[0][0]
    (world / "empty").mkdir()
    (world / "knowledge" / "pruned" / "deep").mkdir(parents=True)
    (world / "knowledge" / "pruned" / "deep" / "x.md").write_bytes(b"x")
    (world / "shut").mkdir()
    (world / "shut" / "unseen.md").write_bytes(b"u")
    _link_dir(world / "linked", roots[1][0])
    links = set()
    try:
        os.symlink(files[0], world / "link.md")
        links = {"link.md"}
    except OSError:  # Windows without the symlink privilege
        pass
    real = os.scandir

    def scandir(path="."):
        if isinstance(path, (str, os.PathLike)) and os.path.basename(path) == "shut":  # the cleanup lists by descriptor on POSIX
            raise PermissionError(13, "no", path)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    def seen(listing):
        out = []
        for folder, dirnames, filenames, listed in _mod._walk(world, listing):
            out.append((folder, list(dirnames), list(filenames)))
            own = {f: os.lstat(long_path(Path(folder) / f)).st_mtime_ns for f in filenames if f not in links}
            assert listed == (own if listing else {}), folder
            dirnames[:] = [d for d in dirnames if d != "pruned"]  # the caller prunes by changing the list
        return out

    listed_walk, plain = seen(True), seen(False)
    assert listed_walk == plain == list(_pruned(os.walk(world)))
    folders = [f for f, _, _ in listed_walk]
    assert str(world / "empty") in folders and str(files[2].parent) in folders
    assert not [f for f in folders if "pruned" in f or f.endswith("shut")]


@pytest.mark.parametrize("globs", [_mod._EXCLUDE_GLOBS, _mod._EAGER_PULL_EXCLUDE_GLOBS, ("a[0-9].x", "b?c"), ("*.TMP", "B?C"), ("a*b*c", "*x*y*"), ()])
def test_the_one_pattern_says_what_a_call_per_glob_said(globs):
    stems = ["", "x", "a.b", ".hidden", "UPPER", "caf\xe9", "two words", "a[1]", "line\nbreak", "a/b", "a\\b", "a1", "b-c"]
    every = _mod._EXCLUDE_GLOBS + _mod._EAGER_PULL_EXCLUDE_GLOBS + ("a[0-9].x", "b?c", "plain.md", "a*b*c", "*x*y*")
    names = {g.replace("*", s) + t for g in every for s in stems for t in ("", "x", "\n", ".md")} | set(stems) | {"a1.x", "bxc"}
    names |= {n.upper() for n in names}
    one = {n for n in names if _mod._matches_any(n, globs)}
    assert one == {n for n in names if any(fnmatch.fnmatch(n, g) for g in globs)}
    assert bool(one) is bool(globs) and len(one) < len(names), "a corpus that cannot tell the two apart"
