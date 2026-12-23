"""The sync manifest keeps every writer's entries (, ).

The manifest (RUNTIME_DIR/owncloud-sync-manifest.json) records, per governed
file, the content this box last reconciled with the store. Several writers
rewrite it: the periodic sweep, the flush endpoint, the pull passes, and the
backend's per-write baseline stamp. Until this fix each bulk writer loaded the
manifest at its start and saved its WHOLE in-memory copy at its end, so a stamp
written in between was erased. The erased stamp leaves the baseline older than
both the local file and the store. One more local edit then reads as
"local and store both changed" and, for a file with no merge handler, wedges
it until someone repairs it by hand.

Measured (bravo, cc-05, 2026-09-23, g-115-10677): a sweep recorded
promotion-day.sh in_sync at d714e558 during its walk, the edit hook's PUT
stamped 9023a912 in the same second, and the sweep's save put d714e558 back.
Measured again (alpha, desktop-host, 2026-10-21): fleet-sweep-stamp.json
sat both-diverged for 509 sweeps after a pull's stamp did not survive.

Coverage:
  1. a stamp that lands between a sweep's walk and its save survives, both for
     a key the sweep skipped and for a key the sweep re-checked earlier in the
     same pass (the measured case: the stamp is newer than the sweep's entry)
  2. positive control: the sweep's own entry still lands when nobody else
     wrote that key
  3. the conflict rule, as a table: newer local mtime wins, an entry without an
     mtime is kept, a concurrent removal or addition is kept
  4. a writer in ANOTHER PROCESS holding the lock is waited for, not
     overwritten (a thread lock alone would fail this)
  5. structure: no function saves the manifest wholesale, by bare or attribute
     call; every bulk writer saves through the merge, and entries are appended
     only by the merge, the version-identity adopt and the stamp
  6. every pull pass keeps an entry another writer saved while it walked: its
     base is the manifest as it loaded it, not a fresh read (g-115-13070)

Harness: moto S3 + the real OwnCloudBackend (its write_bytes does the PUT,
the mirror write and the real stamp), RUNTIME_DIR in tmp_path. Only the
`cloud` fixture needs moto; the other tests run without it.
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

import owncloud_sync as ocs  # noqa: E402

BUCKET = "test-bucket"
LOCKS = "test-locks"
SESSIONS = "test-sessions"
REGION = "us-east-2"
ENV_ID = "ayoai-mind"

# An mtime older than any write this test makes (2023-11-14). Setting a file's
# mtime to it makes the sweep re-check that file, and makes the sweep's entry
# for it older than any stamp written later in the test.
OLD_NS = 1_700_000_000_000_000_000


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _box(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))
    monkeypatch.delenv("MACHINE_MULTI", raising=False)


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    # Imported here, not at module level: the merge table, the cross-process
    # lock and the AST pin use neither, and a module-level skip took them too.
    pytest.importorskip("moto")
    boto3 = pytest.importorskip("boto3")
    from moto import mock_aws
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
    agents = cloud["root"] / "agents"
    for root in (world, agents):
        root.mkdir(parents=True, exist_ok=True)
    be = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, root_map=[(world, "world"), (agents, "agents")],
        machine_id="m1", region=REGION, s3=cloud["s3"], ddb=cloud["ddb"])
    return be, world


def _manifest() -> dict:
    """The manifest a reader sees: the base file plus its journal."""
    return ocs._load_manifest_strict()


def _sweep_with_writes_before_save(be, monkeypatch, writes):
    """One periodic-sweep pass over world/, calling `writes()` after the walk
    and before the manifest save. _update_conflict_streaks runs between the
    two in sweep(), so it is the seam; the real one still runs first."""
    monkeypatch.setattr(ocs, "_owned_agents", lambda be=None: None)
    monkeypatch.setattr(ocs, "_holder_since_map", lambda be=None: {})
    real_streaks = ocs._update_conflict_streaks

    def _streaks_then_writes(stats, **kw):
        real_streaks(stats, **kw)
        writes()

    monkeypatch.setattr(ocs, "_update_conflict_streaks", _streaks_then_writes)
    return ocs.sweep(be, only_root="world", dry_run=False,
                     use_manifest=True, full=False)


def test_stamps_landing_between_the_walk_and_the_save_survive(cloud, monkeypatch):
    """THE RACE. p.md: the sweep re-checks it (in_sync, entry at OLD_NS), then
    the edit hook's PUT stamps a newer version before the save. q.md: the sweep
    skips it (unchanged), then a PUT stamps it before the save. Before the fix
    the save wrote the sweep's whole copy and both stamps were lost."""
    be, world = _backend(cloud)
    p = world / "scripts" / "p.sh"
    q = world / "scripts" / "q.sh"
    for path in (p, q):
        path.parent.mkdir(parents=True, exist_ok=True)
        be.write_bytes(path, path.name.encode() + b" v1\n")
    os.utime(p, ns=(OLD_NS, OLD_NS))   # same bytes, moved mtime -> re-checked

    def _hook_writes():
        be.write_bytes(p, b"p.sh v2\n")
        be.write_bytes(q, b"q.sh v2\n")

    stats = _sweep_with_writes_before_save(be, monkeypatch, _hook_writes)
    assert stats["in_sync"] == 1 and stats["skipped_unchanged"] == 1, stats

    m = _manifest()
    assert m["world/scripts/p.sh"]["md5"] == _md5(b"p.sh v2\n"), (
        "the sweep re-checked p.sh earlier in this pass, but the stamp written "
        "after that is newer and must win; got the sweep's stale entry back: "
        f"{m['world/scripts/p.sh']}")
    assert m["world/scripts/q.sh"]["md5"] == _md5(b"q.sh v2\n"), (
        "the sweep never touched q.sh, so its save must not rewrite it; the "
        f"stamp was erased: {m['world/scripts/q.sh']}")


