"""Tests for the read under OwnCloudBackend's whole-object read-modify-write ().

S3 has no append, so append_jsonl_record, append_jsonl_records and modify_jsonl each read the
WHOLE object through _read_jsonl_fresh, extend the list, and PUT the whole list back. That read
caught (FileNotFoundError, OSError) and returned [], so a read that FAILED could not be told from
an object that was EMPTY: the write then PUT only its new rows over the shared object, fenced on
the ETag the refresh had just made current, so the fence passed and nothing refused it.

These tests drive the real backend end to end (refresh, read, fenced PUT) against a small
in-memory S3, not a method with a stubbed self. They pin: a failed read raises and PUTs nothing;
an object that is absent locally reads as empty only when S3 agrees; and the controls that keep
the guard honest (a healthy store keeps its rows, an object that is absent everywhere is
created, a machine-local path never asks S3).

Hermetic and dependency-free on purpose, like test_owncloud_store_shrink_guard.py: the backend
takes injected clients, and the fake stands in for S3, so this runs where moto is absent. It never
touches a live key (rb-2983: MIND_WORLD does not isolate an own-cloud store).
"""
import errno
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

# core/scripts on sys.path so `import owncloud_backend` resolves (the convention of the
# sibling owncloud test modules).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

botocore_exc = pytest.importorskip("botocore.exceptions")
ClientError = botocore_exc.ClientError

BUCKET = "zds-data"
ENV_ID = "ayoai-mind"

# A plain (not gzip, not composite) store with no merge handler, and a plain store that HAS one.
# A registered store must not be safer here: its merge runs only on a stale fence or a diverged
# mirror, and this fault leaves the fence current.
UNREGISTERED = "world/unregistered-store.jsonl"
REGISTERED = "world/board/coordination.jsonl"
MACHINE_LOCAL = "world/presence/alpha-test.jsonl"

ROWS = [{"id": i, "note": "row-%03d " % i + "x" * 60} for i in range(60)]
NEW = {"id": 1000, "note": "the appended row"}
NEW2 = {"id": 1001, "note": "the second appended row"}


class FakeS3:
    """The few S3 calls the read-modify-write makes, with If-Match / If-None-Match semantics.
    Records every head_object and put_object so a test can count them."""

    def __init__(self):
        self.objects = {}        # key -> (body, etag)
        self.head_calls = []
        self.put_calls = []
        self.head_errors = []    # queued ClientErrors raised by head_object, oldest first

    @staticmethod
    def _etag(body):
        return '"' + hashlib.md5(body).hexdigest() + '"'

    @staticmethod
    def _err(code, op):
        return ClientError({"Error": {"Code": code, "Message": code}}, op)

    def seed(self, key, body):
        self.objects[key] = (body, self._etag(body))
        return self.objects[key][1]

    def head_object(self, **kw):
        self.head_calls.append(kw["Key"])
        if self.head_errors:
            raise self.head_errors.pop(0)
        if kw["Key"] not in self.objects:
            raise self._err("404", "HeadObject")
        body, etag = self.objects[kw["Key"]]
        return {"ETag": etag, "ContentLength": len(body), "Metadata": {}}

    def get_object(self, **kw):
        if kw["Key"] not in self.objects:
            raise self._err("NoSuchKey", "GetObject")
        body, etag = self.objects[kw["Key"]]
        return {"Body": io.BytesIO(body), "ETag": etag, "ContentLength": len(body),
                "Metadata": {}}

    def put_object(self, **kw):
        key, body = kw["Key"], kw["Body"]
        self.put_calls.append(key)
        if "IfNoneMatch" in kw and key in self.objects:
            raise self._err("PreconditionFailed", "PutObject")
        if "IfMatch" in kw and (key not in self.objects
                                or self.objects[key][1] != kw["IfMatch"]):
            raise self._err("PreconditionFailed", "PutObject")
        etag = self._etag(body)
        self.objects[key] = (body, etag)
        return {"ETag": etag}


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch, tmp_path):
    # _put stamps the persistent sync-manifest baseline (located via RUNTIME_DIR).
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    # The tempdir tripwire refuses every PUT from a tmp path; the sibling tests get this from the
    # suite conftest, set here so the file also runs on its own.
    monkeypatch.setenv("MIND_ALLOW_TMP_OWNCLOUD_PUT", "1")


@pytest.fixture
def s3():
    return FakeS3()


