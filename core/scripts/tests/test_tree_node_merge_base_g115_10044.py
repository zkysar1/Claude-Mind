"""The last-reconciled snapshot that gives a both-diverged tree node a merge BASE
(g-115-10044): capture, resolve, sweep backfill, and the backend's capture
pre-filter.

The two-box convergence proof is test_tree_node_merge_base_two_box_g115_10044.py
(it needs moto). Nothing here needs a cloud: the snapshot store is a directory
under the machine-local runtime dir, and every property below is about WHICH bytes
it will ever hand back. The one that carries the feature is that a snapshot is
returned only when its bytes hash to the md5 that names them. A stale, torn or
tampered blob is then "no base", which is the base-less union and so exactly the
behavior before g-115-10044, and never a wrong base. A base NEWER than the bytes
being merged is the one wrong answer the three-way merge cannot detect for itself:
it reads the peer's edit as already in the base and keeps the older text.
"""
import hashlib
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

pytest.importorskip("boto3")  # owncloud_backend imports it at module scope
import owncloud_backend as ocb  # noqa: E402
import owncloud_sync as ocs  # noqa: E402

REL = "world/knowledge/tree/system/g10044-unit-node.md"
V1 = b"# Node\n\n## Alpha\nalpha v1\n"
V2 = b"# Node\n\n## Alpha\nalpha v2\n"


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


@pytest.fixture(autouse=True)
def _runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_owncloud_rt"))


def _blobs(rel: str = REL) -> list:
    d = ocs._merge_base_dir(rel)
    return sorted(p.name for p in d.glob("*.base")) if d.is_dir() else []


def _node_file(tmp_path: Path, body: bytes, *, tree: bool = True,
               name: str = "n.md") -> Path:
    """A real file at a path the merge registry does (tree) or does not (not tree)
    route to the base-taking tree-node handler."""
    d = tmp_path / "world" / ("knowledge/tree/system" if tree else "conventions")
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_bytes(body)
    return f


# ---------------------------------------------------- capture and resolve --------
def test_capture_then_resolve_returns_the_exact_bytes():
    assert ocs._merge_base_capture(REL, V1) is True
    assert ocs._merge_base_resolve(REL, _md5(V1)) == V1


def test_capture_is_idempotent_and_leaves_an_intact_blob_alone():
    assert ocs._merge_base_capture(REL, V1) is True
    blob = ocs._merge_base_dir(REL) / f"{_md5(V1)}.base"
    before = blob.stat().st_mtime_ns
    assert ocs._merge_base_capture(REL, V1) is False
    assert blob.stat().st_mtime_ns == before, "an intact blob was rewritten"


def test_a_new_capture_replaces_the_old_so_a_path_holds_exactly_one_blob():
    # The store is bounded by the NUMBER OF NODES, never by their history.
    ocs._merge_base_capture(REL, V1)
    ocs._merge_base_capture(REL, V2)
    assert _blobs() == [f"{_md5(V2)}.base"]
    assert ocs._merge_base_resolve(REL, _md5(V1)) is None
    assert ocs._merge_base_resolve(REL, _md5(V2)) == V2


def test_resolve_refuses_bytes_that_do_not_hash_to_the_md5_that_names_them():
    ocs._merge_base_capture(REL, V1)
    blob = ocs._merge_base_dir(REL) / f"{_md5(V1)}.base"
    assert ocs._merge_base_resolve(REL, _md5(V1)) == V1, "positive control"
    blob.write_bytes(b"a torn or tampered blob")
    assert ocs._merge_base_resolve(REL, _md5(V1)) is None
    # A capture of the same bytes REPAIRS it, rather than trusting the file name.
    assert ocs._merge_base_capture(REL, V1) is True
    assert ocs._merge_base_resolve(REL, _md5(V1)) == V1


def test_resolve_is_none_for_a_path_never_captured_a_wrong_md5_and_a_missing_blob():
    assert ocs._merge_base_resolve(REL, _md5(V1)) is None
    ocs._merge_base_capture(REL, V1)
    assert ocs._merge_base_resolve(REL, _md5(V2)) is None, "a different version"
    assert ocs._merge_base_resolve("world/knowledge/tree/other.md", _md5(V1)) is None
    (ocs._merge_base_dir(REL) / f"{_md5(V1)}.base").unlink()
    assert ocs._merge_base_resolve(REL, _md5(V1)) is None


def test_the_directory_is_a_digest_so_no_path_character_reaches_the_filesystem():
    odd = "world/knowledge/tree/a b/ünï ../x.md"
    ocs._merge_base_capture(odd, V1)
    ocs._merge_base_capture(REL, V2)
    d_odd, d_rel = ocs._merge_base_dir(odd), ocs._merge_base_dir(REL)
    assert d_odd != d_rel
    assert d_odd.name == hashlib.sha1(odd.encode("utf-8")).hexdigest()
    assert ocs._merge_base_resolve(odd, _md5(V1)) == V1
    assert ocs._merge_base_resolve(REL, _md5(V2)) == V2
    assert ocs._merge_base_resolve(odd, _md5(V2)) is None, "paths must not alias"


