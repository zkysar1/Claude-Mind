"""test_stored_waits.py -- stored waits are retired once a claim has crossed them, and
capped (g-353-13715).

The defect. A Body that releases a goal while a named gate is shut stores that gate as a
predicate in verification.preconditions, through goal-precondition-set.sh. Nothing ever took
one out: g-370-09 carried 19 of them in a 39.7 KB verification block going back to
2026-11-16, every one evaluated at every selection (a command wait runs its command) and
every one riding every claim response. rb-5345: a gate that only accumulates becomes a
ratchet, so the clear ships in the same change as the gate.

Four layers, each pinned where it lives:
  1. gates/stored_waits.py (pure): what counts as spent, the retire, the cap decision, the
     config reader.
  2. goal-precondition-set.py (the one writer): stamps what it stores, refreshes a wait the
     current claim has crossed, refuses a store past the cap (rc 8), and --retire-id removes
     the named entries and nothing else. Pinned over a stub store, and end to end through the
     real wrapper, a real daemon and the record on disk.
  3. the daemon, over a real in-process daemon (DaemonFixture): release, complete-by and a
     terminal status retire the waits the ending claim crossed and nothing else (an entry with
     no stamp, a selector_skip entry, one stored during the claim, a string entry and an entry
     with no id all stay), a retire that would START a not-due hold is skipped, and update-goal
     refuses a verification write that grows the goal past the cap (Layer 0f), introduced-only.
  4. the shipped config: stored_waits.max_per_goal yields a cap, so the cap is reachable
     (guard-4989: a cap no path can reach is dead code).

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_stored_waits.py
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402  (: the daemon layer under test)

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
for _p in (CORE_SCRIPTS, SCRIPT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _daemon_fixture import DaemonFixture  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from gates import stored_waits as SW  # noqa: E402
from test_goal_precondition_set import NEW, OLD, OTHER, PCS, WRAPPER, _Store, _main, _verification  # noqa: E402  (the writer's own harness, imported so a second copy cannot drift)

CLAIMED = "2026-12-12T10:00:00"
NOW = "2026-12-12T12:00:00"


def wt(wid="pc-a", stored=None, **extra) -> dict:
    """A wait entry as the writer stores it; stored is the stamp."""
    entry = {"id": wid, "type": "after_time", "after": "2026-12-20T00:00:00"}
    if stored is not None:
        entry["stored_at"] = stored
    entry.update(extra)
    return entry


def ver(*pcs, **extra) -> dict:
    return dict({"outcomes": ["o1"], "checks": [{"type": "file_check", "path": "x"}],
                 "preconditions": list(pcs)}, **extra)


def live(n: int, prefix: str = "pc-live") -> list:
    return [wt("%s-%02d" % (prefix, i)) for i in range(n)]


def names(verification: dict) -> list:
    return [p if isinstance(p, str) else p.get("id") for p in verification["preconditions"]]


# ── 1. the pure module ───────────────────────────────────────────────────────

def test_parse_ts_reads_the_first_nineteen_characters():
    want = datetime(2026, 12, 12, 10, 0, 0)
    assert SW.parse_ts("2026-12-12T10:00:00") == want
    assert SW.parse_ts("  2026-12-12T10:00:00  ") == want
    assert SW.parse_ts("2026-12-12T10:00:00.123456") == want
    assert SW.parse_ts("2026-12-12T10:00:00+00:00") == want


@pytest.mark.parametrize("bad", [None, 0, 7.5, [], {}, "", "   ", "not a time", "2026-13-45T99:99:99"])
def test_parse_ts_returns_none_for_anything_that_is_not_a_timestamp(bad):
    assert SW.parse_ts(bad) is None


def test_stamp_returns_a_copy_and_leaves_the_entry_alone():
    entry = {"id": "pc-1"}
    out = SW.stamp(entry, NOW)
    assert out == {"id": "pc-1", "stored_at": NOW} and entry == {"id": "pc-1"}


@pytest.mark.parametrize("entry, claimed, spent", [
    (wt(stored="2026-12-12T09:59:59"), CLAIMED, True),                       # stored before the claim began
    (wt(stored="2026-12-12T10:00:00"), CLAIMED, False),                      # stored AT its start: not crossed
    (wt(stored="2026-12-12T10:00:01"), CLAIMED, False),                      # stored during the claim
    (wt(), CLAIMED, False),                                                   # no stamp: a standing condition
    (wt(stored="not a time"), CLAIMED, False),                                # an unreadable stamp proves nothing
    (wt(stored="2026-12-12T09:00:00", selector_skip=True), CLAIMED, False),   # the selector never evaluates it
    (wt(stored="2026-12-12T09:00:00", selector_skip=False), CLAIMED, True),   # a falsy flag does not exempt
    (wt(stored="2026-12-12T09:00:00", box_local=True), CLAIMED, False),       # one box's verdict: retired by id only
    (wt(stored="2026-12-12T09:00:00", box_local="true"), CLAIMED, True),      # only the JSON boolean counts
    (wt("", stored="2026-12-12T09:00:00"), CLAIMED, False),                   # no usable id to name it
    (wt("   ", stored="2026-12-12T09:00:00"), CLAIMED, False),
    ({"type": "after_time", "stored_at": "2026-12-12T09:00:00"}, CLAIMED, False),
    (wt(stored="2026-12-12T09:00:00"), None, False),                          # not claimed: nothing was crossed
    (wt(stored="2026-12-12T09:00:00"), "garbage", False),
    ("a bare string wait", CLAIMED, False),
    (None, CLAIMED, False),
    (7, CLAIMED, False),
])
def test_is_spent(entry, claimed, spent):
    assert SW.is_spent(entry, claimed) is spent


def test_retire_spent_removes_only_the_spent_in_stored_order_and_keeps_everything_else():
    pre = ver(wt("pc-1", "2026-12-12T09:00:00"), wt("pc-2"), wt("pc-3", "2026-12-11T00:00:00"),
              wt("pc-4", "2026-12-12T11:00:00"), "bare", extra_key="kept")
    before = copy.deepcopy(pre)
    new, ids = SW.retire_spent(pre, CLAIMED)
    assert ids == ["pc-1", "pc-3"]
    assert names(new) == ["pc-2", "pc-4", "bare"]
    assert {k: v for k, v in new.items() if k != "preconditions"} == \
           {k: v for k, v in pre.items() if k != "preconditions"}
    assert pre == before, "the input is never mutated"
    assert new is not pre


@pytest.mark.parametrize("verification", [
    None, "oops", [], {}, {"preconditions": None}, {"preconditions": "x"}, {"preconditions": []},
    ver(wt("pc-1"), wt("pc-2", "2026-12-12T10:00:00")),
], ids=["none", "string", "list", "empty", "null-list", "string-list", "no-entries", "nothing-spent"])
def test_retire_spent_returns_the_same_object_when_nothing_is_spent(verification):
    new, ids = SW.retire_spent(verification, CLAIMED)
    assert new is verification and ids == []


def test_a_box_local_wait_is_crossed_but_never_retired():
    pre = ver(wt("pc-1", "2026-12-12T09:00:00"), wt("pc-box", "2026-12-12T09:00:00", box_local=True))
    new, ids = SW.retire_spent(pre, CLAIMED)
    assert ids == ["pc-1"] and names(new) == ["pc-box"]
    assert SW.is_crossed(pre["preconditions"][1], CLAIMED) is True
    assert len(SW.live_entries(pre, CLAIMED)) == 1, "a kept wait takes room under the cap"


@pytest.mark.parametrize("limit, crossed", [
    ("2026-12-12T09:59:59", False), (CLAIMED, False), ("2026-12-12T10:00:01", True), ("soon", True), (None, True)],
    ids=["passed", "passed-at-the-claim", "still-ahead", "unreadable", "none"])
def test_a_wait_whose_time_limit_brought_the_goal_back_is_not_crossed(limit, crossed):
    """: the claim that is ending may rest on the limit alone, so it does not show that the event came."""
    pre = ver(wt("pc-1", "2026-12-12T09:00:00", net_at=limit))
    assert SW.is_crossed(pre["preconditions"][0], CLAIMED) is crossed
    new, ids = SW.retire_spent(pre, CLAIMED)
    assert ids == (["pc-1"] if crossed else []) and (new is pre) is not crossed


def ev(wid, stored=None, **extra) -> dict:
    """A wait on an event, where wt is a clock."""
    return wt(wid, stored, type="file_check", path="reply.json", **extra)


#: Two waits whose limit had passed when the claim began: one the writer stored, one the goal was filed with.
RAN_OUT = [ev("pc-ran-out", "2026-12-12T09:00:00", net_at="2026-12-12T09:30:00"), ev("pc-filed", net_at=CLAIMED)]
DURING = "2026-12-12T10:30:00"


@pytest.mark.parametrize("stored, gone", [
    ([ev("pc-new", DURING)], ["pc-ran-out", "pc-filed"]), ([ev("pc-new", CLAIMED)], ["pc-ran-out", "pc-filed"]),
    ([], []), ([ev("pc-standing")], []), ([ev("pc-box-new", DURING, box_local=True)], []), ([ev("", DURING)], []),
    ([ev("pc-older", "2026-12-12T09:00:00")], ["pc-older"]), ([wt("pc-clock", DURING)], []),
    ([ev("pc-guard", DURING, no_limit="production is on hold, its owner ends it")], []),
], ids=["a-new-wait", "stored-as-the-claim-began", "none", "one-filed-with-the-goal", "a-pin", "one-with-no-name",
        "one-the-claim-crossed", "a-clock", "a-guard-confirmed"])
def test_a_wait_the_claim_stored_takes_the_place_of_those_that_ran_out(stored, gone):
    """: the claimer was told that nobody had seen those events, and chose what to wait for now. Kept
    beside it they would hold the goal back when the new wait opens, and every hand-back would add one more. A
    clock (worker-release.py stores one for "net <date>") says only when to look again, a guard only what else
    has to end."""
    rest = [ev("pc-ahead", net_at=DURING), ev("pc-box", net_at=CLAIMED, box_local=True),
            wt("pc-old-clock", net_at=CLAIMED), "bare"]
    pre = ver(*RAN_OUT, *rest, *stored)
    new, ids = SW.retire_spent(pre, CLAIMED)
    assert ids == gone and names(new) == [n for n in names(pre) if n not in gone]
    assert SW.live_entries(pre, CLAIMED) == new["preconditions"], "the cap counts what stays"
    assert SW.retire_spent(pre, None) == (pre, []), "with no claim nothing was replaced"


def test_a_wait_that_ran_out_is_kept_by_storing_it_again():
    again = dict(RAN_OUT[0], stored_at=DURING, net_at="2026-12-13T10:30:00")
    new, ids = SW.retire_spent(ver(again, RAN_OUT[1]), CLAIMED)
    assert ids == ["pc-filed"] and new["preconditions"] == [again]


def test_live_entries_counts_everything_not_spent_and_a_string_takes_room_too():
    v = ver(wt("pc-1", "2026-12-12T09:00:00"), wt("pc-2"), "bare", {"type": "after_time"})
    assert len(SW.live_entries(v, CLAIMED)) == 3
    assert len(SW.live_entries(v)) == 4, "without a claim nothing is spent"
    assert SW.live_entries(None, CLAIMED) == [] and SW.live_entries({"preconditions": 5}) == []


@pytest.mark.parametrize("cfg, cap", [
    ({"stored_waits": {"max_per_goal": 10}}, 10),
    ({"stored_waits": {"max_per_goal": 1}}, 1),
    ({"stored_waits": {"max_per_goal": 0}}, None),
    ({"stored_waits": {"max_per_goal": -3}}, None),
    ({"stored_waits": {"max_per_goal": True}}, None),
    ({"stored_waits": {"max_per_goal": "10"}}, None),
    ({"stored_waits": {"max_per_goal": 10.0}}, None),
    ({"stored_waits": {}}, None),
    ({"stored_waits": None}, None),
    ({"stored_waits": 10}, None),
    ({}, None), (None, None), ("x", None), ([], None),
])
def test_cap_from_config_takes_a_positive_integer_and_nothing_else(cfg, cap):
    assert SW.cap_from_config(cfg) == cap


def test_the_shipped_config_yields_a_cap():
    """guard-4989 / rb-216: a cap no path can reach is dead code. The one value lives in the
    config, so a config that stopped yielding one would switch both enforcement layers off."""
    from _config_overlay import merged_config
    cap = SW.cap_from_config(merged_config("aspirations.yaml"))
    assert cap is not None, "core/config/aspirations.yaml stored_waits.max_per_goal is missing or unreadable"
    # Not below the 99th percentile of open goals (8 waits, measured 2026-12-12 over 645 goals), or it
    # refuses ordinary goals; below the 19 that  piled up, or it re-admits that pile.
    assert 8 <= cap < 19, cap


def test_evaluate_cap_paths():
    old = ver(*live(3))
    within = SW.evaluate_cap(old, ver(*live(3, "pc-other")), 3, goal_id="g-1")
    assert (within["decision_path"], within["refuse"], within["message"]) == ("within-cap", False, None)

    grown = SW.evaluate_cap(old, ver(*live(4)), 3, goal_id="g-1")
    assert grown["refuse"] is True and grown["decision_path"] == "cap-exceeded"
    assert (grown["live_old"], grown["live_new"], grown["cap"]) == (3, 4, 3)
    assert grown["ids"] == ["pc-live-00", "pc-live-01", "pc-live-02", "pc-live-03"]
    for needle in ("stored_wait_cap", "g-1 would carry 4 live stored waits", "cap of 3", "it carries 3 now",
                   "NOTHING WAS WRITTEN", "stored_waits.max_per_goal", "pc-live-00", "pc-live-03",
                   "goal-precondition-set.sh g-1 --retire-id", "the same id replaces in place"):
        assert needle in grown["message"], needle

    pile = ver(*live(6))      # a legacy pile already over the cap
    assert SW.evaluate_cap(pile, ver(*live(6, "pc-new")), 3)["decision_path"] == "not-grown"
    assert SW.evaluate_cap(pile, ver(*live(5)), 3)["decision_path"] == "not-grown"
    assert SW.evaluate_cap(pile, ver(*live(5)), 3)["refuse"] is False, "shrinking a pile is never refused"
    assert SW.evaluate_cap(pile, ver(*live(7)), 3)["refuse"] is True, "growing it by one is"

    off = SW.evaluate_cap(old, ver(*live(99)), None)
    assert (off["decision_path"], off["refuse"], off["message"]) == ("no-cap", False, None)


def test_evaluate_cap_does_not_count_spent_entries():
    spent = [wt("pc-sp-%d" % i, "2026-12-12T09:00:00") for i in range(5)]
    old, new = ver(*spent, *live(2)), ver(*spent, *live(3))
    ok = SW.evaluate_cap(old, new, 3, claimed_at=CLAIMED)
    assert ok["refuse"] is False and (ok["live_old"], ok["live_new"]) == (2, 3)
    assert SW.evaluate_cap(old, new, 3)["refuse"] is True, "with no claim to cross them they all count"


def test_the_refusal_lists_eight_ids_and_counts_the_rest():
    r = SW.evaluate_cap(ver(*live(10)), ver(*live(12)), 10, goal_id="g-1")
    assert "pc-live-00" in r["message"] and "pc-live-07" in r["message"]
    assert "pc-live-08" not in r["message"] and "and 4 more" in r["message"]
    assert "stored 2026" not in r["message"], "an unstamped entry is listed by id alone"
    stamped = SW.evaluate_cap(ver(wt("pc-s", "2026-12-12T09:00:00")), ver(wt("pc-s", "2026-12-12T09:00:00"), wt("pc-t")), 1)
    assert "pc-s stored 2026-12-12T09:00:00" in stamped["message"]


def test_evaluate_cap_never_raises_on_odd_entries_or_a_hostile_goal_id():
    odd = ver({"id": "{0} %s {x}"}, "str", None, 7, {"id": 5}, {"id": "\u00fc" * 100})
    r = SW.evaluate_cap(ver(), odd, 1, goal_id="g-{1}%s")
    assert r["refuse"] is True and "g-{1}%s would carry" in r["message"]
    assert "(unnamed entry)" in r["message"]
    assert SW.evaluate_cap(None, None, 1)["decision_path"] == "within-cap"


# ── 2. the writer ────────────────────────────────────────────────────────────

def test_plan_store_stamps_what_it_adds_and_what_it_replaces():
    pre = _verification()
    entry = {"type": "after_time", "id": "pc-later", "after": "2026-12-20T00:00:00"}
    new, action = PCS.plan_store(pre, entry, NOW)
    assert action == "added" and new["preconditions"][-1] == dict(entry, stored_at=NOW)
    assert new["preconditions"][:2] == pre["preconditions"], "an entry the writer was not asked about is never stamped"
    new, action = PCS.plan_store(pre, NEW, NOW)
    assert action == "replaced" and new["preconditions"][0] == dict(NEW, stored_at=NOW)
    assert pre == _verification(), "the input is never mutated"


def test_plan_store_ignores_a_stamp_the_caller_supplies():
    new, _ = PCS.plan_store(_verification(), dict(NEW, stored_at="1999-01-01T00:00:00"), NOW)
    assert new["preconditions"][0]["stored_at"] == NOW


def test_plan_store_judges_a_copied_entry_by_its_content_and_not_by_its_stamp():
    """A Body that copies a stored entry back verbatim, stamp and all, has stored the same wait:
    a live one stays exactly as it is (nothing written); only one the claim has crossed is refreshed."""
    copied = dict(OLD, stored_at="2026-12-12T11:30:00")
    pre = {"outcomes": [], "checks": [], "preconditions": [copy.deepcopy(copied), OTHER]}
    new, action = PCS.plan_store(pre, dict(copied), NOW, claimed_at="2026-12-12T11:00:00")
    assert action == "unchanged" and new == pre
    new, action = PCS.plan_store(pre, dict(copied), NOW, claimed_at="2026-12-12T12:00:00")
    assert action == "refreshed" and new["preconditions"][0] == dict(OLD, stored_at=NOW)


def test_plan_store_leaves_an_unstamped_entry_exactly_as_it_is():
    pre = _verification()
    new, action = PCS.plan_store(pre, OLD, NOW, claimed_at="2026-12-12T11:00:00")
    assert action == "unchanged" and new == pre and "stored_at" not in new["preconditions"][0]


@pytest.mark.parametrize("claimed", [None, "2026-12-12T11:00:00"], ids=["unclaimed", "claimed-before-it"])
def test_plan_store_leaves_a_live_stamped_entry_alone(claimed):
    pre = {"outcomes": [], "checks": [], "preconditions": [dict(OLD, stored_at="2026-12-12T11:30:00"), OTHER]}
    new, action = PCS.plan_store(pre, OLD, NOW, claimed_at=claimed)
    assert action == "unchanged" and new == pre


def test_plan_store_refreshes_a_wait_the_current_claim_has_crossed():
    pre = {"outcomes": [], "checks": [], "preconditions": [dict(OLD, stored_at="2026-12-12T09:00:00"), OTHER]}
    new, action = PCS.plan_store(pre, OLD, NOW, claimed_at="2026-12-12T10:00:00")
    assert action == "refreshed"
    assert new["preconditions"] == [dict(OLD, stored_at=NOW), OTHER]


def test_plan_store_refreshes_a_crossed_box_local_wait_stored_again():
    held = dict(OLD, box_local=True)
    pre = {"outcomes": [], "checks": [], "preconditions": [dict(held, stored_at="2026-12-12T09:00:00"), OTHER]}
    new, action = PCS.plan_store(pre, held, NOW, claimed_at="2026-12-12T10:00:00")
    assert action == "refreshed" and new["preconditions"] == [dict(held, stored_at=NOW), OTHER]


def test_retire_ids_removes_the_named_entries_and_reports_the_unknown():
    pre = _verification()
    new, missing = PCS.retire_ids(pre, ["pc-slot", "pc-ghost"])
    assert new["preconditions"] == [OTHER] and missing == ["pc-ghost"]
    assert {k: v for k, v in new.items() if k != "preconditions"} == \
           {k: v for k, v in pre.items() if k != "preconditions"}
    assert pre == _verification(), "the input is never mutated"
    keep = {"outcomes": [], "preconditions": ["a bare string", {"type": "host_is"}, copy.deepcopy(OLD)]}
    assert PCS.retire_ids(keep, ["pc-slot"])[0]["preconditions"] == ["a bare string", {"type": "host_is"}]


def test_verify_retire_judges_the_read_back_against_the_pre_read():
    pre = _verification()
    post, _ = PCS.retire_ids(pre, ["pc-slot"])
    assert PCS.verify_retire(pre, post, ["pc-slot"]) == []
    lost = copy.deepcopy(post)
    del lost["checks"]
    assert "keys beside preconditions" in PCS.verify_retire(pre, lost, ["pc-slot"])[0]
    assert "entries left" in PCS.verify_retire(pre, pre, ["pc-slot"])[0], "the retired entry is still there"
    extra = copy.deepcopy(post)
    extra["preconditions"].append({"type": "host_is", "id": "pc-new"})
    assert "entries left" in PCS.verify_retire(pre, extra, ["pc-slot"])[0]
    assert "not an object" in PCS.verify_retire(pre, "{broken", ["pc-slot"])[0]


def test_store_cap_reads_the_shipped_config_and_fails_open(monkeypatch):
    import _config_overlay
    shipped = SW.cap_from_config(_config_overlay.merged_config("aspirations.yaml"))
    assert shipped is not None and PCS._store_cap() == shipped

    def boom(_name):
        raise OSError("unreadable")

    monkeypatch.setattr(_config_overlay, "merged_config", boom)
    assert PCS._store_cap() is None


NEW_WAIT = {"type": "after_time", "id": "pc-new", "after": "2026-12-20T00:00:00"}


def _cap_store(n_live: int, n_spent: int = 0, claimed_at=None) -> _Store:
    store = _Store()
    store.goal["verification"]["preconditions"] = (
        [wt("pc-sp-%d" % i, "2026-12-12T09:00:00") for i in range(n_spent)]
        + [wt("pc-live-%02d" % i, "2026-12-12T11:00:00") for i in range(n_live)])
    if claimed_at:
        store.goal["claimed_at"] = claimed_at
    return store


def test_main_stamps_the_stored_entry_with_the_store_time(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(NEW, stored_at="1999-01-01T00:00:00"))
    assert rc == 0, err
    res = json.loads(out)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", res["stored_at"])
    assert res["stored_at"] != "1999-01-01T00:00:00"
    assert store.writes[0]["preconditions"][0]["stored_at"] == res["stored_at"]


def test_main_leaves_a_stamped_copy_of_a_live_entry_unwritten(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    copied = dict(OLD, stored_at="2026-12-12T11:30:00")
    store.goal["verification"]["preconditions"][0] = copy.deepcopy(copied)
    rc, out, err = _main(monkeypatch, capsys, store, copied)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []


def test_main_refreshes_a_wait_the_current_claim_has_crossed(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    store.goal["verification"]["preconditions"][0] = dict(OLD, stored_at="2026-12-12T09:00:00")
    store.goal["claimed_at"] = "2026-12-12T10:00:00"
    rc, out, err = _main(monkeypatch, capsys, store, OLD)
    res = json.loads(out)
    assert rc == 0, err
    assert res["action"] == "refreshed" and res["written"] is True
    assert store.writes[0]["preconditions"][0] == dict(OLD, stored_at=res["stored_at"])


def test_main_leaves_an_unchanged_entry_unwritten(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 1)       # even over a cap that would refuse any growth
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, OLD)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []


def test_main_refuses_a_store_past_the_cap_and_writes_nothing(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 3)
    store = _cap_store(3)
    rc, out, err = _main(monkeypatch, capsys, store, NEW_WAIT)
    assert rc == PCS.RC_CAP == 8, err
    assert store.writes == []
    for needle in ("stored_wait_cap", "--retire-id", "pc-live-00", "NOTHING WAS WRITTEN", "cap of 3"):
        assert needle in err, needle


def test_main_refuses_a_dry_run_past_the_cap_too(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 3)
    store = _cap_store(3)
    rc, _, err = _main(monkeypatch, capsys, store, NEW_WAIT, "--dry-run")
    assert rc == PCS.RC_CAP and store.writes == [] and "stored_wait_cap" in err


def test_main_allows_a_store_that_reaches_the_cap(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 4)
    store = _cap_store(3)
    rc, out, err = _main(monkeypatch, capsys, store, NEW_WAIT)
    assert rc == 0, err
    assert len(store.writes) == 1 and len(store.writes[0]["preconditions"]) == 4


def test_main_allows_replacing_a_wait_in_place_at_the_cap(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 3)
    store = _cap_store(3)
    rc, out, err = _main(monkeypatch, capsys, store, dict(wt("pc-live-01"), after="2026-12-25T00:00:00"))
    assert rc == 0, err
    res = json.loads(out)
    assert res["action"] == "replaced" and len(store.writes[0]["preconditions"]) == 3


def test_main_lets_a_goal_over_the_cap_be_edited_but_not_grown(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: 3)
    store = _cap_store(5)
    rc, _, err = _main(monkeypatch, capsys, store, dict(wt("pc-live-02"), after="2026-12-25T00:00:00"))
    assert rc == 0, err                                   # same count: nothing introduced
    rc, _, err = _main(monkeypatch, capsys, store, NEW_WAIT)
    assert rc == PCS.RC_CAP, err                          # one more: refused
    assert len(store.writes) == 1


def test_main_does_not_count_spent_waits(monkeypatch, capsys):
    store = _cap_store(3, n_spent=3, claimed_at="2026-12-12T10:00:00")
    monkeypatch.setattr(PCS, "_store_cap", lambda: 4)
    rc, out, err = _main(monkeypatch, capsys, store, NEW_WAIT)
    assert rc == 0, err
    assert len(store.writes[0]["preconditions"]) == 7, "the writer never retires: the daemon does, at release"
    monkeypatch.setattr(PCS, "_store_cap", lambda: 3)
    store = _cap_store(3, n_spent=3, claimed_at="2026-12-12T10:00:00")
    assert _main(monkeypatch, capsys, store, NEW_WAIT)[0] == PCS.RC_CAP


def test_main_enforces_nothing_when_the_cap_cannot_be_read(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _cap_store(30)
    rc, _, err = _main(monkeypatch, capsys, store, NEW_WAIT)
    assert rc == 0, err and len(store.writes) == 1


def _retire_main(monkeypatch, capsys, store, *ids, flags=()):
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    argv = ["--source", "world", store.goal["id"]]
    for one in ids:
        argv += ["--retire-id", one]
    try:
        rc = PCS.main(argv + list(flags))
    except SystemExit as exc:
        rc = exc.code
    out, err = capsys.readouterr()
    return rc, out, err


def test_retire_removes_the_named_entry_and_nothing_else(monkeypatch, capsys):
    store = _Store()
    pre = copy.deepcopy(store.goal["verification"])
    rc, out, err = _retire_main(monkeypatch, capsys, store, "pc-slot")
    assert rc == 0, err
    res = json.loads(out)
    assert res["action"] == "retired" and res["retired"] == ["pc-slot"] and res["written"] is True
    assert res["confirm_read"] == "agreed" and res["preconditions_ids"] == ["pc-host"]
    assert len(store.writes) == 1
    sent = store.writes[0]
    assert sent["outcomes"] == pre["outcomes"] and sent["checks"] == pre["checks"]
    assert sent["preconditions"] == [OTHER], "the entry that stays is carried over untouched, never stamped"


def test_retire_takes_several_ids_and_a_repeated_one_once(monkeypatch, capsys):
    store = _cap_store(4)
    rc, out, err = _retire_main(monkeypatch, capsys, store, "pc-live-00", "pc-live-02", "pc-live-00")
    assert rc == 0, err
    assert json.loads(out)["retired"] == ["pc-live-00", "pc-live-02"]
    assert [p["id"] for p in store.writes[0]["preconditions"]] == ["pc-live-01", "pc-live-03"]


def test_retire_refuses_an_id_the_goal_does_not_hold(monkeypatch, capsys):
    store = _Store()
    rc, _, err = _retire_main(monkeypatch, capsys, store, "pc-slot", "pc-ghost")
    assert rc == PCS.RC_USAGE and store.writes == []
    assert "pc-ghost" in err and "stored ids" in err and "pc-host" in err


def test_retire_dry_run_writes_nothing(monkeypatch, capsys):
    store = _Store()
    rc, out, err = _retire_main(monkeypatch, capsys, store, "pc-slot", flags=("--dry-run",))
    assert rc == 0, err
    res = json.loads(out)
    assert res["dry_run"] is True and res["written"] is False and res["preconditions_ids"] == ["pc-host"]
    assert store.writes == []


@pytest.mark.parametrize("absent", [False, True], ids=["null", "absent"])
def test_retire_on_a_goal_with_no_verification_is_a_usage_error(monkeypatch, capsys, absent):
    store = _Store()
    if absent:
        del store.goal["verification"]
    else:
        store.goal["verification"] = None
    rc, _, err = _retire_main(monkeypatch, capsys, store, "pc-slot")
    assert rc == PCS.RC_USAGE and "nothing to retire" in err and store.writes == []


def test_retire_refuses_when_verification_moved_before_the_write(monkeypatch, capsys):
    store = _Store(move_after_reads=1)
    rc, _, err = _retire_main(monkeypatch, capsys, store, "pc-slot")
    assert rc == PCS.RC_CONCURRENT_MODIFICATION and "NOTHING WAS WRITTEN" in err and store.writes == []


def test_retire_reports_a_read_back_that_does_not_match(monkeypatch, capsys):
    store = _Store(drop_on_write="checks")
    rc, _, err = _retire_main(monkeypatch, capsys, store, "pc-slot")
    assert rc == PCS.RC_VERIFY_FAILED and "keys beside preconditions" in err


def test_the_modes_exclude_each_other_and_one_is_required(monkeypatch, capsys):
    store = _Store()
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    with pytest.raises(SystemExit) as both:
        PCS.main(["--source", "world", "g-1-01", "--retire-id", "pc-slot", "--entry-stdin"])
    assert both.value.code == 2
    with pytest.raises(SystemExit) as none:
        PCS.main(["--source", "world", "g-1-01"])
    assert none.value.code == 2
    assert store.writes == []


# ── box_local by default for machine-bound waits () ──────────────
# A file_check or host_is wait is a verdict about THIS box's files or hostname. gates/stored_waits.py
# keeps a box_local wait out of the release retire, but the writer stored it only when the caller
# happened to set the key, so a release of the claim that stored the wait retired the guard and
# another box could claim a goal it cannot serve (). The writer now defaults box_local
# true for those two types; an explicit caller value always wins.

FILE_CHECK_ENTRY = {"type": "file_check", "id": "pc-file",
                    "path": "agents/alpha/temp/scratch/14c1939f862a489683efb95c89cd7288/x.md"}


def _stored_wait(store: _Store, wid: str) -> dict:
    return next(p for p in store.writes[0]["preconditions"]
                if isinstance(p, dict) and p.get("id") == wid)


def test_main_stores_a_file_check_wait_box_local_by_default(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(FILE_CHECK_ENTRY))
    assert rc == 0, err
    assert _stored_wait(store, "pc-file").get("box_local") is True


def test_main_stores_a_host_is_wait_box_local_by_default(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(OTHER, host="box-z"))
    assert rc == 0, err
    assert _stored_wait(store, "pc-host").get("box_local") is True


def test_an_explicit_box_local_value_wins_over_the_default(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(FILE_CHECK_ENTRY, box_local=False))
    assert rc == 0, err
    assert _stored_wait(store, "pc-file").get("box_local") is False


def test_another_type_is_not_marked_box_local(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(NEW))
    assert rc == 0, err
    assert "box_local" not in _stored_wait(store, "pc-slot")


def test_a_machine_bound_wait_stored_by_the_writer_survives_the_release(monkeypatch, capsys):
    """The outcome, end to end at the retire layer: a file_check wait stored through the writer
    with no explicit box_local is crossed by a later claim but NOT retired by that claim's end."""
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(FILE_CHECK_ENTRY))
    assert rc == 0, err
    stored_entry = _stored_wait(store, "pc-file")
    verification = {"outcomes": ["o1"], "checks": [], "preconditions": [stored_entry]}
    claimed = "2099-01-01T00:00:00"        # any claim after the store has crossed the wait
    kept, retired = SW.retire_spent(verification, claimed)
    assert retired == [] and kept["preconditions"] == [stored_entry]


