"""Targeted tests for tree-body-presence-audit.py.

Covers the two behaviors the goal's verification checks name:
  1. local-backend no-op (never calls stat())
  2. the 4-way local x remote classification (synced / local_only /
     cache_miss / desync) via a fake remote backend.

Fake backends inject stat() results, so no real store is touched. guard-955:
run under STORAGE_BACKEND=local (the conftest autouse pin covers this; the
fake backends make it moot anyway).
"""
import hashlib
import importlib.util
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

_SCRIPT = Path(__file__).resolve().parents[1] / "tree-body-presence-audit.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("tree_body_presence_audit", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeStat:
    """Truthy stand-in for a present remote object."""


class _FakeRemoteBackend:
    """Remote-synced backend whose stat() returns None (404) for a configured set."""
    name = "own-cloud"

    def __init__(self, absent_paths):
        self._absent = {str(p) for p in absent_paths}

    def stat(self, path):
        if str(path) in self._absent:
            return None
        return _FakeStat()


class _FakeLocalBackend:
    name = "local"

    def stat(self, path):  # pragma: no cover - must never be reached
        raise AssertionError("stat() must never be called on the local backend (no-op expected)")


class _FakeS3Backend(_FakeRemoteBackend):
    """Remote backend that also exposes the S3 surface the orphan scan uses.

    ``remote_registry=None`` makes get_object raise, exercising the degraded
    path where the authoritative registry is unreadable. ``store_bodies`` (name ->
    bytes) gives a listed object a real ETag and a readable body; ``modified``
    (name -> datetime) gives it a LastModified. Names in neither list bare keys,
    the shape the older tests pin.
    """

    def __init__(self, absent_paths, tree_dir, s3_md_names=(), remote_registry=None,
                 store_bodies=None, modified=None):
        super().__init__(absent_paths)
        self._tree_dir = Path(tree_dir)
        self._s3_md = list(s3_md_names)
        self._remote_registry = remote_registry
        self._bodies = dict(store_bodies or {})
        self._modified = dict(modified or {})
        self.bucket = "fake-bucket"
        outer = self

        class _S3:
            @staticmethod
            def get_object(Bucket=None, Key=None):
                name = Key[len("tree/"):]
                if name != "_tree.yaml":
                    if name not in outer._bodies:
                        raise RuntimeError("NoSuchKey")
                    return {"Body": io.BytesIO(outer._bodies[name])}
                if outer._remote_registry is None:
                    raise RuntimeError("AccessDenied")
                return {"Body": io.BytesIO(yaml.safe_dump(outer._remote_registry).encode())}

            @staticmethod
            def list_objects_v2(Bucket=None, Prefix=None, **kw):
                contents = []
                for n in outer._s3_md:
                    obj = {"Key": Prefix + n}
                    if n in outer._bodies:
                        obj["ETag"] = '"%s"' % hashlib.md5(outer._bodies[n]).hexdigest()
                    if n in outer._modified:
                        obj["LastModified"] = outer._modified[n]
                    contents.append(obj)
                return {"Contents": contents, "IsTruncated": False}

        self.s3 = _S3()

    def _s3_key(self, p):
        p = Path(p)
        if p == self._tree_dir:
            return "tree"
        return "tree/" + str(p.relative_to(self._tree_dir)).replace("\\", "/")


def _write_tree(world_dir, nodes):
    """nodes: dict key -> file_field ('world/...' path), None for a no-file node, or a
    full node dict."""
    tree_dir = world_dir / "knowledge" / "tree"
    tree_dir.mkdir(parents=True)
    ndict = {}
    for k, ff in nodes.items():
        ndict[k] = ff if isinstance(ff, dict) else ({"file": ff} if ff else {"parent": "root"})
    (tree_dir / "_tree.yaml").write_text(yaml.safe_dump({"nodes": ndict}))
    return tree_dir


def test_local_backend_is_noop(tmp_path):
    mod = _load_module()
    _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    result = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())
    assert result["local_noop"] is True
    assert result["backend"] == "local"
    assert "counts" not in result  # early return — never classified, never HEADed


