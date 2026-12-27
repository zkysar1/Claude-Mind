"""A READ of a peer agent's file adopts the store copy when the mirror holds a
version the store still retains (g-378-15801).

Git tracks a peer agent's queue, and the bytes it checks out are that agent's
own, committed after its runner wrote them to the store. On a box that does not
run the agent the mirror then equals a RETAINED store version while the sync
baseline is the older version this box last pulled, so every read lands in
_refresh's no_clobber branch and serves the stale copy. The version-identity
lane (owncloud_sync._version_identity_adopt, g-115-6827) repairs exactly that
state, but only the push sweep called it, and the push sweep skips a peer
agent's files (H4a) while the pull sweep covers world and meta only. Measured on
two boxes on 2026-11-24 (one copy stuck since 2026-11-02) and on a third peer
queue on 2026-11-29. The read path now calls the lane for files under the
agents root.

Coverage: the measured case adopts on one read (archive, receipt, baseline);
bytes no store version holds (a CRLF checkout) stay declined and cost ONE
version listing however often they are read; a copy older than its baseline (a
revert) stays declined; a world file is left to the sweep's lane; an unreadable
baseline never adopts.

Harness: the mock object store with versioning, the real OwnCloudBackend,
RUNTIME_DIR in tmp_path.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws  # noqa: E402

import owncloud_sync as ocs  # noqa: E402

BUCKET = "test-bucket"
LOCKS = "test-locks"
SESSIONS = "test-sessions"
REGION = "us-east-2"
ENV_ID = "test-env"

PEER_QUEUE = "peer-a/aspirations.jsonl"
V1 = b'{"id": "asp-001", "runs": 97}\n'
V2 = b'{"id": "asp-001", "runs": 98}\n'
V3 = b'{"id": "asp-001", "runs": 99}\n'


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.delenv("MACHINE_MULTI", raising=False)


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
        agents = tmp_path / "agents"
        world.mkdir()
        agents.mkdir()
        be = OwnCloudBackend(
            env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
            sessions_table=SESSIONS,
            root_map=[(world, "world"), (agents, "agents")],
            machine_id="m1", region=REGION, s3=s3, ddb=ddb)
        yield {"s3": s3, "be": be, "world": world, "agents": agents}


def _git_wrote(cloud, rel=PEER_QUEUE, *, root="agents", local=V2, baseline=V1):
    """The measured shape: this box last pulled `baseline`, git then checked out
    `local` (the peer's committed bytes, which its runner had written to the
    store), and the runner moved the store on to V3."""
    be, s3 = cloud["be"], cloud["s3"]
    p = cloud[root] / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    for body in (V1, V2, V3):
        s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=body)
        # The mock store stamps LastModified to the second, and three writes in one
        # second list in an order that is not their write order: space them.
        time.sleep(1.05)
    p.write_bytes(local)
    ocs._save_manifest({be._rel(p): {"mtime": 1, "md5": _md5(baseline)}})
    return p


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


def test_a_read_adopts_a_peer_copy_that_holds_a_retained_version(cloud):
    """THE MEASURED CASE. Before the fix this read served V2 and flagged the key
    diverged, on every read, until someone repaired the file by hand."""
    be = cloud["be"]
    p = _git_wrote(cloud)

    assert be.read_bytes(p, force_fresh=True) == V3
    assert p.read_bytes() == V3
    assert be._s3_key(p) not in be._diverged_keys
    rows = _receipts()
    assert [r["outcome"] for r in rows] == ["adopted"]
    assert rows[0]["path"] == be._rel(p)
    assert rows[0]["local_md5"] == _md5(V2)
    assert (_archive_dir() / rows[0]["archive"]).read_bytes() == V2
    assert _baseline(cloud, p) == _md5(V3)


def test_bytes_no_store_version_holds_stay_declined_and_are_listed_once(cloud, monkeypatch):
    """A CRLF checkout of V2: git wrote line endings the store never held, so the
    mirror may hold an edit and is kept. The lane's verdict is kept for that
    state, so reading it again costs no second version listing."""
    be = cloud["be"]
    crlf = V2.replace(b"\n", b"\r\n")
    p = _git_wrote(cloud, local=crlf)
    listings = []
    real = be._composite_object_versions

    def counted(key):
        listings.append(key)
        return real(key)

    monkeypatch.setattr(be, "_composite_object_versions", counted)
    for _ in range(3):
        assert be.read_bytes(p, force_fresh=True) == crlf
    assert be._s3_key(p) in be._diverged_keys
    assert len(listings) == 1
    assert _receipts() == []
    assert _baseline(cloud, p) == _md5(V1)


def test_a_copy_older_than_its_baseline_is_kept(cloud):
    """The lane's revert guard holds on the read path too: V1 is retained, but it
    is older than the V2 baseline."""
    be = cloud["be"]
    p = _git_wrote(cloud, local=V1, baseline=V2)

    assert be.read_bytes(p, force_fresh=True) == V1
    assert be._s3_key(p) in be._diverged_keys
    assert _receipts() == []


def test_a_world_file_is_left_to_the_sweep(cloud):
    """Scope control: the push sweep runs the lane on world files every pass, so
    the read path leaves them alone."""
    be = cloud["be"]
    p = _git_wrote(cloud, rel="audit-reports/stamp.json", root="world")

    assert be.read_bytes(p, force_fresh=True) == V2
    assert be._s3_key(p) in be._diverged_keys
    assert _receipts() == []


def test_a_transport_encoded_store_object_is_kept_without_a_listing(cloud, monkeypatch):
    """An encoded writer's version ETags digest the compressed bytes, so version
    identity cannot apply: the lane declines on one HEAD and never lists versions,
    and the read keeps the copy."""
    be, s3 = cloud["be"], cloud["s3"]
    p = _git_wrote(cloud)
    s3.put_object(Bucket=BUCKET, Key=be._s3_key(p), Body=V3,
                  Metadata={"plain-md5": _md5(V3)})        # an encoded writer's marker
    listings = []
    monkeypatch.setattr(be, "_composite_object_versions",
                        lambda key: listings.append(key) or [])

    assert be.read_bytes(p, force_fresh=True) == V2
    assert be._s3_key(p) in be._diverged_keys
    assert listings == []
    assert _receipts() == []


def test_an_unreadable_baseline_never_adopts(cloud, monkeypatch):
    """no_clobber also means 'the baseline could not be read' (fail closed); that
    state must never reach the lane."""
    be = cloud["be"]
    p = _git_wrote(cloud)

    def unreadable(_rel):
        raise ValueError("unparseable manifest")

    monkeypatch.setattr(ocs, "_manifest_peek", unreadable)
    assert be.read_bytes(p, force_fresh=True) == V2
    assert be._s3_key(p) in be._diverged_keys
    assert _receipts() == []
