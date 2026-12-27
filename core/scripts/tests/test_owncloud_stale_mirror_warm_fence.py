"""Goal-store writes the daemon acknowledged, and the store held, were erased by a later
write of the same daemon (g-115-12764). A write erases them when it goes out on a body
built on an OLDER copy under a fence that is CURRENT: no 412, no merge, a 200 to the
caller. This file reproduces the two ways that happens against the real storage code
and pins the changes in owncloud_backend.py that close them.

Everything runs inside moto's mock under fake credentials, on bucket and table names
that exist nowhere. A request sent after the mock has ended would go to a real endpoint,
so no thread, lock or lock renewal may outlive it: the `cloud` fixture finishes every
paused write before the mock ends and reports an error if a writer thread is left.

Lane A, the one measured on the live goal queue (2026-11-17, two store versions): the
fence moved under a write in flight. One fence per key serves the whole process. A locked
write refreshes, reads the mirror and PUTs; the daemon's sweep thread and every read take
no lock, and they move that fence whenever they pull or merge. The second half of this
file stages it: the write is stopped inside its modifier and the sweep or a read runs in
between. The change: inside a lock hold each thread notes the fence its own refresh left,
and `_put` merges (a store with a merge handler) or is refused and runs again (any other
store) when the process's fence is no longer that one (`_write_hold`).

Lane B, reproduced here and not seen on the live store: an older copy lands on the mirror
after the fence was set. On one box whose processes share the local mirror of a store:

  1. the store moves (a peer box wrote);
  2. a second process on this box starts a refresh, and its download of that store
     version is in flight. Reads take no per-path lock;
  3. the daemon serves goal write W: refresh, read, modify, fenced PUT. The store
     holds W and the daemon's in-process fence equals the store's ETag;
  4. the second process's download lands: the mirror is now the OLDER store version,
     without W;
  5. the daemon serves the next goal write. `_refresh` saw "store ETag == my fence",
     returned the local file without looking at it, the read-modify-write ran on the
     older copy, and the fenced PUT passed because the fence was current. W was gone
     from the store, and every box then pulled the loss.

The two changes for lane B:

  - a download lands only while the mirror file is still the one its pass decided
    about (`_atomic_write_local(only_over=...)`, `_mirror_moved`): step 4 no longer
    happens in a process that runs this code;
  - the "store unchanged" shortcut returns the mirror only while it is the file this
    process left (`_mirror_sig`); a file it did not leave is compared by content, and
    an older SYNCED copy is pulled again (`_moved_mirror_verdict`): step 5 is caught
    when the late process still runs the old code.

File basename starts with ``test_`` so domain-leak-check.sh skips it.
"""
import collections
import contextlib
import hashlib
import io
import json
import sys
import threading
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws  # noqa: E402

import _fileops  # noqa: E402
import _owncloud_composite as comp  # noqa: E402
import owncloud_backend as ob  # noqa: E402
import owncloud_sync as osync  # noqa: E402

BUCKET = "example-bucket-stale-mirror"
LOCKS = "example-lock-table"
SESSIONS = "example-sessions-table"
REGION = "us-east-2"
ENV_ID = "example-env"
LATE = "late-reader"            # the thread whose download is held back
WRITER = "writer"               # the thread of a write that is paused mid-way
_PAUSED_WRITES = []             # every paused write of the running test (see `cloud`)
CLAIMANT = "agent-a"
PEER_NOTE = "a peer box wrote this"
FIRST_PEER_NOTE = "a peer box wrote this first"
DAEMON_NOTE = "the daemon wrote this earlier"
EDIT_NOTE = "an unpushed edit on this box"


def test_the_code_under_test_is_this_checkouts_copy():
    """A session that imports another checkout's storage code would run every test
    below against the wrong file and still report a verdict."""
    assert Path(ob.__file__).resolve().parent == SCRIPTS
    assert Path(_fileops.__file__).resolve().parent == SCRIPTS
    assert Path(osync.__file__).resolve().parent == SCRIPTS


# --- hermetic environment ----------------------------------------------------------
@pytest.fixture(autouse=True)
def _hermetic(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-creds"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("ENVIRONMENT_ID", ENV_ID)
    # the box's sync manifest (owncloud_sync locates it through RUNTIME_DIR)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_rt_box"))
    monkeypatch.setattr(_fileops, "_conflict_backoff", lambda *_: 0)


@pytest.fixture(params=["whole", "composite"])
def layout(request, monkeypatch):
    """Both layouts the goal store has had: one object, and a head with segments."""
    if request.param == "composite":
        monkeypatch.setenv(comp.FLAG_ENV, ENV_ID)
        monkeypatch.setattr(comp, "MIN_RAW_BYTES", 1)
    return request.param


@pytest.fixture
def cloud(tmp_path):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        for table, attr in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": attr, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": attr, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        for name in ("box", "peer_box"):
            (tmp_path / name / "world").mkdir(parents=True)
        try:
            yield {"s3": s3, "ddb": ddb, "box": tmp_path / "box",
                   "peer_box": tmp_path / "peer_box", "tmp": tmp_path}
        finally:
            # A test that fails while a write is paused must not leave its thread, its
            # lock and the lock's renewal alive past the mock: their next request would
            # go to a real endpoint. Finish every paused write here, inside the mock.
            while _PAUSED_WRITES:
                _PAUSED_WRITES.pop().abort()
            stray = [t.name for t in threading.enumerate() if t.name == WRITER]
            assert not stray, "a paused write outlived its test: %r" % stray


class StoreView:
    """The store as one process sees it. It counts the HEADs and GETs of `key`, and a
    GET issued from the thread named LATE reads its bytes at call time and hands them
    over only when `gate` is set: a download that is slow to return."""

    def __init__(self, real, key, fetched=None, gate=None):
        self._real, self._key = real, key
        self._fetched, self._gate = fetched, gate
        self.calls = collections.Counter()

    def __getattr__(self, name):
        return getattr(self._real, name)

    def head_object(self, **kw):
        if kw.get("Key") == self._key:
            self.calls["head"] += 1
        return self._real.head_object(**kw)

    def get_object(self, **kw):
        resp = self._real.get_object(**kw)
        if kw.get("Key") != self._key:
            return resp
        self.calls["get"] += 1
        if self._gate is not None and threading.current_thread().name == LATE:
            body = resp["Body"].read()
            self._fetched.set()
            assert self._gate.wait(timeout=30), "the gate never opened"
            resp["Body"] = io.BytesIO(body)
        return resp


def _backend(cloud, s3=None, box="box", machine_id="box-1"):
    return ob.OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, cache_root=cloud[box],
        machine_id=machine_id, region=REGION,
        s3=s3 or cloud["s3"], ddb=cloud["ddb"])


def _path(cloud, box="box"):
    return cloud[box] / "world" / "aspirations.jsonl"


