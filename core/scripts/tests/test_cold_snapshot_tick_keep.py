"""Keep-the-newest-N-and-the-first-of-each-month prune of cold-snapshot-tick.py
(owner rules 2026-12-12, g-353-13713).

Hermetic: a fake S3 client. The properties pinned here are the ones a wrong prune
would break silently: only this lane's snapshot files go, the newest N stay, the first
snapshot to land in each calendar month stays for good, the order is the store's
clock, and a run that is not the newest (or a listing that fails) deletes nothing.
"""
import datetime as dt
import importlib.util
import json
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TICK = _load("cold_snapshot_tick_keep", "cold-snapshot-tick.py")
BASE = "cust/test-env/cold-snapshots/"


class _FakeS3:
    def __init__(self, objects, fail_list=False):
        self.objects = dict(objects)          # key -> LastModified
        self.deleted = []
        self.fail_list = fail_list

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        s3 = self

        class _Pages:
            def paginate(self, Bucket, Prefix):
                if s3.fail_list:
                    raise RuntimeError("AccessDenied")
                keys = sorted(k for k in s3.objects if k.startswith(Prefix))
                half = len(keys) // 2
                for chunk in (keys[:half], keys[half:]):   # two pages
                    yield {"Contents": [{"Key": k, "LastModified": s3.objects[k]}
                                        for k in chunk]}
        return _Pages()

    def delete_object(self, Bucket, Key):
        self.deleted.append(Key)
        self.objects.pop(Key, None)
        return {"DeleteMarker": True}


class _Backend:
    env_id = "test-env"
    bucket = "b"

    def __init__(self, s3):
        self.s3 = s3

    def _customer_prefix(self):
        return "cust/"


def _t(day, hour=12, month=12):
    return dt.datetime(2026, month, day, hour, 0, tzinfo=dt.timezone.utc)


def _snap(objs, stamp, when, base=BASE, archive="world-meta.tar.gz"):
    objs[f"{base}{stamp}/{archive}"] = when
    objs[f"{base}{stamp}/receipt.json"] = when


def _six():
    """December's first snapshot (the month keeper) plus days 8 to 12."""
    objs = {}
    _snap(objs, "2026-12-01T12-00-00", _t(1))
    for d in range(8, 13):
        _snap(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    objs[BASE + "_last-run.json"] = _t(12)
    objs[BASE + "local/cc-02/2026-12-01T00-00-00/machine-local.tar.gz"] = _t(1)
    objs[BASE + "_probe/x.txt"] = _t(1)
    return objs


def _new(stamp, base=BASE, archive="world-meta.tar.gz"):
    return f"{base}{stamp}/{archive}"


def test_keeps_newest_three_and_deletes_only_snapshot_files():
    s3 = _FakeS3(_six())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert out["skipped"] is None
    assert out["kept"] == ["2026-12-10T12-00-00", "2026-12-11T12-00-00", "2026-12-12T12-00-00"]
    assert out["monthly"] == {"2026-12": "2026-12-01T12-00-00"}
    assert out["pruned"] == ["2026-12-08T12-00-00", "2026-12-09T12-00-00"]
    assert BASE + "2026-12-01T12-00-00/world-meta.tar.gz" in s3.objects
    assert sorted(s3.deleted) == sorted(
        f"{BASE}2026-12-0{d}T12-00-00/{n}" for d in (8, 9)
        for n in ("world-meta.tar.gz", "receipt.json"))
    assert out["deleted_keys"] == 4
    # the marker, another lane's archive and a non-stamp prefix are never touched
    for k in ("_last-run.json", "local/cc-02/2026-12-01T00-00-00/machine-local.tar.gz",
              "_probe/x.txt"):
        assert BASE + k in s3.objects


def test_order_is_the_store_clock_not_the_stamp_text():
    # a box whose clock is behind writes a stamp that sorts first but landed last
    objs = {}
    _snap(objs, "2026-12-01T12-00-00", _t(1))         # the month keeper
    _snap(objs, "2026-12-10T12-00-00", _t(10))
    _snap(objs, "2026-12-11T12-00-00", _t(11))
    _snap(objs, "2026-12-12T10-00-00", _t(12, 10))
    _snap(objs, "2026-12-12T05-00-00", _t(12, 13))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T05-00-00"), 3)
    assert out["pruned"] == ["2026-12-10T12-00-00"]
    assert out["kept"][-1] == "2026-12-12T05-00-00"


def test_refuses_when_a_newer_snapshot_exists():
    s3 = _FakeS3(_six())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-11T12-00-00"), 3)
    assert out["pruned"] == [] and s3.deleted == []
    assert "newer" in out["skipped"]


def test_fewer_snapshots_than_keep_deletes_nothing():
    objs = {}
    _snap(objs, "2026-12-11T12-00-00", _t(11))
    _snap(objs, "2026-12-12T12-00-00", _t(12))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert out["pruned"] == [] and s3.deleted == []
    assert out["kept"] == ["2026-12-11T12-00-00", "2026-12-12T12-00-00"]


def test_keep_below_one_disables_the_prune():
    s3 = _FakeS3(_six())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 0)
    assert s3.deleted == [] and "disabled" in out["skipped"]


