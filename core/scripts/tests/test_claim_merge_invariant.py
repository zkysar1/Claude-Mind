"""Regression tests for the  single-claim invariant in
coordination_merge._merge_goal (claimed_by / claimed_at merge rule).

Design residual of g-115-1899-a (rb-3043): the own-cloud CAS layer makes
claim WRITES conflict-safe, but the both-diverged reconcile resolved
claimed_by via the LWW base (newer last_modified wins; equal timestamps fall
to the _canon content tiebreak). Two agents claiming the same goal
near-simultaneously on different boxes therefore each "won" at their own
layer — the reconcile silently handed the goal to the SECOND claimer (or to
whichever side serialized larger), violating first-claim-wins. The claim
endpoint does NOT stamp goal.last_modified (aspirations_write.py claim()
sets only claimed_by/claimed_at), so the equal-last_modified content-tiebreak
shape is the realistic live one, not an edge case.

The fix under test: a dedicated claim-pair rule in _merge_goal —
  * both sides carry a LIVE claim by DIFFERENT agents -> first-writer-wins
    on claimed_at (older claim stands); a stamped claim beats a
    timestamp-less one (endpoint stale-take-back parity); full tie ->
    lexicographic claimed_by. claimed_by/claimed_at move as a PAIR.
  * one-side-null KEEPS the non-null claim UNLESS the null side is provably
    newer than the claim, i.e. its last_modified strictly postdates the
    claim's claimed_at (g-115-2547). claim()/release() never stamp
    last_modified, so claimed_at is the claim's recency signal: a newer null
    side is a genuine release-then-edit (claim cleared); an older-or-equal
    null side — including the both-lack-last_modified content-tiebreak that
    dropped live claims — is a stale PRE-claim snapshot (claim kept, guarding
    against cross-box double-claim). A pure release with no later edit is
    resurrected here and self-heals via the claim-timeout take-back.
  * merged NON-recurring terminal status clears the claim pair (merge-layer
    mirror of the write-path claim-clearing invariant, aspirations.py
    cmd_update_goal Rule 3).

Pure functions — no I/O, no daemon. Governing invariant remains BYTE
commutativity (guard-907): merge(a, b) == merge(b, a) exactly, plus
multiround convergence so the fenced-PUT retry loop terminates.
"""
import json
import sys
from pathlib import Path

import pytest  # noqa: F401 — harness parity with sibling suites

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import coordination_merge as cm  # noqa: E402

# Fleet adoption landed (, 2026-07-16): the claim-pair rule now
# lives in coordination_merge._merge_goal on origin — these are hard
# regression tests. (History: the rule was first a cc-02-local fix,
# , superseded at the  unwedge merge; this file carried
# the spec as strict=False xfail pins until the fleet fix shipped.)


def _goal(gid="g-115-9999", **kw):
    g = {"id": gid, "status": "pending", "recurring": False,
         "last_modified": "2026-07-11T03:00:00",
         "created_at": "2026-07-11T03:00:00"}
    g.update(kw)
    return g


def _merged_pair(a, b):
    """Merge both orders; assert byte commutativity; return one merged dict."""
    ab = cm._merge_goal(a, b)
    ba = cm._merge_goal(b, a)
    assert json.dumps(ab) == json.dumps(ba), \
        "claim merge must stay byte-commutative (guard-907)"
    return ab


# --- headline race: second claimer must NOT steal the goal -------------------

def test_concurrent_claim_first_writer_wins_newer_lww_loser():
    """B claims 40s after A and carries the NEWER last_modified — the old LWW
    base handed B the goal. First-writer-wins must return it to A."""
    a = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00",
              status="in-progress", last_modified="2026-07-11T08:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:40",
              status="in-progress", last_modified="2026-07-11T08:00:40")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "alpha"
    assert m["claimed_at"] == "2026-07-11T08:00:00"


def test_concurrent_claim_equal_last_modified_realistic_shape():
    """claim() does not stamp last_modified, so live concurrent claims tie on
    it and the old code fell to the _canon content tiebreak — winner was
    whichever record serialized larger, not whoever claimed first."""
    a = _goal(claimed_by="zzz-agent", claimed_at="2026-07-11T08:00:00",
              status="in-progress")
    b = _goal(claimed_by="aaa-agent", claimed_at="2026-07-11T08:02:00",
              status="in-progress")
    m = _merged_pair(a, b)
    # zzz-agent claimed FIRST — must win despite any content-size ordering.
    assert m["claimed_by"] == "zzz-agent"
    assert m["claimed_at"] == "2026-07-11T08:00:00"


