"""test_goal_reopen_survives_merge.py - a deliberate reopen of a goal that is not
recurring survives the goal merge, on every merge route and in both argument
orders (g-115-15270).

THE DEFECT. coordination_merge._merge_goal lets a status in its terminal set
(completed, skipped, expired) dominate a non-terminal one, so that a copy which
never saw a close cannot revert it (the 2026-07-03 clobber, pinned by
test_coordination_merge.py test_aspirations_nonrecurring_terminal_dominates).
On its own that rule cannot tell such a copy from a reopen made AFTER the close,
so a stale closed copy put the terminal status back over a deliberate reopen.
Three such events were measured in nine days (g-115-15270).

THE FIX. The two goal writers stamp `reopened_at` (core/scripts/_reopen_stamp.py)
when a status write moves a goal that is not recurring out of a terminal status,
and never clear it. The merge keeps the newer well-formed stamp, and when the two
copies carry different stamps the copy with the newer stamp decides the status.
Only a writer that saw a terminal status writes a stamp, so a newer stamp says
its copy saw everything the older epoch held. With equal stamps, or none,
terminal-dominates applies as before; a re-close to completed, skipped or
expired keeps its reopen's stamp, so it is protected the same way.

WHAT THIS FILE PINS. The stamp's read and next_stamp rules; its registration in
the goal-field allowlist; the merge on every route (the own-cloud merge in both
argument orders, and the version-control ledger driver on the world queue and
on an agent queue); the three measured events, rebuilt from their stored values;
and two properties over a small exhaustive domain. The two writers are pinned in
test_reopen_stamp_writers.py.

POSITIVE CONTROL. The same reopen WITHOUT its stamp is still undone on every
route, so the assertions here cannot pass vacuously: the stamp is what decides.

NOT PINNED HERE, stated limits (goal-schemas.md, 'Reopen Stamp Field'): reopens
made before the fix carry no stamp; a stale terminal copy that carries a later
unrelated edit brings its completed_at back beside the reopen, and can clear a
claim held on the reopened copy (the claim rule belongs to g-115-12904).

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_goal_reopen_survives_merge.py -v
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import _goal_fields  # noqa: E402
import _reopen_stamp  # noqa: E402
import coordination_merge as cm  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ledger = _load("git_merge_ayoai_ledger_for_reopen_tests", "git-merge-ayoai-ledger.py")

FIELD = _reopen_stamp.FIELD

T_CREATE = "2026-11-01T00:00:00"
T_CLOSE = "2026-11-18T19:00:00"     # the first close
T_REOPEN = "2026-11-18T19:25:00"    # the reopen: that write's last_modified, so its stamp
T_EDIT = "2026-11-18T19:40:00"      # a later unrelated edit on a stale copy
T_RECLOSE = "2026-11-18T20:10:00"   # a re-close after the reopen
T_REOPEN2 = "2026-11-18T21:00:00"   # a second reopen
T_LATE = "2026-11-18T22:00:00"      # an edit after everything else


def _goal(**kw) -> dict:
    g = {"id": "g-1-1", "alloc_nonce": "nonce-g-1-1", "title": "a one-off fix",
         "created_at": T_CREATE, "status": "pending", "recurring": False,
         "last_modified": T_CREATE}
    g.update(kw)
    return g


def _closed(**kw) -> dict:
    """The copy a box holds after the first close. It never saw the reopen."""
    return _goal(**{"status": "completed", "completed_at": T_CLOSE,
                    "last_modified": T_CLOSE, **kw})


def _reopened(**kw) -> dict:
    """The record the reopen write leaves: status back to pending, the close's
    completed_at kept (the writers never clear it), stamped with the write's
    own moment."""
    return _closed(**{"status": "pending", "last_modified": T_REOPEN,
                      FIELD: T_REOPEN, **kw})


def _without_stamp(g: dict) -> dict:
    return {k: v for k, v in g.items() if k != FIELD}


def _blob(goal: dict) -> bytes:
    asp = {"id": "asp-1", "status": "active", "goals": [goal]}
    return (json.dumps(asp, ensure_ascii=True) + "\n").encode()


def _merged_goal(blob: bytes) -> dict:
    recs = [json.loads(ln) for ln in blob.decode().splitlines() if ln.strip()]
    assert len(recs) == 1, recs
    goals = recs[0]["goals"]
    assert len(goals) == 1, goals
    return goals[0]


def _all_routes(a: dict, b: dict):
    """Every merge route and argument order, as (label, merged goal). The
    version-control driver gets copy b as the merge base: b is the copy a box
    last synced, and a moved on since."""
    x, y = _blob(a), _blob(b)
    yield "own-cloud merge(a, b)", _merged_goal(cm.merge_aspirations(x, y))
    yield "own-cloud merge(b, a)", _merged_goal(cm.merge_aspirations(y, x))
    for path in ("aspirations.jsonl", "agents/alpha/aspirations.jsonl"):
        yield (f"git {path} ours=a",
               _merged_goal(ledger.merge_bytes(path, x, y, base=y)))
        yield (f"git {path} ours=b",
               _merged_goal(ledger.merge_bytes(path, y, x, base=y)))


def _byte_stable(a: dict, b: dict) -> bool:
    x, y = _blob(a), _blob(b)
    return cm.merge_aspirations(x, y) == cm.merge_aspirations(y, x)


# --- the stamp itself ----------------------------------------------------------

def test_read_accepts_only_a_well_formed_real_time():
    """Stamps are compared as strings, so only the zero-padded writer shape may
    take part. The unpadded values parse as real times, so only the shape check
    keeps them out."""
    assert _reopen_stamp.read({FIELD: T_REOPEN}) == T_REOPEN
    for bad in (None, 20261118, "", "2026-11-18", "2026-11-18T19:25:00Z",
                "2026-11-18T19:25:00.5", "2026-11-18 19:25:00",
                " 2026-11-18T19:25:00", "2026-02-30T10:00:00",
                "2026-11-18T24:00:00", "2026-11-18T19:25:5",
                "2026-1-18T19:25:00"):
        assert _reopen_stamp.read({FIELD: bad}) is None, repr(bad)
    assert _reopen_stamp.read({}) is None
    assert _reopen_stamp.read(None) is None
    assert _reopen_stamp.read([T_REOPEN]) is None


def test_next_stamp_is_strictly_newer_than_any_stamp_the_writer_saw():
    now = "2026-11-18T19:25:00"
    assert _reopen_stamp.next_stamp({}, now) == now
    assert _reopen_stamp.next_stamp({FIELD: "2026-11-18T19:00:00"}, now) == now
    # the same second, and a box whose clock runs behind the stamp's writer
    assert _reopen_stamp.next_stamp({FIELD: now}, now) == "2026-11-18T19:25:01"
    assert (_reopen_stamp.next_stamp({FIELD: "2026-11-18T20:00:00"}, now)
            == "2026-11-18T20:00:01")
    assert (_reopen_stamp.next_stamp({FIELD: "2026-12-31T23:59:59"}, now)
            == "2027-01-01T00:00:00")
    # a malformed stored value reads as absent
    assert _reopen_stamp.next_stamp({FIELD: "garbage"}, now) == now


def test_the_field_is_registered_in_the_goal_field_allowlist():
    """The update endpoint refuses unknown names and goal-field-census-ratchet
    counts them, so an unregistered stamp would read as a bypassed gate.
    Checked through the module's constant, as the writers and the merge reach it."""
    assert FIELD == "reopened_at"
    assert _goal_fields.is_known(FIELD)
    assert FIELD not in _goal_fields.GOAL_STRAY_FIELDS


