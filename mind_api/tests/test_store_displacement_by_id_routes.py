"""replace, merge and increment refuse a write by an id that names more than one record ().

THE DEFECT. g-115-11557 closed it for set-field only. When two boxes mint the same id the cross-box
merge re-ids one of the two and stamps it displaced_from; a write by the OLD id then lands on
whichever record kept it, and nothing in the answer says so. replace overwrote it, merge patched
it, and increment credited it (the class utilization-correct.sh exists to undo, g-115-4349).

WHAT THESE PIN, on every route. Each case that selects between two behaviours is tried on an input
where the two MUST disagree (guard-3292), and every refusal is checked by the bytes of the store,
not by the status alone: a 409 that still wrote would read as a pass.

  - an unasserted write on an id that has a displacer is refused and changes nothing;
  - the refusal names the write it refused, the record now holding the id, every record re-id'd off
    it, and the content key of each;
  - the key of the record the id holds lets the write through, the answer echoes that the compare
    ran (a daemon that predates expect_key ignores it and answers 200, guard-5505), and the notice
    rides the answer and is never stored;
  - the key of the re-id'd record on the OLD id is refused, and a key is enforced even where
    nothing was displaced;
  - the re-id'd record is writable by ITS id with no key;
  - a malformed or empty key is a 400 and a store with no identity fields refuses one.

THE SPOOL LANE. UTILIZATION_COUNTERS_SPOOLED=1 routes an increment to a machine-local spool BEFORE
the store is read (g-358-05), so that lane cannot check an id. An asserted increment must therefore
leave the lane, and an unasserted one is still spooled unchecked: the second case pins that known
limit so that changing it is a decision and not a drift.
"""
from __future__ import annotations

import json

import pytest

from mind_api.src.store_registry import STORE_REGISTRY, content_key
from mind_api.tests.test_store_set_field_displacement import (
    _by_id, _guard_rec, _post, _mark_displaced, _rb_pair, _rb_rec, _world)

ROUTES = ("replace", "merge", "increment")
STORE = "reasoning-bank"
LANDED_CAT = "patched-by-the-route-under-test"
COUNTER = "utilization.times_helpful"
WHAT = {"replace": "a replacement record", "merge": "a merge patch",
        "increment": "an increment of " + COUNTER}


@pytest.fixture(autouse=True)
def _embedded_counter_lane(monkeypatch):
    """Pin the lane that writes the content record. A box cleared for the counter spool carries
    UTILIZATION_COUNTERS_SPOOLED=1 in its session env, which leaks into this in-process daemon and
    sends an increment to the spool: the store then never changes and every assertion below about
    it would read a lane it does not name. The two spool cases set the flag themselves."""
    monkeypatch.delenv("UTILIZATION_COUNTERS_SPOOLED", raising=False)


def _write(route, port, path, store, rec_id, **extra):
    """One write by id through the route under test; returns (status, parsed answer)."""
    query = {"store": store, "id": rec_id}
    query.update(extra)
    if route == "replace":
        rec = dict(_by_id(path, rec_id))
        rec["category"] = LANDED_CAT
        status, body = _post(port, "/v1/store/replace", query, json.dumps(rec).encode())
    elif route == "merge":
        status, body = _post(port, "/v1/store/merge", query,
                             json.dumps({"category": LANDED_CAT}).encode())
    else:
        query["field"] = COUNTER
        status, body = _post(port, "/v1/store/increment", query)
    return status, json.loads(body)


def _landed(route, rec) -> bool:
    """Did the write the route performs show on this record?"""
    if route == "increment":
        return rec["utilization"]["times_helpful"] == 1
    return rec["category"] == LANDED_CAT


# ===========================================================================
# The refusal
# ===========================================================================

@pytest.mark.parametrize("route", ROUTES)
def test_unasserted_write_on_a_displaced_id_is_refused_and_writes_nothing(running_daemon, route):
    port, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write(route, port, path, STORE, "rb-700")

    assert status == 409, resp
    assert resp["error"] == "displaced_id_unasserted"
    assert "NOTHING WAS WRITTEN" in resp["detail"]
    assert path.read_bytes() == before, "the refused call still changed the store"


@pytest.mark.parametrize("route", ROUTES)
def test_the_refusal_names_the_write_who_holds_the_id_and_who_was_displaced_with_both_keys(
        running_daemon, route):
    port, path, key_holder, key_successor = _rb_pair(running_daemon)

    _, resp = _write(route, port, path, STORE, "rb-700")

    detail = resp["detail"]
    assert f"Refusing to write {WHAT[route]} on rb-700" in detail, detail
    assert "rb-701" in detail, detail                 # the record re-id'd off the id
    assert key_holder in detail and key_successor in detail, detail
    assert "expect_key" in detail, detail             # and how to say which one you mean