def test_a_failed_listing_prunes_nothing():
    s3 = _FakeS3(_six(), fail_list=True)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert s3.deleted == [] and "listing failed" in out["skipped"]


def test_a_new_key_outside_the_lane_prunes_nothing():
    s3 = _FakeS3(_six())
    for bad in (None, "", "other/2026-12-12T12-00-00/world-meta.tar.gz",
                BASE + "not-a-stamp/world-meta.tar.gz"):
        out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet", bad, 3)
        assert out["pruned"] == [] and out["skipped"]
    assert s3.deleted == []


def test_an_unexpected_file_under_an_old_stamp_is_left():
    objs = _six()
    objs[BASE + "2026-12-08T12-00-00/notes.txt"] = _t(8)
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert BASE + "2026-12-08T12-00-00/notes.txt" in s3.objects
    assert out["left"] == ["2026-12-08T12-00-00/notes.txt"]


def test_local_lane_prunes_only_this_box(monkeypatch):
    import cold_snapshot as cs
    monkeypatch.setattr(cs, "box_name", lambda: "cc-02")
    mine, theirs = BASE + "local/cc-02/", BASE + "local/cc-03/"
    objs = {}
    for d in (1, 8, 9, 10, 11, 12):
        _snap(objs, f"2026-12-{d:02d}T12-00-00", _t(d), base=mine, archive="machine-local.tar.gz")
    for d in (8, 9):
        _snap(objs, f"2026-12-{d:02d}T12-00-00", _t(d), base=theirs, archive="machine-local.tar.gz")
    _snap(objs, "2026-12-07T12-00-00", _t(7))          # a fleet snapshot, never this lane's
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "local",
                                   _new("2026-12-12T12-00-00", base=mine,
                                        archive="machine-local.tar.gz"), 3)
    assert out["pruned"] == ["2026-12-08T12-00-00", "2026-12-09T12-00-00"]
    assert out["monthly"] == {"2026-12": "2026-12-01T12-00-00"}
    assert all(k.startswith(mine) for k in s3.deleted) and len(s3.deleted) == 4
    assert theirs + "2026-12-08T12-00-00/machine-local.tar.gz" in s3.objects
    assert BASE + "2026-12-07T12-00-00/world-meta.tar.gz" in s3.objects


def test_keep_count_reads_the_env(monkeypatch):
    monkeypatch.delenv("COLD_SNAPSHOT_KEEP", raising=False)
    assert TICK._keep_count() == 3
    for raw, want in (("1", 1), ("0", 0), ("x", 3), (" 5 ", 5)):
        monkeypatch.setenv("COLD_SNAPSHOT_KEEP", raw)
        assert TICK._keep_count() == want


def _run_with(monkeypatch, verdict):
    s3 = _FakeS3(_six())
    backend = _Backend(s3)
    payload = {"verdict": verdict, "archive_key": _new("2026-12-12T12-00-00"),
               "receipt_key": BASE + "2026-12-12T12-00-00/receipt.json", "files": 1}
    monkeypatch.setattr(TICK.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
        stdout=json.dumps(payload), stderr="", returncode=0 if verdict == "ok" else 1))
    monkeypatch.setattr(TICK, "_transcripts_leg", lambda: {
        "verdict": "ok", "ok": True, "detail": "", "copied": 0, "copied_gib": 0})
    monkeypatch.setattr(TICK, "_backend", lambda: backend)
    markers = []
    monkeypatch.setattr(TICK, "_write_marker", lambda b, k, p: markers.append(p))
    monkeypatch.setattr(TICK, "_file_investigate", lambda *a, **k: {})
    monkeypatch.delenv("COLD_SNAPSHOT_KEEP", raising=False)
    TICK.do_run(types.SimpleNamespace(prefix="cold-snapshots", lane="fleet"))
    return s3, markers


