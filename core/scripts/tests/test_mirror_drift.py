"""mirror_drift: the three-way state of a mirror outside the sweep roots, and the
lossless heal of a stale copy (g-115-9927, g-115-9276; user directive 2026-12-01).

THE INCIDENT THESE PIN. agents/bravo/aspirations.jsonl held 340,623 B locally
against 333,833 B in the store. A git fast-forward had put an older committed
blob on the mirror and left the sync baseline alone, so the file read
BOTH-DIVERGED; the backend refused to overwrite it (no_clobber), the selector
scored the stale snapshot, and nothing walks agents/ to repair it. The local
bytes were byte-identical to a version the store still retained, which is what
makes the repair lossless.

TWO KINDS OF TEST. The POSITIVES show a stale copy is adopted and the selector
then reads the store's bytes. The CONTROLS carry the weight, because this change
writes into a governed mirror: a real local edit must come through untouched
(test_a_real_local_edit_is_never_adopted_over), and with the heal switched off
the very same wedge must still DECLINE (test_with_the_heal_off_the_same_wedge_still_declines),
which proves the heal, not some other path, is what cures it (guard-4166).

HARNESS: the adopt lane's own (moto S3 with versioning, the real OwnCloudBackend,
RUNTIME_DIR in tmp_path), imported rather than copied so the two cannot drift.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.importorskip("moto")

import mirror_drift as md  # noqa: E402
import mirror_health as mh  # noqa: E402
import owncloud_sync as ocs  # noqa: E402
import storage_backend  # noqa: E402
from test_owncloud_version_identity_adopt import (  # noqa: E402,F401
    STAMP, V1, V2, V3, _archive_dir, _baseline, _box, _md5, _receipts, _wedge, cloud)

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

MINE = b'{"swept_at": "an edit the store never held"}\n'


def _stamp(cloud, p, body):
    ocs._save_manifest({cloud["be"]._rel(p): {"mtime": 1, "md5": _md5(body)}})


# ---- inspect_file: the three-way verdict ------------------------------------

def test_a_wedged_mirror_reads_both_diverged(cloud):
    p = _wedge(cloud)
    got = md.inspect_file(cloud["be"], p)
    assert got["state"] == md.BOTH_DIVERGED
    assert got["local_md5"] == _md5(V2) and got["baseline_md5"] == _md5(V1)
    assert got["rel"] == f"world/{STAMP}"


def test_the_other_three_way_states(cloud):
    be = cloud["be"]
    p = _wedge(cloud)                      # local V2, store V3, baseline V1
    _stamp(cloud, p, V2)                   # local is the last reconciled state
    assert md.inspect_file(be, p)["state"] == md.STORE_AHEAD
    p.write_bytes(V3)                      # local now equals the store
    _stamp(cloud, p, V3)
    assert md.inspect_file(be, p)["state"] == md.AGREE
    _stamp(cloud, p, V1)                   # same bytes, stale stamp
    assert md.inspect_file(be, p)["state"] == md.BASELINE_DIFFERS
    p.write_bytes(MINE)                    # a local write the store lacks
    _stamp(cloud, p, V3)
    assert md.inspect_file(be, p)["state"] == md.LOCAL_AHEAD


def test_a_verdict_that_cannot_be_reached_says_why(cloud, monkeypatch):
    be, world = cloud["be"], cloud["world"]
    p = _wedge(cloud)
    assert md.inspect_file(be, world / "never-written.txt")["state"] == md.NO_LOCAL
    only_local = world / "only-local.txt"
    only_local.write_bytes(b"x\n")
    assert md.inspect_file(be, only_local)["state"] == md.NO_STORE
    ocs._save_manifest({})
    assert md.inspect_file(be, p)["state"] == md.NO_BASELINE

    def _unreadable(*a, **k):
        raise OSError("manifest unreadable")
    monkeypatch.setattr(ocs, "_load_manifest_strict", _unreadable)
    got = md.inspect_file(be, p)
    assert got["state"] == md.INDETERMINATE and "manifest unreadable" in got["reason"]


def test_scan_inspects_every_path_in_order(cloud):
    p = _wedge(cloud)
    other = cloud["world"] / "never-written.txt"
    got = md.scan(cloud["be"], [p, other])
    assert [g["state"] for g in got] == [md.BOTH_DIVERGED, md.NO_LOCAL]


# ---- heal_stale_copy ---------------------------------------------------------

def test_a_stale_copy_is_adopted_and_the_old_bytes_are_archived(cloud):
    be = cloud["be"]
    p = _wedge(cloud)
    res = md.heal_stale_copy(be, p)
    assert res["verdict"] == md.HEALED, res
    assert p.read_bytes() == V3, "the mirror must now hold the store's bytes"
    assert _baseline(cloud, p) == _md5(V3)
    assert (_archive_dir() / f"{_md5(V2)}.bin").read_bytes() == V2
    [row] = _receipts()
    assert row["outcome"] == "adopted" and row["local_md5"] == _md5(V2)
    assert md.inspect_file(be, p)["state"] == md.AGREE


def test_a_real_local_edit_is_never_adopted_over(cloud):
    """THE load-bearing control: bytes the store never held are somebody's write."""
    be = cloud["be"]
    p = _wedge(cloud, local=MINE)
    res = md.heal_stale_copy(be, p)
    assert res["verdict"] == md.NOT_APPLICABLE, res
    assert "match no retained" in res["reason"], res
    assert p.read_bytes() == MINE, "a genuine local edit must come through untouched"
    assert _baseline(cloud, p) == _md5(V1)
    assert not (_archive_dir().exists() and list(_archive_dir().glob("*.bin")))


