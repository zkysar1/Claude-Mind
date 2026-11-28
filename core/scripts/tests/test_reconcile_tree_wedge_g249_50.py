"""reconcile_tree_wedge: the one-command class-(a) wedge repair ().

The hand recipe (guard-4778, rb-9443, rb-10220, rb-12984) as one process. The two cases the
goal names are pinned first: an S3-ADOPT case lands, and a true UNION is REFUSED and left
byte-for-byte alone (nothing written, nothing archived). Around them: the lossless
version-identity adopt, the fenced LOCAL_WINS push (and its re-classification when a peer moves
the store mid-repair), the stale-side refusal (guard-4949), the duplicate front-matter refusal
(guard-4401), the class-(b) refusal, dry-run as the default, and the streak-cleared exit.

Harness: moto S3 with versioning and the real OwnCloudBackend (the version-identity adopt test's
own fixtures); the flush is injected, because the real one needs the daemon.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.importorskip("moto")

import owncloud_sync as ocs  # noqa: E402
import reconcile_tree_wedge as rtw  # noqa: E402
from owncloud_backend import ConflictError  # noqa: E402
from test_owncloud_version_identity_adopt import (  # noqa: E402,F401  (fixtures are used by name)
    BUCKET, NODE, STAMP, V3, _box, _wedge, cloud)


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _node(*body, last_updated="2026-11-01T00:00:00", extra_fm=()) -> bytes:
    fm = [f"last_updated: {last_updated}", *extra_fm]
    return ("---\n" + "\n".join(fm) + "\n---\n" + "\n".join(body) + "\n").encode()


BASE = _node("## A", "alpha")
AHEAD = _node("## A", "alpha", "beta")            # BASE plus one inserted line


def _noflush():
    return {"flush": "injected"}


def _put(cloud, p, body: bytes):
    cloud["s3"].put_object(Bucket=BUCKET, Key=cloud["be"]._s3_key(p), Body=body)


def _store(cloud, p) -> bytes:
    return cloud["be"].read_authoritative_bytes(p)


def _archive_files():
    d = ocs._runtime_dir() / ocs._ADOPT_ARCHIVE_DIRNAME
    return sorted(d.glob("*.bin")) if d.exists() else []


def _diverge(cloud, rel, local: bytes, store: bytes) -> Path:
    """A class-(a) path whose mirror holds `local` while the store's current object is `store`,
    with `local` never having been a store version (so version identity cannot apply)."""
    be = cloud["be"]
    p = cloud["world"] / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    be.write_bytes(p, b"seed\n")
    _put(cloud, p, store)
    p.write_bytes(local)
    return p


# ---------------------------------------------------------------- pure classifier

def test_subsequence_is_order_preserving_and_strict_about_missing_lines():
    assert rtw.is_subsequence([b"a", b"c"], [b"a", b"b", b"c"])
    assert not rtw.is_subsequence([b"c", b"a"], [b"a", b"b", b"c"])
    assert not rtw.is_subsequence([b"a", b"z"], [b"a", b"b", b"c"])
    assert rtw.is_subsequence([], [b"a"])


def test_classifier_verdicts():
    assert rtw.classify_content(BASE, BASE)[0] == "IN_SYNC"
    assert rtw.classify_content(BASE, AHEAD)[0] == "ADOPT"            # local is the stale subset
    assert rtw.classify_content(AHEAD, BASE)[0] == "LOCAL_WINS"       # store is the subset
    both = rtw.classify_content(_node("## A", "alpha", "mine"), _node("## A", "alpha", "theirs"))
    assert both[0] == "UNION"


def test_a_local_older_than_the_store_is_never_pushed_even_when_the_store_is_a_subset():
    """guard-4949: 'local has content the store lacks' can mean the store RESOLVED and REMOVED it."""
    stale = _node("## A", "alpha", "open item", last_updated="2026-07-29T00:00:00")
    fresh = _node("## A", "alpha", last_updated="2026-11-20T00:00:00")
    # the front-matter lines differ, so containment already fails: same refusal, and it names UNION
    assert rtw.classify_content(stale, fresh)[0] == "UNION"
    # and with equal front matter the store-is-a-subset case needs last_updated on BOTH sides
    no_stamp = b"## A\nalpha\nextra\n"
    assert rtw.classify_content(no_stamp, b"## A\nalpha\n")[0] == "UNION"
    assert "unmeasured" in rtw.classify_content(no_stamp, b"## A\nalpha\n")[1]


def test_a_push_that_would_carry_a_duplicate_front_matter_key_is_refused():
    """guard-4401: YAML keeps one `source:` and silently drops the other."""
    dup = _node("## A", "alpha", "beta", extra_fm=("source: one", "source: two"))
    store = _node("## A", "alpha", extra_fm=("source: one", "source: two"))
    assert rtw.front_matter_duplicates(dup) == ["source"]
    v, why = rtw.classify_content(dup, store)
    assert v == "UNION" and "duplicate front-matter" in why


# ---------------------------------------------------------------- the two named cases

def test_s3_adopt_case_lands_with_the_stale_local_archived(cloud):
    p = _diverge(cloud, NODE, BASE, AHEAD)

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["verdict"] == "ADOPT" and rep["applied"] is True and rep["exit"] == rtw.EXIT_OK
    assert p.read_bytes() == AHEAD, "local must end byte-equal to the store"
    assert _store(cloud, p) == AHEAD
    assert [f.name for f in _archive_files()] == [f"{_md5(BASE)}.bin"], "the overwritten local is archived"
    assert (_archive_files()[0].read_bytes()) == BASE
    receipts = (ocs._runtime_dir() / ocs._ADOPT_ARCHIVE_DIRNAME / "RECEIPT.jsonl").read_text().splitlines()
    assert json.loads(receipts[-1])["verdict"] == "ADOPT"


def test_a_true_union_is_refused_and_nothing_is_touched(cloud):
    local = _node("## A", "alpha", "mine only")
    store = _node("## A", "alpha", "theirs only")
    p = _diverge(cloud, NODE, local, store)

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["verdict"] == "UNION" and rep["exit"] == rtw.EXIT_HAND
    assert rep["diff"]["local_only_lines"] == 1 and rep["diff"]["store_only_lines"] == 1
    assert p.read_bytes() == local, "local must be byte-unchanged"
    assert _store(cloud, p) == store, "the store must be byte-unchanged"
    assert _archive_files() == [], "a refused union archives nothing and writes nothing"


# ---------------------------------------------------------------- the other routes

def test_version_identity_adopt_is_taken_when_containment_fails(cloud):
    """rb-12984: the owner rewrote lines in place, so there is no containment, but local equals a
    RETAINED store version: lossless adopt through the sweep's own predicate."""
    p = _wedge(cloud, rel=NODE)

    dry = rtw.repair_one(cloud["be"], p, apply=False, flush=_noflush)
    assert dry["verdict"] == "ADOPT_VERSION" and dry["applied"] is False
    assert p.read_bytes() != V3, "dry-run writes nothing"

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)
    assert rep["verdict"] == "ADOPT_VERSION" and rep["applied"] is True
    assert p.read_bytes() == V3