# --- records -----------------------------------------------------------------------
def _goal(asp, n, **kw):
    g = {"id": "g-%d-%02d" % (asp, n), "title": "goal %d of %d" % (n, asp),
         "status": "pending", "priority": "MEDIUM",
         "created_at": "2026-01-01T10:00:0%d" % n,
         "last_modified": "2026-01-01T10:00:0%d" % n}
    g.update(kw)
    return g


def _base():
    """Two aspirations, so the composite layout stores two segments."""
    return [
        {"id": "asp-900", "title": "fixture one", "status": "active", "priority": "MEDIUM",
         "goals": [_goal(900, 1), _goal(900, 2), _goal(900, 3)]},
        {"id": "asp-901", "title": "fixture two", "status": "active", "priority": "MEDIUM",
         "goals": [_goal(901, 1), _goal(901, 2)]},
    ]


def _dump(asps):
    return "".join(json.dumps(a, ensure_ascii=True) + "\n" for a in asps)


def _goals(text):
    out = {}
    for line in text.splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                out[g["id"]] = g
    return out


def _mirror(be, p):
    return _goals(be._local(p).read_text(encoding="utf-8"))


def _store(be, p):
    """What the store of record holds, read past every local cache."""
    return _goals(be.read_authoritative_bytes(p).decode("utf-8"))


def _store_etag(cloud, key):
    return cloud["s3"].head_object(Bucket=BUCKET, Key=key)["ETag"]


# --- writers -----------------------------------------------------------------------
def _write(be, p, goal_id, **fields):
    """One goal write through the production path, `_fileops.locked_modify_jsonl`:
    lock, backend.refresh, read the LOCAL mirror, modify, write back, unlock."""
    def modify(asps):
        hit = 0
        for a in asps:
            for g in a["goals"]:
                if g["id"] == goal_id:
                    g.update(fields)
                    hit += 1
        assert hit == 1, "%s matched %d records: this write would prove nothing" % (goal_id, hit)
        return asps

    with pytest.MonkeyPatch.context() as m:
        m.setattr(_fileops, "get_backend", lambda: be)
        _fileops.locked_modify_jsonl(p, modify)


def _peer_write(cloud, goal_id, **fields):
    """A peer box's goal write: its own mirror and its own sync manifest, the same store."""
    with pytest.MonkeyPatch.context() as m:
        m.setenv("RUNTIME_DIR", str(cloud["tmp"] / "_rt_peer"))
        peer = _backend(cloud, box="peer_box", machine_id="box-2")
        _write(peer, _path(cloud, "peer_box"), goal_id, **fields)


def _write_w(daemon, p):
    """W: the write whose loss this file is about."""
    _write(daemon, p, "g-900-01", claimed_by=CLAIMANT, status="in-progress",
           claimed_at="2026-01-01T10:06:00", last_modified="2026-01-01T10:06:00")


def _next_write(be, p):
    """The write after W, to a goal in the OTHER aspiration."""
    _write(be, p, "g-901-01", progress_note="the next write",
           last_modified="2026-01-01T10:07:00")


def _assert_nothing_lost(be, p):
    store = _store(be, p)
    assert store["g-901-01"].get("progress_note") == "the next write"
    assert store["g-900-03"].get("progress_note") == PEER_NOTE
    assert store["g-900-01"].get("claimed_by") == CLAIMANT, \
        "LOST: the store held W, and the next write erased it"


def _assert_layout(cloud, key, layout):
    raw = cloud["s3"].get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert comp.is_head(raw) == (layout == "composite"), "the store is not in the %s layout" % layout


def _land_like_the_old_code(be, p, body, etag, *, stamp=True):
    """What `_refresh` did, before this change, once its download returned: publish
    the bytes whatever is on the mirror, adopt the ETag, stamp the sync baseline. A
    process that still runs that code (a daemon not yet restarted) keeps doing it."""
    ob._atomic_write_local(be._local(p), body)
    be._etags[be._s3_key(p)] = etag
    if stamp:
        be._stamp_manifest_baseline(p, body, etag=etag)


# --- staging -----------------------------------------------------------------------
def _race(cloud, layout, *, late_is="process", late_stamps=True):
    """Steps 1 to 4 with the late process running THIS code. Returns
    (daemon backend, late backend, path, key)."""
    fetched, gate = threading.Event(), threading.Event()
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key, fetched, gate))
    daemon.write_text(p, _dump(_base()))                        # box and store agree
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,     # 1. the store moves
                last_modified="2026-01-01T10:05:00")
    _assert_layout(cloud, key, layout)

    if late_is == "thread":
        late = daemon
    else:
        late = _backend(cloud, s3=StoreView(cloud["s3"], key, fetched, gate))
    if not late_stamps:
        # two daemons on one box, a sync manifest each: the late process's baseline
        # stamp never reaches the manifest the daemon reads
        late._stamp_manifest_baseline = lambda *a, **k: None
    errs = []

    def _late():
        try:
            late.refresh(p)                                     # 2. download in flight
        except Exception as e:                                  # pragma: no cover
            errs.append(e)

    t = threading.Thread(target=_late, name=LATE)
    t.start()
    assert fetched.wait(30), "the late reader never reached its GET"

    _write_w(daemon, p)                                         # 3. write W
    held = _store(daemon, p)
    assert held["g-900-01"].get("claimed_by") == CLAIMANT, \
        "precondition: the store holds W once the daemon has acknowledged it"
    assert held["g-900-03"].get("progress_note") == PEER_NOTE

    gate.set()                                                  # 4. the download returns
    t.join(30)
    assert not t.is_alive() and not errs, errs
    return daemon, late, p, key


