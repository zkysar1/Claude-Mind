"""moto-mocked regression tests for the  per-write manifest
baseline stamp in OwnCloudBackend (_stamp_manifest_baseline).

Root fix for the cross-box lost-update lanes (tree node
system/daemon-only-architecture/owncloud-write-path-loss-lanes): _put and
_merge_reconcile_put success previously advanced only the IN-PROCESS etag
fence; the PERSISTENT sync-manifest baseline was stamped only by the periodic
owncloud_sync sweep (default 120s). In that window a peer-moved S3 object made
_overwrite_decision return "no_clobber" (local falsely read as unpushed) —
the state that let concurrent boxes read stale local inside the write lock,
mint duplicate goal ids, and clobber each other.

Coverage:
  1. _put success writes a manifest entry {mtime, md5(body)} keyed by _rel
  2. THE HEADLINE REGRESSION: after a _put, a fresh-process backend (empty
     in-process fences) whose peer moved S3 refreshes to "download" — the
     peer's bytes land locally (pre-fix: "no_clobber" kept stale local)
  3. stamp failure is fail-open: the journal append raising never fails the PUT
  4. merge-reconcile success path stamps the merged bytes

Harness mirrors test_owncloud_backend.py (moto mock_aws + RUNTIME_DIR
isolation via the autouse fixture pattern).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

ENV_ID = "test-env"
BUCKET = "test-bucket"
LOCKS = "test-locks"
SESSIONS = "test-sessions"
REGION = "us-west-2"


@pytest.fixture(autouse=True)
def _default_machine_id(monkeypatch):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")


@pytest.fixture(autouse=True)
def _isolate_sync_manifest(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))


@pytest.fixture
def aws_env(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)


@pytest.fixture
def cloud(aws_env, tmp_path):
    # Imported here, not at module level: tests that use no cloud run without moto.
    pytest.importorskip("moto")
    import boto3
    from moto import mock_aws
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        ddb.create_table(
            TableName=LOCKS,
            KeySchema=[{"AttributeName": "lock_key", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "lock_key", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        ddb.create_table(
            TableName=SESSIONS,
            KeySchema=[{"AttributeName": "session_key", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "session_key", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        yield {"s3": s3, "ddb": ddb, "root": tmp_path}


def _backend(cloud, machine_id="m1", **kw):
    from owncloud_backend import OwnCloudBackend
    return OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, cache_root=cloud["root"],
        machine_id=machine_id, region=REGION,
        s3=cloud["s3"], ddb=cloud["ddb"], **kw)


def _read_manifest(tmp_path):
    """The manifest a reader sees: the base file plus its journal of appended
    entries (a stamp appends to the journal)."""
    import owncloud_sync
    assert str(owncloud_sync._manifest_path()).startswith(str(tmp_path))
    return owncloud_sync._load_manifest_strict()


def test_put_stamps_manifest_baseline(cloud, tmp_path):
    """_put success writes {mtime, md5(body)} under the _rel key."""
    b = _backend(cloud)
    p = cloud["root"] / "world" / "aspirations.jsonl"
    body = b'{"id": "asp-001"}\n'
    b.write_bytes(p, body)
    m = _read_manifest(tmp_path)
    rel = b._rel(p)
    assert rel in m, f"manifest missing baseline for {rel}; keys={list(m)}"
    assert m[rel]["md5"] == hashlib.md5(body).hexdigest()
    assert isinstance(m[rel]["mtime"], int)


def test_post_put_peer_move_refreshes_to_download(cloud, tmp_path):
    """THE HEADLINE REGRESSION (pre-fix: no_clobber kept stale local).

    Box A writes v1 (stamps baseline). A peer moves S3 to v2. A FRESH-PROCESS
    backend on box A (empty in-process fences — the daemon-restart state)
    refreshes: local == baseline (thanks to the stamp) and S3 moved, so the
    verdict is "download" and the peer's v2 lands locally. Without the stamp,
    local != (absent) baseline read as unpushed-local -> no_clobber -> stale
    local served inside write locks -> duplicate-id mints."""
    b1 = _backend(cloud)
    p = cloud["root"] / "world" / "aspirations.jsonl"
    v1 = b'{"id": "asp-001", "goals": []}\n'
    b1.write_bytes(p, v1)

    # Peer (another box) moves S3 to v2 via raw client.
    v2 = b'{"id": "asp-001", "goals": [{"id": "g-001-01"}]}\n'
    key = b1._s3_key(p)
    cloud["s3"].put_object(Bucket=BUCKET, Key=key, Body=v2)

    # Fresh-process backend: empty _etags/_cache_check (daemon restart).
    b2 = _backend(cloud)
    got = b2.refresh(p)
    assert p.read_bytes() == v2, (
        "fresh-process refresh after a peer move must pull S3 (download "
        "verdict) — stale local means the no_clobber false positive is back")


def test_stamp_failure_is_fail_open(cloud, tmp_path, monkeypatch):
    """A manifest stamp failure WARNs and never fails the PUT."""
    import owncloud_sync

    def _boom(_m):
        raise OSError("disk full (test)")

    monkeypatch.setattr(owncloud_sync, "_append_manifest_changes", _boom)
    b = _backend(cloud)
    p = cloud["root"] / "world" / "x.jsonl"
    res = b.write_bytes(p, b"data\n")
    assert res.version, "PUT must succeed despite stamp failure"
    assert b.read_bytes(p) == b"data\n"
    assert _read_manifest(tmp_path) == {}  # stamp genuinely did not land


def test_merge_reconcile_stamps_merged_bytes(cloud, tmp_path, monkeypatch):
    """_merge_reconcile_put success stamps the MERGED bytes' md5."""
    b = _backend(cloud)
    p = cloud["root"] / "world" / "reasoning-bank.jsonl"  # registered store
    rec1 = b'{"id": "rb-001", "created": "2026-01-01", "title": "a"}\n'
    b.write_bytes(p, rec1)

    # Peer appends rec2 remotely.
    rec2 = b'{"id": "rb-002", "created": "2026-01-02", "title": "b"}\n'
    key = b._s3_key(p)
    cloud["s3"].put_object(Bucket=BUCKET, Key=key, Body=rec1 + rec2)

    # Force the both-diverged merge lane: mark the key diverged and write a
    # local-only rec3 through the backend.
    rec3 = b'{"id": "rb-003", "created": "2026-01-03", "title": "c"}\n'
    b._diverged_keys.add(key)
    b.write_bytes(p, rec1 + rec3)

    merged_local = p.read_bytes()
    # The reasoning-bank handler renumbers ids by stable (created, title)
    # identity, so assert on titles: all three records must survive the union.
    titles = {json.loads(l)["title"] for l in merged_local.decode().splitlines() if l.strip()}
    assert titles == {"a", "b", "c"}, f"merge must union all records; got {titles}"
    m = _read_manifest(tmp_path)
    rel = b._rel(p)
    assert rel in m
    assert m[rel]["md5"] == hashlib.md5(merged_local).hexdigest(), (
        "baseline must match the MERGED bytes that landed locally+S3")