def test_claim_pair_moves_together():
    """Never mix A's claimed_by with B's claimed_at."""
    a = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00",
              last_modified="2026-07-11T09:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:30:00",
              last_modified="2026-07-11T09:30:00")
    m = _merged_pair(a, b)
    assert (m["claimed_by"], m["claimed_at"]) == ("alpha", "2026-07-11T08:00:00")


def test_claimed_at_tie_breaks_lexicographic_deterministic():
    a = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:00")
    b = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "alpha"  # lexicographic-smaller wins the tie
    assert m["claimed_at"] == "2026-07-11T08:00:00"


def test_stamped_claim_beats_timestampless_claim():
    """Endpoint parity: a claimed_at-less claim is legacy/manual residue the
    live endpoint treats as steal-able — the stamped claim must win."""
    a = _goal(claimed_by="ghost")  # no claimed_at
    b = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:05:00")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "zeta"
    assert m["claimed_at"] == "2026-07-11T08:05:00"


# --- release semantics must keep working -------------------------------------

def test_release_newer_than_claim_stays_released():
    """A release-then-edit (claim pair popped, last_modified advanced to 09:00
    by the later edit) beats a stale live-claim snapshot: the null side is
    PROVABLY NEWER than the claim's claimed_at (08:00), so the g-115-2547 rule
    clears the claim. Outcome unchanged from the pre-g-115-2547 LWW base."""
    released = _goal(last_modified="2026-07-11T09:00:00")
    stale_claim = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:00",
                        last_modified="2026-07-11T08:00:00")
    m = _merged_pair(released, stale_claim)
    assert "claimed_by" not in m
    assert "claimed_at" not in m


def test_reclaim_after_release_wins():
    """A claim NEWER than the release is a legitimate re-claim — it stands.
    (null side last_modified 08:30 is NOT newer than the re-claim's claimed_at
    09:00, so the claim is kept.)"""
    released = _goal(last_modified="2026-07-11T08:30:00")
    reclaim = _goal(claimed_by="alpha", claimed_at="2026-07-11T09:00:00",
                    last_modified="2026-07-11T09:00:00")
    m = _merged_pair(released, reclaim)
    assert m.get("claimed_by") == "alpha"
    assert m.get("claimed_at") == "2026-07-11T09:00:00"


# --- one-side-null claim preservation () ---------------------------

def test_one_side_null_both_lack_last_modified_keeps_claim():
    """ headline: a claim written locally, merged against a remote
    snapshot that lacks the claim AND last_modified — the realistic own-cloud
    shape, since claim() never stamps last_modified. The equal-(missing)-
    last_modified content tiebreak used to drop the LIVE claim, double-claiming
    the goal across boxes. The non-null claim must survive: the null side is
    not provably newer (both lack last_modified -> _newer(None, claimed_at) is
    False)."""
    claim = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00",
                  status="in-progress")
    snapshot = _goal(status="pending")            # no claim
    claim.pop("last_modified")
    snapshot.pop("last_modified")
    m = _merged_pair(claim, snapshot)
    assert m.get("claimed_by") == "alpha"
    assert m.get("claimed_at") == "2026-07-11T08:00:00"


def test_one_side_null_older_snapshot_keeps_claim():
    """A stale PRE-claim snapshot is not a release. The comparison is null-side
    last_modified vs the claim's CLAIMED_AT (not vs the claim side's pre-claim
    last_modified): snapshot lm 07:30 is newer than the claim side's pre-claim
    lm 07:00 but OLDER than claimed_at 08:00, so it is still a pre-claim
    snapshot and the claim is kept. Guards the 'compare against claimed_at'
    design decision — comparing against the claim side's last_modified would
    wrongly drop this live claim."""
    claim = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00",
                  status="in-progress", last_modified="2026-07-11T07:00:00")
    snapshot = _goal(status="pending", last_modified="2026-07-11T07:30:00")
    m = _merged_pair(claim, snapshot)
    assert m.get("claimed_by") == "alpha"
    assert m.get("claimed_at") == "2026-07-11T08:00:00"