def _armed_by_an_old_code_lander(cloud, layout, *, stamps_shared_manifest=True):
    """Steps 1 to 4 with the late process running the OLD code, which lands its
    older copy. Returns (daemon backend, path, key)."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:05:00")
    _assert_layout(cloud, key, layout)
    other = _backend(cloud)                         # the second process on this box
    older, older_etag = other.read_authoritative_bytes(p), _store_etag(cloud, key)

    _write_w(daemon, p)
    _land_like_the_old_code(other, p, older, older_etag, stamp=stamps_shared_manifest)

    assert _mirror(daemon, p)["g-900-01"].get("claimed_by") is None, \
        "precondition: the mirror holds the older copy, without W"
    assert daemon._etags[key] == _store_etag(cloud, key), \
        "precondition: the daemon's fence equals the store's ETag"
    assert _store(daemon, p)["g-900-01"].get("claimed_by") == CLAIMANT
    return daemon, p, key


# --- the lane, both processes on this code: the older copy never lands ---------------
def test_a_late_download_does_not_land_over_the_acknowledged_write(cloud, layout):
    """The second process shares the mirror and the sync manifest: a script, a hook
    or a bind-time pull beside the daemon in one checkout."""
    daemon, late, p, key = _race(cloud, layout)
    assert _mirror(daemon, p)["g-900-01"].get("claimed_by") == CLAIMANT, \
        "the late download put its older copy over the daemon's file"
    assert late._etags.get(key) == _store_etag(cloud, key), \
        "the late process decided again and holds the store's current version"
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_a_late_download_does_not_land_when_the_late_process_keeps_its_own_manifest(cloud, layout):
    daemon, _late, p, _key = _race(cloud, layout, late_stamps=False)
    assert _mirror(daemon, p)["g-900-01"].get("claimed_by") == CLAIMANT
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_a_late_reader_thread_in_the_same_process_does_not_land_either(cloud, layout):
    """The daemon's own sweep thread shares its backend instance."""
    daemon, _late, p, key = _race(cloud, layout, late_is="thread")
    assert _mirror(daemon, p)["g-900-01"].get("claimed_by") == CLAIMANT
    assert daemon._etags[key] == _store_etag(cloud, key)
    if layout == "composite":
        assert daemon._composite_heads[key][0] == daemon._etags[key], \
            "a download that did not land left its older head for the next write to plan against"
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_a_download_does_not_land_over_a_file_edited_during_the_fetch(cloud):
    """The same guard keeps an unpushed edit that a tool made while the download was
    out. The old code replaced it with the store copy, and it existed nowhere else."""
    fetched, gate = threading.Event(), threading.Event()
    p = cloud["box"] / "world" / "notes.md"
    key = _backend(cloud)._s3_key(p)
    reader = _backend(cloud, s3=StoreView(cloud["s3"], key, fetched, gate))
    reader.write_text(p, "# Notes\n\nfirst line\n")              # box and store agree
    cloud["s3"].put_object(Bucket=BUCKET, Key=key,               # the store moves
                           Body=b"# Notes\n\nfirst line\na peer added this\n")
    errs = []

    def _late():
        try:
            reader.refresh(p)
        except Exception as e:                                   # pragma: no cover
            errs.append(e)

    t = threading.Thread(target=_late, name=LATE)
    t.start()
    assert fetched.wait(30)
    edited = "# Notes\n\nfirst line\nan edit made on this box\n"
    reader._local(p).write_text(edited, encoding="utf-8")        # a tool, not the backend
    gate.set()
    t.join(30)
    assert not t.is_alive() and not errs, errs
    assert reader._local(p).read_text(encoding="utf-8") == edited


# --- the lane, late process on the old code: the daemon catches the older copy -------
def test_an_older_synced_copy_under_a_current_fence_is_pulled_before_the_next_write(cloud, layout):
    daemon, p, key = _armed_by_an_old_code_lander(cloud, layout)
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)
    assert _mirror(daemon, p)["g-900-01"].get("claimed_by") == CLAIMANT


def test_an_older_copy_landed_after_a_pull_does_not_cost_a_peer_its_write(cloud, layout):
    """Lane B with a fence that is current because the writer has just PULLED the newest
    version, not because it wrote it. The older copy an old-code process lands afterwards
    then costs OTHER boxes their acknowledged writes."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    other = _backend(cloud)                         # the second process on this box
    older, older_etag = other.read_authoritative_bytes(p), _store_etag(cloud, key)
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,     # a peer's acknowledged write
                last_modified="2026-01-01T10:05:00")
    _assert_layout(cloud, key, layout)

    daemon.refresh(p)                               # a read pulls it: the fence is current
    assert _mirror(daemon, p)["g-900-03"].get("progress_note") == PEER_NOTE
    assert daemon._etags[key] == _store_etag(cloud, key)
    _land_like_the_old_code(other, p, older, older_etag)        # the late copy lands
    assert _mirror(daemon, p)["g-900-03"].get("progress_note") is None, \
        "precondition: the mirror holds the older copy, without the peer's write"

    _next_write(daemon, p)
    store = _store(daemon, p)
    assert store["g-901-01"].get("progress_note") == "the next write"
    assert store["g-900-03"].get("progress_note") == PEER_NOTE, \
        "LOST: a peer's acknowledged write was erased by a write built on an older copy"


@pytest.mark.xfail(strict=True, reason=(
    "Known residual of g-115-12764: a late process on the OLD code that also keeps a "
    "sync manifest of its own leaves an older copy this process cannot tell from an "
    "unpushed edit, because the baseline it reads never recorded that landing. Two "
    "daemons on one mirror with a manifest each did run on a live box (measured "
    "2026-11-17), so this stays open while an old-code daemon shares a mirror."))
def test_residual_an_old_code_lander_with_its_own_manifest(cloud):
    daemon, p, _key = _armed_by_an_old_code_lander(cloud, "whole", stamps_shared_manifest=False)
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_a_mirror_replaced_under_every_download_is_left_as_found_and_loses_nothing(cloud, monkeypatch):
    """Three passes find the mirror moved under their download. The process stops,
    lands nothing, and drops a fence it can no longer tie to the file, so its next
    write resolves against the store itself instead of passing on that fence."""
    daemon, p, key = _armed_by_an_old_code_lander(cloud, "whole")
    stale = daemon._local(p).read_bytes()
    real = ob._atomic_write_local

    def _always_moved(local, body, only_over=ob._ANY_MIRROR):
        if only_over is not ob._ANY_MIRROR:
            return False                       # the mirror moved, every time
        return real(local, body)

    monkeypatch.setattr(ob, "_atomic_write_local", _always_moved)
    heads = daemon.s3.calls["head"]
    daemon.refresh(p)
    assert daemon.s3.calls["head"] - heads == ob._MIRROR_MOVED_PASSES
    assert daemon._local(p).read_bytes() == stale
    assert key not in daemon._etags, "a fence stayed that would let a write built on this file through"
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_a_fence_adopted_from_an_observed_version_does_not_vouch_for_the_mirror(cloud, monkeypatch):
    """`mirror_put(expected_version=...)` moves the fence to a version the caller saw
    in the store. When that push then fails, the fence names the store's version over
    a mirror that never held it."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    _write_w(daemon, p)
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:06:30")
    observed = _store_etag(cloud, key)

    def _down(*a, **k):
        raise RuntimeError("transport down")

    with monkeypatch.context() as m:
        m.setattr(daemon, "_store_put", _down)
        with pytest.raises(RuntimeError):
            daemon.mirror_put(p, daemon._local(p).read_bytes(),
                              expected_version=observed, local_is_source=True)
    assert daemon._etags[key] == observed == _store_etag(cloud, key)
    daemon.refresh(p)
    assert _mirror(daemon, p)["g-900-03"].get("progress_note") == PEER_NOTE, \
        "refresh returned a mirror the store had moved past"


# --- controls ----------------------------------------------------------------------
def test_control_without_a_late_download_nothing_is_lost(cloud, layout):
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:05:00")
    _assert_layout(cloud, key, layout)
    _write_w(daemon, p)
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)


def test_control_a_fresh_process_writing_over_an_older_mirror_loses_nothing(cloud):
    """A process with no fence resolves its write against the store (), so
    the older mirror costs nothing there. The lane needs a fence that is current."""
    _daemon, p, _key = _armed_by_an_old_code_lander(cloud, "whole", stamps_shared_manifest=False)
    fresh = _backend(cloud)
    _next_write(fresh, p)
    _assert_nothing_lost(fresh, p)