def test_concurrent_different_path_stamps_both_survive(cloud, tmp_path, monkeypatch):
    """ regression: two backend threads stamping DIFFERENT governed
    paths must not drop each other's manifest entry.

    Pre-fix, _stamp_manifest_baseline did load->mutate->save with no
    cross-path serialization; daemon locks are per-PATH, so two threads
    writing different files could both load the SAME manifest snapshot and
    each save only its own key -> last-writer-wins silently dropped the other
    thread's baseline (re-arming that key's stale-baseline no_clobber window).
    owncloud_sync._manifest_lock() serializes the RMW (g-115-10677; it replaced
    the thread-only _MANIFEST_STAMP_LOCK).

    A stamp appends one line to the manifest journal, so the read-modify-write
    left under the lock is the fold: read base plus journal, write a new base,
    empty the journal. The test folds on every append and holds the first
    fold's read open until the second stamp finishes or 1 s passes. WITH the
    lock the second stamp waits and appends after the fold; WITHOUT it the
    second line lands between that read and the emptying, and is dropped. The
    seam must run in both stamps, or the test proves nothing (g-115-13070: it
    sat on a read the journal stamp no longer made, and passed without the
    lock).
    """
    import threading
    import owncloud_sync

    b = _backend(cloud)
    p1 = cloud["root"] / "world" / "aspirations.jsonl"
    p2 = cloud["root"] / "world" / "reasoning-bank.jsonl"

    # Pre-create the local mirrors so local.stat() inside the stamp succeeds.
    for p, body in ((p1, b"a\n"), (p2, b"b\n")):
        lp = b._local(p)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_bytes(body)

    monkeypatch.setattr(owncloud_sync, "_JOURNAL_FOLD_BYTES", 1)  # every append folds
    monkeypatch.setattr(owncloud_sync, "_FOLD_FAILED_AT", 0.0)
    real_read = owncloud_sync._read_manifest_files  # what the fold rebuilds the base from
    first_read = threading.Event()
    second_done = threading.Event()
    reads = []

    def _slow_read(strict):
        m = real_read(strict)
        reads.append(threading.current_thread().name)
        if len(reads) == 1:
            first_read.set()
            second_done.wait(timeout=1.0)  # hold this fold's read open
        return m

    monkeypatch.setattr(owncloud_sync, "_read_manifest_files", _slow_read)

    errors = []

    def _stamp(path, body, after=None, done=None):
        try:
            if after is not None:
                assert after.wait(timeout=5.0), "the first fold never read"
            b._stamp_manifest_baseline(path, body)
        except Exception as e:  # pragma: no cover  # noqa: BLE001
            errors.append(e)
        finally:
            if done is not None:
                done.set()

    t1 = threading.Thread(target=_stamp, args=(p1, b"a\n"))
    t2 = threading.Thread(target=_stamp, args=(p2, b"b\n", first_read, second_done))
    t1.start()
    t2.start()
    t1.join(timeout=6)
    t2.join(timeout=6)

    assert not errors, f"concurrent stamp raised: {errors}"
    assert len(reads) >= 2, (
        f"the fold seam did not run in both stamps (reads={reads}), so this "
        "test proves nothing")
    m = _read_manifest(tmp_path)
    assert b._rel(p1) in m and b._rel(p2) in m, (
        "both concurrent different-path stamps must survive the RMW; "
        f"manifest keys={list(m)} (a missing key => _manifest_lock "
        "regression)")