# --- the merge, on every route -------------------------------------------------

def test_a_reopen_survives_a_stale_close_on_every_route():
    reopened, closed = _reopened(), _closed()
    for label, g in _all_routes(reopened, closed):
        assert g["status"] == "pending", label
        assert g[FIELD] == T_REOPEN, label
        assert g == reopened, f"{label}: the reopened record should come back whole"
    assert _byte_stable(reopened, closed)


def test_positive_control_an_unstamped_reopen_is_still_undone():
    """The same reopen without its stamp: terminal-dominates puts the close back.
    This is the defect, and the stated limit for reopens made before the fix."""
    unstamped = _without_stamp(_reopened())
    for label, g in _all_routes(unstamped, _closed()):
        assert g["status"] == "completed", label
        assert FIELD not in g, label


def test_a_copy_that_never_saw_the_close_still_cannot_revert_it():
    """The 2026-07-03 protection is unchanged: neither copy carries a stamp, so
    the terminal status dominates even a later edit made on a pre-close copy."""
    stale = _goal(status="in-progress", progress_note="work in flight",
                  last_modified=T_EDIT)
    for label, g in _all_routes(stale, _closed()):
        assert g["status"] == "completed", label
    assert _byte_stable(stale, _closed())


def test_a_reclose_keeps_its_reopens_epoch_and_wins_in_both_orders():
    reclosed = _reopened(status="completed", completed_at=T_RECLOSE,
                         last_modified=T_RECLOSE)
    for label, g in _all_routes(_reopened(), reclosed):
        assert g["status"] == "completed", label
        assert g[FIELD] == T_REOPEN, label
    assert _byte_stable(_reopened(), reclosed)