def test_control_a_mirror_that_is_ahead_still_reaches_the_store(cloud):
    """A local file AHEAD of the store is a write waiting to be pushed. The content
    check must not mistake it for an older copy and pull the store over it."""
    p = _path(cloud)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:05:00")
    _write_w(daemon, p)
    asps = [json.loads(line) for line in
            daemon._local(p).read_text(encoding="utf-8").splitlines() if line.strip()]
    asps[1]["goals"][1].update(progress_note="an unpushed edit on this box",
                               last_modified="2026-01-01T10:06:30")
    daemon._local(p).write_text(_dump(asps), encoding="utf-8")   # a tool, not the backend
    merges = []
    real = daemon._merge_reconcile_put
    daemon._merge_reconcile_put = lambda *a, **k: merges.append(1) or real(*a, **k)
    _next_write(daemon, p)
    _assert_nothing_lost(daemon, p)
    assert _store(daemon, p)["g-901-02"].get("progress_note") == "an unpushed edit on this box"
    assert merges == [], "the edit went out through the merge handler, not as the plain fenced write it was"


NODE = "---\ntitle: topic\n---\n\n# Topic\n\n## Key Insights\n\n- first insight\n"
NODE_EDITED = NODE.replace("- first insight\n", "- first insight, reworded on this box\n")


def test_control_an_unpushed_node_edit_under_a_current_fence_stays_an_ordinary_push(cloud):
    """A tool's edit of a knowledge node sits on the mirror until the write hook
    pushes it, and the daemon may read the node in between. That read must leave the
    edit a plain pending push. Sent to the node's merge handler it would freeze: the
    handler has no base, so one heading with two bodies is a divergence it refuses."""
    p = cloud["box"] / "world" / "knowledge" / "tree" / "topic.md"
    key = _backend(cloud)._s3_key(p)
    handler = ob._coordination_merge_handler(p)
    assert handler is not None and handler(NODE_EDITED.encode(), NODE.encode()) is None, \
        "premise: this pair is one the node merge handler refuses"
    daemon = _backend(cloud)
    daemon.write_text(p, NODE)
    daemon._local(p).write_text(NODE_EDITED, encoding="utf-8", newline="\n")   # a tool, not the backend; LF on every OS
    daemon.refresh(p)                                            # any read in the daemon
    assert daemon._local(p).read_text(encoding="utf-8") == NODE_EDITED
    assert key not in daemon._diverged_keys
    daemon.mirror_put(p, daemon._local(p).read_bytes(),          # the write hook's push
                      expected_version=_store_etag(cloud, key), local_is_source=True)
    assert daemon.read_authoritative_bytes(p).decode("utf-8") == NODE_EDITED


def _count_content_checks(daemon):
    checks = []
    real = daemon._moved_mirror_verdict
    daemon._moved_mirror_verdict = lambda *a, **k: checks.append(real(*a, **k)) or checks[-1]
    return checks


def test_control_a_file_this_process_wrote_or_pulled_costs_no_content_check(cloud):
    """The content check reads the whole file. The files this process itself put on
    the mirror, by a write or by a download, must not pay for it."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    checks = _count_content_checks(daemon)
    _write_w(daemon, p)                        # a write: refresh, then _put
    daemon.refresh(p)
    assert checks == [], "the daemon re-read a file it had just written"
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:06:30")
    gets = daemon.s3.calls["get"]
    daemon.refresh(p)                          # a download
    assert daemon.s3.calls["get"] == gets + 1
    daemon.refresh(p)
    assert checks == [], "the daemon re-read a file it had just downloaded"


def test_control_the_same_bytes_landed_by_another_process_cost_no_download(cloud):
    """Another process re-landing the content the store holds changes the file's
    identity and nothing else: one content check, no GET, and no second check."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    _write_w(daemon, p)
    ob._atomic_write_local(daemon._local(p), daemon._local(p).read_bytes())
    checks = _count_content_checks(daemon)
    gets = daemon.s3.calls["get"]
    daemon.refresh(p)
    daemon.refresh(p)
    assert checks == ["identical"]
    assert daemon.s3.calls["get"] == gets


# --- the conditional publish ---------------------------------------------------------
def test_atomic_write_local_publishes_over_the_file_it_was_told_about(tmp_path):
    f = tmp_path / "m" / "file.txt"
    assert ob._atomic_write_local(f, b"one") is True             # unconditional, as before
    assert ob._atomic_write_local(f, b"two", only_over=ob._mirror_sig(f)) is True
    assert f.read_bytes() == b"two"


def test_atomic_write_local_refuses_a_file_that_was_replaced(tmp_path):
    f = tmp_path / "file.txt"
    ob._atomic_write_local(f, b"one")
    seen = ob._mirror_sig(f)
    ob._atomic_write_local(f, b"another writer")                 # same path, a new file
    assert ob._atomic_write_local(f, b"two", only_over=seen) is False
    assert f.read_bytes() == b"another writer"
    assert sorted(x.name for x in tmp_path.iterdir()) == ["file.txt"], "the temp file was left behind"


def test_atomic_write_local_treats_absence_as_a_state_of_its_own(tmp_path):
    f = tmp_path / "file.txt"
    assert ob._mirror_sig(f) is None
    assert ob._atomic_write_local(f, b"created", only_over=None) is True
    assert ob._atomic_write_local(f, b"again", only_over=None) is False   # it exists now
    assert f.read_bytes() == b"created"


# =====================================================================================
# The fence moved under a write in flight (, the shape measured live)
# =====================================================================================
# One fence per key serves the whole process. A goal write refreshes, reads the mirror
# and PUTs under the file lock; the daemon's sweep thread and every read take no lock
# and move that fence whenever they pull or merge. When one of them does so between a
# write's read and its PUT, the PUT carries a body built on the OLDER copy under a
# fence that is current: no 412, no merge, a 200 to the caller, and every store
# version in between is gone.
#
# Measured on the live goal queue, 2026-11-17, twice (06:34:05Z and 08:33:35Z; eight
# acknowledged writes from five other boxes erased, in five goal records): a second daemon
# on the same box, started from a second checkout, had merged on the shared mirror under
# its own sync manifest, so the serving daemon's baseline no longer matched its own
# mirror. Its next goal write kept that mirror ("no_clobber", key flagged both-diverged),
# its own sweep merged in the middle of the write, and the write's PUT then passed.
#
# Each race test stops the write inside its modifier, so the overlap is certain
# (guard-3953), and runs the other party on the test's main thread: the daemon's sweep
# thread and its request threads are different threads in production too.
W_FIELDS = dict(claimed_by=CLAIMANT, status="in-progress",
                claimed_at="2026-01-01T10:06:00", last_modified="2026-01-01T10:06:00")
