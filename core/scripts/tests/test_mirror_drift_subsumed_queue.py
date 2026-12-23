"""A peer agent's queue mirror that git's merge driver rewrote is adopted from
the store when the store holds every record of it (g-306-692).

THE CASE (measured: g-115-16998, g-378-17628). agents/<name>/aspirations.jsonl is
written by the own-cloud sync AND by git. The merge driver emits a third byte
string (another key order, older values) that no store version holds, so the
version-identity proof of
test_owncloud_version_identity_adopt.py cannot apply, the file stays
BOTH-DIVERGED and every box that is not the agent's holder reads old data.

THE CONTROLS carry the weight, because the repair replaces a governed mirror: a
copy holding anything the store lacks, the claim holder's own box, an unread
claim table, a file that is not an agent queue, a repeated id and a revert are
all left untouched.

HARNESS: the version-identity test's moto S3 (versioned) and its helpers, with a
second backend that also maps the agents root.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.importorskip("moto")
pytest.importorskip("boto3")

import mirror_drift as md  # noqa: E402
import owncloud_sync as ocs  # noqa: E402
import storage_backend  # noqa: E402
from test_owncloud_version_identity_adopt import (  # noqa: E402,F401
    BUCKET, ENV_ID, LOCKS, REGION, SESSIONS, _archive_dir, _baseline, _box, _md5,
    _receipts, cloud)

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _goal(gid, count, stamp, **more):
    return dict({"id": gid, "title": "recurring check", "status": "pending",
                 "recurring": True, "achievedCount": count, "last_modified": stamp,
                 "lastAchievedAt": stamp, "created_at": "2026-12-01T00:00:00"}, **more)


def _queue(*goals, reorder=False):
    asp = {"id": "asp-001", "title": "keep running", "status": "active",
           "goals": list(goals)}
    if reorder:                          # the same records, another serialisation
        asp = {k: asp[k] for k in reversed(list(asp))}
        asp["goals"] = [{k: g[k] for k in reversed(list(g))} for g in asp["goals"]]
    return (json.dumps(asp) + "\n").encode()


OLD = _queue(_goal("g-001-01", 1, "2026-12-01T01:00:00"))
STORE = _queue(_goal("g-001-01", 3, "2026-12-03T01:00:00"))
# What git wrote: older counters in another key order; never a store version.
VARIANT = _queue(_goal("g-001-01", 2, "2026-12-02T01:00:00"), reorder=True)


@pytest.fixture
def box(cloud, monkeypatch, tmp_path):
    """A backend that maps the agents root too, on a box holding no runner claim."""
    from owncloud_backend import OwnCloudBackend
    agents = tmp_path / "agents"
    be = OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS, sessions_table=SESSIONS,
        root_map=[(cloud["world"], "world"), (agents, "agents")], machine_id="m1",
        region=REGION, s3=cloud["s3"], ddb=cloud["ddb"])
    monkeypatch.setattr(ocs, "_owned_agents_with_provenance",
                        lambda be=None: (set(), "live-claims"))
    return {"be": be, "s3": cloud["s3"], "agents": agents, "world": cloud["world"]}


def _wedge(box, local=VARIANT, path=None, baseline=OLD):
    """Store: OLD then STORE. Mirror: `local`. Sync baseline: `baseline`."""
    p = path or box["agents"] / "foxtrot" / "aspirations.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    for body in (OLD, STORE):
        box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=body)
    p.write_bytes(local)
    ocs._save_manifest({box["be"]._rel(p): {"mtime": 1, "md5": _md5(baseline)}})
    assert md.inspect_file(box["be"], p)["state"] == md.BOTH_DIVERGED
    return p


def _left_alone(box, p, local, res, why):
    assert res["verdict"] == md.NOT_APPLICABLE, res
    assert why in res["reason"], res
    assert p.read_bytes() == local
    assert _baseline(box, p) == _md5(OLD)
    assert _receipts() == []


def test_a_merge_variant_the_store_already_holds_is_adopted(box):
    p = _wedge(box)
    dry = md.heal_stale_copy(box["be"], p, dry_run=True)
    assert dry["verdict"] == md.WOULD_HEAL, dry
    assert p.read_bytes() == VARIANT and _receipts() == []

    res = md.heal_stale_copy(box["be"], p)

    assert res["verdict"] == md.HEALED, res
    assert "every record" in res["reason"], res
    assert p.read_bytes() == STORE
    assert _baseline(box, p) == _md5(STORE)
    assert (_archive_dir() / f"{_md5(VARIANT)}.bin").read_bytes() == VARIANT
    [row] = _receipts()
    assert row["outcome"] == "adopted" and "g-306-692" in row["route"]
    assert md.inspect_file(box["be"], p)["state"] == md.AGREE


@pytest.mark.parametrize("local", [
    # a goal the store has never had
    _queue(_goal("g-001-01", 2, "2026-12-02T01:00:00"),
           _goal("g-001-02", 0, "2026-12-02T01:00:00")),
    # a newer write to a goal the store has
    _queue(_goal("g-001-01", 4, "2026-12-04T01:00:00")),
    # a field only the local copy carries
    _queue(_goal("g-001-01", 2, "2026-12-02T01:00:00", outcome_note="done here")),
], ids=["new-goal", "newer-write", "local-only-field"])
def test_a_copy_holding_something_the_store_lacks_is_never_adopted_over(box, local):
    p = _wedge(box, local=local)
    res = md.heal_stale_copy(box["be"], p)
    _left_alone(box, p, local, res, "something the store lacks")


def test_a_goal_the_store_has_evicted_does_not_hold_the_copy_back(box):
    """A stale copy can still list a goal the store has since archived; the
    store's census names it, so adopting loses nothing."""
    census = {"evicted_ids": {"completed": ["g-001-00"]}}
    store = _queue(_goal("g-001-01", 3, "2026-12-03T01:00:00"))
    store = (json.dumps(dict(json.loads(store), archived_census=census)) + "\n").encode()
    local = _queue(_goal("g-001-00", 1, "2026-11-01T01:00:00", status="completed",
                         recurring=False, title="old one-off"),
                   _goal("g-001-01", 2, "2026-12-02T01:00:00"))
    p = _wedge(box, local=local)
    box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=store)
    res = md.heal_stale_copy(box["be"], p)
    assert res["verdict"] == md.HEALED, res
    assert p.read_bytes() == store