def test_same_claimer_both_sides_untouched():
    """Same agent on both sides, NEITHER carrying a body id, is not a race —
    base LWW rides.

    Narrowed by g-306-132-c: same-agent is no longer unconditionally
    non-racing. Two BODIES of one agent (same claimed_by, different
    claimed_by_sid) DO conflict — see the same-agent-different-body section
    below. This case stays untouched because with no sids on either side the
    merge cannot tell two bodies from one body's own re-write, and inventing
    a conflict from incomplete data is the unsafe direction."""
    a = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:00",
              last_modified="2026-07-11T08:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:05",
              last_modified="2026-07-11T08:10:00")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "zeta"
    assert m["claimed_at"] == "2026-07-11T08:00:05"  # base (newer LWW) rides


# --- same agent, DIFFERENT body (-c, trace T5) ----------------------
#
# Two boxes running the SAME agent used to merge silently: `ca_by != cb_by` was
# False and the one-side-null elif was False too (both truthy), so the pair rode
# the LWW base and BOTH bodies kept their own view and executed the goal.
# guard-1460 is the read-side statement of the same defect.
#
# Every case below goes through _merged_pair, which merges in BOTH operand
# orders and asserts byte-commutativity — the "deterministic winner in BOTH
# operand orders" this fix is verified against.

SID_A = "11111111-1111-1111-1111-111111111111"
SID_B = "22222222-2222-2222-2222-222222222222"


def test_same_agent_different_body_older_claim_wins():
    """The headline: one mind, two bodies. Older claimed_at takes the goal."""
    a = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, status="in-progress",
              last_modified="2026-08-03T08:00:00")
    # Body B claims later but carries the NEWER last_modified — the shape that
    # let the LWW base hand it the goal.
    b = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:40",
              claimed_by_sid=SID_B, status="in-progress",
              last_modified="2026-08-03T08:00:40")
    m = _merged_pair(a, b)
    assert m["claimed_at"] == "2026-08-03T08:00:00"
    assert m["claimed_by_sid"] == SID_A, "the older body must hold the goal"


def test_same_agent_different_body_claimed_at_tie_is_deterministic():
    """Same instant: claimed_by carries no ordering information (it is
    identical), so the tie must break on the body id or the merge is not a
    function of its inputs."""
    a = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_B)
    b = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A)
    m = _merged_pair(a, b)
    assert m["claimed_by_sid"] == SID_A  # lexicographic-smaller sid wins


# --- same-agent take-over: the listing side stands () ------------
#
# The write path stamps displaced_claims on the goal when a session takes over
# a dormant same-agent claim. Without a merge rule, first-claim-wins reverted
# every take-over against a peer copy still holding the displaced claim: the
# merged record carried the taker's last_modified with the DISPLACED session's
# claimed_by_sid/claimed_at -- the two-owner shape the goal names.


def test_same_agent_takeover_listing_stands_over_the_claim_it_displaced():
    """The taker LISTING the displaced claim keeps its triple, even though the
    claim it displaced is OLDER -- the take-over is the sanctioned exception to
    first-claim-wins, and the listing is what tells the merge so."""
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, status="in-progress",
              last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="alpha", claimed_at="2026-08-03T09:00:00",
              claimed_by_sid=SID_B, status="in-progress",
              last_modified="2026-08-03T09:00:00",
              displaced_claims=[{"sid": SID_A, "claimed_at": "2026-08-03T08:00:00"}])
    m = _merged_pair(a, b)
    assert m["claimed_by_sid"] == SID_B, "the taker's claim must stand over the claim it lists"
    assert m["claimed_at"] == "2026-08-03T09:00:00"


def test_a_takeover_listing_that_names_a_sid_the_other_side_does_not_hold_falls_through():
    """A listing whose entry names a sid the other side does NOT carry is not
    evidence of a take-over between these two claims: the ordering below
    decides, unchanged (first-claim-wins)."""
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="alpha", claimed_at="2026-08-03T09:00:00",
              claimed_by_sid=SID_B, last_modified="2026-08-03T09:00:00",
              displaced_claims=[{"sid": "33333333-3333-3333-3333-333333333333",
                                 "claimed_at": "2026-08-03T07:00:00"}])
    m = _merged_pair(a, b)
    assert m["claimed_by_sid"] == SID_A, "an unconnected listing must not displace the ordering"