def test_merge_reconcile_partial_write_over_unmoved_remote_still_unions(
        cloud, tmp_path):
    """ TRIPWIRE — do NOT re-introduce a backend-level fast-forward
    short-circuit in _merge_reconcile_put.

    The tempting fix for the tree-node merge wedge is: "if the remote object
    still equals the manifest baseline this box last reconciled against, then
    S3 has not moved, so the outgoing bytes are strictly ahead and the handler
    can be skipped." That premise is FALSE, and this test is the counterexample.

    `remote == our baseline` does NOT imply `body` is a descendant of remote,
    because for every union-merged store the outgoing body is DELIBERATELY a
    PARTIAL write: an appender writes the one record it has and the handler is
    what makes the result whole. Skipping the handler there converts a partial
    append into a full-file clobber that silently discards every record the
    appender did not happen to hold.

    Measured 2026-08-26 (bravo, cc-05) by implementing exactly that
    short-circuit: test_owncloud_codec_backend.py's
    test_fresh_process_write_over_gzip_object_merges_and_reencodes and
    test_interop_plain_writer_over_gzip_then_gzip_reader_reads_plain both
    failed, each losing three records from meta/gate-firings.jsonl. The change
    was reverted.

    The real defect (merge_tree_node_md refusing a fast-forward) is a CONTENT
    question and can only be answered where the content is understood — in the
    handler, which would need a base it is not currently given. The backend
    layer cannot decide it: at this layer a partial append and a fast-forward
    are indistinguishable.
    """
    b = _backend(cloud)
    p = cloud["root"] / "world" / "reasoning-bank.jsonl"  # registered store
    rec1 = b'{"id": "rb-001", "created": "2026-01-01", "title": "a"}\n'
    rec2 = b'{"id": "rb-002", "created": "2026-01-02", "title": "b"}\n'
    b.write_bytes(p, rec1 + rec2)  # baseline := md5(rec1+rec2); S3 holds both

    # S3 has NOT moved since that push, so a baseline probe would read
    # "fast-forward". Now write a PARTIAL body holding only a NEW record.
    rec3 = b'{"id": "rb-003", "created": "2026-01-03", "title": "c"}\n'
    b._diverged_keys.add(b._s3_key(p))
    b.write_bytes(p, rec3)

    titles = {json.loads(l)["title"]
              for l in p.read_bytes().decode().splitlines() if l.strip()}
    assert titles == {"a", "b", "c"}, (
        "a partial write over an UNMOVED remote must still union — losing "
        f"records here means a fast-forward short-circuit is back; got {titles}")


