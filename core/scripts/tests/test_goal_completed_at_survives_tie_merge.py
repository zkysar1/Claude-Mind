"""test_goal_completed_at_survives_tie_merge.py — a goal's close stamp (completed_at)
is not erased by a stale copy that holds an explicit null when the two copies tie on
last_modified, in either argument order (g-378-13859, mechanism M of g-115-12866).

THE DEFECT. coordination_merge._merge_goal takes its base from _order_by_ts, which
breaks a last_modified tie by the lexicographically greater canonical JSON. completed_at
sat on BOTH copies (null on the stale one, a timestamp on the other), so the one-sided-key
rule did not apply, and it was in neither _GOAL_NEWER_FIELDS nor _GOAL_EXPLICIT_MERGE. The
canonical JSON diverges right after '"completed_at": ', where 'n' (null) sorts after '"'
(a timestamp), so the stale copy won the base-pick in BOTH argument orders and the stamp
was erased. The tie is reachable because a close stamp can be written without advancing
last_modified (the terminal-status backfill stamps completed_at alone).

THE FIX. completed_at joins the strictly-newer tier: a timestamp beats null and a later
stamp beats an earlier one. A deliberate CLEAR stays distinguishable, because a clear is
a write that advances last_modified past the stamp and _merge_goal lets a clear on the
base-pick winner hold over an older value (g-115-11591).

The first test is the positive control: it pins that the fixture really is the tie on
which the base-pick lands on the null copy, so the assertions below cannot pass vacuously.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import coordination_merge as cm  # noqa: E402

T_TIE = "2026-10-26T11:42:00"      # last_modified on both copies: the tie
T_CLOSE = "2026-10-26T11:49:40"    # the close stamp, written without advancing last_modified
T_LATER = "2026-10-26T11:59:19"    # a later close of the same goal
T_CLEAR = "2026-10-26T11:54:10"    # a deliberate clear, stamped by its writer


def _goal(**kw) -> dict:
    g = {"id": "g-1-1", "alloc_nonce": "nonce-g-1-1", "title": "close stamp",
         "created_at": "2026-10-26T10:00:00", "status": "completed", "recurring": False,
         "completed_date": "2026-10-26", "last_modified": T_TIE, "completed_at": None}
    g.update(kw)
    return g


def _blob(goal: dict) -> bytes:
    asp = {"id": "asp-1", "status": "active", "goals": [goal]}
    return (json.dumps(asp, ensure_ascii=True) + "\n").encode()


def _merged_goal(blob: bytes) -> dict:
    recs = [json.loads(ln) for ln in blob.decode().splitlines() if ln.strip()]
    assert len(recs) == 1, recs
    goals = recs[0]["goals"]
    assert len(goals) == 1, goals
    return goals[0]


def _both_orders(a: dict, b: dict):
    """Every route and argument order as (label, merged goal): the goal-level
    handler directly and the whole-file route the composite head commit takes."""
    yield "_merge_goal(a, b)", cm._merge_goal(a, b)
    yield "_merge_goal(b, a)", cm._merge_goal(b, a)
    yield "merge_aspirations(a, b)", _merged_goal(cm.merge_aspirations(_blob(a), _blob(b)))
    yield "merge_aspirations(b, a)", _merged_goal(cm.merge_aspirations(_blob(b), _blob(a)))


def test_positive_control_the_fixture_is_the_tie_that_picks_the_null_copy():
    stamped, stale = _goal(completed_at=T_CLOSE), _goal()
    differing = sorted(k for k in set(stamped) | set(stale) if stamped.get(k) != stale.get(k))
    assert differing == ["completed_at"], differing
    assert stamped["last_modified"] == stale["last_modified"]
    for first, second in ((stamped, stale), (stale, stamped)):
        win, _lose = cm._order_by_ts(first, second, "last_modified")
        assert win["completed_at"] is None, (
            "fixture drifted: the base-pick no longer lands on the null copy, so the "
            "tests below would pass without exercising the fix; re-derive the pair")


def test_a_stale_null_does_not_erase_the_close_stamp_in_either_order():
    stamped, stale = _goal(completed_at=T_CLOSE), _goal()
    for label, g in _both_orders(stamped, stale):
        assert g["completed_at"] == T_CLOSE, f"{label}: completed_at={g['completed_at']!r}"
        assert g["status"] == "completed", label
    assert (cm._dump_jsonl([cm._merge_goal(stamped, stale)])
            == cm._dump_jsonl([cm._merge_goal(stale, stamped)]))
    assert (cm.merge_aspirations(_blob(stamped), _blob(stale))
            == cm.merge_aspirations(_blob(stale), _blob(stamped)))


def test_a_clear_made_after_the_stamp_still_holds():
    """A repudiating reopen clears the stamp with a write that advances last_modified
    past it. That is a clear, not a stale pre-close copy, and it must survive."""
    cleared = _goal(completed_at=None, last_modified=T_CLEAR)
    stamped = _goal(completed_at=T_CLOSE)
    for label, g in _both_orders(cleared, stamped):
        assert g["completed_at"] is None, f"{label}: completed_at={g['completed_at']!r}"


def test_a_later_stamp_beats_an_earlier_one_even_on_the_older_record():
    """The stamp is its own selector key. The copy holding the earlier stamp has the
    newer last_modified, so the base-pick lands on it; the later close still stands."""
    earlier = _goal(completed_at=T_CLOSE, last_modified="2026-10-26T11:50:00")
    later = _goal(completed_at=T_LATER, last_modified=T_TIE)
    for label, g in _both_orders(earlier, later):
        assert g["completed_at"] == T_LATER, f"{label}: completed_at={g['completed_at']!r}"


def test_a_stamp_present_on_one_side_only_still_survives():
    """The key moved out of the one-sided loop into the strictly-newer tier; a stamp
    that exists on only one copy must still come through."""
    stamped = _goal(completed_at=T_CLOSE)
    absent = _goal()
    del absent["completed_at"]
    for label, g in _both_orders(stamped, absent):
        assert g["completed_at"] == T_CLOSE, f"{label}: completed_at={g.get('completed_at')!r}"


def test_a_null_against_an_absent_key_merges_to_the_same_bytes_in_either_order():
    """Leaving the one-sided loop hands this pair to the base-pick winner. Whatever it
    keeps, both argument orders must keep the same thing (guard-907)."""
    null_copy, absent_copy = _goal(), _goal()
    del absent_copy["completed_at"]
    assert (cm._dump_jsonl([cm._merge_goal(null_copy, absent_copy)])
            == cm._dump_jsonl([cm._merge_goal(absent_copy, null_copy)]))
    assert (cm.merge_aspirations(_blob(null_copy), _blob(absent_copy))
            == cm.merge_aspirations(_blob(absent_copy), _blob(null_copy)))


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failed += 1
                print(f"FAIL {name}: {exc}")
    sys.exit(1 if failed else 0)