def test_re_storing_a_machine_bound_wait_reads_unchanged(monkeypatch, capsys):
    """The default is the writer's own mark, not content: storing the same file_check entry again
    is 'unchanged', not a replacement of the stored wait (which carries box_local now)."""
    monkeypatch.setattr(PCS, "_store_cap", lambda: None)
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(FILE_CHECK_ENTRY))
    assert rc == 0, err
    rc, out, err = _main(monkeypatch, capsys, store, dict(FILE_CHECK_ENTRY))
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and len(store.writes) == 1


# ── 3. the daemon ────────────────────────────────────────────────────────────

GOAL_ID = "g-200-01"
SID = "44444444-aaaa-bbbb-cccc-444444444444"
T0 = datetime.now().replace(microsecond=0)


def ago(hours: float) -> str:
    return (T0 - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S")


CLAIMED_AT = ago(2)


def pile() -> dict:
    """Eight preconditions, two of them spent by the claim the daemon tests end."""
    return {"outcomes": ["o1"], "checks": [{"type": "file_check", "path": "x"}], "preconditions": [
        wt("pc-spent-a", ago(5)),                             # 0  stored before the claim: crossed
        wt("pc-unstamped"),                                   # 1  no stamp: a standing condition
        wt("pc-spent-b", ago(26)),                            # 2  crossed
        wt("pc-skip", ago(6), selector_skip=True),            # 3  the selector never evaluates it
        wt("pc-this-claim", CLAIMED_AT),                      # 4  stored AT the claim's start
        wt("pc-late", ago(1)),                                # 5  stored DURING the claim
        "a bare string wait",                                 # 6
        {"type": "after_time", "after": "2026-12-20T00:00:00", "stored_at": ago(7)},   # 7  no id
    ]}


SPENT = (0, 2)
SPENT_NOTE = "retired 2 spent stored wait(s): pc-spent-a, pc-spent-b"


def kept(verification: dict) -> list:
    return [p for i, p in enumerate(verification["preconditions"]) if i not in SPENT]


def make_world(tmp: Path, *, verification, recurring: bool = False, release_negatives=None) -> Path:
    world = tmp / "world"
    world.mkdir()
    goal = {
        "id": GOAL_ID, "title": "A goal that carries stored waits", "description": "Ends a claim over stored waits",
        "status": "in-progress", "priority": "MEDIUM", "blocked_by": [], "category": "framework-architecture",
        "recurring": recurring, "verification": verification, "origin_signal": "user_directive",
        "participants": ["agent"], "claimed_by": "alpha", "claimed_at": CLAIMED_AT, "claimed_by_sid": SID,
        "last_modified": CLAIMED_AT,
    }
    if recurring:
        goal.update({"interval_hours": 24, "lastAchievedAt": None, "achievedCount": 0, "currentStreak": 0,
                     "longestStreak": 0, "windowStreak": 0, "longestWindowStreak": 0, "windowStreakMultiplier": 7})
    if release_negatives is not None:
        goal["release_negatives"] = release_negatives
    asp = {"id": "asp-200", "title": "stored waits", "motivation": "Test the retire and the cap",
           "scope": "project", "priority": "MEDIUM", "status": "active", "created": "2026-07-01T00:00:00",
           "goals": [goal]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def stored_goal(world: Path) -> dict:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == GOAL_ID:
                    return g
    raise AssertionError(GOAL_ID + " is missing from the store")


def post(port: int, path: str, params: dict, body=None):
    """POST the way a worker Body's wrapper does; -> (http status, parsed JSON body)."""
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s?%s" % (port, path, urllib.parse.urlencode(params)),
        data=(json.dumps(body).encode("utf-8") if body is not None else b""), method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    req.add_header("X-Mind-Body-Role", "worker")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            return err.code, json.loads(raw)
        except ValueError:
            return err.code, {"http_error": raw}


def release(port: int, kind: str = "progress"):
    return post(port, "/v1/aspirations/release", {"id": GOAL_ID, "source": "world", "sid": SID,
                                                  "reason_kind": kind, "reason": "stopped at a gate"})


def complete_by(port: int):
    return post(port, "/v1/aspirations/complete-by", {"goal_id": GOAL_ID, "source": "world", "agent_name": "alpha"})


def update_goal(port: int, field: str, value):
    return post(port, "/v1/aspirations/update-goal",
                {"id": GOAL_ID, "field": field, "source": "world", "sid": SID}, body=value)


def run_daemon(verification, action, **world_kw):
    """Seed a goal claimed by alpha, run one call against a real in-process daemon, return what it
    answered and the goal as the store holds it afterwards."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = make_world(Path(tmpd), verification=verification, **world_kw)
        with DaemonFixture(world, agent="alpha") as df:
            code, resp = action(df.port)
        return code, resp, stored_goal(world)


def warned(resp: dict, needle: str) -> bool:
    return any(needle in w for w in (resp.get("warnings") or []))


def test_release_retires_the_waits_the_claim_crossed_and_nothing_else():
    v = pile()
    code, resp, g = run_daemon(v, release)
    assert code == 200, resp
    assert g["verification"]["preconditions"] == kept(v), names(g["verification"])
    assert g["verification"]["outcomes"] == v["outcomes"] and g["verification"]["checks"] == v["checks"]
    assert "claimed_by" not in g and "claimed_at" not in g and g["status"] == "pending"
    assert warned(resp, SPENT_NOTE), resp.get("warnings")


def test_release_with_nothing_spent_writes_no_verification_change():
    v = ver(wt("pc-unstamped"), wt("pc-fresh", ago(1)), "a bare string wait")
    code, resp, g = run_daemon(v, release)
    assert code == 200, resp
    assert g["verification"] == v
    assert not warned(resp, "stored wait"), resp.get("warnings")


def test_a_not_due_release_retires_the_same_waits():
    v = pile()
    code, resp, g = run_daemon(v, lambda port: release(port, "not-due"))
    assert code == 200, resp
    assert g["release_negatives"][-1]["kind"] == "not-due"
    assert g["verification"]["preconditions"] == kept(v)
    assert warned(resp, SPENT_NOTE), resp.get("warnings")


def _held_goal(anchor):
    """A goal released not-due 3 h ago whose wait was stored after that release, claimed since."""
    wait = {"id": "pc-anchored", "type": "after_time", "after": ago(-24), "stored_at": ago(2.5)}
    if anchor:
        wait["anchor"] = ago(2)
    v = ver(wait, wt("pc-unstamped"))
    negatives = [{"agent": "alpha", "box": "cc-01", "kind": "not-due", "reason": "gate shut", "at": ago(3)}]
    return v, negatives


def test_a_spent_wait_that_lifts_a_not_due_hold_is_kept_so_a_release_cannot_start_the_hold():
    """The wait is anchored after the not-due release, which is why the selector offers the goal at
    once instead of holding it 12 h. Retiring it would hide the goal for the rest of the window."""
    v, negatives = _held_goal(anchor=True)
    code, resp, g = run_daemon(v, release, release_negatives=negatives)
    assert code == 200, resp
    assert g["verification"] == v, "nothing was retired"
    assert warned(resp, "kept 1 spent stored wait(s) (pc-anchored)") and warned(resp, "restart the not-due hold"), resp.get("warnings")


def test_the_same_wait_without_an_anchor_is_retired():
    """Control for the test above: only the anchor differs, and the hold is in force either way."""
    v, negatives = _held_goal(anchor=False)
    code, resp, g = run_daemon(v, release, release_negatives=negatives)
    assert code == 200, resp
    assert names(g["verification"]) == ["pc-unstamped"]
    assert warned(resp, "retired 1 spent stored wait(s): pc-anchored"), resp.get("warnings")


# ── the end of a claim that rests on a time limit () ──
# The goal came back because the limit of its wait had passed. A not-due hand-back says that the event is
# still to come: the wait stays, and waits one more step of the ladder. Before, it was retired as crossed
# and the goal was offered again after the 12 h hold, with nothing left that says what it waits for.

def _timed_out():
    """One wait whose limit passed before the claim, one whose limit passed during it, one with its limit ahead."""
    return ver(ev("pc-timed-out", ago(40), net_at=ago(3)), ev("pc-ran-out-now", ago(40), net_at=ago(1)),
               ev("pc-ahead", ago(40), net_at=ago(-20)), wt("pc-unstamped"))


def test_a_not_due_hand_back_keeps_a_timed_out_wait_and_moves_its_limit_on():
    v, earlier = _timed_out(), [{"kind": "not-due", "at": ago(h)} for h in (90, 60)]
    code, resp, g = run_daemon(v, lambda port: release(port, "not-due"), release_negatives=earlier)
    assert code == 200, resp
    assert names(g["verification"]) == ["pc-timed-out", "pc-unstamped"], "the two the claim did cross are retired"
    kept_wait, unstamped = g["verification"]["preconditions"]
    assert unstamped == wt("pc-unstamped")
    limit = kept_wait.pop("net_at")
    assert kept_wait == ev("pc-timed-out", ago(40)), "since when it waits stays as it was"
    hours = (datetime.fromisoformat(limit) - datetime.now()).total_seconds() / 3600
    assert 47.9 < hours <= 48, "this is the third not-due hand-back"
    assert warned(resp, "waits one more step: pc-timed-out until " + limit), resp.get("warnings")


@pytest.mark.parametrize("how", [{"renew": "1"}, {}], ids=["a-renewal", "the-holder-claims-again"])
def test_a_claim_its_holder_renews_keeps_the_wait_it_stored(how):
    """: seat-claim-renew.py moves the claim of an assistant session on while it works, and the wait that
    session had stored for its hand-back then read as older than the claim: the release retired it as crossed."""
    v = ver(ev("pc-crossed", ago(3)), ev("pc-mine", ago(1), net_at=ago(-24)), ev("pc-filed"))

    def renew_and_release(port):
        code, resp = post(port, "/v1/aspirations/claim", {"id": GOAL_ID, "source": "world", "agent": "alpha",
                                                          "sid": SID, **how})
        assert code == 200, resp
        return release(port, "not-due")

    code, resp, g = run_daemon(v, renew_and_release)
    assert code == 200 and names(g["verification"]) == ["pc-mine", "pc-filed"], resp
    assert g["verification"]["preconditions"][1] == ev("pc-filed"), "one the goal was filed with gets no stamp"


def test_a_claim_taken_over_carries_nothing_along():
    """Another session's claim began when it took the goal, and the wait was there before it."""
    before = ver(ev("pc-theirs", DURING), ev("pc-old", "2026-12-12T09:00:00"), "bare", ev("pc-first", CLAIMED))
    after = copy.deepcopy(before)
    SW.carry_over(after, None, NOW)
    assert after == before
    SW.carry_over(after, CLAIMED, NOW)
    assert after["preconditions"] == [{**ev("pc-theirs", DURING), "carried_at": NOW}, ev("pc-old", "2026-12-12T09:00:00"),
                                      "bare", {**ev("pc-first", CLAIMED), "carried_at": NOW}]


def test_a_claim_renewed_twice_still_carries_the_wait_and_a_later_claim_crosses_it():
    first, second, later = "2026-12-12T13:00:00", "2026-12-12T14:00:00", "2026-12-12T15:00:00"
    v = ver(ev("pc-mine", DURING))
    SW.carry_over(v, CLAIMED, first)
    SW.carry_over(v, first, second)
    assert v == ver({**ev("pc-mine", DURING), "carried_at": second})
    assert SW.retire_spent(v, second) == (v, [])
    assert SW.retire_spent(v, later)[1] == ["pc-mine"]
    assert not SW.is_crossed(ev("pc-again", "2026-12-12T14:30:00", carried_at=first), second), "stored anew since"
    v = ver(RAN_OUT[0], ev("pc-mine", DURING))
    SW.carry_over(v, CLAIMED, first)
    assert SW.retire_spent(v, first)[1] == ["pc-ran-out"], "it still takes the place of the one that ran out"


def test_a_clock_stored_with_the_hand_back_leaves_the_event_waited_for():
    """worker-release.py stores such a clock by itself when the gate says "net <date>" ()."""
    clock = wt("pc-look-again", ago(1))
    v = ver(ev("pc-timed-out", ago(40), net_at=ago(3)), clock)
    code, resp, g = run_daemon(v, lambda port: release(port, "not-due"))
    assert code == 200 and names(g["verification"]) == ["pc-timed-out", "pc-look-again"], resp
    assert g["verification"]["preconditions"][0]["net_at"] > ago(-23), "its limit moved one step on"
    assert not warned(resp, "spent stored wait"), resp.get("warnings")


@pytest.mark.parametrize("kind", ["not-due", "progress"])
def test_a_hand_back_drops_the_timed_out_waits_the_claim_replaced(kind):
    new = ev("pc-new", ago(1), net_at=ago(-24))
    v = ver(ev("pc-timed-out", ago(40), net_at=ago(3)), ev("pc-filed", net_at=ago(3)), new)
    code, resp, g = run_daemon(v, lambda port: release(port, kind))
    assert code == 200 and g["verification"]["preconditions"] == [new], resp
    assert warned(resp, "retired 2 spent stored wait(s): pc-timed-out, pc-filed"), resp.get("warnings")
    assert not warned(resp, "one more step"), resp.get("warnings")


@pytest.mark.parametrize("kind", ["progress", "locus", "other"])
def test_another_hand_back_leaves_a_timed_out_wait_open(kind):
    """It says nothing about the event, so the goal stays offered and the next claimer is told to look."""
    v = _timed_out()
    code, resp, g = run_daemon(v, lambda port: release(port, kind))
    assert code == 200 and g["release_negatives"][-1]["kind"] == kind, resp
    assert g["verification"]["preconditions"][0] == v["preconditions"][0]
    assert not warned(resp, "one more step"), resp.get("warnings")


def test_a_recurring_goals_limit_is_left_alone():
    """Its interval is its gate; only a hand-written limit can stand there."""
    v = _timed_out()
    code, resp, g = run_daemon(v, lambda port: release(port, "not-due"), recurring=True)
    assert code == 200, resp
    assert g["verification"]["preconditions"][0] == v["preconditions"][0] and not warned(resp, "one more step"), resp


def test_release_still_ends_the_claim_when_the_renewal_raises(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("the renewal cannot run")

    monkeypatch.setattr(aw._net_backoff, "renew_passed_limits", boom)
    code, resp, g = run_daemon(_timed_out(), lambda port: release(port, "not-due"))
    assert code == 200, resp
    assert "claimed_by" not in g and g["release_negatives"][-1]["kind"] == "not-due"
    assert not warned(resp, "one more step"), resp.get("warnings")


@pytest.mark.parametrize("recurring", [False, True], ids=["one-shot", "recurring"])
def test_complete_by_retires_the_waits_the_claim_crossed(recurring):
    v = pile()
    code, resp, g = run_daemon(v, complete_by, recurring=recurring)
    assert code == 200, resp
    assert g["verification"]["preconditions"] == kept(v)
    assert g["status"] == ("pending" if recurring else "completed")
    assert "claimed_by" not in g
    assert warned(resp, SPENT_NOTE), resp.get("warnings")


@pytest.mark.parametrize("status", ["completed", "skipped"])
def test_a_terminal_status_write_retires_the_waits_the_claim_crossed(status):
    v = pile()
    code, resp, g = run_daemon(v, lambda port: update_goal(port, "status", status))
    assert code == 200, resp
    assert g["status"] == status and "claimed_by" not in g
    assert g["verification"]["preconditions"] == kept(v)
    assert warned(resp, SPENT_NOTE), resp.get("warnings")


def test_a_write_that_does_not_end_the_claim_retires_nothing():
    v = pile()
    code, resp, g = run_daemon(v, lambda port: update_goal(port, "priority", "HIGH"))
    assert code == 200, resp
    assert g["priority"] == "HIGH" and g["claimed_by"] == "alpha"
    assert g["verification"] == v


def test_release_still_ends_the_claim_when_the_retire_raises(monkeypatch):
    """Fail-open (guard-142): the retire is housekeeping on the way out, so one that cannot run must
    not stop the release."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("the retire cannot run")

    monkeypatch.setattr(SW, "retire_spent", boom)
    v = pile()
    code, resp, g = run_daemon(v, release)
    assert code == 200, resp
    assert g["verification"] == v, "every wait is kept"
    assert "claimed_by" not in g and "claimed_at" not in g and g["status"] == "pending"
    assert not warned(resp, "stored wait"), resp.get("warnings")


# ── Layer 0f: update-goal refuses a verification write that grows the goal past the cap ──

def shipped_cap() -> int:
    from _config_overlay import merged_config
    cap = SW.cap_from_config(merged_config("aspirations.yaml"))
    assert cap is not None, "the shipped config yields no cap"
    return cap


def pcs_of(n: int, prefix: str = "pc-l") -> list:
    """Live waits: unstamped, so the claim the daemon fixture holds has not crossed them."""
    return [wt("%s-%02d" % (prefix, i)) for i in range(n)]


def write_verification(stored, incoming, **world_kw):
    return run_daemon(stored, lambda port: update_goal(port, "verification", incoming), **world_kw)


def test_update_goal_refuses_a_verification_write_that_grows_the_goal_past_the_cap():
    cap = shipped_cap()
    stored = ver(*pcs_of(cap))
    code, resp, g = write_verification(stored, ver(*pcs_of(cap + 1)))
    assert code == 400, resp
    assert resp["error"] == "stored_wait_cap" and resp["gate"] == "stored-wait-cap"
    out = resp["gate_output"]
    assert out["refuse"] is True and out["decision_path"] == "cap-exceeded"
    assert (out["live_old"], out["live_new"], out["cap"]) == (cap, cap + 1, cap)
    assert "--retire-id" in out["message"] and "NOTHING WAS WRITTEN" in out["message"] and GOAL_ID in out["message"]
    assert g["verification"] == stored, "a refused write changes nothing"


def test_update_goal_allows_a_verification_write_that_reaches_the_cap():
    cap = shipped_cap()
    code, resp, g = write_verification(ver(*pcs_of(cap - 1)), ver(*pcs_of(cap)))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == cap


def test_update_goal_lets_a_pile_over_the_cap_be_edited_and_shrunk_but_not_grown():
    cap = shipped_cap()
    pile_over = ver(*pcs_of(cap + 4))
    edited = ver(*pcs_of(cap + 4, "pc-edited"))
    code, resp, g = write_verification(pile_over, edited)
    assert code == 200 and names(g["verification"]) == names(edited), resp
    code, resp, g = write_verification(pile_over, ver(*pcs_of(cap + 3)))
    assert code == 200 and len(g["verification"]["preconditions"]) == cap + 3, resp
    code, resp, g = write_verification(pile_over, ver(*pcs_of(cap + 5)))
    assert code == 400 and resp["error"] == "stored_wait_cap", resp
    assert g["verification"] == pile_over


def test_update_goal_does_not_count_the_waits_the_claim_has_crossed():
    cap = shipped_cap()
    spent = [wt("pc-sp-%d" % i, ago(5)) for i in range(4)]
    stored = ver(*spent, *pcs_of(cap - 1))
    code, resp, g = write_verification(stored, ver(*spent, *pcs_of(cap)))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == cap + 4
    code, resp, g = write_verification(stored, ver(*spent, *pcs_of(cap + 1)))
    assert code == 400 and resp["error"] == "stored_wait_cap", resp


def test_update_goal_lets_a_verification_write_through_when_the_cap_check_cannot_run(monkeypatch):
    """Fail-open (guard-142): a gate that cannot run must not block the write."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("the cap check cannot run")

    monkeypatch.setattr(SW, "evaluate_cap", boom)
    cap = shipped_cap()
    code, resp, g = write_verification(ver(*pcs_of(cap)), ver(*pcs_of(cap + 1)))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == cap + 1


# ── Layer 0g: update-goal refuses a verification write that introduces a net inside its backoff () ──
# A whole-object verification write bypasses goal-precondition-set.py, so the daemon runs the same
# check: an introduced entry (not already stored as given) whose earliest clock is inside the goal's
# net backoff is refused. Introduced-only, the rule of Layer 0f: a goal that already carries the entry
# can still have its outcomes edited. A recurring goal's interval IS its gate, so it is exempt.
# Override: X-Mind-Override-Net-Backoff "<why this clock IS the real gate>".

# The command starts with an allowlisted prefix (predicate.ALLOWED_COMMAND_PREFIXES): since 
# the update path refuses an introduced command outside it (Layer 0h, after this gate), so a net these
# tests expect through must be one production could store.
NB_NET = {"type": "command_succeeds", "id": "pc-net", "timeout_seconds": 120,
          "command": "bash core/scripts/probe.sh --safety-after 2026-12-11T01:00:00"}
# The backoff minimum is (newest release T0-12 h) + 24 h = T0+12 h; one minute past it.
NB_NET_OK = dict(NB_NET, command="bash core/scripts/probe.sh --safety-after "
                   + (T0 + timedelta(hours=12, minutes=1)).strftime("%Y-%m-%dT%H:%M:%S"))


def _nb_world_kw(n_neg, *, recurring=False, negatives=None):
    """release_negatives rows for a goal handed back not-due n_neg times, newest at T0 - 12 h."""
    rows = [{"kind": "not-due", "at": (T0 - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S")}]
    for i in range(n_neg - 1):
        rows.append({"kind": "not-due",
                     "at": (T0 - timedelta(hours=12 + 24 * (i + 1))).strftime("%Y-%m-%dT%H:%M:%S")})
    if negatives is not None:
        rows = negatives
    return {"release_negatives": rows, "recurring": recurring}


def test_update_goal_refuses_a_verification_write_that_introduces_a_net_inside_the_backoff():
    # one hand-back -> 24 h; newest release T0-12 h, so a 2026-12-11T01:00:00 net is inside it.
    stored = ver(*pcs_of(2))
    incoming = ver(*pcs_of(2), NB_NET)
    code, resp, g = write_verification(stored, incoming, **_nb_world_kw(1))
    assert code == 400, resp
    assert resp["error"] == "net_backoff" and resp["gate"] == "precondition-net-backoff"
    out = resp["gate_output"]
    assert out["refuse"] is True and out["decision_path"] == "inside-backoff"
    assert out["required_hours"] == 24.0 and out["count"] == 1
    assert "NOTHING WAS WRITTEN" in out["message"] and GOAL_ID in out["message"]
    assert g["verification"] == stored, "a refused write changes nothing"


def test_update_goal_allows_a_net_at_the_backoff_minimum():
    stored = ver(*pcs_of(2))
    code, resp, g = write_verification(stored, ver(*pcs_of(2), NB_NET_OK), **_nb_world_kw(1))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == 3


def test_update_goal_lets_an_already_stored_net_survive_an_outcomes_edit():
    """Introduced-only: the goal ALREADY carries the net, so editing its outcomes introduces
    nothing new and the backoff gate sees no new clock."""
    stored = ver(NB_NET, *pcs_of(1))
    edited = ver(dict(NB_NET), *pcs_of(1), outcomes=["o1", "an extra outcome"])
    code, resp, g = write_verification(stored, edited, **_nb_world_kw(1))
    assert code == 200, resp
    assert g["verification"]["outcomes"] == ["o1", "an extra outcome"]


def test_update_goal_lets_an_edit_keep_a_time_limit_that_is_inside_the_backoff_by_now():
    """: the limit stood before the last hand-back. Saying the wait better brings no new clock."""
    had = {"type": "pr_merged", "id": "pc-pr", "repo": "example-owner/example-repo", "pr": 7, "net_at": ago(-3)}
    better = dict(had, description="the reader's verdict")
    code, resp, g = write_verification(ver(had), ver(better), **_nb_world_kw(1))
    assert code == 200 and g["verification"]["preconditions"] == [better], resp
    code, resp, g = write_verification(ver(had), ver(dict(better, net_at=ago(-4))), **_nb_world_kw(1))
    assert code == 400 and resp["error"] == "net_backoff", resp


def test_update_goal_a_recurring_goal_is_exempt():
    stored = ver(*pcs_of(2))
    code, resp, g = write_verification(stored, ver(*pcs_of(2), NB_NET),
                                       **_nb_world_kw(5, recurring=True))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == 3


def test_update_goal_no_hand_back_history_means_no_bound():
    stored = ver(*pcs_of(2))
    code, resp, g = write_verification(stored, ver(*pcs_of(2), NB_NET),
                                       **_nb_world_kw(1, negatives=[]))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == 3


def test_update_goal_lets_a_verification_write_through_when_the_net_check_cannot_run(monkeypatch):
    """Fail-open (guard-142): a gate that cannot run must not block the write."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("the net check cannot run")

    monkeypatch.setattr(aw._net_backoff, "evaluate_net_backoff", boom)
    stored = ver(*pcs_of(2))
    code, resp, g = write_verification(stored, ver(*pcs_of(2), NB_NET), **_nb_world_kw(1))
    assert code == 200, resp
    assert len(g["verification"]["preconditions"]) == 3


def test_update_goal_an_override_header_lets_a_net_inside_the_backoff_through():
    """The override is the caller's one line saying why this clock IS the real gate."""
    stored = ver(*pcs_of(2))
    with tempfile.TemporaryDirectory() as tmpd:
        world = make_world(Path(tmpd), verification=stored, **_nb_world_kw(1))
        with DaemonFixture(world, agent="alpha") as df:
            req = urllib.request.Request(
                "http://127.0.0.1:%d/v1/aspirations/update-goal?%s"
                % (df.port, urllib.parse.urlencode(
                    {"id": GOAL_ID, "field": "verification", "source": "world", "sid": SID})),
                data=json.dumps(ver(*pcs_of(2), NB_NET)).encode("utf-8"), method="POST")
            req.add_header("X-Mind-Agent", "alpha")
            req.add_header("X-Mind-Override-All", "test-fixture")
            req.add_header("X-Mind-Body-Role", "worker")
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Mind-Override-Net-Backoff", "the clock is the deploy window")
            with urllib.request.urlopen(req, timeout=30) as resp:
                code = resp.status
                body = json.loads(resp.read().decode("utf-8"))
                assert len(stored_goal(world)["verification"]["preconditions"]) == 3
    assert code == 200, body


# ── 4. the writer, end to end: the real wrapper, a real daemon and the record on disk ──

def _wrapper(df, *args, entry=None):
    """Run the real goal-precondition-set.sh against the fixture daemon: (exit code, stdout, stderr)."""
    env = os.environ.copy()
    env.update({"RT_DIR": str(df.runtime_dir), "MIND_AGENT": "alpha", "MIND_SID": SID, "STORAGE_BACKEND": "local",
                "MIND_WORLD": str(df.world), "MIND_META": str(df.project_root / "meta"),
                "MIND_AGENT_DIR": str(df.project_root / "agents" / "alpha")})
    proc = subprocess.run(bash_cmd(WRAPPER, "--source", "world", GOAL_ID, *args),
                          input=json.dumps(entry) if entry is not None else None,
                          capture_output=True, text=True, timeout=120, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def test_the_wrapper_stamps_a_stored_wait_and_refuses_the_one_past_the_cap_through_a_real_daemon():
    cap = shipped_cap()
    seeded = ver(*pcs_of(cap - 1))
    with tempfile.TemporaryDirectory() as tmpd:
        world = make_world(Path(tmpd), verification=seeded)
        with DaemonFixture(world, agent="alpha") as df:
            rc, out, err = _wrapper(df, "--entry-stdin", entry={"type": "host_is", "id": "pc-e2e", "host": "box-a"})
            assert rc == 0, err
            res = json.loads(out)
            assert res["action"] == "added" and res["written"] is True and res["confirm_read"] == "agreed"
            held = stored_goal(world)["verification"]
            assert held["preconditions"][:-1] == seeded["preconditions"], "every other wait is as it was"
            # : a wait stored while it was UNMET carries the writer's
            # unmet_at_store mark, so the sweep gives the goal a short recheck floor.
            # : a host_is wait is this box's verdict, so box_local rides along.
            assert held["preconditions"][-1] == {"type": "host_is", "id": "pc-e2e", "host": "box-a",
                                                 "stored_at": res["stored_at"], "unmet_at_store": True,
                                                 "box_local": True}
            assert held["outcomes"] == seeded["outcomes"] and held["checks"] == seeded["checks"]
            rc, _, err = _wrapper(df, "--entry-stdin", entry={"type": "host_is", "id": "pc-e2e-2", "host": "box-a"})
            assert rc == 8 and "stored_wait_cap" in err, (rc, err)
            assert stored_goal(world)["verification"] == held, "a refused store changes nothing"


def test_the_wrapper_retires_named_waits_from_a_pile_over_the_cap_through_a_real_daemon():
    cap = shipped_cap()
    seeded = ver(*pcs_of(cap + 4))
    with tempfile.TemporaryDirectory() as tmpd:
        world = make_world(Path(tmpd), verification=seeded)
        with DaemonFixture(world, agent="alpha") as df:
            rc, out, err = _wrapper(df, "--retire-id", "pc-l-00", "--retire-id", "pc-l-01")
            assert rc == 0, err
            res = json.loads(out)
            assert res["action"] == "retired" and res["retired"] == ["pc-l-00", "pc-l-01"] and res["written"] is True
            held = stored_goal(world)["verification"]
            assert held["preconditions"] == seeded["preconditions"][2:], "only the named waits went, the rest in order"
            assert held["outcomes"] == seeded["outcomes"] and held["checks"] == seeded["checks"]
            rc, _, err = _wrapper(df, "--retire-id", "pc-ghost")
            assert rc == 2 and "pc-ghost" in err, (rc, err)
            assert stored_goal(world)["verification"] == held, "an unknown id changes nothing"


def test_the_wrapper_lets_a_wait_in_a_pile_over_the_cap_be_replaced_but_not_added_to_through_a_real_daemon():
    cap = shipped_cap()
    seeded = ver(*pcs_of(cap + 4))
    with tempfile.TemporaryDirectory() as tmpd:
        world = make_world(Path(tmpd), verification=seeded)
        with DaemonFixture(world, agent="alpha") as df:
            edited = {"type": "host_is", "id": "pc-l-03", "host": "box-a"}
            rc, out, err = _wrapper(df, "--entry-stdin", entry=edited)
            assert rc == 0, err
            res = json.loads(out)
            assert res["action"] == "replaced" and res["written"] is True
            held = stored_goal(world)["verification"]
            expected = list(seeded["preconditions"])
            # : the stored host_is wait carries the writer's box_local default.
            expected[3] = dict(edited, stored_at=res["stored_at"], unmet_at_store=True, box_local=True)
            assert held["preconditions"] == expected, "one wait changed in place and the pile is the size it was"
            rc, _, err = _wrapper(df, "--entry-stdin", entry={"type": "host_is", "id": "pc-e2e-new", "host": "box-a"})
            assert rc == 8 and "stored_wait_cap" in err, (rc, err)
            assert stored_goal(world)["verification"] == held, "a refused store changes nothing"
