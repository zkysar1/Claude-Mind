"""The sync manifest's lock gives up boundedly, waits out orphans, counts what it
loses, and an unreadable manifest never stands in for an empty one
(g-115-13067, g-115-13068).

g-115-13067, from a fresh-eyes review of 85ed2d059a:
  F1. LocalBackend.acquire_lock spun at full CPU forever when the create was
      refused and no lock file existed: the stat's FileNotFoundError branch
      `continue`d past both the timeout check and the sleep.
  F2. The manifest lock waited 30 s under a 60 s stale age, and only a waiter
      breaks a stale lock, so a writer that met an orphan in its first 30 s gave
      up and lost its baseline stamp. Measured on desktop-host at
      2026-10-22T01:32Z: a daemon restart force-killed the holder, the next
      stamp timed out, and a later waiter broke the lock at 60.1 s. Lost stamps
      were a WARN line each and counted nowhere.
g-115-13068 (F7): the fail-closed baseline read in _overwrite_decision used the
  lenient loader, which maps an unparseable manifest to {}, so a corrupt manifest
  read as ABSENT and returned "download" over unpushed local edits. The bulk
  passes had the same reader: they decided on a falsely-empty base, and their
  commit then rewrote the manifest with only their own entries.
g-115-13154 (remainder of F7): that fail-closed check sat BELOW a multipart
  shortcut whose comment said reaching it guarantees local == baseline. True only
  when a baseline was READ: with the manifest unreadable a multipart store ETag
  still returned "download" over unpushed local edits, a single-part one kept them.

Harness: moto S3 + the real OwnCloudBackend, RUNTIME_DIR in tmp_path (as in
test_owncloud_manifest_merge_on_save.py).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import textwrap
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
ENV_ID = "ayoai-mind"


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    ocs._take_manifest_saves_lost()   # start every test from a zero count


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
        for table, key in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        yield {"s3": s3, "ddb": ddb, "root": tmp_path}


def _backend(cloud):
    from owncloud_backend import OwnCloudBackend
    world = cloud["root"] / "world"
    world.mkdir(parents=True, exist_ok=True)
    be = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, root_map=[(world, "world")],
        machine_id="m1", region=REGION, s3=cloud["s3"], ddb=cloud["ddb"])
    return be, world


def _sweep(be, monkeypatch):
    monkeypatch.setattr(ocs, "_owned_agents", lambda be=None: None)
    monkeypatch.setattr(ocs, "_holder_since_map", lambda be=None: {})
    return ocs.sweep(be, only_root="world", dry_run=False,
                     use_manifest=True, full=False)


def _lock_path() -> Path:
    return ocs._manifest_path().with_suffix(".lock")


def _hold_lock(age_s: float) -> Path:
    """A manifest lock whose holder is gone, last touched `age_s` ago."""
    lock = _lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("99999:1", encoding="utf-8")
    t = time.time() - age_s
    os.utime(lock, (t, t))
    return lock


# --- F1: a refused create gives up at its timeout --------------------------

_REFUSED_CREATE = textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, sys.argv[1])
    import storage_backend
    real_open = os.open
    def refuse(path, flags, *a, **kw):
        if os.path.basename(str(path)) == "refused.lock":
            raise PermissionError(13, "create refused (test)")
        return real_open(path, flags, *a, **kw)
    os.open = refuse
    t0 = time.monotonic()
    try:
        storage_backend.LocalBackend().acquire_lock(sys.argv[2], timeout=1)
    except TimeoutError as e:
        print("TIMEOUT %.3f %s" % (time.monotonic() - t0, e))
    else:
        print("ACQUIRED")
""")