def test_four_way_classification(tmp_path):
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {
        "synced_node": "world/knowledge/tree/synced.md",
        "localonly_node": "world/knowledge/tree/localonly.md",
        "cachemiss_node": "world/knowledge/tree/cachemiss.md",
        "desync_node": "world/knowledge/tree/desync.md",
        "root": None,  # no file -> no_file_nodes
    })
    # Local bodies present for synced + localonly; absent for cachemiss + desync.
    (tree_dir / "synced.md").write_text("x")
    (tree_dir / "localonly.md").write_text("x")
    # Remote returns 404 for localonly (never pushed) + desync (absent everywhere).
    backend = _FakeRemoteBackend(absent_paths=[tree_dir / "localonly.md", tree_dir / "desync.md"])

    result = mod.scan(str(tmp_path), str(tmp_path), backend=backend)

    assert result["local_noop"] is False
    c = result["counts"]
    assert c["synced"] == 1
    assert c["local_only"] == 1
    assert c["cache_miss"] == 1
    assert c["desync"] == 1
    assert c["probe_error"] == 0
    assert result["no_file_nodes"] == 1
    assert result["total_with_file"] == 4
    assert {r["key"] for r in result["desync"]} == {"desync_node"}
    assert {r["key"] for r in result["local_only"]} == {"localonly_node"}


def test_probe_error_bucket(tmp_path):
    """A backend whose stat() raises lands the node in probe_error, not a false desync."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")

    class _RaisingBackend:
        name = "own-cloud"

        def stat(self, path):
            raise RuntimeError("transient HEAD failure")

    result = mod.scan(str(tmp_path), str(tmp_path), backend=_RaisingBackend())
    assert result["counts"]["probe_error"] == 1
    assert result["counts"]["desync"] == 0
    assert result["probe_error"][0]["key"] == "n1"


# ── the MIRROR direction: bodies present on a lane, absent from the registry ──


def test_orphan_scan_runs_on_local_backend(tmp_path):
    """The local no-op skips the 4-way scan but NOT the local orphan diff.

    An index-vs-mirror diff needs no remote, so it stays meaningful here;
    s3_unregistered reports None ("not probeable"), never a misleading [].
    """
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")
    (tree_dir / "stray.md").write_text("x")            # genuine orphan
    (tree_dir / ".archive").mkdir()
    (tree_dir / ".archive" / "snap.md").write_text("x")  # deliberately unregistered

    orph = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())["orphans"]
    assert orph["local_unregistered"] == ["stray.md"]
    assert orph["local_unregistered_archived"] == 1     # counted, never a finding
    assert orph["s3_unregistered"] is None
    assert orph["registry_source"] == "local"


def test_stale_local_registry_produces_no_phantom_orphan(tmp_path):
    """A body registered ONLY in the AUTHORITATIVE registry is not an orphan.

    Regression guard for the live 2026-07-26 false positive: under read-through
    caching the mirror's _tree.yaml lags the store, so diffing S3 bodies against
    the LOCAL registry alone reported a newly-registered node as an S3 orphan
    for the ~2min until the mirror caught up.
    """
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"old": "world/knowledge/tree/old.md"})
    (tree_dir / "old.md").write_text("x")
    # The store knows a second node this mirror has not pulled into _tree.yaml yet.
    backend = _FakeS3Backend(
        absent_paths=[], tree_dir=tree_dir,
        s3_md_names=["old.md", "fresh.md"],
        remote_registry={"nodes": {"old": {"file": "world/knowledge/tree/old.md"},
                                   "fresh": {"file": "world/knowledge/tree/fresh.md"}}})

    orph = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]
    assert orph["registry_source"] == "local+remote"
    assert orph["s3_unregistered"] == []   # fresh.md is registered remotely


def test_genuine_s3_orphan_still_detected(tmp_path):
    """Positive control: widening the baseline must not mask real orphans."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")
    backend = _FakeS3Backend(
        absent_paths=[], tree_dir=tree_dir,
        s3_md_names=["n1.md", "ghost.md", ".archive/snap.md"],
        remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"}}})

    orph = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]
    assert orph["s3_unregistered"] == ["ghost.md"]
    assert orph["s3_unregistered_archived"] == 1