@pytest.fixture
def backend(s3, tmp_path):
    from owncloud_backend import OwnCloudBackend
    world = tmp_path / "world"
    world.mkdir()
    return OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table="locks", sessions_table="sessions",
        root_map=[(world, "world")], machine_id="m1", region="us-east-2",
        s3=s3, ddb=object())


def _jsonl(rows):
    return "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in rows).encode("utf-8")


def _path(tmp_path, rel):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _stored_rows(s3, backend, path):
    return [json.loads(ln) for ln in s3.objects[backend._s3_key(path)][0].decode().splitlines()]


def _seed(s3, backend, path, rows=ROWS):
    """Put `rows` in S3 only, as a peer box would have, and return the ETag."""
    return s3.seed(backend._s3_key(path), _jsonl(rows))


def _warm(backend, path):
    """One ordinary read, so this process holds the fence token and a readable mirror, as a
    long-running daemon does between appends."""
    backend.read_text(path, force_fresh=True)


def _fail_reads_of(monkeypatch, mirror, exc):
    """Make reading the local MIRROR raise `exc`, and nothing else. Done by patching the read so
    the fault holds for root too (a chmod does not stop root) and on any filesystem."""
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self == mirror:
            raise exc
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


def _write(method, backend, path):
    """One call of each method that reads the whole object, extends it, and PUTs it back."""
    if method == "append_one":
        return backend.append_jsonl_record(path, NEW)
    if method == "append_many":
        return backend.append_jsonl_records(path, [NEW, NEW2])
    if method == "append_none":
        # An empty batch still re-PUTs what it read, so a failed read would PUT nothing at all.
        return backend.append_jsonl_records(path, [])
    if method == "modify":
        return backend.modify_jsonl(path, lambda items: items + [NEW])
    raise AssertionError(method)


METHODS = ["append_one", "append_many", "append_none", "modify"]

# Three faults a mirror read can raise that are not "the file is absent". None is contrived:
# EACCES is a mirror another user wrote (a root-run script, a daemon as a service user), and
# on Windows an anti-virus or sync client holding the file (the retry in _fileops names it);
# EMFILE is a long-running daemon out of descriptors; EIO is a failing disk.
READ_FAULTS = [
    PermissionError(errno.EACCES, "Permission denied"),
    OSError(errno.EMFILE, "Too many open files"),
    OSError(errno.EIO, "Input/output error"),
]


def _assert_untouched(s3, backend, path, before_rows, before_etag, what):
    """The stored object is byte-for-byte what a peer left, and nothing was sent to S3."""
    key = backend._s3_key(path)
    stored = _stored_rows(s3, backend, path)
    assert stored == before_rows, (
        f"{what}: the shared object held {len(before_rows)} row(s) and now holds "
        f"{len(stored)}; {len(s3.put_calls)} PUT(s) went out")
    assert s3.objects[key][1] == before_etag, f"{what}: the object's version moved"
    assert s3.put_calls == [], f"{what}: {len(s3.put_calls)} PUT(s) went out"


# --- the defect: a failed read of the mirror is not an empty object -----------------------
@pytest.mark.parametrize("rel", [UNREGISTERED, REGISTERED])
@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("fault", READ_FAULTS, ids=lambda e: errno.errorcode[e.errno])
def test_an_unreadable_mirror_never_replaces_the_shared_object(
        backend, s3, tmp_path, monkeypatch, rel, method, fault):
    path = _path(tmp_path, rel)
    etag = _seed(s3, backend, path)
    _warm(backend, path)                       # the mirror holds the object; the fence is current
    assert path.read_bytes() == _jsonl(ROWS)   # positive control: the mirror is not what is broken
    _fail_reads_of(monkeypatch, backend._local(path), fault)

    raised = None
    try:
        _write(method, backend, path)
    except OSError as e:
        raised = e

    _assert_untouched(s3, backend, path, ROWS, etag, f"{method} on {rel} with the mirror read "
                                                     f"raising {errno.errorcode[fault.errno]}")
    assert raised is fault, "the read failure must reach the caller, not be absorbed"


@pytest.mark.parametrize("method", METHODS)
def test_a_mirror_that_cannot_be_written_never_replaces_the_shared_object(
        backend, s3, tmp_path, monkeypatch, method):
    """A fresh process holds no fence, so the PUT HEADs for one and adopts the current ETag.
    The refresh cannot materialize the object (disk full), and that must not read as empty."""
    import owncloud_backend
    path = _path(tmp_path, UNREGISTERED)
    etag = _seed(s3, backend, path)
    mirror = backend._local(path)
    real = owncloud_backend._atomic_write_local
    full = OSError(errno.ENOSPC, "No space left on device")

    def atomic_write_local(local, body, **kw):
        if Path(local) == mirror:
            raise full
        return real(local, body, **kw)

    monkeypatch.setattr(owncloud_backend, "_atomic_write_local", atomic_write_local)

    raised = None
    try:
        _write(method, backend, path)
    except OSError as e:
        raised = e

    _assert_untouched(s3, backend, path, ROWS, etag, f"{method} with the mirror write raising ENOSPC")
    assert raised is full