def test_a_dry_run_reports_would_heal_and_changes_nothing(cloud):
    p = _wedge(cloud)
    res = md.heal_stale_copy(cloud["be"], p, dry_run=True)
    assert res["verdict"] == md.WOULD_HEAL, res
    assert p.read_bytes() == V2 and _baseline(cloud, p) == _md5(V1)
    assert _receipts() == []


def test_a_file_that_is_not_both_diverged_is_left_alone(cloud):
    p = _wedge(cloud)
    _stamp(cloud, p, V2)                   # STORE-AHEAD: the ordinary pull's case
    res = md.heal_stale_copy(cloud["be"], p)
    assert res["verdict"] == md.NOT_APPLICABLE and "not both-diverged" in res["reason"]
    assert p.read_bytes() == V2


def test_a_failure_comes_back_as_an_error_never_as_a_raise(cloud, monkeypatch):
    p = _wedge(cloud)

    def _unreadable(*a, **k):
        raise OSError("manifest unreadable")
    # monkeypatch.context(), never a bare undo(): the box fixtures patched through this same
    # monkeypatch instance, and undo() would revert their RUNTIME_DIR and credentials too.
    with monkeypatch.context() as m:
        m.setattr(ocs, "_load_manifest_strict", _unreadable)
        res = md.heal_stale_copy(cloud["be"], p)
    assert res["verdict"] == md.ERROR and "manifest unreadable" in res["reason"]
    assert p.read_bytes() == V2

    def _lane_down(*a, **k):
        raise RuntimeError("lane down")
    with monkeypatch.context() as m:
        m.setattr(ocs, "_version_identity_adopt", _lane_down)
        res = md.heal_stale_copy(cloud["be"], p)
    assert res["verdict"] == md.ERROR and "lane down" in res["reason"]
    assert p.read_bytes() == V2


def test_a_lane_that_reports_success_but_leaves_the_wedge_is_an_error(cloud, monkeypatch):
    """The heal is judged by the state it leaves behind, never by what the lane said."""
    p = _wedge(cloud)
    monkeypatch.setattr(ocs, "_version_identity_adopt", lambda *a, **k: "0" * 32)
    res = md.heal_stale_copy(cloud["be"], p)
    assert res["verdict"] == md.ERROR and res["state"] == md.BOTH_DIVERGED, res
    assert "reported success" in res["reason"], res
    assert p.read_bytes() == V2


def test_a_lane_that_does_not_finish_is_an_error_and_says_so(cloud, monkeypatch):
    p = _wedge(cloud)
    monkeypatch.setattr(ocs, "_version_identity_adopt", lambda *a, **k: None)
    res = md.heal_stale_copy(cloud["be"], p)
    assert res["verdict"] == md.ERROR and "did not finish" in res["reason"], res
    assert p.read_bytes() == V2


# ---- the selector's declined-refresh branch, on the real backend -------------

def test_the_selector_heals_a_stale_copy_and_then_reads_the_store(cloud, monkeypatch, capsys):
    p = _wedge(cloud)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: cloud["be"])
    ok = gs.refresh_aspiration_caches([p])
    err = capsys.readouterr().err
    assert ok is True, err
    assert "HEALED" in err and "DECLINED" not in err, err
    assert p.read_bytes() == V3
    assert not gs._refresh_declined(cloud["be"], p)


def test_the_selector_still_declines_a_real_conflict_and_keeps_local(cloud, monkeypatch, capsys):
    p = _wedge(cloud, local=MINE)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: cloud["be"])
    ok = gs.refresh_aspiration_caches([p])
    err = capsys.readouterr().err
    assert ok is False
    assert "DECLINED" in err and "g-115-9276" in err and str(p) in err, err
    assert "Self-heal not-applicable" in err, err
    assert p.read_bytes() == MINE


def test_with_the_heal_off_the_same_wedge_still_declines(cloud, monkeypatch, capsys):
    """The negative arm of the first selector test: same wedge, heal disabled."""
    p = _wedge(cloud)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: cloud["be"])
    monkeypatch.setattr(md, "heal_stale_copy", lambda *a, **k: {
        "verdict": md.NOT_APPLICABLE, "reason": "heal disabled by the test"})
    ok = gs.refresh_aspiration_caches([p])
    err = capsys.readouterr().err
    assert ok is False and "DECLINED" in err and "HEALED" not in err, err
    assert p.read_bytes() == V2