def test_a_reclose_without_a_fresh_completed_at_still_wins():
    """A bare status write re-closes without stamping completed_at (the writers
    stamp it only when it is absent), so the re-closed copy carries the FIRST
    close's completed_at. It shares the reopen's epoch, so it wins in both
    argument orders, also against a reopened copy edited after the re-close."""
    reclosed = _reopened(status="completed", last_modified=T_RECLOSE)
    assert reclosed["completed_at"] == T_CLOSE
    for reopened in (_reopened(),
                     _reopened(progress_note="late edit", last_modified=T_LATE)):
        for label, g in _all_routes(reopened, reclosed):
            assert g["status"] == "completed", label
            assert g[FIELD] == T_REOPEN, label
        assert _byte_stable(reopened, reclosed)


def test_a_close_made_on_a_copy_that_never_saw_the_reopen_loses_to_it():
    """The policy of : the merge cannot order a close and a reopen
    made on two boxes by their clocks, and only the stamp records what a copy
    saw. So a close that is LATER by the clock, made on a copy that never saw
    the reopen, loses to the reopen."""
    late_close = _closed(completed_at=T_RECLOSE, last_modified=T_RECLOSE)
    for label, g in _all_routes(_reopened(), late_close):
        assert g["status"] == "pending", label
        assert g[FIELD] == T_REOPEN, label
    assert _byte_stable(_reopened(), late_close)


def test_a_second_reopen_outranks_a_reclose_of_the_first():
    reclosed = _reopened(status="completed", last_modified=T_RECLOSE)
    second = _reopened(**{"last_modified": T_REOPEN2, FIELD: T_REOPEN2})
    for label, g in _all_routes(reclosed, second):
        assert g["status"] == "pending", label
        assert g[FIELD] == T_REOPEN2, label
    assert _byte_stable(reclosed, second)


def test_a_stale_close_with_a_later_edit_keeps_both_the_reopen_and_the_edit():
    """The stale closed copy wins the base pick (its edit is newer than the
    reopen), so the record is built from it, and the stamp still decides the
    status."""
    edited = _closed(progress_note="edit on the stale copy", last_modified=T_EDIT)
    for label, g in _all_routes(_reopened(), edited):
        assert g["status"] == "pending", label
        assert g["progress_note"] == "edit on the stale copy", label
        assert g[FIELD] == T_REOPEN, label
    assert _byte_stable(_reopened(), edited)


def test_a_reopen_to_in_progress_keeps_its_status_and_claim_over_a_stale_close():
    claimed = _reopened(status="in-progress", claimed_by="agent-a",
                        claimed_at="2026-11-18T19:26:00")
    for label, g in _all_routes(claimed, _closed()):
        assert g["status"] == "in-progress", label
        assert g.get("claimed_by") == "agent-a", label
        assert g.get("claimed_at") == "2026-11-18T19:26:00", label
    assert _byte_stable(claimed, _closed())


def test_a_recurring_goal_ignores_the_stamp():
    """Recurring goals cycle, so their status rides the base pick. A stamp on a
    recurring copy (the writers never set one; this models a hand-written value)
    must not decide: the later copy's status stands."""
    later = _goal(recurring=True, interval_hours=24, status="pending",
                  last_modified=T_EDIT)
    stamped = _goal(**{"recurring": True, "interval_hours": 24,
                       "status": "in-progress", "last_modified": T_REOPEN,
                       FIELD: T_REOPEN})
    for label, g in _all_routes(later, stamped):
        assert g["status"] == "pending", label
    assert _byte_stable(later, stamped)


def test_a_malformed_stamp_takes_no_part_in_the_status():
    for bad in ("yesterday", "2026-02-30T10:00:00"):
        damaged = _reopened(**{FIELD: bad})
        for label, g in _all_routes(damaged, _closed()):
            assert g["status"] == "completed", f"{bad}: {label}"
            # a value held by one side survives like any other one-sided key
            assert g[FIELD] == bad, f"{bad}: {label}"
        assert _byte_stable(damaged, _closed())


def test_a_well_formed_stamp_beats_a_malformed_one():
    damaged_close = _closed(**{FIELD: "garbage", "last_modified": T_EDIT})
    for label, g in _all_routes(_reopened(), damaged_close):
        assert g["status"] == "pending", label
        assert g[FIELD] == T_REOPEN, label
    assert _byte_stable(_reopened(), damaged_close)


# --- the three recorded events ------------------------------------------------

# The merge-repro outputs of the  audit
# (world/audit-reports//2026-11-18-reopen-undone-by-merge/out/) read each
# event at its stored versions: the reopened copy that the put-back replaced, and the
# copy from before the reopen that the merge met (two for ). Below are the
# times those records carried, with the stamp the reopen write would have written: its
# own moment, which the audit's census dates by the version that changed the status
# (its README). Each reopened copy carries a last_modified later than its reopen.
#  set status alone back to pending. After the reopen of  and of
#  the reopener set the close fields to null (guard-7511); no case above
# builds that record. Status, last_modified and completed_at are as recorded; the
# other close fields carry placeholder values.
_CLOSE_FIELDS = ("completed_at", "completed_date", "completed_by", "completed_by_sid",
                 "outcome_note")
