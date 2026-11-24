"""_history_store._list_manifest_files takes the file type from the directory
entries, so listing N manifests makes no stat per manifest (g-115-14262).

save() runs the listing inside the store write lock, which for the world goal
store is fleet-wide, and that store's manifests are never pruned. Measured
2026-11-23 on a Windows box, 20,489 manifests: 3.4 s with a stat each (about
50 s under load) against 0.12 s from the directory entries, for the same list.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _history_store as hs  # noqa: E402

NAMES = [
    "2026-11-23T12-40-34.577206_alpha.yaml",
    "2026-11-23T12-46-12.392901_bravo.yaml",
    "2026-11-22T01-00-00.000001_zeta.yaml",
]


def _fixture(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    target = base / "aspirations.jsonl"
    target.write_bytes(b"{}\n")
    mdir = hs._manifest_dir(base, target)
    mdir.mkdir(parents=True)
    for name in NAMES:
        (mdir / name).write_text("hash: x\n", encoding="utf-8")
    # Not manifests: an in-flight atomic write, a stray file, and a DIRECTORY
    # whose name looks like a manifest (the old is_file() check excluded it).
    (mdir / ".0123456789abcdef.tmp").write_bytes(b"partial")
    (mdir / "notes.txt").write_text("x", encoding="utf-8")
    (mdir / "dir.yaml").mkdir()
    return base, target, mdir


def test_lists_only_manifest_files_newest_first(tmp_path):
    base, target, mdir = _fixture(tmp_path)
    got = hs._list_manifest_files(base, target)
    assert got == sorted((mdir / n for n in NAMES), reverse=True)
    assert got[0].name == "2026-11-23T12-46-12.392901_bravo.yaml"


def test_listing_makes_no_stat_per_manifest(tmp_path, monkeypatch):
    base, target, mdir = _fixture(tmp_path)
    per_entry = []
    real_is_file, real_stat = Path.is_file, Path.stat

    def counting_is_file(self, *a, **k):
        if self.parent == mdir:
            per_entry.append(("is_file", self.name))
        return real_is_file(self, *a, **k)

    def counting_stat(self, *a, **k):
        if self.parent == mdir:
            per_entry.append(("stat", self.name))
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "is_file", counting_is_file)
    monkeypatch.setattr(Path, "stat", counting_stat)
    got = hs._list_manifest_files(base, target)
    assert len(got) == len(NAMES)
    assert per_entry == [], f"the listing stat'ed entries one by one: {per_entry}"


def test_a_file_never_saved_has_no_manifests(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    assert hs._list_manifest_files(base, base / "never-saved.jsonl") == []