def test_the_sweeps_own_entry_lands_when_nobody_else_wrote_the_key(
        cloud, monkeypatch):
    """Positive control: a key only the sweep changed is saved as the sweep
    computed it, so the merge did not just stop the sweep from writing."""
    be, world = _backend(cloud)
    r = world / "notes" / "r.md"
    r.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(r, b"r v1\n")
    os.utime(r, ns=(OLD_NS, OLD_NS))

    _sweep_with_writes_before_save(be, monkeypatch, lambda: None)

    assert _manifest()["world/notes/r.md"] == {"mtime": OLD_NS,
                                                "md5": _md5(b"r v1\n")}


def _e(mtime, md5):
    return {"mtime": mtime, "md5": md5}


def test_conflict_rule_table():
    """base = what the writer loaded, new = what it wants, cur = the file now."""
    base = {"untouched": _e(1, "u1"), "theirs-newer": _e(1, "a1"),
            "ours-newer": _e(1, "b1"), "theirs-no-mtime": _e(1, "c1"),
            "they-removed": _e(1, "d1"), "we-remove": _e(1, "e1"),
            "we-remove-they-changed": _e(1, "f1"), "same": _e(1, "s1"),
            "we-left-theirs-older": _e(5, "i5"), "tie": _e(1, "j1")}
    cur = {"untouched": _e(1, "u1"), "theirs-newer": _e(9, "a9"),
           "ours-newer": _e(2, "b2"), "theirs-no-mtime": {"md5": "c9", "etag": "x"},
           "we-remove": _e(1, "e1"), "we-remove-they-changed": _e(4, "f4"),
           "same": _e(1, "s1"), "they-added": _e(7, "g7"),
           "we-left-theirs-older": _e(3, "i3"), "tie": _e(4, "j4t")}
    new = {"untouched": _e(3, "u3"), "theirs-newer": _e(3, "a3"),
           "ours-newer": _e(3, "b3"), "theirs-no-mtime": _e(3, "c3"),
           "they-removed": _e(3, "d3"), "same": _e(1, "s1"),
           "we-added": _e(3, "h3"),
           "we-left-theirs-older": _e(5, "i5"), "tie": _e(4, "j4o")}
    snapshot = json.dumps([base, cur, new], sort_keys=True)

    out = ocs._merge_manifest_changes(cur, base, new)

    assert out == {
        "untouched": _e(3, "u3"),            # only we changed it -> ours
        "theirs-newer": _e(9, "a9"),         # both changed, theirs is newer
        "ours-newer": _e(3, "b3"),           # both changed, ours is newer
        "theirs-no-mtime": {"md5": "c9", "etag": "x"},  # cannot order -> keep theirs
        "we-remove-they-changed": _e(4, "f4"),  # their change beats our removal
        "same": _e(1, "s1"),
        "they-added": _e(7, "g7"),           # not ours to drop
        "we-added": _e(3, "h3"),
        "we-left-theirs-older": _e(3, "i3"), # we did not change it: disk wins
        "tie": _e(4, "j4t"),                 # equal mtimes: keep theirs
    }, out
    # "they-removed" stays removed (their removal beats our older entry);
    # "we-remove" is removed (nobody else touched it).
    assert json.dumps([base, cur, new], sort_keys=True) == snapshot, (
        "the merge must not mutate its inputs")


_HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, sys.argv[1])
    import owncloud_sync as o
    with o._manifest_lock():
        m = o._load_manifest()
        open(sys.argv[2], "w").close()   # tell the parent the lock is held
        time.sleep(1.5)
        m["world/from-other-process.md"] = {"mtime": 2, "md5": "other"}
        o._save_manifest(m)
""")


def test_a_writer_in_another_process_is_waited_for(tmp_path):
    """The stamp and the CLI pulls run in other processes than the daemon's
    sweep, so the lock must be a file, not a thread lock (rb-7496). The other
    process loads, holds, then saves; our merge must wait for it and then keep
    both entries."""
    ocs._save_manifest({"world/seed.md": {"mtime": 1, "md5": "seed"}})
    base = ocs._load_manifest()
    held = tmp_path / "held"
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(SCRIPTS), str(held)],
        env=dict(os.environ))
    try:
        deadline = time.monotonic() + 60
        while not held.exists():
            assert proc.poll() is None, "the lock holder exited before holding"
            assert time.monotonic() < deadline, "the lock holder never held"
            time.sleep(0.02)
        new = dict(base)
        new["world/from-this-process.md"] = {"mtime": 3, "md5": "this"}
        ocs._commit_manifest(new, base)
    finally:
        assert proc.wait(timeout=60) == 0
    m = _manifest()
    assert m.get("world/from-other-process.md", {}).get("md5") == "other", m
    assert m.get("world/from-this-process.md", {}).get("md5") == "this", m
    assert m.get("world/seed.md", {}).get("md5") == "seed", m


def test_a_failed_read_never_shrinks_the_manifest(cloud, monkeypatch):
    """A read-modify-write that read the manifest as EMPTY would save only its
    own entries and drop every other baseline on the box. So a read that fails
    (here: Windows refusing the read while another handle holds the file) must
    abandon the bulk merge's write. The per-write stamp reads nothing: it
    appends its one entry to the journal, so it cannot shrink the manifest."""
    be, world = _backend(cloud)
    seed = {"world/a.md": _e(1, "a1"), "world/b.md": _e(1, "b1")}
    ocs._save_manifest(seed)
    mpath = ocs._manifest_path()
    real_read_text = Path.read_text

    def _refuse_manifest(self, *a, **kw):
        if self == mpath:
            raise PermissionError(13, "held open by another process (test)")
        return real_read_text(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", _refuse_manifest)
    ocs._commit_manifest({**seed, "world/c.md": _e(2, "c2")}, dict(seed))
    note = world / "n.md"
    note.write_bytes(b"n\n")
    be._stamp_manifest_baseline(note, b"n\n")
    monkeypatch.setattr(Path, "read_text", real_read_text)

    m = _manifest()
    assert "world/c.md" not in m, f"the merge wrote although its read failed: {m}"
    assert {k: m.get(k) for k in seed} == seed, (
        f"a failed read must not shrink the manifest to the writer's own entries: {m}")
    assert set(m) == set(seed) | {"world/n.md"}, m
    # Positive control: the same merge writes once the read works, so its
    # absence above came from the failed read.
    ocs._commit_manifest({**seed, "world/c.md": _e(2, "c2")}, dict(seed))
    assert _manifest().get("world/c.md") == _e(2, "c2"), _manifest()


# A key none of the pull passes visits; only the "other writer" touches it.
OTHER = "world/zz-another-writer.md"

# (pass, the store file it must pull, whether the manifest already holds a
# baseline for that file, the call)
_PULL_PASSES = [
    ("pull_continuity", "agents/alpha/session/handoff.yaml", False,
     lambda be, tmp: ocs.pull_continuity(be, "alpha")),
    # the adopt lane commits once before the walk, against its own copy
    ("pull_continuity-adopt", "agents/alpha/session/handoff.yaml", True,
     lambda be, tmp: ocs.pull_continuity(be, "alpha",
                                         adopt_store={"handoff.yaml"})),
    ("pull_temp", "agents/alpha/temp/notes.md", False,
     lambda be, tmp: ocs.pull_temp(be, "alpha")),
    ("materialize_firmware", "world/scripts/tool.sh", False,
     lambda be, tmp: ocs.materialize_firmware(be, tmp / "proj", force=True)),
    ("pull_bootstrap", "world/notes/boot.md", False,
     lambda be, tmp: ocs.pull_bootstrap(be, only_root="world")),
    ("pull_sweep", "world/notes/sweep.md", False,
     lambda be, tmp: ocs.pull_sweep(be, only_root="world")),
]


@pytest.mark.parametrize(
    "seeded,has_baseline,call", [p[1:] for p in _PULL_PASSES],
    ids=[p[0] for p in _PULL_PASSES])
def test_a_pull_pass_keeps_an_entry_written_during_its_walk(
        cloud, monkeypatch, tmp_path, seeded, has_baseline, call):
    """Another writer changes a key right after the pass loaded the manifest.
    The pass must keep that newer entry: it saves only its own difference from
    the copy it loaded. A pass that merged against a fresh read would see its
    stale copy of the key as its own change and put the old value back."""
    # the passes no-op on the local backend; every S3 call here goes to moto
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(ocs, "_SWEEP_STATS_LOG", tmp_path / "sweep-stats.jsonl")
    be, _world = _backend(cloud)
    body = b"from the store\n"
    cloud["s3"].put_object(Bucket=BUCKET, Body=body,
                           Key=be._s3_key(cloud["root"] / seeded))
    seed = {OTHER: _e(1, "old")}
    if has_baseline:
        seed[seeded] = _e(1, "stale")
    ocs._save_manifest(seed)
    real_load = ocs._load_pass_manifest
    loads = []

    def _load_then_the_other_writer(stats, who):
        loaded = real_load(stats, who)
        loads.append(who)
        with ocs._manifest_lock():
            ocs._append_manifest_changes({OTHER: _e(2, "new")})
        return loaded

    monkeypatch.setattr(ocs, "_load_pass_manifest", _load_then_the_other_writer)

    stats = call(be, tmp_path)

    assert loads, f"the pass never loaded through the seam: {stats}"
    m = _manifest()
    assert m.get(seeded, {}).get("md5") == _md5(body), (
        f"positive control: the pass's own entry did not land: {stats} {m}")
    assert m.get(OTHER) == _e(2, "new"), (
        f"the pass put back the entry it loaded over a newer one: {m.get(OTHER)}")


def _callers(path: Path, name: str) -> set:
    """Names of the functions that call `name`, bare or as an attribute
    (`owncloud_sync.name(...)`)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and name in (
                        getattr(node.func, "id", None),
                        getattr(node.func, "attr", None)):
                    found.add(fn.name)
    return found