def test_orphan_failure_preserves_body_presence_result(tmp_path):
    """An additive-direction failure must NOT discard the completed 4-bucket scan.

    Regression guard for the g-115-3237 fresh-eyes finding: a transient
    list_objects_v2 throttle used to propagate out of scan() and throw away
    every successful HEAD (~1250 on the live tree).
    """
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")

    class _ThrottledListing(_FakeS3Backend):
        def __init__(self, tree_dir):
            super().__init__(absent_paths=[], tree_dir=tree_dir, s3_md_names=["n1.md"],
                             remote_registry={"nodes": {}})
            outer_s3 = self.s3

            class _S3:
                get_object = outer_s3.get_object

                @staticmethod
                def list_objects_v2(**kw):
                    raise RuntimeError("SlowDown: rate exceeded")
            self.s3 = _S3()

    result = mod.scan(str(tmp_path), str(tmp_path), backend=_ThrottledListing(tree_dir))

    assert result["counts"]["synced"] == 1           # primary result SURVIVES
    assert "SlowDown" in result["orphans"]["error"]  # failure recorded, not silent
    # the errored block reading as a finding is covered by
    # test_main_errored_orphan_block_is_not_a_clean_zero


def test_registry_source_carries_the_failure_cause(tmp_path):
    """A degraded registry read must say WHY, not just that it degraded."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")
    backend = _FakeS3Backend(absent_paths=[], tree_dir=tree_dir,
                             s3_md_names=["n1.md"], remote_registry=None)  # get_object raises

    src = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["registry_source"]
    assert src.startswith("local (remote registry unreadable")
    assert "AccessDenied" in src   # the CAUSE reaches the reader


def test_main_errored_orphan_block_is_not_a_clean_zero(monkeypatch):
    """Suppression fails CLOSED: a failed probe must not exit 0 (guard-980/487)."""
    mod = _load_module()
    monkeypatch.setattr(mod, "assert_world_dir", lambda *a, **k: None)
    monkeypatch.setattr(mod, "scan", lambda *a, **k: {
        "backend": "own-cloud", "local_noop": False,
        "counts": {"synced": 9, "local_only": 0, "cache_miss": 0, "desync": 0, "probe_error": 0},
        "desync": [], "local_only": [], "probe_error": [],
        "orphans": {"error": "RuntimeError: SlowDown"}})
    assert mod.main(["--exit-on-findings", "--quiet"]) == 3


def _acct(unaccounted=(), registered_tombstone=(), tombstone=0, receipt=0, archive=0):
    return {"tombstone": tombstone, "receipt": receipt, "archive": archive,
            "unaccounted": list(unaccounted), "fresh_unaccounted": [], "fresh_hours": 48,
            "registered_tombstone": list(registered_tombstone)}


def test_main_exit_code_counts_unaccounted_but_not_archived(monkeypatch):
    """main() exit 3 counts UNACCOUNTED files; archived hits are never findings.

    Covers the exit-code arithmetic itself (the branch a live run exercises but
    no test did): a local-backend run has no 4-way buckets at all, so its orphan
    findings are the only thing that can raise the exit code.
    """
    mod = _load_module()
    monkeypatch.setattr(mod, "assert_world_dir", lambda *a, **k: None)
    orph = {"registry_source": "local", "local_unregistered": ["stray.md"],
            "local_unregistered_archived": 3,
            "s3_unregistered": None, "s3_unregistered_archived": None,
            "accounting": _acct(unaccounted=["stray.md"], archive=3)}
    monkeypatch.setattr(mod, "scan",
                        lambda *a, **k: {"backend": "local", "local_noop": True, "orphans": orph})

    assert mod.main(["--exit-on-findings", "--quiet"]) == 3   # a local run CAN exit 3
    assert mod.main(["--quiet"]) == 0                          # ...only with the flag

    orph["accounting"] = _acct(archive=3)                      # archive-only left
    assert mod.main(["--exit-on-findings", "--quiet"]) == 0    # 3 archived != a finding


def test_main_exit_code_sums_desync_atrisk_and_orphans(monkeypatch):
    """On a remote backend the three finding classes are summed, not shadowed."""
    mod = _load_module()
    monkeypatch.setattr(mod, "assert_world_dir", lambda *a, **k: None)
    result = {"backend": "own-cloud", "local_noop": False,
              "counts": {"synced": 5, "local_only": 0, "cache_miss": 0,
                         "desync": 0, "probe_error": 0},
              "desync": [], "local_only": [], "probe_error": [],
              "orphans": {"registry_source": "local+remote",
                          "local_unregistered": [], "local_unregistered_archived": 0,
                          "s3_unregistered": ["ghost.md"], "s3_unregistered_archived": 2,
                          "accounting": _acct(unaccounted=["ghost.md"], archive=2)}}
    monkeypatch.setattr(mod, "scan", lambda *a, **k: result)
    # orphan-only findings must still trip the exit code (desync/at-risk are 0)
    assert mod.main(["--exit-on-findings", "--quiet"]) == 3

    result["orphans"]["accounting"] = _acct(archive=2)
    assert mod.main(["--exit-on-findings", "--quiet"]) == 0


def test_main_exit_code_follows_accounting_not_the_raw_diff(monkeypatch):
    """Tombstones and receipts fill the raw diff but are accounted, so they are not
    findings; a registered stub is one, and a missing accounting block fails CLOSED."""
    mod = _load_module()
    monkeypatch.setattr(mod, "assert_world_dir", lambda *a, **k: None)
    orph = {"registry_source": "local+remote", "local_unregistered": ["a.md", "R/RECEIPT.md"],
            "local_unregistered_archived": 0, "s3_unregistered": ["a.md", "R/RECEIPT.md"],
            "s3_unregistered_archived": 0,
            "accounting": _acct(tombstone=1, receipt=1)}
    result = {"backend": "own-cloud", "local_noop": False, "orphans_only": True, "orphans": orph}
    monkeypatch.setattr(mod, "scan", lambda *a, **k: result)
    assert mod.main(["--exit-on-findings", "--orphans-only", "--quiet"]) == 0

    orph["accounting"] = _acct(tombstone=1, receipt=1, registered_tombstone=["n1.md"])
    assert mod.main(["--exit-on-findings", "--orphans-only", "--quiet"]) == 3

    del orph["accounting"]                       # never a silent clean zero (guard-980)
    assert mod.main(["--exit-on-findings", "--orphans-only", "--quiet"]) == 3


# ── ACCOUNTING (): location and recorded state, never wording ──

_STUB = ("---\nstatus: retired-tombstone\ncanonical: world/knowledge/tree/n1.md\n---\n"
         "# MOVED - do NOT edit\n")
_LIVE = "---\ntopic: Live node\n---\n# Live node\n\nKnowledge.\n"


def test_accounting_buckets_by_location_and_state(tmp_path):
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text(_LIVE)
    (tree_dir / "twin.md").write_text(_STUB)                          # tombstone
    (tree_dir / "RECEIPT.md").write_text("# receipt\n")               # receipt
    (tree_dir / "s").mkdir()
    (tree_dir / "s" / "x.RECEIPT.md").write_text("# receipt\n")       # receipt
    (tree_dir / ".archive").mkdir()
    (tree_dir / ".archive" / "snap.md").write_text(_LIVE)             # archive
    (tree_dir / "lost.md").write_text(_LIVE)                          # unaccounted
    (tree_dir / "n1.md.bak-g1").write_text(_LIVE)                     # unaccounted (stray)
    (tree_dir / "_summary.json").write_text("{}")                     # index infra

    acct = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert (acct["tombstone"], acct["receipt"], acct["archive"]) == (1, 2, 1)
    assert acct["unaccounted"] == ["lost.md", "n1.md.bak-g1"]
    assert acct["registered_tombstone"] == []


def test_tombstone_wording_in_a_body_is_not_a_tombstone(tmp_path):
    """A live node that DISCUSSES tombstones quotes the marker. Only a front-matter
    key makes a stub, or one quote would hide a lost node as accounted."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {})
    (tree_dir / "about-stubs.md").write_text(
        "---\ntopic: Stub protocol\n---\nA stub carries `status: retired-tombstone`.\n"
        "status: retired-tombstone\n")
    (tree_dir / "no-front-matter.md").write_text("status: retired-tombstone\n")
    acct = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["tombstone"] == 0
    assert acct["unaccounted"] == ["about-stubs.md", "no-front-matter.md"]


