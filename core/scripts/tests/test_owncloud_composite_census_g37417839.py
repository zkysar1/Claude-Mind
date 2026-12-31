"""The census part of the composite layout (): an aspiration's archived_census leaves the head
for its own content-addressed segment, behind a FIXED marker every process computes the same way.

Pure-Python: no backend, no daemon, no network. The slow path is the reference: every comparison computes it
with OWNCLOUD_COMPOSITE_CACHE_MB=0, so the reference neither reads nor fills a cache.

Coverage:
  1. flag off, the census stays in the head exactly as before: no census segment, no marker, round trip exact
  2. flag on, the census rides in `<asp>/census`, the head carries the fixed marker and no census bytes, the
     joined bytes equal the input, and the manifest entry is present with 0 goals
  3. the marker is FIXED: two fresh interpreter processes cut the same store to the same head bytes
  4. a fresh process joins a census head it never split: the marker is not a per-process secret (the 2026-12-25
     outage's fatal flaw), and the joined bytes match joined_md5
  5. both readers accept both shapes: the census head joins through _join_fast and _join_slow alike, and an
     old-style head (census in the shell, flag off) joins unchanged
  6. the census segment is content-addressed: a changed census cuts a different body and md5; the same census
     twice cuts the same object name
  7. a non-dict census is refused by split, not carried
  8. GC: a census segment object name is a known head object, and a superseded census orphan is collectable
     exactly as a superseded goal segment is
  9. plan_write PUTs the census segment only when the old head does not already name it
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _owncloud_composite as c  # noqa: E402

CENSUS = c.CENSUS_TOKEN
HERE = Path(__file__).resolve().parent.parent


def _dump(rec) -> str:
    return json.dumps(rec, ensure_ascii=True)


def _legacy(records) -> bytes:
    return "".join(_dump(r) + "\n" for r in records).encode("ascii")


def _goal(asp, n):
    return {"id": "g-%s-%d" % (asp, n), "title": "goal %d of %s" % (n, asp), "status": "pending", "description": "x" * 120}


def _aspiration(asp, numbers, census=None):
    """An aspiration record. A census is present only when `census` is not None; an explicit None means the
    record carries no archived_census key at all (the common case: an aspiration with nothing evicted)."""
    goals = sorted((_goal(asp, n) for n in numbers), key=lambda g: g["id"])
    rec = {"id": "asp-%s" % asp, "title": "aspiration %s" % asp, "status": "active", "goals": goals}
    if census is not None:
        rec["archived_census"] = census
    return rec


CENSUS_VALUE = {"by_status": {"completed": 3, "expired": 1, "blocked": 2}}


def _store():
    return [_aspiration("1", [1, 2, 3], census=CENSUS_VALUE),
            _aspiration("2", [1, 2], census={"by_status": {"completed": 9}}),
            _aspiration("3", [1]),  # no census: no marker, no segment
            {"id": "asp-4", "title": "no goals key"}]


def _census_key(asp):
    return "%s/%s" % (asp, CENSUS)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(c.CACHE_ENV, raising=False)
    monkeypatch.delenv(c.PARTS_ENV, raising=False)
    c.clear_caches()
    yield
    c.clear_caches()


def _flag_on(monkeypatch):
    monkeypatch.setenv(c.PARTS_ENV, "segment:" + CENSUS)


def _cache_off(monkeypatch):
    monkeypatch.setenv(c.CACHE_ENV, "0")


# 1. flag off: today's layout, census stays in the head
def test_flag_off_keeps_census_in_head():
    raw = _legacy(_store())
    s = c.split(raw)
    assert not any(key.endswith("/" + CENSUS) for key in s.segments), "flag off cut a census segment"
    assert c._CENSUS_MARKER.encode("ascii") not in s.head, "flag off wrote the marker into the head"
    assert b"by_status" in s.head, "flag off moved census bytes out of the head"
    assert c.join(s.head, s.segments) == raw, "flag off round trip differs"


# 2. flag on: census leaves the head for its own segment
def test_flag_on_moves_census_to_its_segment(monkeypatch):
    _flag_on(monkeypatch)
    raw = _legacy(_store())
    s = c.split(raw)
    head_txt = s.head.decode("ascii")
    assert "by_status" not in head_txt, "flag on left census bytes in the head"
    assert s.head.count(b"composite-census-v1") == 2, "flag on wrote a marker per census-bearing aspiration"
    assert _census_key("asp-1") in s.segments and _census_key("asp-2") in s.segments
    assert _census_key("asp-3") not in s.segments, "absent census cut a segment"
    manifest = json.loads(head_txt)["segments"]
    assert manifest[_census_key("asp-1")]["goals"] == 0, "census manifest entry claims goals"
    assert c.join(s.head, s.segments) == raw, "flag on round trip differs"


# 3. the marker is FIXED: two fresh processes cut the same store to the same head
def test_marker_is_fixed_across_processes(monkeypatch):
    script = (
        "import sys; sys.path.insert(0,%r); import _owncloud_composite as c;"
        "raw=open(sys.argv[1],'rb').read(); s=c.split(raw);"
        "sys.stdout.write(s.head.decode('ascii'))"
    )
    store = HERE / "tests" / "_census_fix_store.jsonl"
    store.write_bytes(_legacy(_store()))
    try:
        env = dict(os.environ, STORAGE_BACKEND="local", **{c.PARTS_ENV: "segment:" + CENSUS})
        env.pop(c.CACHE_ENV, None)
        outs = [subprocess.run([sys.executable, "-c", script % str(HERE), str(store)],
                               capture_output=True, check=True, env=env).stdout for _ in range(2)]
        assert outs[0] == outs[1], "two processes cut different heads: the marker is not fixed"
    finally:
        store.unlink(missing_ok=True)


# 4. a fresh process joins a census head it never split (the marker is not a per-process secret)
def test_fresh_process_joins_census_head(monkeypatch):
    _flag_on(monkeypatch)
    raw = _legacy(_store())
    s = c.split(raw)
    script = (
        "import json,sys; sys.path.insert(0,%r); import _owncloud_composite as c;"
        "head=open(sys.argv[1],'rb').read(); segs=json.loads(open(sys.argv[2],'rb').read());"
        "segs={k:bytes.fromhex(v) for k,v in segs.items()};"
        "out=c.join(head,segs); sys.stdout.write(out.hex())"
    )
    head_path = HERE / "tests" / "_census_fix_head.json"
    seg_path = HERE / "tests" / "_census_fix_segs.json"
    head_path.write_bytes(s.head)
    seg_path.write_text(json.dumps({k: v.hex() for k, v in s.segments.items()}))
    try:
        env = dict(os.environ, STORAGE_BACKEND="local")
        env.pop(c.PARTS_ENV, None)  # the reader does not need the flag; it must accept the shape anyway
        env.pop(c.CACHE_ENV, None)
        got = subprocess.run([sys.executable, "-c", script % str(HERE), str(head_path), str(seg_path)],
                             capture_output=True, check=True, env=env).stdout
        assert bytes.fromhex(got.decode("ascii")) == raw, "a fresh process joined to different bytes"
    finally:
        head_path.unlink(missing_ok=True)
        seg_path.unlink(missing_ok=True)


# 5. both readers accept both shapes
def test_both_readers_accept_both_shapes(monkeypatch):
    _flag_on(monkeypatch)
    raw = _legacy(_store())
    s = c.split(raw)
    assert c.join(s.head, s.segments) == raw, "fast path did not join the census head"
    _cache_off(monkeypatch)
    c.clear_caches()
    assert c.join(s.head, s.segments) == raw, "slow path did not join the census head"
    # an old-style head (census in the shell, flag off) joins unchanged, even where the flag is on for the reader
    monkeypatch.delenv(c.PARTS_ENV, raising=False)
    c.clear_caches()
    s_old = c.split(raw)
    assert _census_key("asp-1") not in s_old.segments, "flag off cut a census segment"
    assert c.join(s_old.head, s_old.segments) == raw, "old-shape head did not join"


# 6. content-addressed: a changed census cuts a different body and md5; the same census cuts the same name
def test_census_is_content_addressed(monkeypatch):
    _flag_on(monkeypatch)
    a = c.split(_legacy([_aspiration("1", [1], census={"by_status": {"completed": 1}})]))
    b = c.split(_legacy([_aspiration("1", [1], census={"by_status": {"completed": 2}})]))
    same = c.split(_legacy([_aspiration("1", [1], census={"by_status": {"completed": 1}})]))
    key = _census_key("asp-1")
    assert a.segments[key] != b.segments[key], "two censuses cut the same body"
    assert a.manifest[key]["md5"] != b.manifest[key]["md5"], "two censuses share an md5"
    assert a.manifest[key]["md5"] == same.manifest[key]["md5"], "the same census cut different md5s"
    assert c.segment_object_name(key, a.manifest[key]["md5"]).endswith(".jsonl")


# 7. a non-dict census is refused, not carried
@pytest.mark.parametrize("bad", [5, "text", [1, 2]])
def test_non_dict_census_is_refused(monkeypatch, bad):
    _flag_on(monkeypatch)
    rec = {"id": "asp-1", "title": "t", "status": "active", "goals": [_goal("1", 1)], "archived_census": bad}
    raw = _legacy([rec])
    with pytest.raises(c.NotSplittable):
        c.split(raw)


# 8. GC: a census segment is a known head object, and a superseded census orphan is collectable
def test_gc_collects_census_orphans(monkeypatch):
    _flag_on(monkeypatch)
    # head_new references census value A; head_old (the current head) references census value B, so A is an orphan
    head_new = c.split(_legacy([_aspiration("1", [1], census={"by_status": {"completed": 1}})]))
    head_old = c.split(_legacy([_aspiration("1", [1], census={"by_status": {"completed": 2}})]))
    orphan_name = c.segment_object_name(_census_key("asp-1"), head_new.manifest[_census_key("asp-1")]["md5"])
    assert orphan_name in c.head_object_names(head_new.head), "census object name not a known head object"
    # the listing must show every segment head_old references (else plan_gc refuses) plus the orphan
    goal_name = c.segment_object_name("asp-1/0", head_old.manifest["asp-1/0"]["md5"])
    old_census_name = c.segment_object_name(_census_key("asp-1"), head_old.manifest[_census_key("asp-1")]["md5"])
    listing = [(goal_name, 0.0, 10), (old_census_name, 0.0, 10), (orphan_name, 0.0, 10)]
    now = 10 * c.GC_GRACE_S
    # pass 1: the orphan is first seen unreferenced; the ledger records when that began
    first = c.plan_gc(listing, head_old.head, {}, now)
    ledger = first.ledger
    assert orphan_name in ledger, "the census orphan was not recorded as unreferenced"
    # pass 2: the orphan has been unreferenced for a full grace window, so it is collectable
    plan = c.plan_gc(listing, head_old.head, ledger, now + c.GC_GRACE_S)
    assert orphan_name in plan.delete, "a superseded census orphan was not collectable: %s" % plan.refused
    assert old_census_name not in plan.delete, "a still-referenced census was collected"
    assert not plan.unknown, "a census object name was reported unknown"


# 9. plan_write PUTs the census segment only when the old head does not already name it
def test_plan_write_puts_census_only_when_unnamed(monkeypatch):
    _flag_on(monkeypatch)
    raw = _legacy(_store())
    first = c.plan_write(None, raw)
    census_name = c.segment_object_name(_census_key("asp-1"), c.split(raw).manifest[_census_key("asp-1")]["md5"])
    assert census_name in first.segments, "plan_write did not PUT the census segment on a fresh write"
    second = c.plan_write(first.head, raw)
    assert census_name not in second.segments, "plan_write re-PUT a census the old head already names"