def test_a_v1_shape_origin_bucket_does_not_block_the_adopt(box):
    """: a store carrying a v1-shape evicted_origin_signals bucket (a
    message-id key, not an ISO day) used to make the heal lane refuse a copy that
    held nothing the store lacks. The lane's merge test merges each side INTO the
    other, and the merge handler re-applies prune_origin_signal_days, which drops
    the bucket; compared against the RAW store records the pruned result never
    equalled them, so the copy was refused although it held nothing extra. The
    comparison is now against the handler's own view (handler(store, store)), so
    the bucket's shape cannot matter. The bucket is carried on both the store
    version and the sync baseline, so the raw comparison is the only thing that
    can reject the copy; the local copy is a reorder-only variant of that store,
    which is what holds nothing the store lacks."""
    census = {"evicted_ids": {"completed": ["g-001-00"]},
              "evicted_origin_signals": {"msg-abc123": ["board_post:msg-old"]}}
    store = _queue(_goal("g-001-01", 3, "2026-12-03T01:00:00"))
    store = (json.dumps(dict(json.loads(store), archived_census=census)) + "\n").encode()
    # The store's own bytes in another key order: every record, census and all.
    local = _queue(_goal("g-001-01", 3, "2026-12-03T01:00:00"), reorder=True)
    local = (json.dumps(dict(json.loads(local), archived_census=census)) + "\n").encode()
    p = _wedge(box, local=local)
    box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=store)

    res = md.heal_stale_copy(box["be"], p)
    assert res["verdict"] == md.HEALED, res
    assert p.read_bytes() == store
    assert _baseline(box, p) == _md5(store)
    assert (_archive_dir() / f"{_md5(local)}.bin").read_bytes() == local


def test_the_v1_bucket_control_still_refuses_a_copy_holding_more(box):
    """The paired control for the test above: the same v1-shape bucket does NOT
    license a copy that holds a write the store lacks. A local copy with a NEWER
    achievedCount on the shared goal must still be left alone, so the fix cannot
    be read as a blanket accept whenever the census carries the old shape."""
    census = {"evicted_ids": {"completed": ["g-001-00"]},
              "evicted_origin_signals": {"msg-abc123": ["board_post:msg-old"]}}
    store = _queue(_goal("g-001-01", 3, "2026-12-03T01:00:00"))
    store = (json.dumps(dict(json.loads(store), archived_census=census)) + "\n").encode()
    local = _queue(_goal("g-001-01", 4, "2026-12-04T01:00:00"), reorder=True)
    p = _wedge(box, local=local)
    box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=store)

    res = md.heal_stale_copy(box["be"], p)
    _left_alone(box, p, local, res, "something the store lacks")


def test_the_claim_holder_box_is_left_alone(box, monkeypatch):
    p = _wedge(box)
    monkeypatch.setattr(ocs, "_owned_agents_with_provenance",
                        lambda be=None: ({"foxtrot"}, "live-claims"))
    _left_alone(box, p, VARIANT, md.heal_stale_copy(box["be"], p), "runner claim")


def test_unread_claims_prove_nothing(box, monkeypatch):
    p = _wedge(box)
    monkeypatch.setattr(ocs, "_owned_agents_with_provenance",
                        lambda be=None: (set(), "transient-error"))
    _left_alone(box, p, VARIANT, md.heal_stale_copy(box["be"], p), "transient-error")


def test_only_agent_queues_take_the_second_proof(box):
    p = _wedge(box, path=box["world"] / "aspirations.jsonl")
    res = md.heal_stale_copy(box["be"], p)
    _left_alone(box, p, VARIANT, res, "not an agent aspirations queue")


def test_a_repeated_goal_id_is_not_compared(box):
    twice = _queue(_goal("g-001-01", 2, "2026-12-02T01:00:00"),
                   _goal("g-001-01", 1, "2026-12-01T01:00:00"))
    p = _wedge(box, local=twice)
    _left_alone(box, p, twice, md.heal_stale_copy(box["be"], p), "repeats an id")


def test_a_revert_is_not_second_guessed(box):
    """OLD is a retained version older than the baseline: the first lane calls it a
    revert, and the second proof (which OLD would pass) must not run."""
    p = _wedge(box, local=OLD, baseline=VARIANT)
    box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=VARIANT)
    box["s3"].put_object(Bucket=BUCKET, Key=box["be"]._s3_key(p), Body=STORE)
    res = md.heal_stale_copy(box["be"], p)
    assert res["verdict"] == md.NOT_APPLICABLE and "revert" in res["reason"], res
    assert p.read_bytes() == OLD and _receipts() == []


def test_the_selector_heals_a_peer_queue_variant(box, monkeypatch, capsys):
    p = _wedge(box)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: box["be"])
    ok = gs.refresh_aspiration_caches([p])
    err = capsys.readouterr().err
    assert ok is True, err
    assert "HEALED" in err and "DECLINED" not in err, err
    assert p.read_bytes() == STORE