# ===========================================================================
# The assertion
# ===========================================================================

@pytest.mark.parametrize("route", ROUTES)
def test_the_key_of_the_holder_writes_it_echoes_the_check_and_stores_no_notice(
        running_daemon, route):
    port, path, key_holder, _ = _rb_pair(running_daemon)
    successor_before = _by_id(path, "rb-701")

    status, resp = _write(route, port, path, STORE, "rb-700", expect_key=key_holder)

    assert status == 200, resp
    assert resp["precondition"] == {"checked": True, "expect_key": key_holder}
    assert resp["record"]["_displacement_notice"].startswith("AMBIGUOUS ID: rb-700")
    assert _landed(route, resp["record"])
    on_disk = _by_id(path, "rb-700")
    assert _landed(route, on_disk)
    assert "_displacement_notice" not in on_disk, "the notice is advice, never stored"
    assert _by_id(path, "rb-701") == successor_before, "the other record was modified"


@pytest.mark.parametrize("route", ROUTES)
def test_the_key_of_the_displaced_record_on_the_old_id_is_refused(running_daemon, route):
    """The author's own mistake: they mean rb-701 (their record) but still cite rb-700."""
    port, path, _, key_successor = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write(route, port, path, STORE, "rb-700", expect_key=key_successor)

    assert status == 409, resp
    assert resp["error"] == "expect_key_mismatch"
    assert "rb-701" in resp["detail"], resp["detail"]   # where their record went
    assert path.read_bytes() == before


@pytest.mark.parametrize("route", ROUTES)
def test_the_displaced_record_is_writable_by_its_own_id_without_a_key(running_daemon, route):
    """Control: the refusal is specific to the id something was displaced OFF."""
    port, path, _, _ = _rb_pair(running_daemon)
    holder_before = _by_id(path, "rb-700")

    status, resp = _write(route, port, path, STORE, "rb-701")

    assert status == 200, resp
    assert "_displacement_notice" not in resp["record"]
    assert "precondition" not in resp, "no key was sent, so no compare ran to echo"
    assert _landed(route, _by_id(path, "rb-701"))
    assert _by_id(path, "rb-700") == holder_before


