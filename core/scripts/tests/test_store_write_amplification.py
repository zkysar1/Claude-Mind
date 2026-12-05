""": the write-amplification ranking counts one file under one key.

A changelog row a Windows box wrote before g-115-11675 names a nested file with a backslash. The ranking
(core/scripts/store-write-amplification.py, collect) counted by the raw string, so on a POSIX box one file read as
two keys, the directory of a Windows row fell outside _synced (Path() of a backslash string is ONE part there, so a
directory exclusion never matched) and its size lookup went to a path that does not exist and read 0. The fix
folds a backslash to a slash before the count; these tests feed the ranking both spellings of one file and read
the result back.

The sync policy is pinned to one excluded directory, so the cases do not move when owncloud_sync's lists do.
"""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "store-write-amplification.py"


@pytest.fixture
def ranking(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("store_write_amplification_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    # World and meta are pinned together, so no path reads the real stores (guard-652).
    monkeypatch.setattr(mod, "WORLD_DIR", world)
    monkeypatch.setattr(mod, "META_DIR", meta)
    monkeypatch.setattr(mod, "_EXCLUDE_DIRS", {"presence"})
    monkeypatch.setattr(mod, "_EXCLUDE_NAMES", set())
    monkeypatch.setattr(mod, "_EXCLUDE_GLOBS", ())
    return mod, world, meta


def _log(base, files):
    rows = [{"timestamp": f"2026-12-01T00:{i:02d}:00", "agent": "alpha", "file": f, "action": "edit",
             "summary": "", "lines_changed": 1} for i, f in enumerate(files)]
    (base / "changelog.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return rows


def _store(base, rel, size):
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


def _shape(rows):
    return [(r["store"], r["writes"], r["size_bytes"]) for r in rows]


def test_one_file_in_two_spellings_is_one_row_with_its_real_size(ranking):
    mod, world, _ = ranking
    rows = _log(world, ["knowledge/tree/_tree.yaml", "knowledge\\tree\\_tree.yaml", "knowledge\\tree\\_tree.yaml"])
    _store(world, "knowledge/tree/_tree.yaml", 4096)
    assert len({r["file"] for r in rows}) == 2  # control: the changelog really holds two spellings of the one file
    synced, excluded, _span, _first, _last = mod.collect()
    assert _shape(synced) == [("world/knowledge/tree/_tree.yaml", 3, 4096)]
    assert excluded == []


@pytest.mark.parametrize("spellings", [
    ["presence/alpha.jsonl"],                           # control: the spelling a POSIX box writes
    ["presence\\alpha.jsonl"],                          # a Windows row alone
    ["presence/alpha.jsonl", "presence\\alpha.jsonl"],  # both
])
def test_a_directory_exclusion_holds_for_either_spelling(ranking, spellings):
    mod, world, _ = ranking
    _log(world, spellings)
    _store(world, "presence/alpha.jsonl", 100)
    synced, excluded, _span, _first, _last = mod.collect()
    assert synced == []
    assert _shape(excluded) == [("world/presence/alpha.jsonl", len(spellings), 100)]


def test_the_printed_ranking_lists_the_file_once(ranking, capsys):
    mod, world, _ = ranking
    _log(world, ["knowledge/tree/_tree.yaml", "knowledge\\tree\\_tree.yaml"])
    _store(world, "knowledge/tree/_tree.yaml", 2048)
    assert mod.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert _shape(out["synced"]) == [("world/knowledge/tree/_tree.yaml", 2, 2048)]


def test_a_top_level_file_and_a_meta_row_are_counted_as_before(ranking):
    mod, world, meta = ranking
    _log(world, ["aspirations.jsonl", "aspirations.jsonl"])
    _log(meta, ["strategy.yaml"])
    _store(world, "aspirations.jsonl", 10)
    _store(meta, "strategy.yaml", 20)
    synced, excluded, _span, _first, _last = mod.collect()
    assert sorted(_shape(synced)) == [("meta/strategy.yaml", 1, 20), ("world/aspirations.jsonl", 2, 10)]
    assert excluded == []
