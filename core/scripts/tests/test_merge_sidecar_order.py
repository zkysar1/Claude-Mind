""": a read-receipt sidecar merges in read_at order, so keep-newest keeps the newest.

jsonl_hygiene rotates a board sidecar by dropping its FRONT slice, which is only right
while the merge keeps the file chronological (_log_ts's own docstring says so). The
sidecar's receipts stamp `read_at`, which is not a _LOG_TS_FIELDS member, so the merge
sorted them by _canon alone, and sort_keys puts `"kind": "handled"` ahead of `"msg_id"`:
every HANDLED receipt led the file. The rotation then archived the freshest receipts
first (1325 of a 1634-row drop set on 2026-11-03), board readers see only the live
sidecar, and the posts those receipts had answered came back as unhandled.

Kept out of test_merge_rotated_board_jsonl.py on purpose: that module opens with
`pytest.importorskip("moto")`, which skips every test in it on a box without moto,
so a test here would never run where it is needed.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402


def _blob(recs):
    return "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in recs).encode()


def _receipt(i, read_at, kind=None):
    r = {"msg_id": f"msg-{i:05d}", "reader_agent": "zeta", "reader_sid": "sid-1",
         "read_at": read_at}
    if kind:
        r["kind"] = kind                      # appended LAST, as board.py writes it
    return r


def _sides():
    """Old shown receipts, and fresh handled ones that sort ahead of them by text."""
    shown = [_receipt(i, f"2026-09-{1 + i // 100:02d}T00:{i % 60:02d}:00") for i in range(300)]
    handled = [_receipt(1000 + i, f"2026-11-{1 + i // 40:02d}T00:{i % 60:02d}:00", "handled")
               for i in range(100)]
    return shown, handled


@pytest.mark.parametrize("merge", [cm.merge_append_only_jsonl, cm.merge_rotated_board_jsonl])
def test_a_merged_sidecar_is_in_read_at_order(merge):
    shown, handled = _sides()
    out = merge(_blob(shown[:150] + handled[:50]), _blob(shown[150:] + handled[50:]))
    stamps = [json.loads(ln)["read_at"] for ln in out.decode().splitlines()]
    assert len(stamps) == len(shown) + len(handled)
    assert stamps == sorted(stamps)
    assert merge(_blob(handled), _blob(shown)) == out                       # guard-907
    # Control: the pre-fix key is what put every handled receipt first.
    old = sorted(shown + handled, key=lambda r: (cm._log_ts(r), cm._canon(r)))
    assert [r.get("kind") for r in old[:len(handled)]] == ["handled"] * len(handled)


def test_keep_newest_trim_of_a_merged_sidecar_archives_the_oldest_receipts():
    shown, handled = _sides()
    merged = [json.loads(ln) for ln in
              cm.merge_rotated_board_jsonl(_blob(shown), _blob(handled)).decode().splitlines()]
    n_drop, _ = jh._select(merged, by="lines", max_lines=len(handled) + 50)
    dropped, kept = merged[:n_drop], merged[n_drop:]
    assert n_drop == len(shown) - 50
    assert not [r for r in dropped if r.get("kind") == "handled"]           # no disposition archived
    assert max(r["read_at"] for r in dropped) <= min(r["read_at"] for r in kept)


def test_read_at_orders_a_receipt_but_does_not_date_it():
    r = _receipt(1, "2026-11-03T01:02:03", "handled")
    assert cm._order_ts(r) == "2026-11-03T01:02:03"
    assert cm._log_ts(r) == ""                # still undated for _front_evicted_lines ()
    assert cm._order_ts(dict(r, timestamp="2026-10-01T00:00:00")) == "2026-10-01T00:00:00"
    assert cm._order_ts({"id": "x"}) == "" and cm._order_ts("not a dict") == ""