_CLEARED = dict.fromkeys(_CLOSE_FIELDS)


def _close(completed_at: str) -> dict:
    """The close fields as the close path leaves them."""
    return {"completed_at": completed_at, "completed_date": completed_at[:10],
            "completed_by": "agent-a", "completed_by_sid": "sid-a",
            "outcome_note": "what the close recorded"}


# (goal, the reopen write's moment, store side, stale sides)
_RECORDED = (
    ("g-384-17", "2026-11-18T14:10:15",
     {"last_modified": "2026-11-18T14:10:26", **_close("2026-11-18T13:47:10")},
     ({"last_modified": "2026-11-18T13:47:16", **_close("2026-11-18T13:47:10")},
      {"last_modified": "2026-11-18T13:47:10", **_close("2026-11-18T13:47:10")})),
    ("g-384-11", "2026-11-15T14:31:48",
     {"last_modified": "2026-11-15T14:32:35", **_CLEARED},
     ({"last_modified": "2026-11-15T14:31:20", **_close("2026-11-15T13:42:06")},)),
    ("g-374-1740", "2026-11-10T14:33:40",
     {"last_modified": "2026-11-10T14:33:57", **_CLEARED},
     ({"last_modified": "2026-11-10T14:33:33", **_close("2026-11-09T13:26:18")},)),
)


def test_the_three_recorded_reopens_hold_once_stamped():
    """Without a stamp each event merges to what the store recorded: status alone
    set back to completed, every other field as the store side had it, the cleared
    close fields still null. With the stamp its reopen write would have written,
    the store side comes back whole on every route and in both argument orders."""
    for gid, stamp, store, stales in _RECORDED:
        unstamped = _goal(status="pending", **store)
        reopened = {**unstamped, FIELD: stamp}
        for fields in stales:
            stale = _goal(status="completed", **fields)
            for label, g in _all_routes(unstamped, stale):
                assert g == {**unstamped, "status": "completed"}, f"{gid} unstamped, {label}"
            for label, g in _all_routes(reopened, stale):
                assert g == reopened, f"{gid}, {label}"
            assert _byte_stable(reopened, stale), gid


# --- two properties over a small exhaustive domain ----------------------------

_STATUSES = ("pending", "in-progress", "completed")
_STAMPS = (None, T_REOPEN, T_REOPEN2)
_TIMES = (T_CLOSE, T_RECLOSE, T_LATE)


def _domain() -> list:
    out = []
    for status, stamp, lm in itertools.product(_STATUSES, _STAMPS, _TIMES):
        g = _goal(status=status, last_modified=lm)
        if stamp is not None:
            g[FIELD] = stamp
        out.append(g)
    return out


def test_pairs_commute_byte_for_byte_and_absorb_a_replayed_input():
    """Every ordered pair over status x stamp x last_modified (27 copies).
    merge(x, y) and merge(y, x) are the same bytes; merging the result with
    itself, or replaying either input into it, changes no field. The code
    before this fix failed the replay (measured 2026-11-19): two open copies
    with the same last_modified, one of them stamped, merged to one status,
    and replaying an input flipped it, because the merged record carries the
    stamp and so turns the content tiebreak of _order_by_ts the other way."""
    dom = _domain()
    for x, y in itertools.product(dom, repeat=2):
        bx, by = _blob(x), _blob(y)
        m = cm.merge_aspirations(bx, by)
        assert m == cm.merge_aspirations(by, bx), (x, y)
        g = _merged_goal(m)
        for again in (m, bx, by):
            assert _merged_goal(cm.merge_aspirations(m, again)) == g, (x, y, again)


def _epoch(g: dict) -> str:
    stamp = _reopen_stamp.read(g)
    return "" if stamp is None else stamp     # no stamp sorts oldest


def test_a_fold_is_closed_exactly_when_a_copy_in_the_newest_epoch_is_closed():
    """Every triple over the same domain, folded in all three association
    orders. The result is terminal if and only if some copy that carries the
    newest stamp is terminal, so fold order never decides open against closed.
    The old rule broke this whenever a closed copy from an older epoch met a
    reopen."""
    dom = _domain()
    terminal = set(cm._TERMINAL_STATUSES)
    for x, y, z in itertools.product(dom, repeat=3):
        newest = max(_epoch(c) for c in (x, y, z))
        want = any(c["status"] in terminal
                   for c in (x, y, z) if _epoch(c) == newest)
        for r in (cm._merge_goal(cm._merge_goal(x, y), z),
                  cm._merge_goal(cm._merge_goal(y, z), x),
                  cm._merge_goal(cm._merge_goal(x, z), y)):
            assert (r["status"] in terminal) == want, (x, y, z, r)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-v"]))