_PASS_COUNTERS = ("scanned", "in_sync", "pushed", "would_push", "conflicts", "errors",
                  "skipped_unchanged", "stale_skipped", "diverged_skipped",
                  "nobaseline_skipped", "nobaseline_reconciled", "multipart_deferred",
                  "s3_absent", "would_pull", "pulled", "local_ahead_skipped")


@contextlib.contextmanager
def _state_of(cloud, name):
    """Run as the process whose machine-local state directory is `name`. The sync
    manifest lives there, so each daemon and each box has a baseline of its own."""
    with pytest.MonkeyPatch.context() as m:
        m.setenv("RUNTIME_DIR", str(cloud["tmp"] / name))
        yield


def _pass_stats():
    stats = dict.fromkeys(_PASS_COUNTERS, 0)
    stats.update(push_paths=[], error_paths=[], pulled_files=[])
    return stats


def _baseline_md5(be, p):
    """The md5 the current process's sync manifest holds for the file."""
    return osync._manifest_entry(osync._load_manifest_strict().get(be._rel(p)))[1]


def _sweep_one(be, p):
    """One file of a daemon's periodic push sweep: `_sync_one` with the arguments
    `owncloud_sync.sweep` hands it on an own-cloud box (the baseline from the manifest,
    multi_machine and own_cloud_authority both true). Returns the pass's stats."""
    stats = _pass_stats()
    osync._sync_one(be, p, dry_run=False, stats=stats, baseline_md5=_baseline_md5(be, p),
                    multi_machine=True, own_cloud_authority=True, holder_since_by_agent={})
    assert not stats["errors"], stats
    return stats


def _pull_one_file(be, p):
    """One file of a daemon's periodic pull half, as `owncloud_sync.pull_sweep` calls it."""
    stats = _pass_stats()
    osync._pull_one(be, p, dry_run=False, stats=stats, baseline_md5=_baseline_md5(be, p))
    assert not stats["errors"], stats
    return stats


def _set(goal_id, **fields):
    def modify(asps):
        hit = 0
        for a in asps:
            for g in a["goals"]:
                if g["id"] == goal_id:
                    g.update(fields)
                    hit += 1
        assert hit == 1, "%s matched %d records: this write would prove nothing" % (goal_id, hit)
        return asps
    return modify


def _rows_on_disk(be, p):
    """The mirror file's rows, read from disk: nothing goes through the backend."""
    return [json.loads(line) for line in
            be._local(p).read_text(encoding="utf-8").splitlines() if line.strip()]


def _edit_mirror(be, p, goal_id, **fields):
    """A tool edits the mirror file directly: nothing goes through the backend."""
    be._local(p).write_text(_dump(_set(goal_id, **fields)(_rows_on_disk(be, p))),
                            encoding="utf-8")


def _count_merges(be):
    merges = []
    real = be._merge_reconcile_put
    be._merge_reconcile_put = lambda *a, **k: merges.append(1) or real(*a, **k)
    return merges


def _on_another_thread(fn, *args):
    """Run `fn` to its end on a thread of its own: a second request thread of the daemon."""
    t = threading.Thread(target=fn, args=args)
    t.start()
    t.join(30)
    assert not t.is_alive()


@contextlib.contextmanager
def _lock_hold(be, path):
    """The calling thread holds the lock of `path`, taken the way every locked writer
    takes it."""
    lock = path.with_suffix(".lock")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(_fileops, "get_backend", lambda: be)
        _fileops.acquire_lock(lock)
        try:
            yield
        finally:
            _fileops.release_lock(lock)


def _age_the_locks_this_thread_holds(be):
    """Make every lock the calling thread holds look older than any real hold. Only code
    that keeps a record of the thread's holds has anything to age."""
    hold = getattr(be, "_write_hold", None)
    if hold is not None:
        held = hold().held
        for lock_key in held:
            held[lock_key] -= 2 * ob._WRITE_HOLD_MAX_S


class _PausedWrite:
    """A write through `_fileops.locked_modify_jsonl` that stops inside its modifier: the
    file lock is held, the refresh and the read are done, the PUT has not gone out.
    Whatever the test does before `finish()` happens in the middle of the write.

    With `leaked_lock`, the writing thread took that file's lock long before the write and
    still holds it: a pooled thread that once failed to give a lock back."""

    def __init__(self, be, p, modify, *, leaked_lock=None):
        self.calls, self.errs = 0, []
        self._in_modify, self._resume = threading.Event(), threading.Event()
        self._t = threading.Thread(target=self._run, args=(be, p, modify, leaked_lock),
                                   name=WRITER)
        _PAUSED_WRITES.append(self)         # the `cloud` fixture finishes it if the test does not
        self._t.start()
        assert self._in_modify.wait(30), "the write never reached its modifier: %r" % self.errs

    def _run(self, be, p, modify, leaked_lock):
        def paused(rows):
            self.calls += 1
            self._in_modify.set()
            assert self._resume.wait(30), "the write was never resumed"
            return modify(rows)

        try:
            with contextlib.ExitStack() as stack:
                m = stack.enter_context(pytest.MonkeyPatch.context())
                m.setattr(_fileops, "get_backend", lambda: be)
                if leaked_lock is not None:             # given back when the thread ends
                    stack.enter_context(_lock_hold(be, leaked_lock))
                    _age_the_locks_this_thread_holds(be)
                _fileops.locked_modify_jsonl(p, paused)
        except Exception as e:                                  # noqa: BLE001
            self.errs.append(e)
            self._in_modify.set()

    def finish(self):
        self.abort()
        assert not self._t.is_alive() and not self.errs, self.errs

    def abort(self):
        """Let the write run to its end and wait for it. Safe to call twice."""
        self._resume.set()
        self._t.join(60)


def _peer_push(cloud, goal_id, **fields):
    """A peer box moves the store WITHOUT the file lock: what its sweep does with a file
    that was edited on that box (`_try_merge_put` -> `merge_put`)."""
    with _state_of(cloud, "_rt_peer"):
        peer = _backend(cloud, box="peer_box", machine_id="box-2")
        pp = _path(cloud, "peer_box")
        peer.refresh(pp)
        _edit_mirror(peer, pp, goal_id, **fields)
        assert peer.merge_put(pp, peer._local(pp).read_bytes()) is not None


def _race_base():
    """`_base()` with the note field already on every goal. A write that only changes
    values leaves a goal's key sequence alone, so merging an older copy with a newer one
    gives the newer one byte for byte and the merge PUTs nothing (the first live event).
    A write that ADDS a key makes the handler put that goal's keys in canonical order,
    and the merge then pushes the re-ordered copy: a different branch of the same code."""
    asps = _base()
    for a in asps:
        for g in a["goals"]:
            g["progress_note"] = ""
    return asps


