"""Falsifiers for the review findings on the version-identity adopt lane (, F3 and F4).

F3: the lane adopts when the mirror's md5 equals ANY retained store version. A mirror reverted to a version OLDER
than the synced baseline holds work the baseline had already moved past, so it is not a stale cache whose stamp
was lost; adopting it away is wrong (lossless only because of the archive). Falsifier: store [V1, V2, V3],
baseline = V2, mirror = V1 (newer on disk than V3): the lane must decline.

F4: when the lane returns not-applicable AFTER another writer moved the mirror, the caller must not push the
pre-pass bytes it read earlier.
Harness and fixtures are those of test_owncloud_version_identity_adopt.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import owncloud_sync as ocs  # noqa: E402
from test_owncloud_sync import _new_stats  # noqa: E402,F401
from test_owncloud_version_identity_adopt import (  # noqa: E402,F401
    BUCKET, NODE, STAMP, V1, V2, V3, _box, _md5, _baseline, _wedge, cloud)


def _sync_with(cloud, p, baseline):
    stats = _new_stats()
    got = ocs._sync_one(cloud["be"], p, dry_run=False, stats=stats, baseline_md5=baseline,
                        multi_machine=True, own_cloud_authority=True)
    return got, stats


def test_f3_a_mirror_reverted_below_the_baseline_is_not_adopted_away(cloud):
    be, s3 = cloud["be"], cloud["s3"]
    p = cloud["world"] / STAMP
    p.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(p, V1)                                           # store holds V1
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V2)        # then V2
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V3)        # then V3 (a peer's)
    ocs._save_manifest({be._rel(p): {"mtime": 1, "md5": _md5(V2)}})  # synced baseline = V2
    p.write_bytes(V1)                                               # a deliberate local revert below the baseline

    got, stats = _sync_with(cloud, p, _md5(V2))

    assert p.read_bytes() == V1, "the revert was adopted away"
    assert not stats.get("version_adopted")


def test_f3_control_a_mirror_ahead_of_the_baseline_is_still_adopted(cloud):
    p = _wedge(cloud)                                               # baseline V1, mirror V2, store V3
    got, stats = _sync_with(cloud, p, _md5(V1))
    assert stats.get("version_adopted") == 1 and p.read_bytes() == V3


def test_f4_na_after_another_writer_moved_the_mirror_never_pushes_the_pre_pass_bytes(cloud, monkeypatch):
    """The adopt lane returns not-applicable; between the caller's read of the mirror and the push, the mirror
    now holds V3 (a pull by another writer). The caller's push must carry what the mirror holds NOW."""
    p = _wedge(cloud, rel=NODE)                          # class (a): merge-registered, so the caller goes on to a merge push
    be = cloud["be"]
    pushed = []
    real_adopt = ocs._version_identity_adopt

    def _mirror_moves_then_na(be_, full, **kw):
        full.write_bytes(V3)                             # another writer's pull lands: the mirror now holds V3
        kw["stats"]["last_version_adopt_na_reason"] = "test: the baseline changed since this pass read it"
        return ocs._ADOPT_NA

    def _spy(full, local_bytes, *a, **k):
        pushed.append(local_bytes)
        return None

    monkeypatch.setattr(ocs, "_version_identity_adopt", _mirror_moves_then_na)
    monkeypatch.setattr(be, "merge_put", _spy, raising=False)
    _sync_with(cloud, p, _md5(V1))

    assert V2 not in pushed, "the merge push carried the bytes read BEFORE the mirror moved"


def test_f5_the_adopt_pull_is_not_a_no_op_when_the_fence_token_already_names_the_store_etag(cloud):
    """A prior non-412 failure leaves _etags[key] == the store's ETag while the mirror holds older bytes.
    refresh() then returns early ('the store has not moved') and the adopt re-stamped for nothing."""
    p = _wedge(cloud)                                    # baseline V1, mirror V2, store V3
    be = cloud["be"]
    head = cloud["s3"].head_object(Bucket=BUCKET, Key=be._s3_key(p))
    be._etags[be._s3_key(p)] = head["ETag"]              # the fence token a failed push left behind

    got, stats = _sync_with(cloud, p, _md5(V1))

    assert p.read_bytes() == V3, "the adopt pull returned early on the stale fence token"
    assert stats.get("version_adopted") == 1


# ---- T2: each safeguard has a test that fails when the safeguard is removed -----------------------------------

def test_t2_an_archive_copy_that_does_not_read_back_raises(monkeypatch):
    """The archive read-back md5 (_archive_preimage): a copy that lands with other bytes is an OSError."""
    import owncloud_backend as ob
    monkeypatch.setattr(ob, "_atomic_write_local", lambda blob, data: Path(blob).parent.mkdir(parents=True, exist_ok=True)
                        or Path(blob).write_bytes(b"corrupt"))
    with pytest.raises(OSError):
        ocs._archive_preimage(V2, _md5(V2))


def test_t2_an_archive_that_already_verifies_is_reused_not_rewritten(monkeypatch):
    """The reuse shortcut: a re-wedge on the same bytes archives once."""
    import owncloud_backend as ob
    blob = ocs._archive_preimage(V2, _md5(V2))

    def _must_not_write(*a, **k):
        raise AssertionError("the verified archive was rewritten")

    monkeypatch.setattr(ob, "_atomic_write_local", _must_not_write)
    assert ocs._archive_preimage(V2, _md5(V2)) == blob


def test_t2_a_failed_re_stamp_declines_and_changes_nothing(cloud, monkeypatch):
    """except (OSError, ValueError) around the re-stamp: a save that fails is a decline, never a half repair."""
    p = _wedge(cloud)

    def _save_fails(*a, **k):
        raise OSError("disk full (test)")

    monkeypatch.setattr(ocs, "_append_manifest_changes", _save_fails)
    got, stats = _sync_with(cloud, p, _md5(V1))

    assert got is None and p.read_bytes() == V2
    assert not stats.get("version_adopted")
    assert "re-stamp failed" in (stats.get("last_version_adopt_na_reason") or "")


def test_t2_the_lane_does_not_run_without_the_own_cloud_authority(cloud):
    """if own_cloud_authority: the lane adopts the STORE's bytes, which only an own-cloud box may do."""
    p = _wedge(cloud)
    stats = _new_stats()
    ocs._sync_one(cloud["be"], p, dry_run=False, stats=stats, baseline_md5=_md5(V1),
                  multi_machine=True, own_cloud_authority=False)

    assert p.read_bytes() == V2 and not stats.get("version_adopted")
    assert not (ocs._runtime_dir() / "owncloud-adopt-archive").exists()


def test_f6_a_transport_encoded_store_is_declined_truthfully_without_a_version_listing(cloud, monkeypatch):
    p = _wedge(cloud)
    be, s3 = cloud["be"], cloud["s3"]
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V3, Metadata={"plain-md5": _md5(V3)})   # an encoded writer's marker

    listed = []
    real = be._composite_object_versions
    monkeypatch.setattr(be, "_composite_object_versions", lambda key: listed.append(key) or real(key))
    got, stats = _sync_with(cloud, p, _md5(V1))

    assert got is None and p.read_bytes() == V2
    assert (stats.get("last_version_adopt_na_reason") or "").startswith("the store object is transport-encoded")
    assert not listed, "the version listing ran for a transport-encoded object"