def _seed_identical_mirror(b, cloud, name, body):
    """S3 holds `body` and the local mirror equals it, with NO baseline stamp:
    the state a cold process meets for a file some other process synced."""
    p = cloud["root"] / "world" / "knowledge" / "tree" / name
    cloud["s3"].put_object(Bucket=BUCKET, Key=b._s3_key(p), Body=body)
    lp = b._local(p)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_bytes(body)
    return p


def test_identical_refresh_with_current_baseline_skips_the_manifest_rewrite(
        cloud, tmp_path, monkeypatch):
    """: every file a COLD process reads (empty in-process fence)
    lands in _refresh's "identical" branch, and that branch re-stamped the
    baseline, which re-parsed and re-saved the whole sync manifest per file: a
    selector reading 2,428 tree nodes spent 45 minutes there (34 MB manifest,
    one save per node). With the baseline already the entry a stamp would
    write, the read must touch the manifest ZERO times for the save and parse
    it ONCE for all the files."""
    import owncloud_sync

    b1 = _backend(cloud)
    paths = [_seed_identical_mirror(b1, cloud, f"n{i}.md", b"---\nt: %d\n---\n" % i)
             for i in range(5)]
    for p in paths:  # first cold read stamps each baseline (absent -> current)
        _backend(cloud).refresh(p)
    assert len(_read_manifest(tmp_path)) == 5

    saves, loads = [], []
    real_save, real_load = owncloud_sync._save_manifest, owncloud_sync._read_manifest_whole
    real_append = owncloud_sync._append_manifest_changes
    monkeypatch.setattr(owncloud_sync, "_save_manifest",
                        lambda m: (saves.append(1), real_save(m))[1])
    monkeypatch.setattr(owncloud_sync, "_append_manifest_changes",
                        lambda c: (saves.append(1), real_append(c))[1])
    monkeypatch.setattr(owncloud_sync, "_read_manifest_whole",
                        lambda strict: (loads.append(1), real_load(strict))[1])

    def _idents():  # the base and its journal: either may be absent
        return (owncloud_sync._file_ident(owncloud_sync._manifest_path()),
                owncloud_sync._file_ident(owncloud_sync._journal_path()))

    before = _idents()

    cold = _backend(cloud)  # a fresh process: empty fences and caches
    for p in paths:
        cold.refresh(p)

    assert saves == [], (
        f"{len(saves)} manifest save(s) for 5 identical reads: the per-file "
        "re-stamp is back (g-115-15150)")
    # at most one: the setup's own stamps above carry the peek's memo forward
    # (), so a process that peeked before may need no parse at all
    assert len(loads) <= 1, (
        f"{len(loads)} whole-manifest parses for 5 reads; the peek must parse "
        "once per manifest identity, not once per file")
    assert _idents() == before


def test_identical_refresh_with_absent_baseline_still_stamps(cloud, tmp_path):
    """The skip is for a CURRENT baseline only: with no entry the identical
    branch must still stamp, or a later peer write finds local != baseline and
    wedges the file (rb-3145, guard-1004)."""
    b = _backend(cloud)
    body = b"---\ntopic: absent\n---\n"
    p = _seed_identical_mirror(b, cloud, "absent.md", body)
    assert _read_manifest(tmp_path) == {}

    _backend(cloud).refresh(p)

    e = _read_manifest(tmp_path)[b._rel(p)]
    assert e["md5"] == hashlib.md5(body).hexdigest()
    assert e["mtime"] == b._local(p).stat().st_mtime_ns
    assert e.get("etag"), "the stamp must record the S3 ETag it reconciled against"