def test_a_heal_that_raises_cannot_stop_the_selector(cloud, monkeypatch, capsys):
    p = _wedge(cloud)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: cloud["be"])

    def _raises(*a, **k):
        raise RuntimeError("heal exploded")
    monkeypatch.setattr(md, "heal_stale_copy", _raises)
    ok = gs.refresh_aspiration_caches([p])
    err = capsys.readouterr().err
    assert ok is False and "DECLINED" in err and "heal exploded" in err, err


# ---- mirror_health.observe_queues over the real backend ----------------------

def _clock(monkeypatch, *stamps):
    seq = iter(stamps)
    monkeypatch.setattr(mh, "_now_iso", lambda: next(seq))


def test_observing_a_stale_copy_records_it_and_changes_nothing(cloud, monkeypatch):
    p = _wedge(cloud)
    _clock(monkeypatch, "2026-12-01T10:00:00")
    rec = mh.observe_queues(cloud["be"], [p])
    assert rec["observed"] is True, rec
    rel = f"world/{STAMP}"
    assert rec["states"] == {md.BOTH_DIVERGED: 1} and rec["files"] == {rel: md.BOTH_DIVERGED}
    assert rec["diverged"][rel]["stale_copy"] is True and not rec["healed"]
    assert p.read_bytes() == V2 and _baseline(cloud, p) == _md5(V1), "observation is read-only"
    on_disk = json.loads(mh.queue_record_path().read_text(encoding="utf-8"))
    assert on_disk["diverged"][rel]["first_seen"] == "2026-12-01T10:00:00"


def test_a_second_observation_keeps_first_seen_and_the_probe_then_wedges(cloud, monkeypatch):
    p = _wedge(cloud)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    _clock(monkeypatch, "2026-12-01T10:00:00", "2026-12-01T10:12:00")
    mh.observe_queues(cloud["be"], [p])
    rec = mh.observe_queues(cloud["be"], [p])
    d = rec["diverged"][f"world/{STAMP}"]
    assert d["first_seen"] == "2026-12-01T10:00:00" and d["last_seen"] == "2026-12-01T10:12:00"
    v = mh.probe()                                  # no streaks file: the sweep is "not running"
    assert v["verdict"] == "wedged" and list(v["queue_files"]) == [f"world/{STAMP}"], v


def test_heal_adopts_a_stale_copy_and_clears_it_from_the_record(cloud, monkeypatch):
    p = _wedge(cloud)
    _clock(monkeypatch, "2026-12-01T10:00:00")
    rec = mh.observe_queues(cloud["be"], [p], heal=True)
    rel = f"world/{STAMP}"
    assert rec["diverged"] == {} and rel in rec["healed"], rec
    assert rec["states"] == {md.AGREE: 1}
    assert p.read_bytes() == V3 and _baseline(cloud, p) == _md5(V3)


def test_a_real_conflict_is_reported_and_never_healed(cloud, monkeypatch):
    """THE load-bearing control for --heal: bytes the store never held stay put."""
    p = _wedge(cloud, local=MINE)
    _clock(monkeypatch, "2026-12-01T10:00:00")
    rec = mh.observe_queues(cloud["be"], [p], heal=True)
    d = rec["diverged"][f"world/{STAMP}"]
    assert d["stale_copy"] is False and not rec["healed"], rec
    assert p.read_bytes() == MINE and _baseline(cloud, p) == _md5(V1)


def test_a_backend_that_is_not_own_cloud_is_not_observed(tmp_path):
    from types import SimpleNamespace
    rec = mh.observe_queues(SimpleNamespace(name="local"), [tmp_path / "x"])
    assert rec["observed"] is False and "not own-cloud" in rec["reason"]


def test_a_queue_with_no_store_object_is_unobserved_not_diverged(cloud, monkeypatch):
    only_local = cloud["world"] / "only-local.txt"
    only_local.write_bytes(b"x\n")
    _clock(monkeypatch, "2026-12-01T10:00:00")
    rec = mh.observe_queues(cloud["be"], [only_local])
    assert rec["diverged"] == {} and list(rec["unobserved"]) == ["world/only-local.txt"], rec
    assert rec["unobserved"]["world/only-local.txt"].startswith(md.NO_STORE)


def test_a_store_that_hangs_costs_the_budget_and_nothing_more(tmp_path):
    from types import SimpleNamespace
    f = tmp_path / "q.jsonl"
    f.write_bytes(b"x\n")

    def _hang(path):
        time.sleep(3)
    be = SimpleNamespace(name="own-cloud", _rel=lambda p: "agents/x/q.jsonl", stat=_hang)
    t0 = time.time()
    rec = mh.observe_queues(be, [f], budget_s=0.3)
    assert rec["observed"] is False and "timed out" in rec["reason"]
    assert time.time() - t0 < 2.5, "the budget must bound the wait"