def _a_second_daemon_wrote_the_shared_mirror(cloud, layout, *, second="merges", lane=None):
    """Two daemons on one box share the mirror directory and keep a sync manifest each
    (the manifest lives in a checkout's own state directory). Stages what the second one
    leaves behind: a mirror holding a store version this daemon never took, a baseline
    that still names this daemon's last write, and a store that has moved on since.

      second="merges"  its sweep finds mirror and store both moved off ITS baseline and
                       union-merges on the shared file: the live shape, where that daemon
                       ran code from before the sweep-owner gate (g-374-1472);
      second="pulls"   its pull half finds the mirror at ITS baseline and the store
                       moved, and pulls. The sweep-owner gate covers the push sweep
                       only, so a second daemon on current code still does this.

    Returns (daemon backend, path, key)."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_race_base()))           # mirror, store and baseline agree
    other = _backend(cloud)                             # the second daemon: the same mirror
    with _state_of(cloud, "_rt_second"):                # its last pass found the file in sync
        other._stamp_manifest_baseline(p, daemon._local(p).read_bytes(),
                                       etag=_store_etag(cloud, key))
    if second == "merges":                              # the mirror moves off ITS baseline
        _write(daemon, p, "g-901-01", progress_note=DAEMON_NOTE,
               last_modified="2026-01-01T10:01:00")
    _peer_write(cloud, "g-900-02", progress_note=FIRST_PEER_NOTE,   # and the store moves
                last_modified="2026-01-01T10:02:00")
    _assert_layout(cloud, key, layout)
    with _state_of(cloud, "_rt_second"):
        stats = _sweep_one(other, p) if second == "merges" else _pull_one_file(other, p)
    lane = lane or {"merges": "diverged_merged", "pulls": "pulled"}[second]
    assert stats.get(lane) == 1, "the second daemon took another lane: %r" % (stats,)
    assert _mirror(daemon, p)["g-900-02"].get("progress_note") == FIRST_PEER_NOTE
    assert _baseline_md5(daemon, p) != hashlib.md5(daemon._local(p).read_bytes()).hexdigest(), \
        "precondition: this daemon's baseline no longer names the file on its own mirror"
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,         # the store moves past it
                last_modified="2026-01-01T10:05:00")
    return daemon, p, key


def _assert_every_write_is_in_the_store(be, p, *, daemon_note=False, edit=False):
    store = _store(be, p)
    assert store["g-900-01"].get("claimed_by") == CLAIMANT, "the write itself is not in the store"
    assert store["g-900-02"].get("progress_note") == FIRST_PEER_NOTE
    assert store["g-900-03"].get("progress_note") == PEER_NOTE, \
        "LOST: a peer's acknowledged write was erased by a write built on an older copy"
    if daemon_note:
        assert store["g-901-01"].get("progress_note") == DAEMON_NOTE
    if edit:
        assert store["g-901-02"].get("progress_note") == EDIT_NOTE


# --- the daemon's own sweep, in the middle of its write --------------------------------
@pytest.mark.parametrize("second", ["merges", "pulls"])
def test_a_sweep_merge_in_the_middle_of_a_write_costs_no_peer_its_write(cloud, layout, second):
    """The first live event: the sweep's merge added nothing (the mirror held no change the
    store lacked), so it PUT nothing, brought the mirror to the store's version, moved the
    shared fence there and cleared the both-diverged flag the write had just set."""
    daemon, p, key = _a_second_daemon_wrote_the_shared_mirror(cloud, layout, second=second)
    w = _PausedWrite(daemon, p, _set("g-900-01", **W_FIELDS))
    assert key in daemon._diverged_keys, \
        "precondition: the write's refresh kept the mirror and flagged the key both-diverged"
    noops = daemon._merge_noop_identical
    stats = _sweep_one(daemon, p)                       # the sweep thread, mid-write
    assert stats.get("diverged_merged") == 1, stats
    assert daemon._merge_noop_identical == noops + 1, \
        "precondition: this merge added nothing and PUT nothing"
    assert daemon._etags[key] == _store_etag(cloud, key) and key not in daemon._diverged_keys, \
        "precondition: the sweep moved the shared fence to the store's version and cleared the flag"
    w.finish()
    _assert_every_write_is_in_the_store(daemon, p, daemon_note=second == "merges")


def test_a_sweep_merge_that_pushes_in_the_middle_of_a_write_costs_no_peer_its_write(cloud, layout):
    """The second live event: the mirror also held a change the store lacked, so the
    sweep's merge PUT a version of its own, and the write then replaced that version too."""
    daemon, p, key = _a_second_daemon_wrote_the_shared_mirror(cloud, layout)
    _edit_mirror(daemon, p, "g-901-02", progress_note=EDIT_NOTE,
                 last_modified="2026-01-01T10:05:30")
    w = _PausedWrite(daemon, p, _set("g-900-01", **W_FIELDS))
    before = _store_etag(cloud, key)
    stats = _sweep_one(daemon, p)
    assert stats.get("diverged_merged") == 1, stats
    assert _store_etag(cloud, key) != before, "precondition: this merge pushed a version of its own"
    w.finish()
    _assert_every_write_is_in_the_store(daemon, p, daemon_note=True, edit=True)


def test_a_sweep_version_adopt_in_the_middle_of_a_write_costs_no_peer_its_write(cloud):
    """Where the store keeps version history and the file is one object, the sweep
    recognises the mirror as a retained store version and pulls instead of merging
    (g-115-6827). That pull moves the shared fence in the same way."""
    cloud["s3"].put_bucket_versioning(Bucket=BUCKET,
                                      VersioningConfiguration={"Status": "Enabled"})
    daemon, p, _key = _a_second_daemon_wrote_the_shared_mirror(
        cloud, "whole", lane="version_adopted")
    w = _PausedWrite(daemon, p, _set("g-900-01", **W_FIELDS))
    stats = _sweep_one(daemon, p)
    assert stats.get("version_adopted") == 1, stats
    w.finish()
    _assert_every_write_is_in_the_store(daemon, p, daemon_note=True)


# --- any pull, in the middle of a write: no second daemon needed ------------------------
@pytest.mark.parametrize("puller", ["a read on another thread", "the sweep's pull of a stale mirror"])
def test_a_pull_in_the_middle_of_a_write_costs_no_peer_its_write(cloud, layout, puller):
    """The file lock serialises locked writers, and a peer's sweep pushes without it. When
    such a push lands during a write and any other thread of the daemon then pulls it,
    the fence names a version the write never read."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    w = _PausedWrite(daemon, p, _set("g-900-01", **W_FIELDS))
    _peer_push(cloud, "g-900-03", progress_note=PEER_NOTE, last_modified="2026-01-01T10:05:00")
    _assert_layout(cloud, key, layout)
    if puller == "a read on another thread":
        daemon.refresh(p)
    else:
        stats = _sweep_one(daemon, p)
        assert stats.get("stale_pulled") == 1, stats
    assert _mirror(daemon, p)["g-900-03"].get("progress_note") == PEER_NOTE \
        and daemon._etags[key] == _store_etag(cloud, key), \
        "precondition: the pull landed and moved the shared fence"
    w.finish()
    store = _store(daemon, p)
    assert store["g-900-01"].get("claimed_by") == CLAIMANT
    assert store["g-900-03"].get("progress_note") == PEER_NOTE, \
        "LOST: a peer's acknowledged write was erased by a write built on an older copy"


def test_a_thread_that_once_leaked_a_lock_is_still_held_to_what_it_reads(cloud):
    """A lock taken long ago and never given back stops counting as a hold. That must not
    cost the thread its notes in the holds it opens afterwards."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    w = _PausedWrite(daemon, p, _set("g-900-01", **W_FIELDS),
                     leaked_lock=cloud["box"] / "world" / "another-file.jsonl")
    _peer_push(cloud, "g-900-03", progress_note=PEER_NOTE, last_modified="2026-01-01T10:05:00")
    daemon.refresh(p)                                            # a read on another thread
    assert daemon._etags[key] == _store_etag(cloud, key), "precondition: the pull moved the fence"
    w.finish()
    store = _store(daemon, p)
    assert store["g-900-01"].get("claimed_by") == CLAIMANT
    assert store["g-900-03"].get("progress_note") == PEER_NOTE, \
        "LOST: a peer's acknowledged write was erased by a write built on an older copy"


