"""Pins the world/cost-snapshot.json newest-generated_at merge handler ().

Before this registration `merge_handler_for` returned None for the snapshot, so
the own-cloud sweep saw both-diverged and SKIPPED it on every pass. The store is
write-class (b): nothing reconciles below the write, so the skip is permanent
until someone repairs it by hand. Measured wedges: 539 consecutive sweeps
(2026-09-02, a CRLF/LF split ALONE — identical readings, different line
endings), 300+ (2026-09-22) and 1,633 (2026-10-17..19, local 12:00:17 against
store 04:43:24).

The snapshot is ONE whole object rebuilt by build_snapshot(), not a record set,
so the reconcile is newest-generated_at-wins (the winner's own bytes), never a
union. The governing invariant is BYTE commutativity (guard-907, guard-4641):
each box runs the merge with (local, remote) swapped and both must land on the
same bytes, or the fenced PUT ping-pongs.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import coordination_merge as cm  # noqa: E402
import owncloud_sync as _mod  # noqa: E402
from test_owncloud_sync import _md5, _new_stats  # noqa: E402
from test_owncloud_sync_merge_lanes import MergeBackend  # noqa: E402

T_PRIOR = "2026-10-18T12:00:00"   # the baseline both boxes last synced
T_STORE = "2026-10-19T04:43:24"   # the older reading (the store, occurrence 3)
T_LOCAL = "2026-10-19T12:00:17"   # the newer reading (the local box)
HANDLER = "cost-snapshot.json"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Autouse fixtures do not cross module boundaries (see
    test_owncloud_sync_merge_lanes), so this module pins its own env."""
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    monkeypatch.delenv("OWNERSHIP_STALE_SECONDS", raising=False)
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)


@pytest.fixture(autouse=True)
def _redirect_merge_events_log(tmp_path, monkeypatch):
    """_try_merge_put appends a durable merge-event line on every successful
    merge; keep it inside tmp (g-115-2937)."""
    monkeypatch.setattr(
        _mod, "_merge_events_path",
        lambda: tmp_path / "owncloud-merge-events.jsonl")


def _snap(generated_at, mtd=10.0, **extra) -> dict:
    d = {"generated_at": generated_at,
         "yesterday": {"date": "2026-10-18", "total_usd": 1.5, "by_service": []},
         "last_7_days": [],
         "month_to_date_usd": mtd,
         "projected_month_usd": 100.0,
         "source": "billing-source"}
    d.update(extra)
    return d


def _bytes(d: dict, crlf: bool = False) -> bytes:
    """The writers' serialization: json.dump(indent=1), no trailing newline. A
    Windows text-mode open("w") turns every "\\n" into "\\r\\n"."""
    s = json.dumps(d, indent=1)
    return (s.replace("\n", "\r\n") if crlf else s).encode("utf-8")


# --- registration: through the one-lookup classifier, never a dict grep --------

def test_registered_in_every_path_form():
    for path in ("world/cost-snapshot.json",
                 "C:/x/world/cost-snapshot.json",
                 "C:\\x\\world\\cost-snapshot.json",
                 "/opt/ayoai-mind/.mind-data/world/cost-snapshot.json",
                 "cost-snapshot.json"):
        handler = cm.merge_handler_for(path)
        assert handler is cm.merge_cost_snapshot, f"{path} is unregistered"


def test_neighbour_basenames_stay_unregistered():
    """Dispatch is by exact basename: a backup or a sibling file is NOT swept
    into last-writer-wins by a lookalike name."""
    for name in ("cost-snapshot-old.json", "cost-snapshot.json.bak",
                 "old-cost-snapshot.json", "cost-snapshot.yaml"):
        assert cm.merge_handler_for(f"world/{name}") is None, name


# --- the newest reading wins, as the writer's own bytes ------------------------