def test_registered_stub_is_reported_unless_the_index_records_its_retirement(tmp_path):
    """An index entry whose body is a stub serves the stub to retrieval as current
    knowledge. One whose entry carries `valid_to` is a retired key, kept registered on
    purpose because the index merge re-adds removed keys (g-358-182)."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {
        "n1": "world/knowledge/tree/n1.md",
        "n2": "world/knowledge/tree/n2.md",
        "old": {"file": "world/knowledge/tree/old.md", "valid_to": "2026-09-17T15:58:16"}})
    (tree_dir / "n1.md").write_text(_STUB)
    (tree_dir / "n2.md").write_text(_LIVE)
    (tree_dir / "old.md").write_text(_STUB)
    acct = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["registered_tombstone"] == ["n1.md"]
    assert acct["retired_key"] == 1
    assert acct["unaccounted"] == []


def test_the_store_copy_decides_when_the_local_copy_differs(tmp_path):
    """The mirror is a cache (guard-5930): an ETag mismatch means the store is read."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text(_LIVE)
    (tree_dir / "retired.md").write_text(_LIVE)    # stale local copy of a stub
    (tree_dir / "revived.md").write_text(_STUB)    # stale local stub of a live body
    backend = _FakeS3Backend(
        absent_paths=[], tree_dir=tree_dir,
        s3_md_names=["n1.md", "retired.md", "revived.md", "ghost.md"],
        remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"}}},
        store_bodies={"n1.md": _LIVE.encode(), "retired.md": _STUB.encode(),
                      "revived.md": _LIVE.encode()})
    acct = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["tombstone"] == 1                          # retired.md, per the store
    # ghost.md: listed, no local copy, unreadable from the store -> never accounted
    assert acct["unaccounted"] == ["ghost.md", "revived.md"]