# --- absent is absent only when S3 agrees ------------------------------------------------
@pytest.mark.parametrize("method", METHODS)
def test_a_mirror_that_vanished_while_the_object_exists_is_not_an_empty_object(
        backend, s3, tmp_path, monkeypatch, method):
    """The mirror is gone between the refresh and the read (a sweep, a cleanup). Local absence
    is evidence about the MIRROR; only S3 can say the object is absent."""
    path = _path(tmp_path, UNREGISTERED)
    etag = _seed(s3, backend, path)
    _warm(backend, path)
    gone = FileNotFoundError(errno.ENOENT, "No such file or directory")
    _fail_reads_of(monkeypatch, backend._local(path), gone)

    raised = None
    try:
        _write(method, backend, path)
    except OSError as e:
        raised = e

    _assert_untouched(s3, backend, path, ROWS, etag, f"{method} with the mirror gone")
    assert raised is gone


def test_a_head_that_cannot_answer_is_not_an_agreement_that_the_object_is_absent(
        backend, s3, tmp_path):
    """The refresh read 404; the confirming HEAD then fails with a server error, once. Unreadable
    is not absent: the append must raise there, not carry on to create the object from its new
    rows. The fault is one HEAD wide so a confirmation that swallowed it would let the PUT's own
    later HEAD read 404 and the append land, which this asserts did not happen."""
    path = _path(tmp_path, UNREGISTERED)
    boom = ClientError({"Error": {"Code": "500", "Message": "boom"}}, "HeadObject")
    real_head = s3.head_object
    calls = {"n": 0}

    def head_object(**kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise boom                        # the confirmation: the store cannot answer
        return real_head(**kw)                # the refresh (1st) and any later HEAD: 404

    s3.head_object = head_object
    with pytest.raises(ClientError) as ei:
        backend.append_jsonl_record(path, NEW)
    assert ei.value is boom
    assert s3.put_calls == []


# --- controls: what must keep working ----------------------------------------------------
@pytest.mark.parametrize("method,added", [
    ("append_one", [NEW]), ("append_many", [NEW, NEW2]), ("append_none", []), ("modify", [NEW]),
])
def test_a_healthy_mirror_keeps_every_row_and_adds_the_new_ones(
        backend, s3, tmp_path, method, added):
    path = _path(tmp_path, UNREGISTERED)
    _seed(s3, backend, path)
    _warm(backend, path)
    _write(method, backend, path)
    assert _stored_rows(s3, backend, path) == ROWS + added
    assert len(s3.put_calls) == 1


@pytest.mark.parametrize("method,added", [
    ("append_one", [NEW]), ("append_many", [NEW, NEW2]), ("modify", [NEW]),
])
def test_an_object_absent_everywhere_is_created_from_the_new_rows(
        backend, s3, tmp_path, method, added):
    """No object and no mirror: the first append to a store. This is the case the broad
    except was written for, and it must still read as empty."""
    path = _path(tmp_path, UNREGISTERED)
    assert not path.exists()
    assert backend._s3_key(path) not in s3.objects
    _write(method, backend, path)
    assert _stored_rows(s3, backend, path) == added
    assert len(s3.put_calls) == 1


def test_modify_seeds_initial_only_for_an_object_that_is_absent_everywhere(
        backend, s3, tmp_path):
    path = _path(tmp_path, UNREGISTERED)
    seed = [{"id": -1}]
    backend.modify_jsonl(path, lambda items: items + [NEW], initial=seed)
    assert _stored_rows(s3, backend, path) == seed + [NEW]


def test_a_machine_local_path_reads_as_empty_without_asking_s3(backend, s3, tmp_path):
    """Machine-local files are never on S3, so an absent one is absent and there is no object
    for S3 to disagree about."""
    path = _path(tmp_path, MACHINE_LOCAL)
    assert backend._machine_local(path)
    backend.append_jsonl_record(path, NEW)
    assert [json.loads(ln) for ln in path.read_text().splitlines()] == [NEW]
    assert s3.head_calls == [] and s3.put_calls == []