def test_newer_generated_at_wins_in_both_argument_orders():
    """Occurrence 3: local 12:00:17 against store 04:43:24."""
    older, newer = _bytes(_snap(T_STORE, mtd=10.0)), _bytes(_snap(T_LOCAL, mtd=12.5))
    assert cm.merge_cost_snapshot(older, newer) == newer
    assert cm.merge_cost_snapshot(newer, older) == newer


def test_winner_bytes_are_returned_verbatim():
    """The winner is NOT re-serialized: a CRLF winner stays CRLF, so the writer's
    own formatting survives the merge."""
    older = _bytes(_snap(T_STORE))
    newer_crlf = _bytes(_snap(T_LOCAL), crlf=True)
    assert cm.merge_cost_snapshot(older, newer_crlf) == newer_crlf
    assert cm.merge_cost_snapshot(newer_crlf, older) == newer_crlf


def test_timestamp_outranks_the_byte_tiebreak():
    """Reciprocal control for the CRLF/LF case below. CRLF sorts byte-GREATER
    than LF, so a handler that applied the byte tiebreak before the timestamp
    would pick the OLDER CRLF reading here."""
    older_crlf = _bytes(_snap(T_STORE), crlf=True)
    newer_lf = _bytes(_snap(T_LOCAL))
    assert older_crlf > newer_lf
    assert cm.merge_cost_snapshot(older_crlf, newer_lf) == newer_lf
    assert cm.merge_cost_snapshot(newer_lf, older_crlf) == newer_lf


# --- equal timestamps: a deterministic, role-free tiebreak ---------------------

def test_pure_crlf_lf_split_is_commutative_and_converges():
    """The 539-sweep wedge: the SAME reading written by a Windows box and a POSIX
    box differs in line endings only."""
    lf, crlf = _bytes(_snap(T_LOCAL)), _bytes(_snap(T_LOCAL), crlf=True)
    assert lf != crlf and json.loads(lf) == json.loads(crlf)
    ab, ba = cm.merge_cost_snapshot(lf, crlf), cm.merge_cost_snapshot(crlf, lf)
    assert ab == ba, "byte-identical regardless of argument order (guard-907)"
    assert ab in (lf, crlf)
    assert json.loads(ab) == json.loads(lf)


def test_equal_generated_at_different_content_is_deterministic():
    a, b = _bytes(_snap(T_LOCAL, mtd=10.0)), _bytes(_snap(T_LOCAL, mtd=99.0))
    ab, ba = cm.merge_cost_snapshot(a, b), cm.merge_cost_snapshot(b, a)
    assert ab == ba
    assert ab in (a, b)


# --- a torn or unreadable side never beats a readable one ----------------------

@pytest.mark.parametrize("bad", [
    b"",                                          # empty
    b'{"generated_at": "2026-10-19T1',             # torn mid-write
    b"not json at all",
    b"[]",                                         # valid JSON, not an object
    b"null",
    json.dumps({"month_to_date_usd": 1.0}).encode(),   # object, no generated_at
], ids=["empty", "torn", "garbage", "list", "null", "no-generated_at"])
def test_unreadable_side_loses_to_a_readable_one(bad):
    good = _bytes(_snap(T_STORE))
    assert cm.merge_cost_snapshot(bad, good) == good
    assert cm.merge_cost_snapshot(good, bad) == good


def test_two_unreadable_sides_are_still_commutative():
    a, b = b'{"generated_at": "torn-a', b'{"generated_at": "torn-b'
    assert cm.merge_cost_snapshot(a, b) == cm.merge_cost_snapshot(b, a)


def test_byte_order_mark_does_not_make_a_side_unreadable():
    """A hand-edit in a Windows editor can prepend a BOM; the reading is still a
    reading and competes on its timestamp."""
    older = _bytes(_snap(T_STORE))
    newer_bom = b"\xef\xbb\xbf" + _bytes(_snap(T_LOCAL))
    assert cm.merge_cost_snapshot(older, newer_bom) == newer_bom
    assert cm.merge_cost_snapshot(newer_bom, older) == newer_bom