def test_do_run_prunes_after_a_verified_run(monkeypatch):
    s3, markers = _run_with(monkeypatch, "ok")
    assert len(s3.deleted) == 4
    assert markers[-1]["prune"]["pruned"] == ["2026-12-08T12-00-00", "2026-12-09T12-00-00"]


def test_do_run_never_prunes_after_a_failed_run(monkeypatch):
    s3, markers = _run_with(monkeypatch, "size-mismatch")
    assert s3.deleted == []
    assert markers[-1]["prune"] is None


def test_the_first_snapshot_of_every_month_is_kept_for_good():
    # the one-time backfill: months already stored keep their first snapshot only
    objs, stamps = {}, [
        ("2026-07-31T17-25-36", _t(31, 17, 7)), ("2026-07-31T17-45-21", _t(31, 18, 7)),
        ("2026-07-31T17-57-33", _t(31, 19, 7)), ("2026-08-06T18-35-53", _t(6, 18, 8)),
        ("2026-08-09T07-10-00", _t(9, 7, 8)), ("2026-09-06T14-04-05", _t(6, 14, 9)),
        ("2026-09-13T14-07-14", _t(13, 14, 9)), ("2026-10-01T16-22-00", _t(1, 16, 10)),
        ("2026-10-02T16-48-14", _t(2, 16, 10)), ("2026-11-01T06-07-17", _t(1, 6, 11)),
        ("2026-11-02T06-28-55", _t(2, 6, 11)), ("2026-12-01T21-48-10", _t(1, 21)),
        ("2026-12-04T23-54-17", _t(4, 23)), ("2026-12-10T01-42-29", _t(10, 1)),
        ("2026-12-11T13-15-02", _t(11, 13)), ("2026-12-12T13-42-56", _t(12, 14))]
    for stamp, when in stamps:
        _snap(objs, stamp, when)
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T13-42-56"), 3)
    assert out["monthly"] == {
        "2026-07": "2026-07-31T17-25-36", "2026-08": "2026-08-06T18-35-53",
        "2026-09": "2026-09-06T14-04-05", "2026-10": "2026-10-01T16-22-00",
        "2026-11": "2026-11-01T06-07-17", "2026-12": "2026-12-01T21-48-10"}
    assert out["kept"] == ["2026-12-10T01-42-29", "2026-12-11T13-15-02", "2026-12-12T13-42-56"]
    assert out["pruned"] == ["2026-07-31T17-45-21", "2026-07-31T17-57-33", "2026-08-09T07-10-00",
                             "2026-09-13T14-07-14", "2026-10-02T16-48-14", "2026-11-02T06-28-55",
                             "2026-12-04T23-54-17"]
    left = sorted({k[len(BASE):].split("/")[0] for k in s3.objects})
    assert left == sorted(list(out["monthly"].values()) + out["kept"])


def test_the_month_keeper_is_the_first_to_land_not_the_lowest_stamp():
    objs = {}
    _snap(objs, "2026-11-20T00-00-00", _t(2, month=11))     # landed first in November
    _snap(objs, "2026-11-05T00-00-00", _t(25, month=11))    # a box clock behind, landed late
    for d in (10, 11, 12):
        _snap(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert out["monthly"]["2026-11"] == "2026-11-20T00-00-00"
    assert out["pruned"] == ["2026-11-05T00-00-00"]


def test_month_keepers_survive_every_later_run():
    s3 = _FakeS3(_six())
    TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                             _new("2026-12-12T12-00-00"), 3)
    for d in (13, 14, 15):
        _snap(s3.objects, f"2026-12-{d:02d}T12-00-00", _t(d))
        out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                       _new(f"2026-12-{d:02d}T12-00-00"), 3)
        assert out["monthly"] == {"2026-12": "2026-12-01T12-00-00"}
    _snap(s3.objects, "2027-01-01T00-30-00", dt.datetime(2027, 1, 1, 1, 0, tzinfo=dt.timezone.utc))
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2027-01-01T00-30-00"), 3)
    assert out["monthly"] == {"2026-12": "2026-12-01T12-00-00", "2027-01": "2027-01-01T00-30-00"}
    left = sorted({k[len(BASE):].split("/")[0] for k in s3.objects
                   if k[len(BASE):][:4] in ("2026", "2027")})
    assert left == ["2026-12-01T12-00-00", "2026-12-14T12-00-00", "2026-12-15T12-00-00",
                    "2027-01-01T00-30-00"]