def test_two_takers_of_one_dormant_claim_stay_first_claim_wins():
    """Neither side lists the other (a race, not a sanctioned take-over): the
    older claim stands, exactly as before the fix."""
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="alpha", claimed_at="2026-08-03T09:00:00",
              claimed_by_sid=SID_B, last_modified="2026-08-03T09:00:00")
    m = _merged_pair(a, b)
    assert m["claimed_by_sid"] == SID_A


def test_the_takeover_listing_itself_survives_the_merge():
    """displaced_claims is a one-sided key: it rides the merge (),
    so a later merge over the merged record still sees the listing."""
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="alpha", claimed_at="2026-08-03T09:00:00",
              claimed_by_sid=SID_B, last_modified="2026-08-03T09:00:00",
              displaced_claims=[{"sid": SID_A, "claimed_at": "2026-08-03T08:00:00"}])
    m = _merged_pair(a, b)
    assert m.get("displaced_claims") == [{"sid": SID_A, "claimed_at": "2026-08-03T08:00:00"}]


# --- ended claims: a release, a recurring close, a take-back () ---
#
# An entry with `ended` names ONE claim that is over. The endpoints that write it are
# pinned in test_claim_staleness_takeback.py.

def _ended(sid, at, how="release"):
    return {"sid": sid, "claimed_at": at, "ended": how}


def _held(agent, sid, at, **kw):
    return _goal(claimed_by=agent, claimed_by_sid=sid, claimed_at=at,
                 last_modified=kw.pop("last_modified", at), **kw)


def test_a_claim_stands_over_an_old_copy_of_the_claim_that_ended_before_it():
    """Also when that copy is older than the claim's last renewal."""
    new = _held("bravo", SID_B, "2026-08-03T11:07:36",
                displaced_claims=[_ended(SID_A, "2026-08-03T07:15:27")])
    for at in ("2026-08-03T07:15:27", "2026-08-03T06:00:00"):
        m = _merged_pair(_held("alpha", SID_A, at), new)
        assert (m["claimed_by"], m["claimed_by_sid"]) == ("bravo", SID_B)
        assert m["claimed_at"] == "2026-08-03T11:07:36"


def test_an_ended_entry_does_not_displace_a_newer_claim_of_the_same_session():
    """Alpha claimed again after the release bravo's record knows of: two live claims,
    so the older one stands, as before."""
    again = _held("alpha", SID_A, "2026-08-03T11:00:00")
    late = _held("bravo", SID_B, "2026-08-03T11:07:36",
                 displaced_claims=[_ended(SID_A, "2026-08-03T07:15:27")])
    assert _merged_pair(again, late)["claimed_by_sid"] == SID_A


def test_two_sessions_that_took_turns_are_not_a_tie():
    """Alpha, bravo, alpha again. The old copy lists alpha's FIRST claim, which says
    nothing about the third, so alpha's claim stands."""
    now = _held("alpha", SID_A, "2026-08-03T12:00:00", displaced_claims=[
        _ended(SID_A, "2026-08-03T08:00:00"), _ended(SID_B, "2026-08-03T10:00:00")])
    old = _held("bravo", SID_B, "2026-08-03T10:00:00",
                displaced_claims=[_ended(SID_A, "2026-08-03T08:00:00")])
    assert _merged_pair(now, old)["claimed_by_sid"] == SID_A


def test_a_later_edit_of_an_old_copy_does_not_lose_the_ended_claims():
    """The old copy is the base (newer last_modified) and brings a list of its own.
    Without the union the merged record forgets alpha's end, and the next old copy
    puts alpha's claim back."""
    new = _held("bravo", SID_B, "2026-08-03T11:07:36",
                displaced_claims=[_ended(SID_A, "2026-08-03T07:15:27")])
    other = _ended("33333333-3333-3333-3333-333333333333", "2026-08-01T07:00:00")
    edited = _held("alpha", SID_A, "2026-08-03T07:15:27",
                   last_modified="2026-08-03T11:30:00", displaced_claims=[other])
    m = _merged_pair(new, edited)
    assert m["claimed_by_sid"] == SID_B
    assert m["displaced_claims"] == [other, _ended(SID_A, "2026-08-03T07:15:27")]
    assert _merged_pair(m, _held("alpha", SID_A, "2026-08-03T07:15:27"))["claimed_by_sid"] == SID_B