# --- the merge settles ----------------------------------------------------------

def test_merge_settles():
    """merge(m, m) == m, and re-merging either input into the result changes
    nothing — a handler that kept mutating would re-diverge forever."""
    a, b = _bytes(_snap(T_STORE, mtd=10.0)), _bytes(_snap(T_LOCAL, mtd=12.5))
    m = cm.merge_cost_snapshot(a, b)
    assert cm.merge_cost_snapshot(m, m) == m
    assert cm.merge_cost_snapshot(m, a) == m
    assert cm.merge_cost_snapshot(m, b) == m
    lf, crlf = _bytes(_snap(T_LOCAL)), _bytes(_snap(T_LOCAL), crlf=True)
    m2 = cm.merge_cost_snapshot(lf, crlf)
    assert cm.merge_cost_snapshot(m2, lf) == m2 == cm.merge_cost_snapshot(m2, crlf)


# --- sweep level: the file the sweep SKIPPED for 539 passes now converges ------

def _diverged(tmp_path, local: bytes, store: bytes):
    be = MergeBackend([(tmp_path, "world")])
    f = tmp_path / HANDLER
    f.write_bytes(local)
    be.s3[str(f)] = store
    return be, f


def _sweep(be, f):
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(_bytes(_snap(T_PRIOR))),
                         multi_machine=True)
    return out, stats


def test_sweep_converges_a_pure_crlf_lf_split(tmp_path):
    """Occurrence 1 (2026-09-02, per the  record): both sides moved off
    the baseline to the same reading in different line endings. Registered ->
    merge lane, not the skip."""
    local, store = _bytes(_snap(T_LOCAL)), _bytes(_snap(T_LOCAL), crlf=True)
    be, f = _diverged(tmp_path, local, store)
    out, stats = _sweep(be, f)
    assert stats.get("diverged_merged") == 1
    assert stats.get("diverged_skipped") in (None, 0)
    assert "conflict_paths" not in stats
    assert be.merge_puts == [str(f)]
    assert f.read_bytes() == be.s3[str(f)], "both sides converged byte-identical"
    assert out == _md5(f.read_bytes())
    assert stats["merge_events"] == [{"file": str(f), "lane": "diverged_merged"}]


def test_sweep_converges_a_generation_split_on_the_newer_reading(tmp_path):
    """Occurrence 3 (2026-10-17..19, per the  record): the local reading
    is newer than the store's. The newer reading survives on both sides; nothing
    is unioned."""
    local, store = _bytes(_snap(T_LOCAL, mtd=12.5)), _bytes(_snap(T_STORE, mtd=10.0))
    be, f = _diverged(tmp_path, local, store)
    out, stats = _sweep(be, f)
    assert stats.get("diverged_merged") == 1
    assert be.s3[str(f)] == local
    assert f.read_bytes() == local
    assert out == _md5(local)


@pytest.mark.parametrize("shape", ["crlf-lf-split", "generation-split"])
def test_sweep_without_the_handler_still_freezes(tmp_path, monkeypatch, shape):
    """Reciprocal arm: with the registration removed the SAME two states hit the
    clobber-safe conflict skip — which is the wedge this goal cures, so the
    tests above are measuring the handler and not the harness."""
    if shape == "crlf-lf-split":
        local, store = _bytes(_snap(T_LOCAL)), _bytes(_snap(T_LOCAL), crlf=True)
    else:
        local, store = _bytes(_snap(T_LOCAL)), _bytes(_snap(T_STORE))
    monkeypatch.delitem(cm._HANDLERS, HANDLER)
    be, f = _diverged(tmp_path, local, store)
    out, stats = _sweep(be, f)
    assert out is None
    assert stats.get("diverged_skipped") == 1
    assert stats.get("conflict_paths") == [str(f)]
    assert stats.get("diverged_merged") in (None, 0)
    assert be.merge_puts == []
    assert be.s3[str(f)] == store and f.read_bytes() == local