def test_no_bulk_writer_saves_the_manifest_wholesale():
    """A writer that saves the whole manifest erases every entry written since
    it loaded. No production path calls _save_manifest: the merge, the per-write
    stamp and the adopt lanes' re-stamp append the entries they change to the
    journal, under the lock; only an append folds the journal into the base; and
    every bulk writer goes through _commit_manifest. The adopt re-stamp is
    reached only from a lane that has proved the mirror holds nothing new."""
    for script in ("owncloud_sync.py", "owncloud_backend.py"):
        assert _callers(SCRIPTS / script, "_save_manifest") == set(), script
    assert _callers(SCRIPTS / "owncloud_sync.py", "_append_manifest_changes") == {
        "_commit_manifest", "_adopt_over_mirror"}
    assert _callers(SCRIPTS / "owncloud_sync.py", "_adopt_over_mirror") == {
        "_version_identity_adopt", "_subsumed_queue_adopt"}
    assert _callers(SCRIPTS / "owncloud_backend.py", "_append_manifest_changes") == {
        "_stamp_manifest_baseline"}
    assert _callers(SCRIPTS / "owncloud_sync.py", "_fold_manifest_journal") == {
        "_append_manifest_changes"}
    bulk_writers = {
        "sweep", "pull_continuity", "pull_temp", "materialize_firmware",
        "pull_sweep", "pull_agent_stores"}
    #  brings pull_agent_scheduled on a branch of its own: required where
    # the function is in the file, absent where it is not.
    if "def pull_agent_scheduled(" in (SCRIPTS / "owncloud_sync.py").read_text(encoding="utf-8"):
        bulk_writers.add("pull_agent_scheduled")
    assert _callers(SCRIPTS / "owncloud_sync.py", "_commit_manifest") == bulk_writers
