"""moto-mocked regression for : `--adopt-store` has THREE fences, not two.

100% local: moto intercepts every boto3 call with fake creds — NO real AWS, NO
network, NO cloud writes. File basename starts with ``test_`` so
domain-leak-check.sh skips it (the boto3 / S3 tokens here are test infrastructure).

THE DEFECT, measured in production on 2026-11-09 11:58Z on a fleet box. A worker's
/start stamped one top-level line (`session_start`) into the agent-wide
working-memory.yaml mirror before its join. CW1a's adopt script classified the mirror
`session-start-only` (the one shape it may discard), archived it, and ran
`owncloud-pull.sh --only working-memory.yaml --adopt-store working-memory.yaml`. The pull
reported success, wrote nothing, and the script's own read-back printed
`FAILED verification: local still differs from the store`. The store had NO new version
in that window (the version chain shows one version, 11:43:12, which is also the
baseline), so the read-back was not racing a writer.

THE MECHANISM. test_owncloud_pull_adopt_store.py documents two fences the adopt must drop:
the persistent manifest baseline (read by `_pull_one` and again by
`_overwrite_decision`). `OwnCloudBackend._refresh` has a THIRD, in-process one, checked
BEFORE either of those: `if local.exists() and self._etags.get(key) == etag: return local`
("unchanged since our last download"). The Mind API daemon runs the pull in its
process-wide backend, and that backend already holds the store's current ETag whenever it
was the one that downloaded (or last stamped) that version, which is exactly the state of a
mirror that is `session-start-only` ahead of an unmoved store. `_refresh` then returns the
local file untouched; `_pull_one` counts `pulled += 1` and re-stamps the baseline to the
md5 of the STAMPED local bytes. Nothing was replaced and the lane reported success.
A three-way mirror never hit it: there the store has moved past the token the daemon
holds, so the ETags differ and the download runs.

WHY THE SHORTCUT ITSELF STAYS. rb-3146: every `force_fresh` caller is an RMW-fence
prep, where "my token already equals the store's ETag" is the right answer and a local
file ahead of the store is a write waiting to be pushed. Making `_refresh` content-aware
would turn that protection into a clobber. Only `--adopt-store` has been told, per path
and by a caller that proved the shape, that discarding the local bytes is intended. So the
fix lives in that lane: the pull forgets the in-process token of each adopted path
together with the baseline it already drops.

WHAT THIS FILE DOES NOT COVER, stated rather than left implicit (guard-1462): the HTTP
round trip of /v1/admin/owncloud-pull, the daemon's real singleton backend, and the
adopt script's own read-back (test_wm_mirror_adopt.py drives that against a fake gateway).
"""
import hashlib
import sys
from pathlib import Path

import pytest

# core/scripts on sys.path so `import owncloud_backend` resolves (mirrors the
# import convention used by the sibling test modules in this directory).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws  # noqa: E402

BUCKET = "zds-data"
LOCKS = "example-lock-table"
SESSIONS = "example-sessions-table"
REGION = "us-east-2"
ENV_ID = "ayoai-mind"

WM = "working-memory.yaml"
# The two mirrors differ in ONE stamp line and have the SAME length: a same-size,
# same-line-count difference is the shape the production failure had (10,007,953 bytes
# on both sides), so a size or line-count shortcut cannot tell them apart either.
BASE = "slots:\n  - 1\nsession_start: '2026-11-09T11:00:00'\n"
STAMPED = BASE.replace("11:00:00", "11:57:44")
PEER = "slots:\n  - 1\n  - 2\nsession_start: '2026-11-09T11:30:00'\n"


@pytest.fixture(autouse=True)
def _default_machine_id(monkeypatch):
    """from_env() fail-closes when MACHINE_ID is unset/'unknown' (G5)."""
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")