def test_a_store_without_a_merge_handler_reruns_its_cycle_when_the_fence_moved(cloud):
    """Such a store has nothing but the fence (guard-6883). With the fence moved under the
    write the PUT used to pass; now it meets the version the write read, is refused, and
    the read-modify-write runs again on the newer copy."""
    p = cloud["box"] / "world" / "fixture-ledger.jsonl"
    assert ob._coordination_merge_handler(p) is None, "premise: this store has no merge handler"
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump([{"id": "r-1", "n": 1}, {"id": "r-2", "n": 1}]))

    def bump(rows):
        for r in rows:
            if r["id"] == "r-1":
                r["n"] = 2
        return rows

    w = _PausedWrite(daemon, p, bump)
    cloud["s3"].put_object(Bucket=BUCKET, Key=key,               # a peer's push, no lock
                           Body=_dump([{"id": "r-1", "n": 1}, {"id": "r-2", "n": 5}]).encode())
    daemon.refresh(p)                                            # a read on another thread
    assert daemon._etags[key] == _store_etag(cloud, key), "precondition: the pull moved the fence"
    w.finish()
    rows = {r["id"]: r["n"] for r in
            map(json.loads, daemon.read_authoritative_bytes(p).decode("utf-8").splitlines())}
    assert rows == {"r-1": 2, "r-2": 5}, "LOST: the write went out on a fence it had not read"
    assert w.calls == 2, "the write did not run its cycle again on the conflict"


@pytest.mark.parametrize("first_write", ["changes a record", "changes nothing"])
def test_a_second_write_in_the_hold_after_a_merge_merges_too(cloud, layout, first_write):
    """A hold may write one file twice from the rows it has in hand. When its first write
    went through the merge handler, the store holds more than this thread handed over, so
    the next one merges as well. Both branches of the merge: it PUT the union, or it added
    nothing to the store and PUT nothing."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_race_base()))
    with _lock_hold(daemon, p):
        daemon.refresh(p)
        rows = _rows_on_disk(daemon, p)                  # what this hold read
        _peer_push(cloud, "g-900-03", progress_note=PEER_NOTE,
                   last_modified="2026-01-01T10:05:00")  # the store moves, without the lock
        _on_another_thread(daemon.refresh, p)            # another thread pulls: the fence moves
        noops = daemon._merge_noop_identical
        if first_write == "changes a record":
            _set("g-900-01", **W_FIELDS)(rows)
        daemon.write_text(p, _dump(rows))
        noops = daemon._merge_noop_identical - noops
        _set("g-901-01", progress_note=EDIT_NOTE, last_modified="2026-01-01T10:07:00")(rows)
        daemon.write_text(p, _dump(rows))                # built on the rows in hand
    _assert_layout(cloud, key, layout)
    store = _store(daemon, p)
    assert store["g-901-01"].get("progress_note") == EDIT_NOTE
    assert store["g-900-03"].get("progress_note") == PEER_NOTE, \
        "LOST: a peer's acknowledged write was erased by a write built on an older copy"
    if first_write == "changes a record":
        assert store["g-900-01"].get("claimed_by") == CLAIMANT
    assert noops == (first_write == "changes nothing"), \
        "the first write did not take the merge branch this case is about"


# --- controls for the write base --------------------------------------------------------
@pytest.mark.parametrize("first_write", ["changes a record", "changes nothing"])
def test_control_a_write_after_a_merge_that_added_nothing_is_fenced_not_merged(cloud, first_write):
    """The fence moved under this hold, so its first write goes through the merge handler.
    The thread had re-read the newer copy from disk, so the merge adds nothing to the bytes
    it handed over and the store holds exactly its write. The next write is fenced on that
    one, like any later write of a hold: it may remove a record, and a merge would put the
    record back."""
    p = _path(cloud)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_race_base()))
    with _lock_hold(daemon, p):
        daemon.refresh(p)                                # what this hold read through the backend
        _peer_push(cloud, "g-900-03", progress_note=PEER_NOTE,
                   last_modified="2026-01-01T10:05:00")  # the store moves, without the lock
        _on_another_thread(daemon.refresh, p)            # another thread pulls: the fence moves
        rows = _rows_on_disk(daemon, p)                  # and this thread reads the file again
        if first_write == "changes a record":
            _set("g-900-01", progress_note=EDIT_NOTE, last_modified="2026-01-01T10:06:00")(rows)
        daemon.write_text(p, _dump(rows))
        merges = _count_merges(daemon)
        daemon.write_text(p, _dump(rows[:1]))            # drops the second aspiration
    assert merges == [], "the write after a merge that added nothing went through the merge handler"
    store = _store(daemon, p)
    assert "g-901-01" not in store, "a merge put back the record this hold removed"
    assert store["g-900-03"].get("progress_note") == PEER_NOTE
    if first_write == "changes a record":
        assert store["g-900-01"].get("progress_note") == EDIT_NOTE


def test_control_a_read_of_a_file_under_no_store_root_inside_a_hold_stays_a_no_op(cloud):
    """A reader may refresh a file that ships with the code and lives under no store root:
    it has no key and no fence. Inside a lock hold that is a no-op too."""
    daemon = _backend(cloud)
    shipped = cloud["tmp"] / "shipped" / "settings.yaml"
    shipped.parent.mkdir()
    shipped.write_text("a: 1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        daemon._s3_key(shipped)                          # premise: no key can be derived
    with _lock_hold(daemon, _path(cloud)):
        daemon.refresh(shipped)
        assert Path(daemon.ensure_local(shipped)) == shipped


def test_control_a_write_on_a_mirror_the_second_daemon_wrote_still_merges(cloud, layout):
    """With no sweep in the way, the write's own refresh flags the key and its PUT goes
    through the merge handler, as before."""
    daemon, p, _key = _a_second_daemon_wrote_the_shared_mirror(cloud, layout)
    _write(daemon, p, "g-900-01", **W_FIELDS)
    _assert_every_write_is_in_the_store(daemon, p, daemon_note=True)


def test_control_a_sweep_merge_before_the_write_leaves_it_a_plain_fenced_write(cloud, layout):
    daemon, p, _key = _a_second_daemon_wrote_the_shared_mirror(cloud, layout)
    assert _sweep_one(daemon, p).get("diverged_merged") == 1
    merges = _count_merges(daemon)
    _write(daemon, p, "g-900-01", **W_FIELDS)
    _assert_every_write_is_in_the_store(daemon, p, daemon_note=True)
    assert merges == [], "a write on a healed mirror went through the merge handler"


def test_control_writes_under_one_lock_hold_stay_plain_fenced_writes(cloud):
    """The daemon's goal endpoints write a second file under the first file's lock, and a
    hold may write one file twice. Each write is fenced on the one before it: none goes to
    the merge handler and none is refused."""
    p = _path(cloud)
    archive = cloud["box"] / "world" / "aspirations-archive.jsonl"
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    daemon.write_text(archive, _dump([{"id": "asp-800", "title": "archived earlier",
                                       "status": "completed", "goals": []}]))
    merges, conflicts = _count_merges(daemon), daemon._cas_conflicts
    with _lock_hold(daemon, p):
        daemon.refresh(archive)
        daemon.refresh(p)
        kept, asps = _rows_on_disk(daemon, archive), _rows_on_disk(daemon, p)
        daemon.write_text(archive, _dump(kept + asps[1:]))       # a second file, this lock
        daemon.write_text(p, _dump(asps[:1]))                    # the file itself
        asps[0]["goals"][0].update(progress_note="the second write of this hold",
                                   last_modified="2026-01-01T10:09:00")
        daemon.write_text(p, _dump(asps[:1]))                    # and again, built on the first
    assert merges == [] and daemon._cas_conflicts == conflicts
    assert daemon._etags[key] == _store_etag(cloud, key)
    store = _store(daemon, p)
    assert store["g-900-01"].get("progress_note") == "the second write of this hold"
    assert "g-901-01" not in store, "the move to the archive was undone"


def _a_peer_wrote_and_another_thread_pulled_it(cloud, daemon, p):
    """The store moves and a second thread of the daemon pulls the new version: the
    process's fence now names a version the calling thread has not read through the
    backend. Returns the rows the calling thread then reads from the file on disk."""
    _peer_write(cloud, "g-900-03", progress_note=PEER_NOTE,
                last_modified="2026-01-01T10:05:00")
    _on_another_thread(daemon.refresh, p)
    return _rows_on_disk(daemon, p)


def _assert_a_plain_write_that_lost_nothing(daemon, p, merges, why):
    assert merges == [], why
    assert _store(daemon, p)["g-900-03"].get("progress_note") == PEER_NOTE


def test_control_what_a_thread_read_is_forgotten_when_its_lock_hold_ends(cloud):
    """A note belongs to one lock hold. The same thread's next hold, which writes without
    reading through the backend, is fenced on the process's fence, as before."""
    p = _path(cloud)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    _write(daemon, p, "g-900-01", **W_FIELDS)            # hold 1: a locked read-modify-write
    rows = _a_peer_wrote_and_another_thread_pulled_it(cloud, daemon, p)
    merges = _count_merges(daemon)
    with _lock_hold(daemon, p):                          # hold 2: nothing read through the backend
        daemon.write_text(p, _dump(rows))
    _assert_a_plain_write_that_lost_nothing(
        daemon, p, merges, "a write was held to what its thread read in an EARLIER hold")