# ---- a failed run is not a backup (research desk 2026-12-12) ----------------------
# cold_snapshot.py writes started.json before the archive and verified.json only once
# the run's verdict is ok, so the listing alone tells a failed (or died) run from a
# good one. A stamp with neither marker predates them and counts as good, as before.

def _good(objs, stamp, when, **kw):
    _snap(objs, stamp, when, **kw)
    base = kw.get("base", BASE)
    objs[f"{base}{stamp}/started.json"] = when
    objs[f"{base}{stamp}/verified.json"] = when


def _failed(objs, stamp, when, **kw):
    _snap(objs, stamp, when, **kw)
    objs[f"{kw.get('base', BASE)}{stamp}/started.json"] = when


def _desk_case():
    """The desk's rerun: failed Nov 1, good Nov 2, good Dec 1 to 3, failed Dec 4 and 5, good Dec 6."""
    objs = {}
    _failed(objs, "2026-11-01T12-00-00", _t(1, month=11))
    _good(objs, "2026-11-02T12-00-00", _t(2, month=11))
    for d in (1, 2, 3):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    for d in (4, 5):
        _failed(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    _good(objs, "2026-12-06T12-00-00", _t(6))
    return objs


def test_failed_runs_do_not_count_toward_the_newest_kept():
    s3 = _FakeS3(_desk_case())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-06T12-00-00"), 3)
    assert out["skipped"] is None
    assert out["kept"] == ["2026-12-02T12-00-00", "2026-12-03T12-00-00", "2026-12-06T12-00-00"]
    for stamp in ("2026-12-02T12-00-00", "2026-12-03T12-00-00", "2026-12-06T12-00-00"):
        assert BASE + stamp + "/world-meta.tar.gz" in s3.objects


def test_a_months_keeper_is_its_first_good_run_not_a_failed_one():
    s3 = _FakeS3(_desk_case())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-06T12-00-00"), 3)
    assert out["monthly"] == {"2026-11": "2026-11-02T12-00-00", "2026-12": "2026-12-01T12-00-00"}
    assert BASE + "2026-11-02T12-00-00/world-meta.tar.gz" in s3.objects


def test_a_failed_run_goes_only_once_keep_good_runs_landed_after_it():
    s3 = _FakeS3(_desk_case())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-06T12-00-00"), 3)
    # Nov 1 has five good runs after it; Dec 4 and 5 only one, so they wait
    assert out["pruned"] == ["2026-11-01T12-00-00"]
    assert out["unverified"] == ["2026-11-01T12-00-00", "2026-12-04T12-00-00", "2026-12-05T12-00-00"]
    assert sorted(s3.deleted) == sorted(BASE + "2026-11-01T12-00-00/" + n
                                        for n in ("world-meta.tar.gz", "receipt.json", "started.json"))


def test_a_pruned_good_run_takes_its_markers_with_it():
    objs = {}
    for d in (1, 8, 9, 10, 11, 12):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-12T12-00-00"), 3)
    assert out["pruned"] == ["2026-12-08T12-00-00", "2026-12-09T12-00-00"]
    assert out["left"] == [] and out["deleted_keys"] == 8


# ---- a month whose every run warned still keeps a copy (owner's task, 2026-12-18) --
# A run whose archive landed whole but whose verdict was degraded writes degraded.json
# instead of verified.json. It is not a clean backup, so it never counts toward the
# newest kept and never beats a clean run for its month; but a month with no clean run
# keeps its newest warning run for good, rather than losing every copy.

def _warned(objs, stamp, when, **kw):
    _failed(objs, stamp, when, **kw)
    objs[f"{kw.get('base', BASE)}{stamp}/degraded.json"] = when


def _warning_month():
    """November: three runs, all landed with a warning. December: good runs 1 to 3."""
    objs = {}
    for d in (5, 15, 25):
        _warned(objs, f"2026-11-{d:02d}T12-00-00", _t(d, month=11))
    for d in (1, 2, 3):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    return objs


def test_a_month_with_only_warning_runs_keeps_its_newest_for_good():
    s3 = _FakeS3(_warning_month())
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-03T12-00-00"), 3)
    assert out["monthly"] == {"2026-11": "2026-11-25T12-00-00", "2026-12": "2026-12-01T12-00-00"}
    assert out["monthly_from_warning"] == ["2026-11"]
    assert out["pruned"] == ["2026-11-05T12-00-00", "2026-11-15T12-00-00"]
    for name in ("world-meta.tar.gz", "receipt.json", "started.json", "degraded.json"):
        assert BASE + "2026-11-25T12-00-00/" + name in s3.objects
        assert BASE + "2026-11-05T12-00-00/" + name not in s3.objects   # markers go too
    # and it stays through every later run
    for d in range(4, 20):
        _good(s3.objects, f"2026-12-{d:02d}T12-00-00", _t(d))
        out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                       _new(f"2026-12-{d:02d}T12-00-00"), 3)
        assert out["monthly"]["2026-11"] == "2026-11-25T12-00-00"
    assert BASE + "2026-11-25T12-00-00/world-meta.tar.gz" in s3.objects