@pytest.fixture(autouse=True)
def _isolate_sync_manifest(monkeypatch, tmp_path):
    """The persistent sync-manifest lives under RUNTIME_DIR; point it at a per-test
    tmp dir so these tests never read or write real machine state."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))


@pytest.fixture(autouse=True)
def _no_history_snapshot(monkeypatch):
    """The pre-pull .history snapshot is a best-effort side effect (fail-open by
    contract, and a no-op for a tmp path); keep it out of a test about bytes."""
    import owncloud_sync
    monkeypatch.setattr(owncloud_sync, "_snapshot_before_pull",
                        lambda *a, **k: None)


@pytest.fixture
def aws_env(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)


@pytest.fixture
def cloud(aws_env, tmp_path):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        for table, key in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key,
                                       "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        yield {"s3": s3, "ddb": ddb, "root": tmp_path}


def _box(cloud):
    """A backend whose agents root is the test tree, plus the mirror path under it."""
    from owncloud_backend import OwnCloudBackend
    agents = cloud["root"] / "agents"
    be = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, root_map=[(agents, "agents")],
        machine_id="m1", region=REGION, s3=cloud["s3"], ddb=cloud["ddb"])
    return be, agents / "alpha" / "session" / WM


def _store_write(cloud, be, path, text):
    """A peer (the reducer) writes the store; this box's backend does not see it."""
    cloud["s3"].put_object(Bucket=BUCKET, Key=be._s3_key(path),
                           Body=text.encode("utf-8"))


def _baseline_md5(be, path):
    import owncloud_sync as o
    return o._manifest_entry(o._load_manifest_strict().get(be._rel(path)))[1]


def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _fenced_box_with_a_stamped_mirror(cloud):
    """The production state at CW1a: the daemon downloaded the store's current version
    (mirror == baseline == store, and its in-process token == the store's ETag), then
    a non-backend writer stamped the mirror."""
    be, wm = _box(cloud)
    _store_write(cloud, be, wm, BASE)
    be.refresh(wm)                                     # the daemon's own download
    assert wm.read_text() == BASE
    assert _baseline_md5(be, wm) == _md5(BASE)
    assert be._etags.get(be._s3_key(wm)), "arming: the daemon holds the store's ETag"
    wm.write_text(STAMPED)                             # /start's session_start stamp
    assert len(STAMPED) == len(BASE) and STAMPED != BASE
    return be, wm


def _adopt(be):
    import owncloud_sync as o
    return o.pull_continuity(be, "alpha", only={WM}, adopt_store={WM})


def test_adopt_replaces_a_stamped_mirror_when_the_daemon_already_holds_the_store_etag(cloud):
    """THE REGRESSION. Before the fix this ends with the STAMPED bytes still on disk,
    pulled=1, errors=0 and a baseline equal to the stamped bytes' md5."""
    be, wm = _fenced_box_with_a_stamped_mirror(cloud)

    stats = _adopt(be)

    assert stats["errors"] == 0 and stats.get("adopted") == [WM]
    assert wm.read_text() == BASE, (
        "the adopt reported success and left the stamped mirror in place: the "
        "in-process ETag token made _refresh a silent no-op")
    assert _baseline_md5(be, wm) == _md5(BASE), (
        "the baseline must record what the pull INSTALLED, not the md5 of the "
        "bytes it failed to replace")


def test_adopt_forgets_only_the_adopted_path_s_token(cloud):
    """The third fence is dropped per path, like the baseline. An unrelated file's
    in-process token must survive, or one adopt would turn every later write to that file
    into an unfenced PUT (rb-3702)."""
    be, wm = _fenced_box_with_a_stamped_mirror(cloud)
    other = wm.parent / "handoff.yaml"
    _store_write(cloud, be, other, "a: 1\n")
    be.refresh(other)
    other_key = be._s3_key(other)
    token = be._etags.get(other_key)
    assert token, "arming: the daemon holds a token for the unrelated file"

    _adopt(be)

    assert be._etags.get(other_key) == token


def test_adopt_still_works_when_the_store_moved_past_the_daemon_s_token(cloud):
    """Control: the three-way shape, which never hit the defect. Passing before and
    after the fix is what shows the regression test above is selective, not that the
    adopt lane is broken everywhere."""
    be, wm = _fenced_box_with_a_stamped_mirror(cloud)
    _store_write(cloud, be, wm, PEER)                  # the reducer moved on; the daemon did not see it

    stats = _adopt(be)

    assert stats["errors"] == 0 and stats.get("adopted") == [WM]
    assert wm.read_text() == PEER
    assert _baseline_md5(be, wm) == _md5(PEER)


def test_an_ordinary_pull_still_keeps_the_stamped_write(cloud):
    """Negative control for the FIX: the token is forgotten for adopt names only. A
    plain pull of the same state must keep protecting the local bytes, or the fix has
    widened the overwrite path (the thing the adopt lane promises it does not do)."""
    be, wm = _fenced_box_with_a_stamped_mirror(cloud)
    import owncloud_sync as o

    stats = o.pull_continuity(be, "alpha", only={WM})

    assert stats["local_ahead_skipped"] == 1 and stats["pulled"] == 0
    assert wm.read_text() == STAMPED
