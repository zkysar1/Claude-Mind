"""A deleted date segment stays deleted, and its expiry survives a resurrection ().

Two halves, each with a control that pushes or aborts when the rule is absent, so a check
that blocked everything could not pass:
  1. owncloud_sync._sync_one withholds the push of a store-absent file when this box's
     manifest baseline equals its local bytes on a multi-machine setup (a peer deleted it);
     no baseline, an edited file, a single machine, or WITHHOLD_PEER_DELETES=False still push.
  2. The gate-firings expiry and the board retention no longer abort a whole run when an
     archive target already exists because a segment came back.
"""
import hashlib
import importlib.util
import json
import os
import pathlib
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
os.environ["STORAGE_BACKEND"] = "local"  # guard-955: pin before anything resolves a backend

import owncloud_sync as ocs  # noqa: E402
import _deletion_record as dr  # noqa: E402
from storage_backend import FileStat  # noqa: E402


def _load(stem, fname):
    spec = importlib.util.spec_from_file_location(stem, _SCRIPTS / fname)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


expire = _load("gate_firings_segments_expire_g11713", "gate-firings-segments-expire.py")
board = _load("board_segments_retain_g11713", "board-segments-retain.py")


def _md5(b):
    return hashlib.md5(b).hexdigest()


# --- 1. the push lane ---------------------------------------------------------
class Backend:
    def __init__(self, world, meta):
        self._roots = [(world, "world"), (meta, "meta")]
        self.s3, self.puts = {}, []

    def stat(self, path):
        b = self.s3.get(str(path))
        return None if b is None else FileStat(version='"' + _md5(b) + '"', size=len(b),
                                                mtime_ns=0)

    def mirror_put(self, path, content, *, expected_version=None, local_is_source=False):
        self.s3[str(path)] = content
        self.puts.append(str(path))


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
    seg = meta / "gate-firings-2026-08-18.jsonl"
    seg.write_bytes(b'{"gate":"old"}\n')
    return Backend(world, meta), seg


def _sync(be, seg, **kw):
    stats = {"would_push": 0, "pushed": 0, "push_paths": [], "conflicts": 0,
             "in_sync": 0}
    ocs._sync_one(be, seg, dry_run=False, stats=stats, **kw)
    return stats


def test_store_absent_with_baseline_equal_to_local_is_a_peer_delete(box):
    be, seg = box
    st = _sync(be, seg, baseline_md5=_md5(seg.read_bytes()), multi_machine=True)
    assert be.puts == [], "a peer-deleted segment must not be re-uploaded"
    assert st["deletion_peer_withheld"] == 1
    assert st["deletion_peer_withheld_paths"] == [str(seg)]
    assert seg.exists(), "the box's own copy stays: its own expiry removes it"


def test_control_no_baseline_still_pushes(box):
    be, seg = box
    _sync(be, seg, baseline_md5=None, multi_machine=True)
    assert be.puts == [str(seg)], "first bootstrap keeps pushing (rb-1512)"


def test_control_an_edited_file_still_pushes(box):
    be, seg = box
    _sync(be, seg, baseline_md5=_md5(b"older bytes"), multi_machine=True)
    assert be.puts == [str(seg)], "local != baseline is new local content"


def test_control_single_machine_still_pushes(box):
    be, seg = box
    _sync(be, seg, baseline_md5=_md5(seg.read_bytes()), multi_machine=False)
    assert be.puts == [str(seg)], "a single machine has no peer to have deleted it"


def test_control_the_switch_off_restores_the_old_rule(box, monkeypatch):
    be, seg = box
    monkeypatch.setattr(ocs, "WITHHOLD_PEER_DELETES", False)
    _sync(be, seg, baseline_md5=_md5(seg.read_bytes()), multi_machine=True)
    assert be.puts == [str(seg)]