@pytest.mark.parametrize("stale", [
    {"mtime": 1, "md5": "0" * 32},                     # wrong md5, wrong mtime
    {"md5": hashlib.md5(b"---\ntopic: stale\n---\n").hexdigest()},  # right md5, no mtime/etag
])
def test_identical_refresh_with_stale_baseline_restamps(cloud, tmp_path, stale):
    """A baseline that is present but is NOT the entry a stamp would write (a
    different md5, or the legacy shape without mtime and etag) is re-stamped."""
    b = _backend(cloud)
    body = b"---\ntopic: stale\n---\n"
    p = _seed_identical_mirror(b, cloud, "stale.md", body)
    rt = tmp_path / "_owncloud_rt"
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "owncloud-sync-manifest.json").write_text(
        json.dumps({b._rel(p): stale}), encoding="utf-8")

    _backend(cloud).refresh(p)

    e = _read_manifest(tmp_path)[b._rel(p)]
    assert e["md5"] == hashlib.md5(body).hexdigest()
    assert isinstance(e["mtime"], int) and e.get("etag"), e


def test_baseline_current_answers_false_on_any_doubt(cloud, tmp_path):
    """No manifest, an unparseable one, no entry for the key, a different
    entry: each answers False (stamp as before), and none raises."""
    b = _backend(cloud)
    body = b"x\n"
    p = _seed_identical_mirror(b, cloud, "doubt.md", body)
    etag = cloud["s3"].head_object(Bucket=BUCKET, Key=b._s3_key(p))["ETag"]
    rt = tmp_path / "_owncloud_rt"
    mf = rt / "owncloud-sync-manifest.json"

    assert b._baseline_current(p, body, etag) is False  # no manifest file
    rt.mkdir(parents=True, exist_ok=True)
    mf.write_text("{not json", encoding="utf-8")
    assert b._baseline_current(p, body, etag) is False  # unparseable
    mf.write_text(json.dumps({"other": {"md5": "1"}}), encoding="utf-8")
    assert b._baseline_current(p, body, etag) is False  # no entry for the key
    mf.write_text(json.dumps({b._rel(p): {"md5": "1"}}), encoding="utf-8")
    assert b._baseline_current(p, body, etag) is False  # a different entry
    mf.write_text(json.dumps({b._rel(p): b._baseline_entry(p, body, etag)}),
                  encoding="utf-8")
    assert b._baseline_current(p, body, etag) is True   # exactly the stamp's entry


def test_manifest_peek_follows_the_file_and_never_serves_a_replaced_one(tmp_path):
    """The memo is keyed on the file's identity, so another writer's save is
    seen at the next peek, even when it keeps the file the SAME size (a one-char
    md5 change). A caller cannot edit the cache through what it gets back."""
    import owncloud_sync

    with pytest.raises(FileNotFoundError):
        owncloud_sync._manifest_peek("a")           # absent manifest: unknown
    owncloud_sync._save_manifest({"a": {"md5": "1"}})
    assert owncloud_sync._manifest_peek("a") == {"md5": "1"}
    assert owncloud_sync._manifest_peek("zzz") is None  # absent entry: None

    got = owncloud_sync._manifest_peek("a")
    got["md5"] = "mutated"
    assert owncloud_sync._manifest_peek("a") == {"md5": "1"}, "the cache was edited"

    owncloud_sync._save_manifest({"a": {"md5": "2"}})   # same size, new file
    assert owncloud_sync._manifest_peek("a") == {"md5": "2"}
    owncloud_sync._save_manifest({"a": {"md5": "3"}, "b": {"md5": "4"}})
    assert owncloud_sync._manifest_peek("a") == {"md5": "3"}
    assert owncloud_sync._manifest_peek("b") == {"md5": "4"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