def _other_spelling(goal):
    """The same record, its displaced entries with their keys in another order."""
    return dict(goal, displaced_claims=[{k: e[k] for k in sorted(e)}
                                        for e in goal["displaced_claims"]])


def test_two_spellings_of_one_list_merge_to_the_same_bytes():
    """The store keeps key order, so equal values are not equal bytes: each machine
    kept its own copy and put it back over the other's, without end (guard-907)."""
    g = _held("bravo", SID_B, "2026-08-03T11:07:36", displaced_claims=[
        _ended(SID_A, "2026-08-03T07:15:27"), _ended(SID_C, "2026-08-03T09:00:00")])
    m = _merged_pair(g, _other_spelling(g))
    assert m["displaced_claims"] == g["displaced_claims"]
    assert json.dumps(_merged_pair(m, g)) == json.dumps(_merged_pair(m, _other_spelling(g)))


def test_a_merge_leaves_the_writers_bytes_alone():
    """Machine 1 ends a claim on a goal that already lists one; machine 2 still has the
    list before that. Two machines, each merging the store's copy into its own and
    putting what differs, are done after one put."""
    before = [_ended(SID_A, "2026-08-03T07:15:27")]
    one = _goal(displaced_claims=before + [_ended(SID_C, "2026-08-03T09:00:00")])
    two = _goal(displaced_claims=list(before))
    assert json.dumps(_merged_pair(one, two)) == json.dumps(one)
    store, mine, puts = one, [two, one], 0
    for turn in range(16):
        out = cm._merge_goal(mine[turn % 2], store)
        puts += json.dumps(out) != json.dumps(store)
        store = mine[turn % 2] = out
    assert (puts, json.dumps(store)) == (0, json.dumps(one))


def test_the_union_keeps_one_entry_per_session_and_the_five_newest():
    sids = [f"{n}0000000-0000-0000-0000-000000000000" for n in range(7)]
    a = _goal(displaced_claims=[_ended(s, f"2026-08-03T0{n}:00:00") for n, s in enumerate(sids[:5])])
    b = _goal(displaced_claims=[_ended(s, f"2026-08-03T0{n}:30:00") for n, s in enumerate(sids) if n > 3])
    kept = _merged_pair(a, b)["displaced_claims"]
    assert [e["claimed_at"][11:16] for e in kept] == ["02:00", "03:00", "04:30", "05:30", "06:30"]


def test_same_agent_one_sided_sid_is_not_a_conflict():
    """Only one side carries a body id — most likely one body merged against
    its own pre-sid snapshot (claimed_by_sid postdates the claim schema).
    Manufacturing a conflict here would hand the goal to whichever copy
    happens to carry the field."""
    a = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:05",
              last_modified="2026-08-03T08:10:00")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "omni"
    assert m["claimed_at"] == "2026-08-03T08:00:05"  # base LWW rides, as before


def test_same_agent_same_body_is_not_a_conflict():
    """One body re-writing its own claim must stay on the LWW base."""
    a = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:05",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:10:00")
    m = _merged_pair(a, b)
    assert m["claimed_at"] == "2026-08-03T08:00:05"
    assert m["claimed_by_sid"] == SID_A


# --- claimed_by_sid is part of the claim UNIT --------------------------------
#
# Before -c the field was not merged at all: it rode `out = dict(win)`
# from the LWW base. Whenever the conflict winner was not the LWW winner, the
# merged record paired the WINNER's claimed_by/claimed_at with the LOSER's body
# id — a claim attributed to a session that never made it. Reachable in the
# pre-existing different-AGENT branch too, not only the new same-agent one.

