"""Pins the world/readings/strategic-scan-world-snapshot.json newest-computed_at
merge handler (g-115-10714).

The snapshot is one whole object rebuilt by strategic_scan_world.build_snapshot(),
published at most once per cadence window but written by whichever agent computes
first, on any box. Without a registered handler `merge_handler_for` returns None,
the store is write-class (b) fence-only, and two boxes landing a write on the one
object in the same minute leave a both-diverged file every sweep skips -- the
wedge cost-snapshot.json paid for 539, 300+ and 1,633 consecutive sweeps.

The governing invariant is BYTE commutativity (guard-907): each box runs the merge
with (local, remote) swapped and both must land on the same bytes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))

import coordination_merge as cm  # noqa: E402

T_OLD = "2026-10-27T01:00:00"
T_NEW = "2026-10-27T03:30:00"
HANDLER = cm.merge_strategic_scan_world_snapshot


def _snap(computed_at, by="alpha", **extra) -> dict:
    d = {"schema": 1, "snapshot_id": "ssw-x-" + by, "computed_at": computed_at,
         "computed_by": by, "controls_pass": True}
    d.update(extra)
    return d


def _bytes(d: dict, crlf: bool = False) -> bytes:
    s = json.dumps(d, indent=1, sort_keys=True)
    return (s.replace("\n", "\r\n") if crlf else s).encode("utf-8")


def test_registered_in_every_path_form():
    for path in ("world/readings/strategic-scan-world-snapshot.json",
                 "C:/x/world/readings/strategic-scan-world-snapshot.json",
                 "C:\\x\\world\\readings\\strategic-scan-world-snapshot.json",
                 "/opt/ayoai-mind/.mind-data/world/readings/strategic-scan-world-snapshot.json",
                 "strategic-scan-world-snapshot.json"):
        assert cm.merge_handler_for(path) is HANDLER, f"{path} is unregistered"


def test_neighbour_basenames_stay_unregistered():
    """Dispatch is by exact basename: the ledger beside it, a backup, or a
    lookalike is NOT swept into last-writer-wins."""
    for name in ("strategic-scan-world-snapshot.json.bak",
                 "old-strategic-scan-world-snapshot.json", "strategic-scan-world-snapshot.yaml",
                 "strategic-scan-world-snapshot-2.json"):
        assert cm.merge_handler_for(f"world/readings/{name}") is None, name
    # The ledger beside it is registered since , with its OWN union
    # handler. What must still hold is that it is never swept into this
    # newest-wins one: that would keep one box's whole ledger and drop the other's.
    ledger = cm.merge_handler_for("world/readings/strategic-scan-readings.md")
    assert ledger is cm.merge_readings_ledger and ledger is not HANDLER


def test_newer_computed_at_wins_in_both_argument_orders():
    older, newer = _bytes(_snap(T_OLD, by="alpha")), _bytes(_snap(T_NEW, by="zeta"))
    assert HANDLER(older, newer) == newer
    assert HANDLER(newer, older) == newer


def test_winner_is_the_writers_own_bytes_not_a_reserialization():
    """The winner is returned verbatim, so a peer's serialization style survives."""
    odd = json.dumps(_snap(T_NEW, by="zeta")).encode("utf-8")  # compact, unsorted
    assert HANDLER(_bytes(_snap(T_OLD)), odd) == odd


def test_equal_computed_at_is_byte_commutative():
    """Same instant, different content (two boxes computed in one second): the
    raw-byte tiebreak is a function of CONTENT, so both orders pick one winner."""
    a, b = _bytes(_snap(T_NEW, by="alpha")), _bytes(_snap(T_NEW, by="zeta"))
    assert a != b
    assert HANDLER(a, b) == HANDLER(b, a)


def test_crlf_lf_split_alone_converges():
    """The cost-snapshot wedge was a CRLF/LF split ALONE: identical readings,
    different line endings. Every box must land on the same bytes."""
    lf, crlf = _bytes(_snap(T_NEW), crlf=False), _bytes(_snap(T_NEW), crlf=True)
    assert lf != crlf
    assert HANDLER(lf, crlf) == HANDLER(crlf, lf)


def test_torn_or_unparseable_side_sorts_oldest():
    good = _bytes(_snap(T_OLD))
    for bad in (b"", b"{", b"not json", b"[]", b'{"computed_at": null}', b"{}"):
        assert HANDLER(bad, good) == good, bad
        assert HANDLER(good, bad) == good, bad


def test_both_sides_unparseable_is_still_commutative():
    a, b = b"{", b"also not json"
    assert HANDLER(a, b) == HANDLER(b, a)


def test_bom_prefixed_side_is_read():
    """utf-8-sig: a writer that prefixed a BOM must not sort as torn."""
    bom_new = b"\xef\xbb\xbf" + _bytes(_snap(T_NEW, by="zeta"))
    assert HANDLER(_bytes(_snap(T_OLD)), bom_new) == bom_new