def test_fresh_unaccounted_uses_the_store_write_time(tmp_path):
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {})
    now = datetime.now(timezone.utc)
    backend = _FakeS3Backend(
        absent_paths=[], tree_dir=tree_dir, s3_md_names=["new.md", "old.md"],
        remote_registry={"nodes": {}},
        store_bodies={"new.md": _LIVE.encode(), "old.md": _LIVE.encode()},
        modified={"new.md": now - timedelta(hours=1), "old.md": now - timedelta(hours=100)})
    acct = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["unaccounted"] == ["new.md", "old.md"]
    assert acct["fresh_unaccounted"] == ["new.md"]


def test_orphans_only_skips_the_per_node_head_scan(tmp_path):
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text(_LIVE)

    class _NoHeads(_FakeS3Backend):
        def stat(self, path):
            raise AssertionError("--orphans-only must not HEAD every node")

    backend = _NoHeads(absent_paths=[], tree_dir=tree_dir, s3_md_names=["n1.md"],
                       remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"}}},
                       store_bodies={"n1.md": _LIVE.encode()})
    result = mod.scan(str(tmp_path), str(tmp_path), backend=backend, orphans_only=True)
    assert result["orphans_only"] is True and "counts" not in result
    assert result["orphans"]["accounting"]["unaccounted"] == []