def test_sid_travels_with_the_pair_across_agents():
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              claimed_by_sid=SID_A, last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-08-03T08:00:40",
              claimed_by_sid=SID_B, last_modified="2026-08-03T08:00:40")
    m = _merged_pair(a, b)
    assert (m["claimed_by"], m["claimed_by_sid"]) == ("alpha", SID_A), \
        "winner's claimed_by must not pair with the loser's body id"


def test_terminal_status_clears_sid_with_the_pair():
    done = _goal(status="completed", last_modified="2026-08-03T08:00:00")
    live = _goal(status="in-progress", claimed_by="omni",
                 claimed_at="2026-08-03T08:05:00", claimed_by_sid=SID_A,
                 last_modified="2026-08-03T08:05:00")
    m = _merged_pair(done, live)
    assert m["status"] == "completed"
    assert "claimed_by" not in m and "claimed_by_sid" not in m, \
        "a completed goal must not carry a body id"


def test_release_clears_sid_with_the_pair():
    """Null side provably newer than the claim -> genuine release."""
    claim = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
                  claimed_by_sid=SID_A, last_modified="2026-08-03T07:00:00")
    released = _goal(last_modified="2026-08-03T09:00:00")
    m = _merged_pair(claim, released)
    assert "claimed_by" not in m and "claimed_by_sid" not in m


# --- the claimed_by_sid sub-branches, mutation-pinned () ------------
#
# Fresh-eyes mutation-tested all six claimed_by_sid sub-branches of _merge_goal
# against this suite (foxtrot, msg-20260803-062524-foxtrot-5036). Only the
# conflict SET and the terminal-clear POP were killed; FOUR survived — the
# conflict POP, the release-clear POP, and BOTH halves of the release-keep
# if/else. The code was correct throughout; the suite simply could not tell.
#
# Why they survived, and the rule for reading the cases below: `out` starts as
# dict(win), the LWW winner. Every pre-existing fixture happened to put the sid
# on the side `out` was already copied from, so setting it changed nothing and
# popping it removed nothing — the mutant and the original were observationally
# equivalent under the fixture though they differ in production (guard-2219).
# So each test here puts the sid on the side `out` does NOT start from. That is
# the whole design constraint; a case that ignores it re-creates the no-op.
#
# Correction to the filing: fixture (1) was specified as killing L1091 AND
# L1093. It cannot — those are the two arms of one if/else, so any single
# fixture takes exactly one of them. Four cases, one per surviving line.

SID_C = "33333333-3333-3333-3333-333333333333"


def test_conflict_winner_without_sid_does_not_inherit_losers_sid():
    """Conflict POP. alpha claims FIRST but carries no body id (a legacy
    pre-sid claim); zeta claims later, carries SID_B, and holds the newer
    last_modified — so `out` starts from zeta's record. First-writer-wins
    hands the claim to alpha, and without the pop the merged goal reads
    claimed_by=alpha beside zeta's body id: a claim attributed to a session
    that never made it, which is the mixed pair the unit rule exists to
    prevent. Sibling of test_sid_travels_with_the_pair_across_agents, which
    covers the arm where the winner HAS a sid."""
    a = _goal(claimed_by="alpha", claimed_at="2026-08-03T08:00:00",
              status="in-progress", last_modified="2026-08-03T08:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-08-03T08:00:40",
              claimed_by_sid=SID_B, status="in-progress",
              last_modified="2026-08-03T08:00:40")
    m = _merged_pair(a, b)
    assert m["claimed_by"] == "alpha"
    assert "claimed_by_sid" not in m, \
        "a sid-less winner must not inherit the loser's body id"


def test_release_clear_drops_a_sid_the_lww_winner_actually_holds():
    """Release-clear POP. test_release_clears_sid_with_the_pair puts the sid
    on the LWW LOSER, so `out` never held it and the pop there is a no-op.
    Here the claim side is BOTH the sid holder and the LWW winner (a later
    edit advanced its last_modified past the release), while the null side is
    still provably newer than claimed_at — so the release fires and has to
    strip a sid `out` genuinely carries. Without the pop the goal keeps the
    releasing body's id with no claim beside it."""
    claim = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
                  claimed_by_sid=SID_A, status="in-progress",
                  last_modified="2026-08-03T10:00:00")
    released = _goal(status="pending", last_modified="2026-08-03T09:00:00")
    m = _merged_pair(claim, released)
    assert "claimed_by" not in m and "claimed_at" not in m
    assert "claimed_by_sid" not in m, \
        "a released goal must not keep the releasing body's id"