def test_acquire_lock_gives_up_at_its_timeout_when_the_create_is_refused(tmp_path):
    """F1. Run in a child so the pre-fix spin cannot hang the suite: the
    subprocess timeout kills it."""
    lock = tmp_path / "rt" / "refused.lock"
    try:
        r = subprocess.run(
            [sys.executable, "-c", _REFUSED_CREATE, str(SCRIPTS), str(lock)],
            capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        pytest.fail("acquire_lock(timeout=1) was still spinning after 20 s on a "
                    "refused create with no lock file present (g-115-13067 F1)")
    assert r.returncode == 0, r.stderr
    out = r.stdout.strip()
    assert out.startswith("TIMEOUT "), out
    waited = float(out.split()[1])
    # Lower bound too (rb-13238): it retried until its timeout, not raised at once.
    assert 1.0 <= waited < 2.0, out
    assert "create refused" in out, (
        "the TimeoutError must say the create was refused, or it reads as a "
        f"lock someone holds: {out}")
    assert not lock.exists()


def test_acquire_lock_retries_at_once_when_the_holder_just_released(
        tmp_path, monkeypatch):
    """F1's other branch. A create that met FileExistsError, then a stat that
    finds no file, is the release race: the holder let go in between, so the
    retry stays immediate, as before the fix. Only a refused create waits; a
    sleep here added 0.1 s to every contended handoff of every LocalBackend
    lock. Patched in storage_backend's namespace only, never os/time."""
    import storage_backend
    lock = tmp_path / "rt" / "race.lock"
    raced, sleeps = [], []

    class _Os:
        def __getattr__(self, name):
            return getattr(os, name)

        def open(self, path, flags, *a, **kw):
            if Path(path) == lock and not raced:
                raced.append(path)   # held at create, released before the stat
                raise FileExistsError(17, "held (test)")
            return os.open(path, flags, *a, **kw)

    class _Time:
        def __getattr__(self, name):
            return getattr(time, name)

        def sleep(self, s):
            sleeps.append(s)

    monkeypatch.setattr(storage_backend, "os", _Os())
    monkeypatch.setattr(storage_backend, "time", _Time())
    storage_backend.LocalBackend().acquire_lock(lock, timeout=1)
    assert raced and lock.exists()
    assert sleeps == [], f"the release race slept before retrying: {sleeps}"


# --- F2: the wait outlasts the stale age, and losses are counted -----------

def test_the_manifest_lock_wait_outlasts_its_stale_age():
    assert ocs._MANIFEST_LOCK_TIMEOUT_S > ocs._MANIFEST_LOCK_STALE_S, (
        "only a waiter breaks a stale lock: a wait shorter than the stale age "
        "gives up on an orphan before it may be broken")


def test_a_writer_that_meets_a_young_orphan_still_saves(monkeypatch):
    """F2, outcome 2. The real constants, scaled down 20x so the test takes
    seconds: an orphan 10 s old (scaled) must be waited out and broken, and the
    save must land. Against the pre-fix 30/60 pair (1.5/3.0 scaled) the wait
    ends at orphan age 2.0 s, before the 3.0 s stale age, and the save is lost."""
    scale = 20.0
    monkeypatch.setattr(ocs, "_MANIFEST_LOCK_STALE_S",
                        ocs._MANIFEST_LOCK_STALE_S / scale)
    monkeypatch.setattr(ocs, "_MANIFEST_LOCK_TIMEOUT_S",
                        ocs._MANIFEST_LOCK_TIMEOUT_S / scale)
    seed = {"world/seed.md": {"mtime": 1, "md5": "seed"}}
    ocs._save_manifest(seed)
    _hold_lock(10.0 / scale)

    t0 = time.monotonic()
    ocs._commit_manifest({**seed, "world/new.md": {"mtime": 2, "md5": "new"}},
                         dict(seed))
    waited = time.monotonic() - t0

    m = ocs._load_manifest_strict()  # the base plus the journal the commit appends to
    assert m.get("world/new.md", {}).get("md5") == "new", (
        f"the save was lost to an orphaned lock after {waited:.2f} s: {m}")
    assert m.get("world/seed.md", {}).get("md5") == "seed", m
    assert ocs._take_manifest_saves_lost() == 0
    assert not _lock_path().exists(), "the writer must release the lock it took"


def test_lost_manifest_saves_are_counted_and_the_sweep_reports_them(
        cloud, monkeypatch):
    """F2, outcome 3. A live lock (fresh mtime) outlasts a short wait twice: once
    for a bulk commit, once for the backend's per-write stamp. Both are counted,
    and the next sweep moves the count into its stats and resets it."""
    be, world = _backend(cloud)
    note = world / "n.md"
    note.write_bytes(b"n\n")
    monkeypatch.setattr(ocs, "_MANIFEST_LOCK_TIMEOUT_S", 0.3)
    lock = _hold_lock(0.0)

    ocs._commit_manifest({"world/a.md": {"mtime": 2, "md5": "a"}}, {})
    be._stamp_manifest_baseline(note, b"n\n")
    lock.unlink()

    stats = _sweep(be, monkeypatch)
    assert stats["manifest_saves_lost"] == 2, stats
    assert ocs._take_manifest_saves_lost() == 0, "the sweep must reset the count"


# --- F7: an unreadable manifest is never an empty one ----------------------

def test_an_unparseable_manifest_never_lets_the_store_overwrite_local_edits(cloud):
    """ outcome 1. The local file holds an unpushed edit and the
    store has moved; with the manifest unparseable there is no trustworthy
    baseline, so the decision must keep local. Pre-fix: "download"."""
    be, world = _backend(cloud)
    f = world / "notes" / "a.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(f, b"v1\n")
    f.write_bytes(b"v1 plus an unpushed local edit\n")
    store_etag = '"' + _md5(b"v2 written by a peer\n") + '"'
    mpath = ocs._manifest_path()

    mpath.write_text("{", encoding="utf-8")
    assert be._overwrite_decision(f, be._local(f), store_etag) == "no_clobber"

    # Paired control: an ABSENT manifest is the deliberate store-authoritative
    # first pull, and must stay "download" (test_refresh_no_baseline_pulls_
    # s3_authoritative). Only a read FAILURE fails closed. Absent is the base
    # AND its journal: the write's stamp went to the journal.
    mpath.unlink()
    ocs._journal_path().unlink()
    assert be._overwrite_decision(f, be._local(f), store_etag) == "download"


# --- : the same property for a multipart store ETag --------------

_MULTIPART_ETAG = '"' + ("a" * 32) + '-3"'   # '<hex>-N' is the multipart form


def _unreadable_manifest_bytes(shape: str) -> bytes:
    """The four shapes the  probe used (measured 2026-10-23)."""
    twenty = json.dumps({f"world/f{i}.md": {"mtime": i, "md5": _md5(b"%d" % i)}
                         for i in range(20)})
    return {
        "open brace": b"{",
        "truncated": twenty.encode()[:1044],
        "invalid utf-8": b'{"world/a.md": "\xc3\x28"}',
        "top-level list": b"[1, 2]",
    }[shape]


def _put_multipart(s3, key: str, parts: list) -> str:
    """Seed `key` with a real multipart object (ETag '<hex>-N') through the S3
    API. Every part but the last must be >= 5 MiB, so callers pass one big part."""
    uid = s3.create_multipart_upload(Bucket=BUCKET, Key=key)["UploadId"]
    done = []
    for n, body in enumerate(parts, 1):
        r = s3.upload_part(Bucket=BUCKET, Key=key, UploadId=uid,
                           PartNumber=n, Body=body)
        done.append({"PartNumber": n, "ETag": r["ETag"]})
    return s3.complete_multipart_upload(
        Bucket=BUCKET, Key=key, UploadId=uid,
        MultipartUpload={"Parts": done})["ETag"]


@pytest.mark.parametrize("shape", ["open brace", "truncated",
                                   "invalid utf-8", "top-level list"])
@pytest.mark.parametrize("etag_form", ["single-part", "multipart"])
def test_an_UNREADABLE_baseline_FAILS_CLOSED_for_every_etag_form(
        cloud, etag_form, shape):
    """The bias this pins (guard-2373): a baseline that cannot be READ fails
    CLOSED ("no_clobber"), while one that is merely ABSENT fails OPEN
    (test_an_ABSENT_baseline_stays_fail_OPEN_for_every_etag_form). Both arrive as
    baseline_md5 None, so the split is deliberate and each side is pinned.
    rb-100255: the ETag forms once took different branches, so each is tested.
    At e1409d5c49 the multipart rows returned "download" and the single-part
    rows "no_clobber"."""
    be, world = _backend(cloud)
    f = world / "notes" / "a.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(f, b"v1\n")
    f.write_bytes(b"v1 plus an unpushed local edit\n")
    etag = (_MULTIPART_ETAG if etag_form == "multipart"
            else '"' + _md5(b"v2 written by a peer\n") + '"')
    mpath = ocs._manifest_path()
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_bytes(_unreadable_manifest_bytes(shape))
    with pytest.raises(ValueError):
        ocs._load_manifest_strict()      # precondition: this shape IS unreadable

    assert be._overwrite_decision(f, be._local(f), etag) == "no_clobber", (
        f"a {etag_form} ETag over an unreadable manifest ({shape}) returned "
        "download: the unpushed local edit would be replaced by the store copy")


@pytest.mark.parametrize("etag_form", ["single-part", "multipart"])
def test_an_ABSENT_baseline_stays_fail_OPEN_for_every_etag_form(cloud, etag_form):
    """The other side of the split (guard-2373). No manifest at all is the
    deliberate store-authoritative first pull, for a multipart ETag too. Failing
    this closed broke force_fresh peer-update visibility, and for a multipart
    object it is the no_clobber that froze every write on 2026-07-02."""
    be, world = _backend(cloud)
    f = world / "notes" / "a.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(f, b"v1\n")
    f.write_bytes(b"v1 plus an unpushed local edit\n")
    etag = (_MULTIPART_ETAG if etag_form == "multipart"
            else '"' + _md5(b"v2 written by a peer\n") + '"')
    ocs._manifest_path().unlink(missing_ok=True)
    ocs._journal_path().unlink()  # the write's stamp is a journal line

    assert be._overwrite_decision(f, be._local(f), etag) == "download"


def test_a_refresh_over_a_multipart_object_keeps_unpushed_edits_when_the_manifest_is_unreadable(
        cloud):
    """ end to end, through _refresh and a REAL multipart object. The
    mirror holds an unpushed edit, the store holds a different object, and the
    manifest is unreadable: the edit must survive the forced refresh and the key
    must be flagged so a following _put can reconcile. Paired control on the same
    object: with the manifest ABSENT the same refresh pulls the store copy, so
    the object is reachable and the refresh really does download when it may."""
    be, world = _backend(cloud)
    f = world / "notes" / "big.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    key = be._s3_key(f)
    store_body = b"p" * (5 * 1024 * 1024) + b"tail\n"
    etag = _put_multipart(cloud["s3"], key, [store_body[:-5], store_body[-5:]])
    assert "-" in etag.strip('"'), f"the store object must be multipart: {etag}"
    edit = b"an unpushed local edit\n"
    f.write_bytes(edit)
    mpath = ocs._manifest_path()
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text("{", encoding="utf-8")

    assert be.read_bytes(f, force_fresh=True) == edit
    assert f.read_bytes() == edit, "the refresh replaced the unpushed local edit"
    assert key in be._diverged_keys

    mpath.unlink()
    assert be.read_bytes(f, force_fresh=True) == store_body, (
        "control: with no manifest the refresh is the store-authoritative pull")


def test_a_sweep_over_an_unparseable_manifest_leaves_it_for_repair(
        cloud, monkeypatch):
    """ outcome 2. Pre-fix, the sweep read the bad file as {}, decided
    every file as baseline-less, and its commit rewrote the manifest with only
    this pass's entries. Now the pass refuses, says why, and changes nothing."""
    be, world = _backend(cloud)
    f = world / "notes" / "a.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(f, b"v1\n")
    f.write_bytes(b"v1 plus an unpushed local edit\n")
    mpath = ocs._manifest_path()
    mpath.write_text("{", encoding="utf-8")

    stats = _sweep(be, monkeypatch)

    assert mpath.read_text(encoding="utf-8") == "{", (
        "the sweep rewrote an unparseable manifest; every baseline it had not "
        f"loaded is gone: {mpath.read_text(encoding='utf-8')[:200]}")
    assert stats["errors"] == 1, stats
    assert [e["phase"] for e in stats["error_paths"]] == ["manifest-load"], stats
    assert stats["pushed"] == 0 and stats["scanned"] == 0, stats
    assert f.read_bytes() == b"v1 plus an unpushed local edit\n"


def test_a_commit_leaves_an_unparseable_manifest_for_repair():
    mpath = ocs._manifest_path()
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text("{", encoding="utf-8")

    ocs._commit_manifest({"world/a.md": {"mtime": 2, "md5": "a"}}, {})

    assert mpath.read_text(encoding="utf-8") == "{"
    assert ocs._take_manifest_saves_lost() == 1


def test_a_manifest_whose_top_level_is_not_an_object_is_unparseable():
    mpath = ocs._manifest_path()
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError):
        ocs._load_manifest_strict()
    mpath.unlink()
    assert ocs._load_manifest_strict() == {}, "absent stays empty, by design"


def _calls(fn: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == name
               for n in ast.walk(fn))


def test_every_bulk_pass_loads_through_the_refusing_loader():
    """Structure: each function that saves through _commit_manifest decides
    from _load_pass_manifest and never from the lenient _load_manifest."""
    tree = ast.parse((SCRIPTS / "owncloud_sync.py").read_text(encoding="utf-8"))
    passes = {fn.name: fn for fn in ast.walk(tree)
              if isinstance(fn, ast.FunctionDef)
              and _calls(fn, "_commit_manifest")}
    expected = {"sweep", "pull_continuity", "pull_temp",
                "materialize_firmware",
                "pull_sweep", "pull_agent_stores"}
    #  brings pull_agent_scheduled on a branch of its own. Where the
    # function is in the file it must be one of the passes, else it must not count.
    if any(isinstance(fn, ast.FunctionDef) and fn.name == "pull_agent_scheduled"
           for fn in ast.walk(tree)):
        expected.add("pull_agent_scheduled")
    assert set(passes) == expected, sorted(passes)
    for name, fn in passes.items():
        assert _calls(fn, "_load_pass_manifest"), name
        assert not _calls(fn, "_load_manifest"), name