def test_control_a_read_outside_a_lock_hold_notes_nothing(cloud):
    """Reads take no lock. A later hold of the same thread is not held to them."""
    p = _path(cloud)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    daemon.refresh(p)                                    # this thread reads, outside any hold
    rows = _a_peer_wrote_and_another_thread_pulled_it(cloud, daemon, p)
    merges = _count_merges(daemon)
    with _lock_hold(daemon, p):
        daemon.write_text(p, _dump(rows))
    _assert_a_plain_write_that_lost_nothing(
        daemon, p, merges, "a write was held to what its thread read OUTSIDE any hold")


def test_control_a_read_under_a_leaked_lock_is_not_carried_into_a_later_hold(cloud):
    """A pooled thread that took a lock and never gave it back would otherwise stay "in a
    hold" for the rest of its life, and a later write of its own would be held to a read
    from long before."""
    p = _path(cloud)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    with _lock_hold(daemon, cloud["box"] / "world" / "another-file.jsonl"):   # stands for the leak
        daemon.refresh(p)                                # this thread holds a lock: noted
        rows = _a_peer_wrote_and_another_thread_pulled_it(cloud, daemon, p)
        _age_the_locks_this_thread_holds(daemon)
        merges = _count_merges(daemon)
        with _lock_hold(daemon, p):                      # a later hold: nothing read through the backend
            daemon.write_text(p, _dump(rows))
    _assert_a_plain_write_that_lost_nothing(
        daemon, p, merges, "a write was held to what its thread read under a leaked lock")


def test_control_a_push_with_a_declared_version_is_fenced_on_that_version(cloud):
    """`mirror_put(expected_version=...)` states which store version its content replaces
    (the hand-made union of guard-4778 is pushed this way). Inside a lock hold that
    statement wins over what the thread read earlier in the hold."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud)
    daemon.write_text(p, _dump(_base()))
    with _lock_hold(daemon, p):
        daemon.refresh(p)                                # what this hold read
        _peer_push(cloud, "g-900-03", progress_note=PEER_NOTE,
                   last_modified="2026-01-01T10:05:00")
        observed = _store_etag(cloud, key)
        union = [json.loads(x) for x in
                 daemon.read_authoritative_bytes(p).decode("utf-8").splitlines() if x.strip()]
        union = _set("g-900-01", **W_FIELDS)(union)      # built by hand on the observed version
        merges = _count_merges(daemon)
        daemon.mirror_put(p, _dump(union).encode("utf-8"), expected_version=observed)
    assert merges == [], "a push with a declared version was sent to the merge handler"
    store = _store(daemon, p)
    assert store["g-900-01"].get("claimed_by") == CLAIMANT
    assert store["g-900-03"].get("progress_note") == PEER_NOTE


def test_control_an_uncontended_write_makes_the_store_calls_it_made_before(cloud, layout):
    """The write base costs no request: one HEAD of the key for the refresh, no GET."""
    p = _path(cloud)
    key = _backend(cloud)._s3_key(p)
    daemon = _backend(cloud, s3=StoreView(cloud["s3"], key))
    daemon.write_text(p, _dump(_base()))
    heads, gets = daemon.s3.calls["head"], daemon.s3.calls["get"]
    _write(daemon, p, "g-900-01", **W_FIELDS)
    assert (daemon.s3.calls["head"] - heads, daemon.s3.calls["get"] - gets) == (1, 0)
    _assert_layout(cloud, key, layout)