def test_kept_claim_carries_its_body_id_when_the_snapshot_wins_lww():
    """Release-keep SET — the consequential one. This is the 
    double-claim guard with a body id attached.
    test_one_side_null_older_snapshot_keeps_claim is exactly this shape with
    no sid anywhere in the fixture, so it exercises only the no-op half.

    Here the stale pre-claim snapshot holds the NEWER last_modified, so `out`
    starts from the record with no sid at all. Without the SET the kept claim
    reads claimed_by=omni / claimed_at=08:00 and NO body id — and a sid-less
    claim then fails _diff_body's bool(ca_sid)/bool(cb_sid) guard on the NEXT
    merge, so a second body's LATER claim wins. That is g-306-132-c
    reintroduced through the merge itself."""
    claim = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
                  claimed_by_sid=SID_A, status="in-progress",
                  last_modified="2026-08-03T07:00:00")
    snapshot = _goal(status="pending", last_modified="2026-08-03T07:30:00")
    m = _merged_pair(claim, snapshot)
    assert m["claimed_by"] == "omni"
    assert m["claimed_at"] == "2026-08-03T08:00:00"
    assert m["claimed_by_sid"] == SID_A, \
        "the kept claim must keep its body id, or the next merge cannot see it"


def test_kept_claim_without_sid_strips_a_residue_sid_from_the_snapshot():
    """Release-keep POP. The claim is legacy/pre-sid; the stale snapshot
    carries a leftover body id and wins LWW, so `out` holds a sid the kept
    claim never had. Without the pop the merge MANUFACTURES the mixed pair —
    claimed_by=omni beside a body id that claimed nothing.

    A claim-less sid is residue rather than anything a writer emits today
    (claim/release/stale-take-back all move the three fields together). It is
    reachable precisely because this pop is what prevents it: _merge_goal is
    applied repeatedly against its own output (see the convergence tests), so
    a merge that preserves the residue keeps re-preserving it, and one box
    that produced it propagates it. A total merge must be closed over the
    shapes it can itself emit."""
    claim = _goal(claimed_by="omni", claimed_at="2026-08-03T08:00:00",
                  status="in-progress", last_modified="2026-08-03T07:00:00")
    snapshot = _goal(status="pending", claimed_by_sid=SID_C,
                     last_modified="2026-08-03T07:30:00")
    m = _merged_pair(claim, snapshot)
    assert m["claimed_by"] == "omni"
    assert m["claimed_at"] == "2026-08-03T08:00:00"
    assert "claimed_by_sid" not in m, \
        "a sid-less claim must not pick up a residue body id"


# --- terminal status clears the claim pair (write-path Rule 3 mirror) --------

def test_nonrecurring_terminal_clears_claim_pair():
    """Side A completed (claim popped at write time); side B holds a NEWER
    live claim. Terminal dominates status; the claim pair must not ride
    back onto the completed goal."""
    done = _goal(status="completed", last_modified="2026-07-11T08:00:00")
    claim = _goal(claimed_by="zeta", claimed_at="2026-07-11T09:00:00",
                  status="in-progress", last_modified="2026-07-11T09:00:00")
    m = _merged_pair(done, claim)
    assert m["status"] == "completed"
    assert "claimed_by" not in m
    assert "claimed_at" not in m


def test_recurring_claim_survives_terminal_cycle():
    """Recurring goals CYCLE through completed -> pending; status rides the
    LWW base and the claim pair must NOT be force-cleared for them."""
    done = _goal(status="completed", recurring=True,
                 last_modified="2026-07-11T08:00:00")
    claim = _goal(claimed_by="zeta", claimed_at="2026-07-11T09:00:00",
                  status="in-progress", recurring=True,
                  last_modified="2026-07-11T09:00:00")
    m = _merged_pair(done, claim)
    assert m.get("claimed_by") == "zeta"  # base LWW (newer side) rides


# --- convergence --------------------------------------------------------------

