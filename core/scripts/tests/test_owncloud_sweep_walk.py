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
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))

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
