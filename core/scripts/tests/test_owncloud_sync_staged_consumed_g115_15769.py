"""A consumed staged-WM unit is never pushed back ().

A reducer drain tombstones a unit (<unit>-wm.consumed, written to the store) and then deletes its
triple, but every other box keeps its mirror copy, and "store absent -> new local content -> push"
brings the unit back (g-115-11724: 113 units, 267 MB). owncloud_sync._sync_one now withholds the
push of a store-absent triple file whose unit has that tombstone. The g-115-11713 rule (manifest
baseline == local bytes, multi-machine) cannot cover a box with no baseline, a single machine, or
the single-file lane, which passes none; this rule needs none of them.

Each rule has a control that pushes when the rule is absent, so a check that blocked everything
could not pass. The tombstone is written by the REAL producer (body-merge._mark_consumed) and read
by the REAL sync lane, so a drift in the name on either side turns the first test red.

Daemon-safe: a recording fake backend over tmp dirs.

Run:
  STORAGE_BACKEND=local python -m pytest \
      core/scripts/tests/test_owncloud_sync_staged_consumed_g115_15769.py -q
"""
import hashlib
import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
os.environ["STORAGE_BACKEND"] = "local"  # guard-955: pin before anything resolves a backend

import owncloud_sync as ocs  # noqa: E402
import _deletion_record as dr  # noqa: E402
from storage_backend import FileStat  # noqa: E402