def test_multiround_convergence():
    """Re-merging the merged record against either input is a fixed point —
    the fenced-PUT retry loop must terminate."""
    a = _goal(claimed_by="alpha", claimed_at="2026-07-11T08:00:00",
              status="in-progress", last_modified="2026-07-11T08:00:00")
    b = _goal(claimed_by="zeta", claimed_at="2026-07-11T08:00:40",
              status="in-progress", last_modified="2026-07-11T08:00:40")
    m1 = _merged_pair(a, b)
    m2 = _merged_pair(m1, b)
    m3 = _merged_pair(m1, a)
    assert json.dumps(m1, sort_keys=True) == json.dumps(m2, sort_keys=True)
    assert json.dumps(m1, sort_keys=True) == json.dumps(m3, sort_keys=True)


def test_terminal_clear_multiround_convergence():
    done = _goal(status="completed", last_modified="2026-07-11T08:00:00")
    claim = _goal(claimed_by="zeta", claimed_at="2026-07-11T09:00:00",
                  status="in-progress", last_modified="2026-07-11T09:00:00")
    m1 = _merged_pair(done, claim)
    m2 = _merged_pair(m1, claim)
    assert json.dumps(m1, sort_keys=True) == json.dumps(m2, sort_keys=True)


# --- the executor stamp follows the claim that stands () ---------

def _claimed_and_started(sid, at, modified):
    return _goal(claimed_by="alpha", claimed_at=at, claimed_by_sid=sid,
                 executed_by="alpha", executed_by_sid=sid,
                 status="in-progress", last_modified=modified)


def test_a_losing_claim_leaves_no_executor_stamp_on_the_winners_claim():
    """The  shape: the second claim carries the newer last_modified,
    so the base pick starts from it and its executed_by_sid stayed behind."""
    winner = _claimed_and_started(SID_A, "2026-11-28T00:16:37", "2026-11-28T00:16:37")
    loser = _claimed_and_started(SID_B, "2026-11-28T00:22:00", "2026-11-28T00:25:21")
    m = _merged_pair(winner, loser)
    assert (m["claimed_by_sid"], m["executed_by_sid"], m["executed_by"]) == (SID_A, SID_A, "alpha")


def test_a_winner_that_never_started_sheds_the_losers_executor_stamp():
    winner = _goal(claimed_by="alpha", claimed_at="2026-11-28T00:16:37", claimed_by_sid=SID_A,
                   status="in-progress", last_modified="2026-11-28T00:16:37")
    loser = _claimed_and_started(SID_B, "2026-11-28T00:22:00", "2026-11-28T00:25:21")
    m = _merged_pair(winner, loser)
    assert m["claimed_by_sid"] == SID_A
    assert "executed_by_sid" not in m and "executed_by" not in m


def test_a_kept_claim_brings_its_start_stamp_over_a_newer_stale_snapshot():
    claim = _claimed_and_started(SID_A, "2026-11-28T08:00:00", "2026-11-28T07:00:00")
    snapshot = _goal(status="pending", executed_by="alpha", executed_by_sid=SID_B,
                     last_modified="2026-11-28T07:30:00")
    m = _merged_pair(claim, snapshot)
    assert (m["claimed_by_sid"], m["executed_by_sid"]) == (SID_A, SID_A)


def test_a_release_keeps_the_last_executor_as_history():
    claim = _claimed_and_started(SID_A, "2026-11-28T08:00:00", "2026-11-28T07:00:00")
    released = _goal(status="pending", executed_by="alpha", executed_by_sid=SID_A,
                     last_modified="2026-11-28T09:00:00")
    m = _merged_pair(claim, released)
    assert "claimed_by" not in m and m["executed_by_sid"] == SID_A


def test_the_loser_of_a_merged_conflict_reads_taken_not_overwritten():
    """Merge and still-mine together: the whole path the filing measured."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "gsr_for_merge", Path(__file__).resolve().parent.parent / "goal-store-resolve.py")
    gsr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gsr)
    winner = _claimed_and_started(SID_A, "2026-11-28T00:16:37", "2026-11-28T00:16:37")
    loser = _claimed_and_started(SID_B, "2026-11-28T00:22:00", "2026-11-28T00:25:21")
    m = _merged_pair(winner, loser)
    assert gsr.claim_state(m, SID_B)[0] == "taken"
    assert gsr.claim_state(m, SID_A)[0] == "held"