def test_a_store_that_still_holds_the_object_is_unaffected(box):
    be, seg = box
    be.s3[str(seg)] = seg.read_bytes()
    st = _sync(be, seg, baseline_md5=_md5(seg.read_bytes()), multi_machine=True)
    assert st["in_sync"] == 1 and be.puts == []
    assert "deletion_peer_withheld" not in st


# --- 2. the expiry survives a resurrection ----------------------------------
def _hygiene(tmp, days=40):
    p = tmp / "store-hygiene.yaml"
    p.write_text("stores:\n  - path: " + expire._G5_PATH_KEY + "\n    enabled: true\n"
                 "    mode: cap\n    retention_days: " + str(days) + "\n", encoding="utf-8")
    return p


def _expire(tmp, meta, arch, capsys):
    rc = expire.main(["--meta-dir", str(meta), "--hygiene", str(_hygiene(tmp)),
                      "--today", "2026-09-21", "--apply", "--archive-dir", str(arch)])
    return rc, json.loads(capsys.readouterr().out)


def test_expiry_survives_a_resurrected_segment_and_says_so(tmp_path, capsys):
    meta = tmp_path / "meta"
    meta.mkdir()
    arch = tmp_path / "gy"
    a = meta / "gate-firings-2026-07-01.jsonl"
    b = meta / "gate-firings-2026-07-02.jsonl"
    a.write_bytes(b'{"g":"a"}\n')
    b.write_bytes(b'{"g":"b"}\n')
    arch.mkdir()
    (arch / a.name).write_bytes(a.read_bytes())          # the earlier run archived it identically
    (arch / b.name).write_bytes(b'{"g":"b-original"}\n')  # ...and the copy that came back differs
    rc, rep = _expire(tmp_path, meta, arch, capsys)
    assert rc == 0 and rep["action"] == "deleted", rep
    assert sorted(rep["deleted"]) == [a.name, b.name]
    assert not a.exists() and not b.exists()
    assert sorted(rep["resurrected"]) == [a.name, b.name]
    assert (arch / b.name).read_bytes() == b'{"g":"b-original"}\n', "never overwritten"
    beside = [p for p in arch.iterdir() if p.name.startswith(b.name + ".resurrected-")]
    assert len(beside) == 1 and beside[0].read_bytes() == b'{"g":"b"}\n'
    assert "RESURRECTED" in (arch / "RECEIPT.md").read_text(encoding="utf-8")


def test_control_a_first_run_reports_no_resurrection(tmp_path, capsys):
    meta = tmp_path / "meta"
    meta.mkdir()
    s = meta / "gate-firings-2026-07-01.jsonl"
    s.write_bytes(b'{"g":"a"}\n')
    rc, rep = _expire(tmp_path, meta, tmp_path / "gy", capsys)
    assert rc == 0 and rep["resurrected"] == [] and not s.exists()
    assert "RESURRECTED" not in (tmp_path / "gy" / "RECEIPT.md").read_text(encoding="utf-8")


# --- 3. the board twin --------------------------------------------------------
def test_board_cold_copy_lands_a_differing_copy_beside_the_named_one(tmp_path):
    arch = tmp_path / "cold"
    arch.mkdir()
    (arch / "seg.jsonl").write_bytes(b"original\n")
    row = board.cold_copy("seg.jsonl", b"rewritten\n", arch)
    assert (arch / "seg.jsonl").read_bytes() == b"original\n"
    assert pathlib.Path(row["copied_to"]).name.startswith("seg.jsonl.resurrected-")
    assert pathlib.Path(row["copied_to"]).read_bytes() == b"rewritten\n"
    again = board.cold_copy("seg.jsonl", b"rewritten\n", arch)  # a re-run reuses it
    assert again["copied_to"] == row["copied_to"]


def test_board_cold_copy_identical_bytes_are_reused(tmp_path):
    arch = tmp_path / "cold"
    arch.mkdir()
    (arch / "seg.jsonl").write_bytes(b"same\n")
    row = board.cold_copy("seg.jsonl", b"same\n", arch)
    assert pathlib.Path(row["copied_to"]).name == "seg.jsonl"
