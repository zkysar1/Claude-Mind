"""history save() reuses the version this process last saved ().

To encode a delta, save() needs the prior version's bytes. Rebuilding them
gunzips the anchor and replays up to anchor_interval - 1 patches, and save()
runs inside the store's write lock, which for the world goal store is
fleet-wide: 1.51 s at chain length 19 for that 43 MB store (measured
2026-11-23 on a Windows box). When the newest manifest is the one this process
wrote, save() takes the bytes it kept instead. Full blobs are written at gzip
level 1 (4.06 s -> 1.47 s for the same store).
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _history_store as hs  # noqa: E402


@pytest.fixture(autouse=True)
def _empty_cache(monkeypatch):
    monkeypatch.setattr(hs, "_LAST_SAVED", {})


def _version(k):
    body = b"".join(b'{"id": "g-%04d", "status": "pending"}\n' % i for i in range(3000))
    return body + b'{"id": "tail", "edit": %d}\n' % k


def _count_rebuilds(monkeypatch):
    """Record each top-level _resolve_chain call (its recursion passes _seen)."""
    calls = []
    real = hs._resolve_chain

    def counting(content_hash, base_dir, _seen=None):
        if _seen is None:
            calls.append(content_hash)
        return real(content_hash, base_dir, _seen)

    monkeypatch.setattr(hs, "_resolve_chain", counting)
    return calls


def _save(base, k, name="store.jsonl"):
    return hs._read_manifest(hs.save(base / name, _version(k), base, agent="a"))


def test_a_save_after_this_process_saved_reuses_its_bytes(tmp_path, monkeypatch):
    for k in range(3):
        _save(tmp_path, k)
    rebuilds = _count_rebuilds(monkeypatch)
    manifest = _save(tmp_path, 3)
    assert rebuilds == [], "the prior version was rebuilt from its chain"
    assert manifest["encoding"] == "delta" and manifest["chain_length"] == 3
    assert hs._resolve_chain(manifest["hash"], tmp_path) == _version(3)


def test_the_chain_is_rebuilt_when_the_newest_manifest_is_another_writers(tmp_path, monkeypatch):
    _save(tmp_path, 0)
    prior = _save(tmp_path, 1)
    (key, (_name, content_hash, data)), = hs._LAST_SAVED.items()
    hs._LAST_SAVED[key] = ("2000-01-01T00-00-00.000000_other.yaml", content_hash, data)
    rebuilds = _count_rebuilds(monkeypatch)
    manifest = _save(tmp_path, 2)
    assert rebuilds == [prior["hash"]]
    assert hs._resolve_chain(manifest["hash"], tmp_path) == _version(2)


def test_kept_bytes_of_another_version_are_never_used(tmp_path, monkeypatch):
    _save(tmp_path, 0)
    prior = _save(tmp_path, 1)
    (key, (name, _hash, _data)), = hs._LAST_SAVED.items()
    hs._LAST_SAVED[key] = (name, "0" * 64, b"not the prior version\n")
    rebuilds = _count_rebuilds(monkeypatch)
    manifest = _save(tmp_path, 2)
    assert rebuilds == [prior["hash"]]
    assert hs._resolve_chain(manifest["hash"], tmp_path) == _version(2)


def test_a_prior_whose_storage_is_gone_reanchors_as_before(tmp_path):
    _save(tmp_path, 0)
    prior = _save(tmp_path, 1)
    assert prior["encoding"] == "delta"
    hs._patch_path(tmp_path, prior["hash"], prior["base"]).unlink()
    manifest = _save(tmp_path, 2)
    assert manifest["encoding"] == "full", "a delta on a prior that cannot be rebuilt is unrestorable"
    assert hs._resolve_chain(manifest["hash"], tmp_path) == _version(2)


def test_a_full_blob_is_written_at_the_fastest_gzip_level(tmp_path):
    manifest = _save(tmp_path, 0)
    assert manifest["encoding"] == "full"
    blob = hs._blob_path(tmp_path, manifest["hash"]).read_bytes()
    # RFC 1952 XFL byte: 4 = fastest (level 1); level 6 writes 0.
    assert blob[8] == 4
    assert hs._gunzip_bytes(blob) == _version(0)


def test_the_kept_versions_stay_under_the_byte_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(hs, "LAST_SAVED_MAX_BYTES", 250_000)
    for i in range(4):
        _save(tmp_path, i, name=f"store-{i}.jsonl")
    kept = hs._LAST_SAVED
    assert sum(len(entry[2]) for entry in kept.values()) <= 250_000
    assert str(hs._manifest_dir(tmp_path, tmp_path / "store-3.jsonl")) in kept, "the newest save is kept"
    assert str(hs._manifest_dir(tmp_path, tmp_path / "store-0.jsonl")) not in kept, "the oldest goes first"
