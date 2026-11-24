"""test_goal_field_amendment_survives_merge.py — a STAMPED field-only amendment to a goal
survives a goal merge in every shape of the handler probe, on every route and in both
argument orders (g-115-15406).

THE DEFECT. The stale-blocker cascades rewrite a dependent goal's blocked_by without moving
its last_modified. coordination_merge._merge_goal takes a whole-record base copy picked by
last_modified and, on a tie, by canonical JSON, so the amended copy and its stale ancestor
tie and the content tiebreak can put the removed blocker back in BOTH argument orders
(measured live on g-384-27, 161.5 s after the removal). A stale copy that carries a LATER
last_modified from an unrelated edit wins outright (shape 5 of the probe).

THE FIX is two halves (rb-5493). This file pins the RESOLVER half: a writer stamps
amended_fields[<field>] in the same mutation as the field, and the copy with the strictly
later stamp decides blocked_by / blocked_since, absence included. The writer half is a
separate change; until it lands no record carries a stamp, and the unstamped controls below
prove the tier is inert for such records. A positive control proves the defect reproduces
without a stamp, so the stamped assertions cannot pass vacuously.
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import coordination_merge as cm  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ledger = _load("git_merge_ayoai_ledger_for_amend_tests", "git-merge-ayoai-ledger.py")

T0 = "2026-11-18T16:00:00"       # both copies' last_modified in the tie shapes
S1 = "2026-11-18T16:12:06"       # the cascade's amendment stamp (last_modified NOT moved)
S2 = "2026-11-18T16:30:00"       # a later stamped write
T_LATER = "2026-11-18T16:20:00"  # an unrelated edit on the stale copy


def _goal(**kw) -> dict:
    g = {"id": "g-9-1", "alloc_nonce": "nonce-g-9-1", "title": "dependent goal",
         "created_at": "2026-11-01T00:00:00", "status": "blocked", "recurring": False,
         "priority": "MEDIUM", "blocked_by": ["g-9-5", "g-9-4"],
         "blocked_since": "2026-11-10T00:00:00", "last_modified": T0}
    g.update(kw)
    return g


def _cascade(stale: dict, removed: str) -> dict:
    """The stale-blocker cascade's write on a copy of `stale`: the list without the
    resolved blocker, blocked_since cleared and status restored when it empties,
    last_modified UNMOVED, stamps written in the same mutation."""
    left = [b for b in stale["blocked_by"] if b != removed]
    g = dict(stale, blocked_by=left, amended_fields={"blocked_by": S1})
    if not left:
        g.update(blocked_since=None, status="pending",
                 amended_fields={"blocked_by": S1, "blocked_since": S1})
    return g


def _both(a: dict, b: dict) -> dict:
    """Merge in both argument orders, assert byte-equal results, return one."""
    ab, ba = cm._merge_goal(a, b), cm._merge_goal(b, a)
    assert json.dumps(ab) == json.dumps(ba), (ab, ba)
    return ab


def test_positive_control_unstamped_removal_is_undone_in_both_orders():
    """The defect: with the removed blocker sorting HIGH, the stale copy's canonical JSON
    is the greater one, so it wins the tie in BOTH orders and the removal is undone."""
    stale = _goal()
    amended = dict(stale, blocked_by=["g-9-4"])           # g-9-5 removed, no stamp
    assert _both(stale, amended)["blocked_by"] == ["g-9-5", "g-9-4"]


def test_stamped_removal_survives_a_last_modified_tie_in_both_orders():
    for removed in ("g-9-5", "g-9-4"):                    # sorts high / sorts low
        stale = _goal()
        merged = _both(stale, _cascade(stale, removed))
        assert merged["blocked_by"] == [b for b in stale["blocked_by"] if b != removed], removed
        assert merged["status"] == "blocked", removed     # a blocker is left: no restore
        assert merged["amended_fields"] == {"blocked_by": S1}, removed


def test_stamped_removal_survives_a_stale_copy_with_later_last_modified():
    """Shape 5: the stale copy carries a later last_modified from an unrelated edit, so it
    wins the whole-record base pick. The stamped field still comes from the amended copy
    and the unrelated edit is kept."""
    stale = _goal(priority="HIGH", last_modified=T_LATER)
    merged = _both(stale, _cascade(_goal(), "g-9-5"))
    assert merged["blocked_by"] == ["g-9-4"]
    assert merged["priority"] == "HIGH" and merged["last_modified"] == T_LATER


def test_emptying_the_list_restores_status_on_a_stale_base_both_orders():
    """The cascade empties blocked_by, clears blocked_since and flips blocked -> pending
    (g-115-6262). The stale base says blocked; the merge must not hand back the
    reason-less-blocked state (status blocked, blocked_by [], no blocker_ref)."""
    for stale in (_goal(blocked_by=["g-9-5"]),
                  _goal(blocked_by=["g-9-5"], priority="HIGH", last_modified=T_LATER)):
        merged = _both(stale, _cascade(_goal(blocked_by=["g-9-5"]), "g-9-5"))
        assert merged["blocked_by"] == [] and merged["blocked_since"] is None
        assert merged["status"] == "pending"


def test_status_restore_stays_inside_the_writers_guard_triple():
    empty = _cascade(_goal(blocked_by=["g-9-5"]), "g-9-5")
    # a structured blocker is a separate axis the writer never touches
    stale = _goal(blocked_by=["g-9-5"], blocker_ref={"type": "dependency"})
    assert _both(stale, dict(empty, blocker_ref={"type": "dependency"}))["status"] == "blocked"
    # only blocked is ours to undo: a claimed copy keeps its status
    stale = _goal(blocked_by=["g-9-5"], status="in-progress")
    assert _both(stale, empty)["status"] == "in-progress"
    # a stamped copy that RE-BLOCKS does not touch status
    reblock = _goal(blocked_by=["g-9-8"], blocked_since=S2,
                    amended_fields={"blocked_by": S2, "blocked_since": S2})
    assert _both(_goal(blocked_by=["g-9-5"]), reblock)["blocked_by"] == ["g-9-8"]


def test_stamped_amendment_with_a_moved_last_modified_is_kept():
    """Shape 4, the control: an amendment that moved last_modified wins the base pick."""
    stale = _goal()
    amended = dict(_cascade(stale, "g-9-5"), last_modified=S1)
    assert _both(stale, amended)["blocked_by"] == ["g-9-4"]


def test_a_later_stamp_beats_an_earlier_stamp_in_either_order():
    cleared = _cascade(_goal(blocked_by=["g-9-5"]), "g-9-5")          # stamps S1
    reblock = _goal(blocked_by=["g-9-8"], blocked_since=S2,
                    amended_fields={"blocked_by": S2, "blocked_since": S2})
    merged = _both(cleared, reblock)
    assert merged["blocked_by"] == ["g-9-8"] and merged["blocked_since"] == S2
    older = dict(reblock, amended_fields={"blocked_by": "2026-11-18T16:00:01",
                                          "blocked_since": "2026-11-18T16:00:01"})
    assert _both(cleared, older)["blocked_by"] == []


def test_a_stamped_pop_is_a_deletion_and_an_unstamped_pop_comes_back():
    stale = _goal()
    popped = {k: v for k, v in stale.items() if k != "blocked_since"}
    assert "blocked_since" in _both(stale, popped)                   # control: resurrected
    stamped = dict(popped, amended_fields={"blocked_since": S1})
    assert "blocked_since" not in _both(stale, stamped)


def test_stamp_maps_union_per_key_and_serialize_identically():
    a = _goal(amended_fields={"blocked_since": S2, "blocked_by": S1})
    b = _goal(amended_fields={"blocked_by": S2})
    merged = _both(a, b)
    assert list(merged["amended_fields"].items()) == [("blocked_by", S2), ("blocked_since", S2)]


def test_a_non_dict_stamp_map_is_ignored_not_fatal():
    good = _cascade(_goal(), "g-9-5")
    merged = _both(_goal(amended_fields="garbage"), good)
    assert merged["blocked_by"] == ["g-9-4"]
    assert merged["amended_fields"] == {"blocked_by": S1}


def test_unstamped_records_get_no_stamp_map():
    merged = _both(_goal(), _goal(priority="HIGH", last_modified=T_LATER))
    assert "amended_fields" not in merged and merged["priority"] == "HIGH"


def test_commutative_and_idempotent_over_stamped_and_unstamped_pairs():
    one = _goal(blocked_by=["g-9-5"])
    recs = [
        _goal(), one, _goal(priority="HIGH", last_modified=T_LATER),
        _cascade(_goal(), "g-9-5"), _cascade(_goal(), "g-9-4"), _cascade(one, "g-9-5"),
        _goal(blocked_by=["g-9-8"], blocked_since=S2,
              amended_fields={"blocked_by": S2, "blocked_since": S2}),
        dict({k: v for k, v in _goal().items() if k != "blocked_since"},
             amended_fields={"blocked_since": S1}),
    ]
    for x, y in itertools.permutations(recs, 2):
        assert json.dumps(cm._merge_goal(x, y)) == json.dumps(cm._merge_goal(y, x)), (x, y)
    for x in recs:
        assert json.dumps(cm._merge_goal(x, x)) == json.dumps(x), x


def _blob(goal: dict) -> bytes:
    asp = {"id": "asp-1", "status": "active", "goals": [goal]}
    return (json.dumps(asp, ensure_ascii=True) + "\n").encode()


def _merged_goal(blob: bytes) -> dict:
    recs = [json.loads(ln) for ln in blob.decode().splitlines() if ln.strip()]
    assert len(recs) == 1 and len(recs[0]["goals"]) == 1, recs
    return recs[0]["goals"][0]


def test_stamped_removal_survives_on_every_route_and_order():
    for stale in (_goal(), _goal(priority="HIGH", last_modified=T_LATER)):
        writer, peer = _blob(_cascade(_goal(), "g-9-5")), _blob(stale)
        routes = [("own-cloud writer,peer", cm.merge_aspirations(writer, peer)),
                  ("own-cloud peer,writer", cm.merge_aspirations(peer, writer))]
        for path in ("aspirations.jsonl", "agents/alpha/aspirations.jsonl"):
            routes.append((f"git {path} ours=writer", ledger.merge_bytes(path, writer, peer, base=peer)))
            routes.append((f"git {path} ours=peer", ledger.merge_bytes(path, peer, writer, base=peer)))
        for label, merged in routes:
            assert _merged_goal(merged)["blocked_by"] == ["g-9-4"], label