def test_the_store_is_machine_local_under_the_runtime_dir(tmp_path):
    ocs._merge_base_capture(REL, V1)
    root = tmp_path / "_owncloud_rt" / ocs._MERGE_BASE_DIRNAME
    assert ocs._merge_base_dir(REL).parent == root
    assert list(root.rglob("*.base")), "no blob under the runtime dir"


# ------------------------------------------------------------ sweep backfill ----
def test_backfill_snapshots_a_node_whose_file_still_hashes_to_its_baseline(tmp_path):
    f = _node_file(tmp_path, V1)
    stats: dict = {}
    ocs._merge_base_backfill(f, REL, _md5(V1), stats)
    assert stats.get("merge_base_captured") == 1, stats
    assert ocs._merge_base_resolve(REL, _md5(V1)) == V1
    ocs._merge_base_backfill(f, REL, _md5(V1), stats)
    assert stats.get("merge_base_captured") == 1, "a held snapshot is not retaken"


def test_backfill_needs_the_file_to_still_hash_to_the_baseline(tmp_path):
    # The file moved on since the baseline was stamped, so its bytes are NOT the
    # last-reconciled ones; the next stamp captures them. Snapshotting them under
    # the old md5 would be a wrong base.
    f = _node_file(tmp_path, V2)
    stats: dict = {}
    ocs._merge_base_backfill(f, REL, _md5(V1), stats)
    assert "merge_base_captured" not in stats and _blobs() == []


def test_backfill_skips_whatever_cannot_take_a_base(tmp_path):
    tree_file = _node_file(tmp_path, V1)
    other_md = _node_file(tmp_path, V1, tree=False)
    stats: dict = {}
    ocs._merge_base_backfill(tree_file, "world/knowledge/tree/system/n.yaml",
                             _md5(V1), stats)                     # not a .md key
    ocs._merge_base_backfill(other_md, "world/conventions/n.md",
                             _md5(V1), stats)                     # no base-taking handler
    ocs._merge_base_backfill(tree_file, REL, None, stats)         # no baseline md5
    assert stats == {} and _blobs() == []
    # POSITIVE CONTROL: the same file with a real baseline md5 IS captured.
    ocs._merge_base_backfill(tree_file, REL, _md5(V1), stats)
    assert stats.get("merge_base_captured") == 1


def test_backfill_is_capped_per_sweep_and_counts_what_it_deferred(tmp_path):
    f = _node_file(tmp_path, V1)
    stats = {"merge_base_captured": ocs._MERGE_BASE_BACKFILL_CAP}
    ocs._merge_base_backfill(f, REL, _md5(V1), stats)
    assert stats["merge_base_deferred"] == 1
    assert stats["merge_base_captured"] == ocs._MERGE_BASE_BACKFILL_CAP
    assert _blobs() == [], "the cap must stop the write, not only the count"


def test_backfill_fails_open_and_counts_the_failure(tmp_path, monkeypatch):
    f = _node_file(tmp_path, V1)

    def boom(rel, body):
        raise OSError("disk full")

    monkeypatch.setattr(ocs, "_merge_base_capture", boom)
    stats: dict = {}
    ocs._merge_base_backfill(f, REL, _md5(V1), stats)      # must not raise
    assert stats.get("merge_base_errors") == 1
    assert stats["last_merge_base_error"].startswith("OSError")


# ------------------------------------- the backend's capture at a baseline stamp --
class _Be:
    """Just enough backend for OwnCloudBackend._capture_merge_base: it asks the
    backend only for the manifest key of the path."""

    def _rel(self, path):
        return REL


def _capture(path, body):
    return ocb.OwnCloudBackend._capture_merge_base(_Be(), path, body)


def test_the_backend_captures_for_a_base_taking_store_only(tmp_path):
    _capture(_node_file(tmp_path, V1, tree=False), V1)
    assert _blobs() == [], "a .md store with no base-taking handler keeps none"
    _capture(tmp_path / "meta" / "n.yaml", V1)
    assert _blobs() == [], "a non-markdown path keeps none"
    _capture(_node_file(tmp_path, V1), V1)                 # POSITIVE CONTROL
    assert _blobs() == [f"{_md5(V1)}.base"]


def test_the_markdown_pre_filter_runs_before_the_handler_lookup(tmp_path, monkeypatch):
    # The lookup imports coordination_merge (~110 ms once per process), and a stamp
    # runs for every governed write, so a non-markdown path must skip it.
    looked = []
    monkeypatch.setattr(ocb, "_coordination_merge_handler",
                        lambda p: looked.append(str(p)))
    _capture(tmp_path / "meta" / "n.yaml", V1)
    assert looked == []
    _capture(_node_file(tmp_path, V1), V1)
    assert len(looked) == 1


def test_a_capture_failure_never_raises_into_the_stamp(tmp_path, monkeypatch):
    # It runs inside _stamp_manifest_baseline's try: an exception there would void
    # the stamp, and a missed snapshot only costs the base-less union.
    def boom(rel, body):
        raise OSError("disk full")

    monkeypatch.setattr(ocs, "_merge_base_capture", boom)
    assert _capture(_node_file(tmp_path, V1), V1) is None
    assert _blobs() == []