def test_local_wins_pushes_through_the_fence_and_archives_the_overwritten_store_bytes(cloud):
    p = _diverge(cloud, NODE, AHEAD, BASE)

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["verdict"] == "LOCAL_WINS" and rep["applied"] is True and rep["exit"] == rtw.EXIT_OK
    assert _store(cloud, p) == AHEAD and p.read_bytes() == AHEAD
    assert (ocs._runtime_dir() / ocs._ADOPT_ARCHIVE_DIRNAME / f"{_md5(BASE)}.bin").read_bytes() == BASE


def test_a_peer_write_under_the_fence_re_classifies_and_is_never_clobbered(cloud):
    """The fence raises ConflictError; the retry re-reads the store, finds a line local lacks, and
    stops as a UNION instead of pushing over the peer."""
    p = _diverge(cloud, NODE, AHEAD, BASE)
    peer = _node("## A", "alpha", "peer line")
    be = cloud["be"]
    real = be.mirror_put

    def raced(path, content, **kw):
        _put(cloud, p, peer)                 # the peer lands between our stat and our put
        raise ConflictError("If-Match lost")

    be.mirror_put = raced
    try:
        rep = rtw.repair_one(be, p, apply=True, flush=_noflush)
    finally:
        be.mirror_put = real

    assert rep["verdict"] == "UNION" and rep["exit"] == rtw.EXIT_HAND
    assert _store(cloud, p) == peer, "the peer's bytes must survive"
    assert p.read_bytes() == AHEAD, "local is untouched"


def test_a_class_b_path_is_refused_to_the_two_sweep_lane(cloud):
    p = _wedge(cloud, rel=STAMP)

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["verdict"] == "NOT_CLASS_A" and rep["exit"] == rtw.EXIT_NOT_APPLICABLE
    assert "reconcile-owncloud-conflicts" in rep["reason"]


def test_dry_run_is_the_default_posture_of_repair_one_without_apply(cloud):
    p = _diverge(cloud, NODE, BASE, AHEAD)

    rep = rtw.repair_one(cloud["be"], p, apply=False, flush=_noflush)

    assert rep["verdict"] == "ADOPT" and rep["applied"] is False and rep["exit"] == rtw.EXIT_OK
    assert p.read_bytes() == BASE and _archive_files() == []


def test_in_sync_is_a_noop(cloud):
    p = _diverge(cloud, NODE, BASE, BASE)

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["verdict"] == "IN_SYNC" and rep["exit"] == rtw.EXIT_OK and _archive_files() == []


# ---------------------------------------------------------------- the streak-cleared confirmation

def test_the_repair_fails_loudly_when_the_streak_survives_the_flush(cloud):
    p = _diverge(cloud, NODE, BASE, AHEAD)
    ocs._conflict_streaks_path().parent.mkdir(parents=True, exist_ok=True)
    ocs._conflict_streaks_path().write_text(json.dumps({str(p): 7}), encoding="utf-8")

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=_noflush)

    assert rep["applied"] is True and rep["streak_cleared"] is False and rep["exit"] == rtw.EXIT_FAILED


def test_the_repair_reports_cleared_when_the_flush_empties_the_streak_map(cloud):
    p = _diverge(cloud, NODE, BASE, AHEAD)
    ocs._conflict_streaks_path().parent.mkdir(parents=True, exist_ok=True)
    ocs._conflict_streaks_path().write_text(json.dumps({str(p): 7}), encoding="utf-8")

    def flush():
        ocs._conflict_streaks_path().write_text("{}", encoding="utf-8")
        return {"flush": "cleared"}

    rep = rtw.repair_one(cloud["be"], p, apply=True, flush=flush)

    assert rep["streak_cleared"] is True and rep["exit"] == rtw.EXIT_OK