@pytest.mark.parametrize("route", ROUTES)
def test_a_key_is_enforced_even_where_nothing_was_displaced(running_daemon, route):
    port, path, key_holder, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write(route, port, path, STORE, "rb-701", expect_key=key_holder)

    assert status == 409, resp
    assert resp["error"] == "expect_key_mismatch"
    assert "No record was re-id'd off rb-701" in resp["detail"], resp["detail"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("bad", ["", "zz", "0123456789abcde"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_malformed_or_empty_key_is_a_400_that_writes_nothing(running_daemon, route, bad):
    port, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write(route, port, path, STORE, "rb-701", expect_key=bad)

    assert status == 400, resp
    assert resp["error"] == "invalid_expect_key"
    assert path.read_bytes() == before


@pytest.mark.parametrize("route", ["replace", "merge"])
def test_a_store_with_no_identity_fields_refuses_a_key(running_daemon, route):
    _, port = running_daemon

    status, body = _post(port, "/v1/store/" + route,
                         {"store": "journal", "id": "1", "expect_key": "0" * 16},
                         json.dumps({"session": 1}).encode())

    assert status == 400, body
    assert json.loads(body)["error"] == "expect_key_unsupported"


@pytest.mark.parametrize("route", ROUTES)
def test_a_write_by_id_where_nothing_was_displaced_is_unchanged(running_daemon, route):
    """Control for every refusal above: no displacer and no key behaves as it always did."""
    project_root, port = running_daemon
    status, body = _post(port, "/v1/store/append", {"store": STORE},
                         json.dumps(_rb_rec(id="rb-702", title="plain entry")).encode())
    assert status == 200, body
    path = _world(project_root, "reasoning-bank.jsonl")

    status, resp = _write(route, port, path, STORE, "rb-702")

    assert status == 200, resp
    assert set(resp) == {"ok", "record"}
    assert _landed(route, _by_id(path, "rb-702"))


# ===========================================================================
# The second store: guardrails (same routes, its own identity fields and validator)
# ===========================================================================

@pytest.mark.parametrize("route", ROUTES)
def test_guardrails_refuse_then_accept_the_key(running_daemon, route):
    project_root, port = running_daemon
    for gid, rule in (("guard-700", "check the oven timer before leaving the kitchen"),
                      ("guard-701", "read the whole diff before approving a merge")):
        status, body = _post(port, "/v1/store/append", {"store": "guardrails"},
                             json.dumps(_guard_rec(id=gid, rule=rule)).encode())
        assert status == 200, body
    path = _world(project_root, "guardrails.jsonl")
    _mark_displaced(path, "guard-701", "guard-700")
    key = content_key(STORE_REGISTRY["guardrails"], _by_id(path, "guard-700"))
    before = path.read_bytes()

    status, resp = _write(route, port, path, "guardrails", "guard-700")
    assert status == 409, resp
    assert resp["error"] == "displaced_id_unasserted"
    assert path.read_bytes() == before

    status, resp = _write(route, port, path, "guardrails", "guard-700", expect_key=key)
    assert status == 200, resp
    assert _landed(route, _by_id(path, "guard-700"))
    assert not _landed(route, _by_id(path, "guard-701")), "the other record was written"


# ===========================================================================
# The counter spool lane
# ===========================================================================

def test_an_asserted_increment_leaves_the_spool_lane_and_is_checked(running_daemon, monkeypatch):
    monkeypatch.setenv("UTILIZATION_COUNTERS_SPOOLED", "1")
    port, path, key_holder, key_successor = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write("increment", port, path, STORE, "rb-700", expect_key=key_successor)
    assert status == 409, "a key sent to the spool lane was never compared: " + json.dumps(resp)
    assert resp["error"] == "expect_key_mismatch"
    assert path.read_bytes() == before

    status, resp = _write("increment", port, path, STORE, "rb-700", expect_key=key_holder)
    assert status == 200, resp
    assert "spooled" not in resp, "an asserted increment must be written, not spooled"
    assert resp["precondition"] == {"checked": True, "expect_key": key_holder}
    assert _landed("increment", _by_id(path, "rb-700")), "it lands in the content record"


def test_an_unasserted_increment_on_the_spool_lane_credits_a_displaced_id_no_record(
        running_daemon, monkeypatch):
    """The known limit at test time is CLOSED AT FLUSH (). The spool lane still appends
    without reading the store, so it still cannot see the displacement at the door — but
    utilization-flush.py now checks every aggregated id against the content store's displaced_from
    stamps before writing the sidecar, and skips a displaced id's delta: it is credited to NO
    record, not to whichever record holds the id now. This test pins the door half (spool is
    taken, content store untouched); the flush half is pinned in
    core/scripts/tests/test_utilization_spool.py. If this fails, read store.py increment()
    before editing the expectation."""
    monkeypatch.setenv("UTILIZATION_COUNTERS_SPOOLED", "1")
    port, path, _, _ = _rb_pair(running_daemon)
    before = path.read_bytes()

    status, resp = _write("increment", port, path, STORE, "rb-700")

    assert status == 200, resp
    assert resp.get("spooled") is True, resp
    assert path.read_bytes() == before, "the spool lane never touches the content store"


def test_a_flush_skips_a_displaced_id_and_logs_it(running_daemon, monkeypatch):
    """The flush half of : a spool delta on an id another record was re-id'd off is
    skipped and logged — the sidecar gains NO entry for the ambiguous id and NO credit lands on
    the record that holds it. Control: the non-displaced id in the same spool flushes normally.
    The fixture already displaces rb-701 off rb-700, so the deltas go on BOTH ids: rb-700
    (displaced off) must be skipped; rb-701 (the successor, its own id) must land."""
    import importlib.util
    from pathlib import Path as _Path
    monkeypatch.setenv("UTILIZATION_COUNTERS_SPOOLED", "1")
    port, path, _, _ = _rb_pair(running_daemon)
    world = path.parent

    repo_root = _Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "uflush_g16178", str(repo_root / "core" / "scripts" / "utilization-flush.py"))
    uf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(uf)
    us = uf.us

    us.record_increment("reasoning-bank", "rb-700", "times_helpful", world_dir=world)
    us.record_increment("reasoning-bank", "rb-701", "times_helpful", world_dir=world)

    class _Args:
        min_interval_seconds = 0
        burst_records = 500
        force = True
        dry_run = False

    rc = uf.flush_kind("reasoning-bank", str(world), ["times_helpful"], None, _Args())
    assert rc == 1, "only the non-displaced id should have changed a record"
    counters = us.load_counters("reasoning-bank", world)
    assert "rb-700" not in counters, "the displaced id was credited to a record"
    assert counters.get("rb-701", {}).get("times_helpful") == 1, (
        "the successor's own delta was lost")