def test_a_file_only_the_long_path_helper_can_probe_still_counts(tmp_path, monkeypatch):
    """guard-507: on Windows past 259 chars a plain is_file() reads False and
    read_bytes() raises although the file is there. On a local backend no store lane
    makes up for it, so a plain probe is a false clean. Simulated by blinding the plain
    calls for one directory while long_path gets the real ones."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"s": "world/knowledge/tree/deep/stub.md"})
    (tree_dir / "deep").mkdir()
    (tree_dir / "deep" / "lost.md").write_text(_LIVE)
    (tree_dir / "deep" / "stub.md").write_text(_STUB)
    real_is_file, real_read = Path.is_file, Path.read_bytes

    def _blind_read(self):
        if self.parent.name == "deep":
            raise FileNotFoundError(2, "simulated MAX_PATH")
        return real_read(self)

    monkeypatch.setattr(Path, "is_file",
                        lambda self: self.parent.name != "deep" and real_is_file(self))
    monkeypatch.setattr(Path, "read_bytes", _blind_read)

    class _LongPath:
        def __init__(self, p):
            self._p = Path(p)

        def is_file(self):
            return real_is_file(self._p)

        def read_bytes(self):
            return real_read(self._p)

        def exists(self):
            return self._p.exists()

        def stat(self):
            return self._p.stat()

    monkeypatch.setattr(mod, "long_path", _LongPath)
    acct = mod.scan(str(tmp_path), str(tmp_path), backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["unaccounted"] == ["deep/lost.md"]
    assert acct["registered_tombstone"] == ["deep/stub.md"]


def test_unreadable_remote_registry_degrades_and_says_so(tmp_path):
    """An unreadable authoritative registry falls back to local and LABELS it."""
    mod = _load_module()
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    (tree_dir / "n1.md").write_text("x")
    backend = _FakeS3Backend(absent_paths=[], tree_dir=tree_dir,
                             s3_md_names=["n1.md"], remote_registry=None)

    orph = mod.scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]
    # Degraded, and SAYS so (the exact cause string is asserted by
    # test_registry_source_carries_the_failure_cause — not duplicated here).
    assert orph["registry_source"].startswith("local (remote registry unreadable")
    # The point of this test: the S3 lane still ENUMERATES on the degraded path
    # rather than erroring out — n1.md is registered locally, so no orphan.
    assert orph["s3_unregistered"] == []
    assert "error" not in orph


# ── REACHABILITY (): what a registered body links, never where a file sits ──

def _reach_fixture(tmp_path, register_n1):
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"} if register_n1 else {})
    (tree_dir / "n1.md").write_text(
        _LIVE + "Archived as [the old copy](.archive/a.md); its receipt is `s/b.RECEIPT.md`; "
        "the cut lives at world/knowledge/tree/deep/c.md.\nA sibling, `d.md` (d.md), is "
        "named by basename only.\n")
    for rel, text in ((".archive/a.md", _LIVE), ("s/b.RECEIPT.md", "# receipt\n"),
                      ("deep/c.md", _LIVE), ("deep/d.md", _LIVE), ("deep/e.md", _LIVE),
                      ("u.md", _LIVE + "See [e](deep/e.md).\n"), ("twin.md", _STUB)):
        (tree_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree_dir / rel).write_text(text)
    return _load_module().scan(str(tmp_path), str(tmp_path),
                               backend=_FakeLocalBackend())["orphans"]["accounting"]


def test_unlinked_is_reachability_not_location(tmp_path):
    """The registered n1 reaches A by a markdown link, B by a backticked relative path and C
    by its path written out. D is named by basename only, and its basename resolves beside
    n1, not in deep/. E is linked only by the unregistered u.md, which retrieval never
    serves. The stub is excluded. Location and reach disagree both ways: archived A is
    reached, unaccounted C is reached, and unaccounted D is not."""
    acct = _reach_fixture(tmp_path, register_n1=True)
    assert (acct["archive"], acct["receipt"], acct["tombstone"]) == (1, 1, 1)
    assert acct["unaccounted"] == ["deep/c.md", "deep/d.md", "deep/e.md", "u.md"]
    assert acct["unlinked"] == ["deep/d.md", "deep/e.md", "u.md"]
    assert acct["link_scan_unreadable"] == 0


def test_unlinked_positive_control_with_the_linking_node_unregistered(tmp_path):
    acct = _reach_fixture(tmp_path, register_n1=False)
    assert acct["unlinked"] == [".archive/a.md", "deep/c.md", "deep/d.md", "deep/e.md",
                                "n1.md", "s/b.RECEIPT.md", "u.md"]


def test_reach_strips_fragments_and_skips_urls_and_paths_out_of_the_tree(tmp_path):
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/sub/n1.md"})
    (tree_dir / "sub").mkdir()
    (tree_dir / "sub" / "n1.md").write_text(
        _LIVE + '[f](../f.md#history) [g](<g.md> "title") [h](https://example.com/h.md) '
        "[o](../../../outside.md) and knowledge/tree/k.md.bak\n")
    for rel in ("f.md", "sub/g.md", "h.md", "k.md"):
        (tree_dir / rel).write_text(_LIVE)
    acct = _load_module().scan(str(tmp_path), str(tmp_path),
                               backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["unlinked"] == ["h.md", "k.md"]


class _UnservedS3(_FakeS3Backend):
    """A store that lists a body with its ETag and then refuses to serve it."""

    def __init__(self, *a, unserved=(), **k):
        super().__init__(*a, **k)
        served = self.s3.get_object

        def get_object(Bucket=None, Key=None):
            if Key[len("tree/"):] in unserved:
                raise RuntimeError("SlowDown")
            return served(Bucket=Bucket, Key=Key)

        self.s3.get_object = get_object


def test_an_unread_registered_body_is_counted_and_an_absent_one_is_not(tmp_path):
    """n1 is in the store and cannot be read, so its link to a.md goes unseen: a false
    alarm, which the ratchet refuses to record, never a false clean. `gone` has no body
    anywhere, so it reaches nothing and leaves nothing unseen."""
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md",
                                      "gone": "world/knowledge/tree/gone.md"})
    (tree_dir / "n1.md").write_text(_LIVE)              # a stale local copy: the store decides
    backend = _UnservedS3(
        absent_paths=[], tree_dir=tree_dir, s3_md_names=["n1.md", "a.md"],
        remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"},
                                   "gone": {"file": "world/knowledge/tree/gone.md"}}},
        store_bodies={"n1.md": (_LIVE + "[a](a.md)\n").encode(), "a.md": _LIVE.encode()},
        unserved={"n1.md"})
    acct = _load_module().scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["link_scan_unreadable"] == 1
    assert acct["unlinked"] == ["a.md"]


def test_unlinked_counts_the_store_s_files_never_a_machine_local_one(tmp_path):
    """The key is MIN-merged across boxes, so it must read the same on each (rb-6062). A
    file only this box holds, such as a machine-local stamp the sync never pushes, stays
    the census's to report."""
    tree_dir = _write_tree(tmp_path, {})
    (tree_dir / "stamp.last-flush").write_text("2026-10-22T13:02:35")
    backend = _FakeS3Backend(absent_paths=[], tree_dir=tree_dir, s3_md_names=["listed.md"],
                             remote_registry={"nodes": {}},
                             store_bodies={"listed.md": _LIVE.encode()})
    acct = _load_module().scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["unaccounted"] == ["listed.md", "stamp.last-flush"]
    assert acct["unlinked"] == ["listed.md"]