def _load(mod_name, filename):
    """Load a hyphen-named CLI module by path (the house idiom)."""
    spec = importlib.util.spec_from_file_location(mod_name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


bm = _load("body_manifest_g115_15769", "body-manifest.py")
bmerge = _load("body_merge_g115_15769", "body-merge.py")

UNIT = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
STALE = b"a staged Body WM the reducer already merged\n"
TRIPLE = ("-wm.yaml", "-wm-baseline.yaml", "-wm.hash")


def _md5(b):
    return hashlib.md5(b).hexdigest()


class Backend:
    """The store as a dict keyed by str(path); local files are real files."""

    def __init__(self, world, meta):
        self._roots = [(world, "world"), (meta, "meta")]
        self.s3, self.puts, self.fail_stat = {}, [], set()

    def stat(self, path):
        if str(path) in self.fail_stat:
            raise OSError("store unreachable")
        b = self.s3.get(str(path))
        return None if b is None else FileStat(version='"' + _md5(b) + '"', size=len(b),
                                                mtime_ns=0)

    def mirror_put(self, path, content, *, expected_version=None, local_is_source=False):
        self.s3[str(path)] = content
        self.puts.append(str(path))

    def write_bytes(self, path, data):  # what body-merge._mark_consumed writes the tombstone with
        self.s3[str(path)] = data


@pytest.fixture()
def box(tmp_path, monkeypatch):
    for var in ("MACHINE_MULTI", "OWNERSHIP_STALE_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(ocs, "_SWEEP_STATS_LOG", tmp_path / "sweep-stats.jsonl")
    monkeypatch.setattr(dr, "_CACHE", {"key": None, "rows": {}})
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    return world, meta, Backend(world, meta)


def _file(root, rel, data=STALE):
    p = root.joinpath(*rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _staged(world, name, data=STALE):
    return _file(world, f"body-staged-wm/alpha/{name}", data)


def _consume(be, world, unit=UNIT):
    """The reducer's half, by the real producer: the tombstone lands in the store."""
    bmerge._mark_consumed(be, world / "body-staged-wm" / "alpha", unit)


def _tomb(p, unit=UNIT):
    return str(p.with_name(unit + "-wm.consumed"))


def _sync(be, p, dry_run=False, **kw):
    stats = {"would_push": 0, "pushed": 0, "push_paths": [], "conflicts": 0, "in_sync": 0}
    ocs._sync_one(be, p, dry_run=dry_run, stats=stats, **kw)
    return stats


# --- the rule -----------------------------------------------------------------
@pytest.mark.parametrize("suffix", TRIPLE)
def test_a_consumed_units_triple_file_is_not_pushed(box, suffix):
    world, _, be = box
    _consume(be, world)
    p = _staged(world, UNIT + suffix)
    st = _sync(be, p)
    assert be.puts == [], "a consumed unit must not be re-uploaded"
    assert st["deletion_staged_consumed_withheld"] == 1
    assert st["deletion_staged_consumed_withheld_paths"] == [str(p)]
    assert p.exists(), "the push lane never drops a file"


@pytest.mark.parametrize("suffix", TRIPLE)
def test_control_the_same_file_pushes_when_the_store_holds_no_tombstone(box, suffix):
    world, _, be = box
    p = _staged(world, UNIT + suffix)
    st = _sync(be, p)
    assert be.puts == [str(p)]
    assert "deletion_staged_consumed_withheld" not in st


def test_control_another_units_tombstone_does_not_withhold(box):
    world, _, be = box
    _consume(be, world, unit=OTHER)
    p = _staged(world, UNIT + "-wm.yaml")
    _sync(be, p)
    assert be.puts == [str(p)]


def test_control_the_evictions_archive_is_not_a_triple_file(box):
    """A drain leaves the archive in the store as the durable copy, so an unpushed one is real."""
    world, _, be = box
    _consume(be, world)
    p = _staged(world, UNIT + "-capture-evictions-archive.jsonl")
    _sync(be, p)
    assert be.puts == [str(p)]


@pytest.mark.parametrize("where", ["world/other-dir/alpha", "meta/body-staged-wm/alpha",
                                   "world/body-staged-wm", "world/body-staged-wm/alpha/deeper"])
def test_control_only_the_staged_dir_of_the_world_root_is_governed(box, where):
    world, meta, be = box
    root = meta if where.startswith("meta/") else world
    p = _file(root, where.split("/", 1)[1] + "/" + UNIT + "-wm.yaml")
    be.s3[_tomb(p)] = b"a tombstone this path shape must not honour\n"
    _sync(be, p)
    assert be.puts == [str(p)]


def test_control_a_name_that_is_only_a_suffix_names_no_unit(box):
    world, _, be = box
    p = _staged(world, "-wm.yaml")
    be.s3[_tomb(p, unit="")] = b"x\n"
    _sync(be, p)
    assert be.puts == [str(p)]


def test_a_store_that_still_holds_the_file_is_not_judged_by_the_tombstone(box):
    world, _, be = box
    _consume(be, world)
    p = _staged(world, UNIT + "-wm.yaml")
    be.s3[str(p)] = STALE
    st = _sync(be, p)
    assert st["in_sync"] == 1 and be.puts == []
    assert "deletion_staged_consumed_withheld" not in st
    be.s3[str(p)] = b"store bytes that differ from the local copy\n"   # diverged, not absent
    assert "deletion_staged_consumed_withheld" not in _sync(be, p)


# --- what the baseline rule cannot cover ---------------------------------------
@pytest.mark.parametrize("baseline,multi", [(None, True), (None, False), ("equal", False),
                                            ("older", True)])
def test_it_needs_no_baseline_and_no_second_machine(box, baseline, multi):
    world, _, be = box
    _consume(be, world)
    p = _staged(world, UNIT + "-wm.yaml")
    base = {None: None, "equal": _md5(STALE), "older": _md5(b"older bytes")}[baseline]
    st = _sync(be, p, baseline_md5=base, multi_machine=multi)
    assert be.puts == [] and st["deletion_staged_consumed_withheld"] == 1
    assert "deletion_peer_withheld" not in st


def test_the_single_file_lane_withholds_too(box):
    world, _, be = box
    _consume(be, world)
    p = _staged(world, UNIT + "-wm.yaml")
    out = {}
    assert ocs.sync_file(be, p, dry_run=False, stats_out=out) == 0
    assert be.puts == [] and out["deletion_staged_consumed_withheld"] == 1


def test_a_dry_run_counts_the_withhold(box):
    world, _, be = box
    p = _staged(world, UNIT + "-wm.yaml")
    assert _sync(be, p, dry_run=True)["would_push"] == 1, "control: nothing records it yet"
    _consume(be, world)
    st = _sync(be, p, dry_run=True)
    assert st["would_push"] == 0 and st["deletion_staged_consumed_withheld"] == 1


# --- the failure direction ------------------------------------------------------
def test_a_failed_tombstone_stat_pushes_nothing_and_is_counted(box):
    world, _, be = box
    p = _staged(world, UNIT + "-wm.yaml")
    be.fail_stat.add(_tomb(p))
    st = _sync(be, p)
    assert be.puts == [] and st["errors"] == 1
    assert st["error_paths"][0]["phase"] == "push-stat"
    assert st["error_paths"][0]["path"] == str(p) and p.exists()
    be.fail_stat.clear()                              # the next sweep asks again
    _sync(be, p)
    assert be.puts == [str(p)]


# --- the wiring -------------------------------------------------------------------
def test_the_sweep_summary_names_the_counter(box):
    world, _, be = box
    _consume(be, world)
    st = _sync(be, _staged(world, UNIT + "-wm.yaml"))
    assert "deletion-staged-consumed-withheld 1" in dr.summary(st)


def test_the_names_mirror_the_producer_and_the_reducer():
    assert ocs._STAGED_WM_DIRNAME == bm._WORLD_STAGED_DIRNAME
    assert set(ocs._STAGED_TRIPLE_SUFFIXES) == {bm._STAGED_WM_SUFFIX, bm._STAGED_BASELINE_SUFFIX,
                                                bm._STAGED_HASH_SUFFIX}
    assert ocs._STAGED_CONSUMED_SUFFIX == bm._STAGED_CONSUMED_SUFFIX
    assert ocs._STAGED_CONSUMED_SUFFIX == bmerge._STAGED_CONSUMED_SUFFIX
