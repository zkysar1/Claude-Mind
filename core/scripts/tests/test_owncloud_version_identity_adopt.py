"""A both-diverged mirror that holds a version the store still retains is
adopted from the store automatically (g-115-6827).

The wedge: the manifest baseline is older than both the local mirror and the
store, so the sweep reads "both changed" and, for a file with no merge handler,
skips it every pass until someone repairs it by hand. Measured four times with
detection-to-repair gaps of 17 to 32 hours (fleet-sweep-stamp.json on
desktop-host, 2026-10-21: 509 sweeps). In every specimen the local bytes
were byte-identical to a RETAINED store version: this box had pulled or pushed
that version, the stamp recording it did not survive, and the store then moved
on. Local therefore holds nothing the store never held, so adopting the store's
current bytes loses nothing. The version listing proves it with ETags alone, so
it needs no read of an old version, which agent boxes are often denied
(guard-2464).

The lane (owncloud_sync._version_identity_adopt) runs at the top of the
both-diverged branch, before the merge, because a merge-registered tree node
whose union merge REFUSES never reaches the CONFLICT branch. It:
  archives the local bytes to a verified copy (retention of old store versions
    is not readable from an agent box, so the archive is not optional),
  re-stamps the baseline to the local bytes under the manifest lock, only if
    the baseline and the local file are still what this pass classified,
  then takes the ordinary pull (be.refresh), whose own no-clobber gate re-reads
    the local file, so an edit landing mid-repair is kept, never overwritten.

Coverage: the measured class-(b) case; a class-(a) tree node (adopted before
the merge, and the log names the class); a genuinely new local edit, a denied
listing and a delete marker, also one tied in time with a version (all decline
to the old CONFLICT skip and say why); a mirror matching the store's latest
version (in sync, nothing archived); a baseline that moved and a local edit
that landed mid-repair (both keep the newer state); a failed archive (declines
before touching anything); dry run; and one full sweep pass.

Harness: moto S3 with versioning, the real OwnCloudBackend, RUNTIME_DIR in
tmp_path, the history snapshot recorded instead of written.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws  # noqa: E402

import owncloud_sync as ocs  # noqa: E402
from test_owncloud_sync import _new_stats  # noqa: E402

BUCKET = "test-bucket"
LOCKS = "test-locks"
SESSIONS = "test-sessions"
REGION = "us-east-2"
ENV_ID = "ayoai-mind"

STAMP = "audit-reports/fleet-sweep-stamp.json"     # class (b): no merge handler
NODE = "knowledge/tree/system/x/node.md"            # class (a): merge_tree_node_md
V1 = b'{"swept_at": "23:13:32"}\n'
V2 = b'{"swept_at": "23:15:01"}\n'
V3 = b'{"swept_at": "23:25:04"}\n'


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    snapshots = []
    monkeypatch.setattr(ocs, "_snapshot_before_pull",
                        lambda full, summary=None: snapshots.append(str(full)))
    return snapshots


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_bucket_versioning(Bucket=BUCKET,
                                 VersioningConfiguration={"Status": "Enabled"})
        for table, key in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        from owncloud_backend import OwnCloudBackend
        world = tmp_path / "world"
        world.mkdir()
        be = OwnCloudBackend(
            env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
            sessions_table=SESSIONS, root_map=[(world, "world")],
            machine_id="m1", region=REGION, s3=s3, ddb=ddb)
        yield {"s3": s3, "ddb": ddb, "be": be, "world": world}


def _wedge(cloud, rel=STAMP, local=V2):
    """The measured shape: this box held V1 (baseline V1), pulled V2 from the
    writer box but lost the stamp, then the writer moved the store to V3.
    `local` replaces the mirror's V2 when a test needs local bytes the store
    never held."""
    be, s3 = cloud["be"], cloud["s3"]
    p = cloud["world"] / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(p, V1)
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V2)
    be.refresh(p)
    assert p.read_bytes() == V2
    ocs._save_manifest({be._rel(p): {"mtime": 1, "md5": _md5(V1)}})   # lost stamp
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V3)
    if local != V2:
        p.write_bytes(local)
    return p


def _version_id(cloud, p, body):
    vs = cloud["s3"].list_object_versions(
        Bucket=BUCKET, Prefix=cloud["be"]._s3_key(p))["Versions"]
    return next(v["VersionId"] for v in vs if v["ETag"].strip('"') == _md5(body))


def _sync(cloud, p, *, dry_run=False):
    stats = _new_stats()
    got = ocs._sync_one(cloud["be"], p, dry_run=dry_run, stats=stats,
                        baseline_md5=_md5(V1), multi_machine=True,
                        own_cloud_authority=True)
    return got, stats


def _baseline(cloud, p):
    return ocs._manifest_entry(ocs._load_manifest().get(cloud["be"]._rel(p)))[1]


def _archive_dir():
    return ocs._runtime_dir() / "owncloud-adopt-archive"


def _receipts():
    f = _archive_dir() / "RECEIPT.jsonl"
    if not f.exists():
        return []
    return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def test_a_mirror_holding_a_retained_version_is_adopted(cloud, capsys):
    """THE MEASURED CASE (class b). Before this lane: CONFLICT skip forever."""
    p = _wedge(cloud)

    got, stats = _sync(cloud, p)

    assert got == _md5(V3)
    assert p.read_bytes() == V3, "the mirror must now hold the store's bytes"
    assert _baseline(cloud, p) == _md5(V3)
    assert stats.get("version_adopted") == 1
    assert not stats.get("conflict_paths") and not stats.get("diverged_skipped")
    assert (_archive_dir() / f"{_md5(V2)}.bin").read_bytes() == V2, (
        "the replaced local bytes must be archived")
    [row] = _receipts()
    assert row["local_md5"] == _md5(V2)
    assert row["matched_version_id"] == _version_id(cloud, p, V2)
    assert row["class"] is None and row["outcome"] == "adopted"
    assert row["path"] == f"world/{STAMP}"
    line = capsys.readouterr().err
    assert "version-adopt" in line and "class=none" in line, line


def test_a_class_a_node_is_adopted_before_the_merge_runs(cloud, monkeypatch,
                                                         capsys):
    """A merge-registered tree node whose union merge refuses never reaches
    the CONFLICT branch, so the lane must run before the merge. The log names
    the class so the route is auditable (bravo, g-115-6827)."""
    p = _wedge(cloud, rel=NODE)

    def _merge_must_not_run(*a, **k):
        raise AssertionError("the merge ran before the version check")

    monkeypatch.setattr(ocs, "_try_merge_put", _merge_must_not_run)
    got, stats = _sync(cloud, p)

    assert got == _md5(V3) and p.read_bytes() == V3
    assert stats.get("version_adopted") == 1
    assert "class=merge_tree_node_md" in capsys.readouterr().err
    assert _receipts()[-1]["class"] == "merge_tree_node_md"


@pytest.mark.parametrize("case", ["new-local-edit", "listing-denied",
                                  "latest-is-delete-marker",
                                  "delete-marker-tied-with-a-version"])
def test_declines_fall_back_to_the_conflict_skip_and_say_why(cloud, monkeypatch,
                                                            capsys, case):
    edited = V2 + b'{"local": "an edit the store never held"}\n'
    p = _wedge(cloud, local=edited if case == "new-local-edit" else V2)
    before = p.read_bytes()
    be = cloud["be"]
    if case == "listing-denied":
        from owncloud_backend import OwnCloudPermissionError

        def _denied(key):
            raise OwnCloudPermissionError("ListObjectVersions denied (test)")
        monkeypatch.setattr(be, "_composite_object_versions", _denied)
        why = "version listing failed"
    elif case.startswith("latest-is-") or case.startswith("delete-marker-"):
        real = be._composite_object_versions

        def _deleted(key):
            versions = [dict(v, is_latest=False) for v in real(key)]
            marker = {"version_id": "dm", "is_latest": True, "marker": True,
                      "etag": None, "size": 0, "last_modified": 9e9}
            if case == "latest-is-delete-marker":
                return [marker] + versions
            # Same second as the newest version: the listing's stable sort
            # keeps versions before markers, so the marker is not first.
            return versions + [dict(marker,
                                    last_modified=versions[0]["last_modified"])]
        monkeypatch.setattr(be, "_composite_object_versions", _deleted)
        why = "delete marker"
    else:
        why = "match no retained store version"

    got, stats = _sync(cloud, p)

    assert got is None and p.read_bytes() == before
    assert stats.get("conflict_paths") == [str(p)]
    assert not stats.get("version_adopted")
    assert _baseline(cloud, p) == _md5(V1), "a decline must not re-stamp"
    assert _receipts() == []
    err = capsys.readouterr().err
    assert "CONFLICT" in err and why in err, err


def test_a_mirror_matching_the_stores_latest_version_is_in_sync(cloud,
                                                                 monkeypatch):
    """The store moved to the mirror's bytes after this pass's HEAD. That is
    the in-sync case read late: record the baseline, archive and pull nothing,
    and print no CONFLICT for a file that agrees with the store."""
    p = _wedge(cloud, local=V3)
    monkeypatch.setattr(cloud["be"], "stat", lambda path: SimpleNamespace(
        version=f'"{_md5(V2)}"', plain_md5=None))  # the HEAD this pass read

    got, stats = _sync(cloud, p)

    assert got == _md5(V3) and p.read_bytes() == V3
    assert stats["in_sync"] == 1 and not stats.get("version_adopted")
    assert not stats.get("conflict_paths")
    assert not _archive_dir().exists() and _receipts() == []


def test_a_baseline_that_moved_since_classification_is_kept(cloud, monkeypatch):
    """A stamp landing between this pass's read and the repair is newer
    information: the lane declines instead of re-stamping over it."""
    p = _wedge(cloud)
    be = cloud["be"]
    real = be._composite_object_versions

    def _listing_then_a_stamp_lands(key):
        out = real(key)
        ocs._save_manifest({be._rel(p): {"mtime": 5, "md5": "f" * 32}})
        return out

    monkeypatch.setattr(be, "_composite_object_versions",
                        _listing_then_a_stamp_lands)
    got, stats = _sync(cloud, p)

    assert got is None and p.read_bytes() == V2
    assert _baseline(cloud, p) == "f" * 32
    assert not stats.get("version_adopted")


def test_an_edit_landing_before_the_re_stamp_declines(cloud, monkeypatch):
    """The re-stamp re-reads the local file under the manifest lock: bytes
    that changed after the archive are an edit, never stamped as reconciled."""
    p = _wedge(cloud)
    real_archive = ocs._archive_preimage
    edit = V2 + b'{"edit": "landed before the re-stamp"}\n'

    def _archive_then_edit(data, md5):
        blob = real_archive(data, md5)
        p.write_bytes(edit)
        return blob

    monkeypatch.setattr(ocs, "_archive_preimage", _archive_then_edit)
    got, stats = _sync(cloud, p)

    assert got is None and p.read_bytes() == edit
    assert _baseline(cloud, p) == _md5(V1)
    assert stats.get("conflict_paths") == [str(p)]


def test_an_edit_landing_mid_repair_is_never_overwritten(cloud, monkeypatch):
    """The pull re-reads the local file in the backend's own no-clobber gate,
    so an edit made after the re-stamp survives, and the lane reports the
    repair as unfinished instead of adopted."""
    p = _wedge(cloud)
    be = cloud["be"]
    real_refresh = be.refresh
    edit = V2 + b'{"edit": "landed mid-repair"}\n'

    def _edit_then_refresh(path):
        Path(path).write_bytes(edit)
        return real_refresh(path)

    monkeypatch.setattr(be, "refresh", _edit_then_refresh)
    got, stats = _sync(cloud, p)

    assert got is None
    assert p.read_bytes() == edit, "the mid-repair edit was overwritten"
    assert not stats.get("version_adopted")
    assert stats.get("version_adopt_incomplete") == 1
    assert _receipts()[-1]["outcome"].startswith("incomplete")


def test_a_failed_archive_declines_before_touching_anything(cloud, monkeypatch):
    p = _wedge(cloud)

    def _archive_fails(*a, **k):
        raise OSError("disk full (test)")

    monkeypatch.setattr(ocs, "_archive_preimage", _archive_fails)
    got, stats = _sync(cloud, p)

    assert got is None and p.read_bytes() == V2
    assert _baseline(cloud, p) == _md5(V1)
    assert stats.get("conflict_paths") == [str(p)]


def test_dry_run_counts_and_changes_nothing(cloud):
    p = _wedge(cloud)

    got, stats = _sync(cloud, p, dry_run=True)

    assert got is None and p.read_bytes() == V2
    assert stats.get("version_adopt_would") == 1
    assert _baseline(cloud, p) == _md5(V1)
    assert not _archive_dir().exists()


def test_one_sweep_pass_repairs_the_wedge(cloud, monkeypatch):
    """End to end through sweep(): the own-cloud authority the lane needs comes
    from STORAGE_BACKEND, and the committed baseline is the store's md5."""
    p = _wedge(cloud)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(ocs, "_owned_agents", lambda be=None: None)
    monkeypatch.setattr(ocs, "_update_conflict_streaks", lambda s, **kw: None)

    stats = ocs.sweep(cloud["be"], only_root="world", dry_run=False,
                      use_manifest=True, full=False)

    assert stats.get("version_adopted") == 1, stats
    assert p.read_bytes() == V3
    assert _baseline(cloud, p) == _md5(V3)
    assert not stats.get("conflict_paths")
