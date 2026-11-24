"""A sync pass that changed nothing does not rewrite the manifest ().

The manifest (RUNTIME_DIR/owncloud-sync-manifest.json, plus the journal of
appended entries beside it: test_owncloud_manifest_journal.py) holds an entry
per governed file. Every bulk pass (the periodic sweep, the
pulls) ends in _commit_manifest, which until this fix ALWAYS re-read the file
under the lock and saved the merge, even when the pass had changed no entry.
Measured 2026-11-23 on an idle daemon: 153,496 entries (30 MB) rewritten with
0 entries changed, about 3 MB/s of writes per daemon on a shared disk that was
89% busy.

Pinned:
  1. a sweep over files that are all in sync makes no manifest save, and the
     file keeps its inode and mtime; positive control in the same test: a sweep
     whose re-check moves an entry still saves it
  2. a commit whose pass changed nothing takes no lock and reads nothing
  3. a commit whose only change lost to a newer entry on disk does not rewrite
  4. a commit whose change wins saves it (the skip never swallows a change)

Harness: moto S3 + the real OwnCloudBackend, RUNTIME_DIR in tmp_path, as in
test_owncloud_manifest_merge_on_save.py.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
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
ENV_ID = "ayoai-mind"
OLD_NS = 1_700_000_000_000_000_000  # 2023-11-14: older than any write here


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    assert str(ocs._manifest_path()).startswith(str(tmp_path))  # guard-7706


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET,
                         CreateBucketConfiguration={"LocationConstraint": REGION})
        for table, key in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        yield {"s3": s3, "ddb": ddb, "root": tmp_path}


@pytest.fixture
def saves(monkeypatch):
    """Count every manifest write: a whole save, or an append of changed
    entries to the journal (the sweep's commit and every backend stamp, which
    imports _append_manifest_changes from this module at call time)."""
    calls = []
    real_save, real_append = ocs._save_manifest, ocs._append_manifest_changes

    def counted_save(m):
        calls.append(len(m))
        real_save(m)

    def counted_append(changes):
        calls.append(len(changes))
        real_append(changes)

    monkeypatch.setattr(ocs, "_save_manifest", counted_save)
    monkeypatch.setattr(ocs, "_append_manifest_changes", counted_append)
    return calls


def _sweep(be, monkeypatch):
    monkeypatch.setattr(ocs, "_owned_agents", lambda be=None: None)
    monkeypatch.setattr(ocs, "_holder_since_map", lambda be=None: {})
    return ocs.sweep(be, only_root="world", dry_run=False, use_manifest=True,
                     full=False)


def _ident(p: Path):
    """The manifest base `p` and its journal, either of which may be absent."""
    return ocs._file_ident(p), ocs._file_ident(ocs._journal_path())


def test_a_sweep_that_changes_nothing_does_not_rewrite_the_manifest(
        cloud, monkeypatch, saves):
    from owncloud_backend import OwnCloudBackend
    world = cloud["root"] / "world"
    be = OwnCloudBackend(env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
                         sessions_table=SESSIONS, root_map=[(world, "world")],
                         machine_id="m1", region=REGION, s3=cloud["s3"],
                         ddb=cloud["ddb"])
    files = [world / "notes" / "a.md", world / "scripts" / "b.sh"]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        be.write_bytes(f, f.name.encode() + b" v1\n")
    _sweep(be, monkeypatch)                      # settle: every file in sync
    before, n0 = _ident(ocs._manifest_path()), len(saves)

    stats = _sweep(be, monkeypatch)

    assert stats["skipped_unchanged"] == len(files), stats
    assert len(saves) == n0, "a pass that changed no entry saved the manifest"
    assert _ident(ocs._manifest_path()) == before, "the manifest was rewritten"

    # Positive control: same bytes, moved mtime -> the sweep re-checks the file
    # and moves its entry, and that change is still committed.
    os.utime(files[0], ns=(OLD_NS, OLD_NS))
    _sweep(be, monkeypatch)
    assert len(saves) > n0
    entry = ocs._load_manifest_strict()["world/notes/a.md"]
    assert entry == {"mtime": OLD_NS, "md5": _md5(b"a.md v1\n")}


def test_a_commit_that_changed_nothing_takes_no_lock_and_reads_nothing(monkeypatch):
    seen = []
    monkeypatch.setattr(ocs, "_manifest_lock",
                        lambda: seen.append("lock") or contextlib.nullcontext())
    monkeypatch.setattr(ocs, "_load_manifest_strict", lambda: seen.append("read") or {})
    monkeypatch.setattr(ocs, "_save_manifest", lambda m: seen.append("save"))
    base = {"world/x.md": {"mtime": 1, "md5": "a"}}

    ocs._commit_manifest(dict(base), base)

    assert seen == []


def test_a_change_that_lost_to_a_newer_entry_on_disk_does_not_rewrite(saves):
    k = "world/x.md"
    base = {k: {"mtime": 1, "md5": "a"}}
    new = {k: {"mtime": 2, "md5": "b"}}
    on_disk = {k: {"mtime": 3, "md5": "c"}}       # stamped after this pass loaded
    ocs._save_manifest(on_disk)
    before, n0 = _ident(ocs._manifest_path()), len(saves)

    ocs._commit_manifest(new, base)

    assert len(saves) == n0, "the merge kept the file as it was, yet it was saved"
    assert _ident(ocs._manifest_path()) == before
    assert ocs._load_manifest_strict() == on_disk


def test_a_change_that_wins_is_saved(saves):
    k = "world/x.md"
    base = {k: {"mtime": 1, "md5": "a"}}
    ocs._save_manifest(base)
    n0 = len(saves)

    ocs._commit_manifest({k: {"mtime": 2, "md5": "b"}}, base)

    assert len(saves) == n0 + 1
    assert ocs._load_manifest_strict() == {k: {"mtime": 2, "md5": "b"}}