def _put_files(tree_dir, files):
    for rel, text in files.items():
        (tree_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree_dir / rel).write_text(text)


def test_unlinked_follows_the_archives_a_registered_body_reaches(tmp_path):
    """A ledger links the rollup that holds its older lines, and the rollup links each cut: a
    reader follows both, so every cut is reached (g-115-15245). cut-1 reaches cut-3 two hops
    down and links back to the rollup, so the closure is transitive and ends on a cycle. The
    receipt reaches the file it describes. x.md is an archive nothing links, the control that
    the closure adds reach and does not accept every archive."""
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    _put_files(tree_dir, {
        "n1.md": _LIVE + "Older lines: [the rollup](.archive/rollup.md); receipt `s/b.RECEIPT.md`.\n",
        ".archive/rollup.md": _LIVE + "Cuts: [one](cut-1.md) and `cut-2.md`.\n",
        ".archive/cut-1.md": _LIVE + "On: [deeper](deeper/cut-3.md); back: [rollup](rollup.md).\n",
        ".archive/cut-2.md": _LIVE,
        ".archive/deeper/cut-3.md": _LIVE,
        "s/b.RECEIPT.md": "# receipt\nMoved: [the file](../.archive/old.md).\n",
        ".archive/old.md": _LIVE,
        ".archive/x.md": _LIVE,
    })
    acct = _load_module().scan(str(tmp_path), str(tmp_path),
                               backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert (acct["archive"], acct["receipt"]) == (6, 1)
    assert acct["unlinked"] == [".archive/x.md"]
    assert acct["link_scan_unreadable"] == 0


def test_only_a_reached_archive_or_receipt_passes_its_links_on(tmp_path):
    """c.md is unaccounted and reached by n1, yet the file it links stays unlinked: an
    unaccounted file is the alarm, so it cannot vouch for another. x.md is an archive no
    registered body reaches, so the file it links stays unlinked as well."""
    tree_dir = _write_tree(tmp_path, {"n1": "world/knowledge/tree/n1.md"})
    _put_files(tree_dir, {
        "n1.md": _LIVE + "See [c](deep/c.md).\n",
        "deep/c.md": _LIVE + "See [e](e.md).\n",
        "deep/e.md": _LIVE,
        ".archive/x.md": _LIVE + "See [y](y.md).\n",
        ".archive/y.md": _LIVE,
    })
    acct = _load_module().scan(str(tmp_path), str(tmp_path),
                               backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["unlinked"] == [".archive/x.md", ".archive/y.md", "deep/e.md"]


def test_a_stub_under_an_archive_is_never_unlinked(tmp_path):
    """A retirement stub holds no knowledge, so it is not listed wherever it sits. One moved
    under .archive/ is still counted as an archive, and an archived live twin stays listed."""
    tree_dir = _write_tree(tmp_path, {})
    _put_files(tree_dir, {".archive/old.tombstone.md": _STUB, ".archive/twin.md": _LIVE})
    acct = _load_module().scan(str(tmp_path), str(tmp_path),
                               backend=_FakeLocalBackend())["orphans"]["accounting"]
    assert acct["archive"] == 2
    assert acct["unlinked"] == [".archive/twin.md"]


def test_the_closure_follows_the_store_s_archives_never_a_machine_local_one(tmp_path):
    """Only a file the store lists passes its links on, so the count reads the same on every
    box (rb-6062). n1 reaches a (in the store) and local (on this disk only). a leads to c,
    and local leads to b: b stays unlinked, because a box without that file would not reach it."""
    tree_dir = _write_tree(tmp_path, {})
    _put_files(tree_dir, {".archive/local.md": _LIVE + "See [b](b.md).\n"})
    backend = _FakeS3Backend(
        absent_paths=[], tree_dir=tree_dir,
        s3_md_names=["n1.md", ".archive/a.md", ".archive/b.md", ".archive/c.md"],
        remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"}}},
        store_bodies={"n1.md": (_LIVE + "[a](.archive/a.md) [local](.archive/local.md)\n").encode(),
                      ".archive/a.md": (_LIVE + "[c](c.md)\n").encode(),
                      ".archive/b.md": _LIVE.encode(), ".archive/c.md": _LIVE.encode()})
    acct = _load_module().scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["unlinked"] == [".archive/b.md"]


def test_an_unread_archive_in_the_closure_is_counted_and_an_unread_stub_candidate_is_kept(tmp_path):
    """The rollup is listed and cannot be served, so the cut it links goes unseen: a false
    alarm the ratchet refuses to record, never a false clean. lost.md is unreached and
    unreadable, so it is not followed (not counted) and is not known to be a stub (kept)."""
    tree_dir = _write_tree(tmp_path, {})
    backend = _UnservedS3(
        absent_paths=[], tree_dir=tree_dir,
        s3_md_names=["n1.md", ".archive/rollup.md", ".archive/cut.md", ".archive/lost.md"],
        remote_registry={"nodes": {"n1": {"file": "world/knowledge/tree/n1.md"}}},
        store_bodies={"n1.md": (_LIVE + "[r](.archive/rollup.md)\n").encode(),
                      ".archive/rollup.md": (_LIVE + "[c](cut.md)\n").encode(),
                      ".archive/cut.md": _LIVE.encode(), ".archive/lost.md": _STUB.encode()},
        unserved={".archive/rollup.md", ".archive/lost.md"})
    acct = _load_module().scan(str(tmp_path), str(tmp_path), backend=backend)["orphans"]["accounting"]
    assert acct["link_scan_unreadable"] == 1
    assert acct["unlinked"] == [".archive/cut.md", ".archive/lost.md"]