def test_a_warning_run_never_stands_for_a_month_that_has_a_clean_run():
    objs = {}
    _warned(objs, "2026-12-01T12-00-00", _t(1))
    for d in (2, 3, 4, 5):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-05T12-00-00"), 3)
    assert out["monthly"] == {"2026-12": "2026-12-02T12-00-00"}
    assert out["monthly_from_warning"] == []
    assert out["kept"] == ["2026-12-03T12-00-00", "2026-12-04T12-00-00", "2026-12-05T12-00-00"]
    assert "2026-12-01T12-00-00" in out["pruned"]


def test_a_warning_run_does_not_count_toward_the_newest_kept():
    objs = {}
    for d in (1, 2):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    _warned(objs, "2026-12-03T12-00-00", _t(3))
    _good(objs, "2026-12-04T12-00-00", _t(4))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-04T12-00-00"), 3)
    assert out["kept"] == ["2026-12-01T12-00-00", "2026-12-02T12-00-00", "2026-12-04T12-00-00"]
    assert out["unverified"] == ["2026-12-03T12-00-00"]


def test_a_month_of_broken_runs_still_keeps_nothing():
    # started.json alone means the archive did not land whole (or the run died):
    # that is no backup, so the fallback does not keep it
    objs = {}
    for d in (5, 15, 25):
        _failed(objs, f"2026-11-{d:02d}T12-00-00", _t(d, month=11))
    for d in (1, 2, 3):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d))
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "fleet",
                                   _new("2026-12-03T12-00-00"), 3)
    assert "2026-11" not in out["monthly"] and out["monthly_from_warning"] == []
    assert out["pruned"] == ["2026-11-05T12-00-00", "2026-11-15T12-00-00", "2026-11-25T12-00-00"]


def test_the_local_lane_keeps_a_warning_month_too(monkeypatch):
    import cold_snapshot as cs
    monkeypatch.setattr(cs, "box_name", lambda: "cc-01")
    base = BASE + "local/cc-01/"
    objs = {}
    for d in (5, 25):
        _warned(objs, f"2026-11-{d:02d}T12-00-00", _t(d, month=11),
                base=base, archive="machine-local.tar.gz")
    for d in (1, 2, 3):
        _good(objs, f"2026-12-{d:02d}T12-00-00", _t(d), base=base, archive="machine-local.tar.gz")
    s3 = _FakeS3(objs)
    out = TICK.prune_old_snapshots(_Backend(s3), "cold-snapshots", "local",
                                   _new("2026-12-03T12-00-00", base=base,
                                        archive="machine-local.tar.gz"), 3)
    assert out["monthly"]["2026-11"] == "2026-11-25T12-00-00"
    assert out["pruned"] == ["2026-11-05T12-00-00"]
