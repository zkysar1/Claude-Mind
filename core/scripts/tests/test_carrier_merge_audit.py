"""Tests for carrier_merge_audit.py and the way worker-ref-consume.sh --check
prints its verdict beside the MIXED flag.

What the audit exists to answer: a carrier merge whose result differs from HEAD
by paired added and deleted lines (MIXED, +N / -M) tells the reducer nothing
about WHAT was overwritten. Every test below pins one answer the line count
cannot give, and each carries its control, because an audit that always says
CLEARS (or never does) passes any single-direction test:

  * died / invented / twins / changed each have a case that fires and a sibling
    that must not, built from the same shape;
  * the merge BASE is what separates a delivered Body edit from a stale
    overwrite, so the same inputs are run with and without it;
  * a duplicate-line collapse is not a loss (guard-6539), and a re-serialised
    record is not an edit (canonical keys);
  * aspirations are audited per GOAL, because the line holds every goal;
  * every failure prints UNMEASURED, never CLEARS.

The integration half builds tmp git repos and runs `worker-ref-consume.sh
--check`. `--check` in a tmp repo is structurally unable to stamp the shared
pull signal (the producer refuses a foreign --repo), and the carry ledger is
redirected with its seam on every invocation so no test reads production state.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never bare "bash" argv)

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
CONSUME = SCRIPTS / "worker-ref-consume.sh"
CLI = SCRIPTS / "carrier_merge_audit.py"

import carrier_merge_audit as cma  # noqa: E402

PATH = "agents/alpha/ledger.jsonl"
EVENTS = "agents/alpha/events.jsonl"


# --------------------------------------------------------------------- helpers
def jl(*records):
    """One-record-per-line bytes. A str is written verbatim (for malformed lines)."""
    out = b""
    for r in records:
        out += (r if isinstance(r, str) else json.dumps(r)).encode("utf-8") + b"\n"
    return out


def rec(i, **kw):
    return {"id": "r%d" % i, "v": 0, **kw}


def run_audit(pre, tip, merged, base=cma.UNKNOWN):
    return cma.audit(pre, tip, merged, base, PATH)


FIVE = [rec(i) for i in range(1, 6)]


# ------------------------------------------------------------- died / invented
def test_identical_inputs_clear_with_every_count_zero():
    """The control every other test leans on: nothing happened, so CLEARS."""
    b = jl(*FIVE)
    rep = run_audit(b, b, b, b)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["died"] == {"main_lost": 0, "tip_deleted": 0, "tip_only": 0}
    assert (rep["invented"], rep["twins"]) == (0, 0)
    assert rep["changed"] == {"delivered": 0, "drift": 0, "content": {}}


def test_record_both_inputs_hold_but_the_merge_dropped_is_main_lost():
    rep = run_audit(jl(*FIVE), jl(*FIVE), jl(*FIVE[:2], *FIVE[3:]), jl(*FIVE))
    assert rep["verdict"] == "NOT CLEARED"
    assert rep["died"]["main_lost"] == 1
    assert rep["samples"]["main_lost"] == ["r3"]


def test_tip_side_delete_of_an_untouched_record_is_tip_deleted_not_main_lost():
    """The base is what says main never touched r5 and the Body removed it."""
    pre = jl(*FIVE)
    tip = merged = jl(*FIVE[:4])
    rep = run_audit(pre, tip, merged, base=pre)
    assert rep["died"] == {"main_lost": 0, "tip_deleted": 1, "tip_only": 0}, rep
    assert rep["verdict"] == "NOT CLEARED" and rep["samples"]["tip_deleted"] == ["r5"]
    # CONTROL: the same bytes with no base cannot be explained, so it is main_lost.
    blind = run_audit(pre, tip, merged)
    assert blind["died"]["main_lost"] == 1 and blind["died"]["tip_deleted"] == 0, blind


def test_a_delete_main_made_and_the_merge_honoured_is_not_a_loss():
    """Main pruned r5; the Body's snapshot still holds its untouched copy. The merge
    result lacks r5 because main said so. rb-12672: the tip lacking or holding what
    main changed is not the merge losing anything."""
    base = jl(*FIVE)
    pre = jl(*FIVE[:4])
    rep = run_audit(pre, base, pre, base=base)
    assert rep["verdict"] == "CLEARS" and rep["died"] == {"main_lost": 0, "tip_deleted": 0, "tip_only": 0}, rep
    # CONTROL: without the base the same shape reads as a record that never arrived.
    blind = run_audit(pre, base, pre)
    assert blind["verdict"] == "NOT CLEARED" and blind["died"]["tip_only"] == 1, blind


def test_a_record_the_tip_added_that_never_arrives_is_tip_only():
    base = jl(*FIVE[:3])
    rep = run_audit(base, jl(*FIVE[:4]), base, base=base)
    assert rep["died"]["tip_only"] == 1 and rep["verdict"] == "NOT CLEARED", rep
    assert rep["samples"]["tip_only"] == ["r4"]


def test_invented_record_in_the_result_is_named():
    b = jl(*FIVE)
    rep = run_audit(b, b, jl(*FIVE, rec(9)), b)
    assert rep["invented"] == 1 and rep["samples"]["invented"] == ["r9"] and rep["verdict"] == "NOT CLEARED"


def test_conflict_marker_line_is_invented_and_counted_unparsed():
    b = jl(*FIVE)
    rep = run_audit(b, b, jl(*FIVE, "<<<<<<< HEAD"), b)
    assert rep["unparsed"] == {"pre": 0, "tip": 0, "merged": 1}, rep
    assert rep["invented"] == 1 and rep["verdict"] == "NOT CLEARED"
    assert rep["samples"]["invented"][0].startswith("unparsed: <<<<<<<")


def test_absent_blobs_are_empty_not_an_error():
    """A path the Body created: absent in pre and base, present in tip and merged."""
    tip = jl(*FIVE)
    rep = cma.audit(None, tip, tip, None, PATH)
    assert rep["verdict"] == "CLEARS" and rep["lines"]["pre"] == 0, rep
    # CONTROL: a merge that deletes the whole file loses every record.
    gone = cma.audit(tip, tip, None, tip, PATH)
    assert gone["verdict"] == "NOT CLEARED" and gone["died"]["main_lost"] == 5, gone


# ----------------------------------------------------------------------- twins
def test_a_record_that_survives_as_a_pair_is_a_twin():
    """rb-12184: two versions of one id survive a line-union merge as two lines."""
    base, pre, tip = jl(rec(1)), jl(rec(1)), jl(rec(1, v=1))
    rep = run_audit(pre, tip, jl(rec(1), rec(1, v=1)), base)
    assert rep["twins"] == 1 and rep["verdict"] == "NOT CLEARED", rep
    # CONTROL: the merge that picked the Body's copy and kept one line has no twin.
    one = run_audit(pre, tip, jl(rec(1, v=1)), base)
    assert one["twins"] == 0 and one["verdict"] == "CLEARS", one


def test_an_unchanged_duplicate_line_is_not_a_twin():
    dup = jl(rec(1), rec(1), rec(2))
    rep = run_audit(dup, dup, dup, dup)
    assert rep["twins"] == 0 and rep["verdict"] == "CLEARS" and rep["dup_lines"]["merged"] == 1, rep


def test_a_duplicate_line_collapse_is_not_a_loss():
    """guard-6539: a ledger with 1080 duplicate lines merged to fewer lines and the
    line diff read as data loss. By record nothing died."""
    pre = jl(rec(1), rec(1), rec(1), rec(2))
    tip = merged = jl(rec(1), rec(2))
    rep = run_audit(pre, tip, merged, tip)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["dup_lines"] == {"pre": 2, "tip": 0, "merged": 0}, rep
    assert rep["lines"]["pre"] == 4 and rep["lines"]["merged"] == 2


# --------------------------------------------------------------------- changed
def test_a_body_only_edit_is_delivered_and_clears_only_with_the_base():
    base = pre = jl(*FIVE)
    tip = merged = jl(rec(1), rec(2, v=1), *FIVE[2:])
    rep = run_audit(pre, tip, merged, base)
    assert rep["changed"]["delivered"] == 1 and rep["verdict"] == "CLEARS", rep
    # CONTROL: the identical bytes with no base cannot be told from a stale overwrite.
    blind = run_audit(pre, tip, merged)
    assert blind["changed"]["content"] == {"took_tip": 1} and blind["verdict"] == "NOT CLEARED", blind


def test_both_sides_edited_and_the_body_copy_won_is_overwrote():
    base = jl(*FIVE)
    pre = jl(rec(1), rec(2, v=5), *FIVE[2:])
    tip = merged = jl(rec(1), rec(2, v=1), *FIVE[2:])
    rep = run_audit(pre, tip, merged, base)
    assert rep["changed"]["content"] == {"overwrote": 1}, rep
    assert rep["samples"]["overwrote"] == ["r2[v]"] and rep["verdict"] == "NOT CLEARED"


def test_a_main_edit_undone_by_an_untouched_body_copy_is_reverted():
    """rb-12157: the Body never touched r2, main edited it, and a clean merge put
    the OLD copy back. No conflict fires; only the record comparison sees it."""
    base = tip = merged = jl(*FIVE)
    pre = jl(rec(1), rec(2, v=5), *FIVE[2:])
    rep = run_audit(pre, tip, merged, base)
    assert rep["changed"]["content"] == {"reverted": 1}, rep
    assert rep["verdict"] == "NOT CLEARED"


def test_a_third_version_is_blended():
    base = pre = jl(*FIVE)
    tip = jl(rec(1), rec(2, v=1), *FIVE[2:])
    merged = jl(rec(1), rec(2, v=7), *FIVE[2:])
    rep = run_audit(pre, tip, merged, base)
    assert rep["changed"]["content"] == {"blended": 1} and rep["verdict"] == "NOT CLEARED", rep


def test_a_counter_only_difference_is_drift_and_does_not_block():
    """Measured on real ledger merges: every changed record differed in
    retrieval_stats alone."""
    base = jl(rec(1, retrieval_stats={"n": 1}))
    pre = jl(rec(1, retrieval_stats={"n": 2}))
    tip = merged = jl(rec(1, retrieval_stats={"n": 3}))
    rep = run_audit(pre, tip, merged, base)
    assert rep["changed"]["drift"] == 1 and rep["changed"]["content"] == {}, rep
    assert rep["verdict"] == "CLEARS"
    # CONTROL: the same overwrite with ONE other key changed is content.
    base2 = jl(rec(1, retrieval_stats={"n": 1}, status="open"))
    pre2 = jl(rec(1, retrieval_stats={"n": 2}, status="done"))
    tip2 = merged2 = jl(rec(1, retrieval_stats={"n": 3}, status="open"))
    rep2 = run_audit(pre2, tip2, merged2, base2)
    assert rep2["changed"]["drift"] == 0 and rep2["verdict"] == "NOT CLEARED", rep2
    assert rep2["samples"]["overwrote"] == ["r1[retrieval_stats,status]"]


# ---------------------------------------------------------- stale-copy ()
def test_a_tip_that_only_drops_a_key_is_a_stale_copy_not_delivered():
    """: a Body's stale snapshot predates a field main added. The tip's copy
    is a strict key subset of the base, every shared value equal. Against the base, the
    tip only REMOVES the key — it is not an edit, and must not read as delivered."""
    base = jl(rec(1, v=0, spark_answers={"q": "a"}))
    pre = jl(rec(1, v=0, spark_answers={"q": "a"}))  # main untouched since base
    # The tip is the base MINUS spark_answers (the Body's snapshot predates the field).
    tip = merged = jl(rec(1, v=0))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"] == {"stale_copy": 1}, rep
    assert rep["changed"]["delivered"] == 0, rep
    assert rep["samples"]["stale_copy"] == ["r1[spark_answers]"], rep
    text = cma.render(rep)
    assert "stale-copy" in "\n".join(text), text
    assert "spark_answers" in "\n".join(text), text


def test_a_tip_that_nulls_a_key_is_a_stale_copy():
    """Same shape as a drop: the tip sets the key to null instead of removing it."""
    base = jl(rec(1, v=0, spark_answers={"q": "a"}))
    pre = jl(rec(1, v=0, spark_answers={"q": "a"}))
    tip = merged = jl(rec(1, v=0, spark_answers=None))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"] == {"stale_copy": 1}, rep
    assert rep["samples"]["stale_copy"] == ["r1[spark_answers]"], rep


def test_a_tip_that_adds_a_key_is_delivered_not_stale_copy():
    """CONTROL: a tip that ADDS a key main lacks is a normal edit (delivered), not a
    stale copy. The stale-copy class only fires when the tip has FEWER keys than the base."""
    base = jl(rec(1, v=0))
    pre = jl(rec(1, v=0))  # main untouched since base
    tip = merged = jl(rec(1, v=0, spark_answers={"q": "a"}))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["changed"]["delivered"] == 1, rep
    assert "stale_copy" not in rep["changed"].get("content", {}), rep


def test_a_tip_that_changes_a_value_is_delivered_not_stale_copy():
    """CONTROL: a tip that changes a value is a normal edit (delivered), not a stale
    copy. The stale-copy class only fires when ALL shared values are equal."""
    base = jl(rec(1, v=0, spark_answers={"q": "a"}))
    pre = jl(rec(1, v=0, spark_answers={"q": "a"}))
    tip = merged = jl(rec(1, v=1, spark_answers={"q": "a"}))  # v changed
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["changed"]["delivered"] == 1, rep
    assert "stale_copy" not in rep["changed"].get("content", {}), rep


def test_stale_copy_does_not_fire_without_the_base():
    """CONTROL: without the base, a stale copy cannot be told from a Body edit.
    The classification falls through to took_tip (no base to compare against)."""
    pre = jl(rec(1, v=0, spark_answers={"q": "a"}))
    tip = merged = jl(rec(1, v=0))
    rep = run_audit(pre, tip, merged)  # no base
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"] == {"took_tip": 1}, rep
    assert "stale_copy" not in rep["changed"].get("content", {}), rep


def test_multiple_stale_copies_are_all_named_and_capped():
    """Several records that only drop keys are all stale_copy, all named."""
    base = jl(rec(1, v=0, fa={"a": 1}), rec(2, v=0, fb={"b": 2}), rec(3, v=0, fc={"c": 3}))
    pre = jl(rec(1, v=0, fa={"a": 1}), rec(2, v=0, fb={"b": 2}), rec(3, v=0, fc={"c": 3}))
    tip = merged = jl(rec(1, v=0), rec(2, v=0), rec(3, v=0))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"] == {"stale_copy": 3}, rep
    samples = rep["samples"]["stale_copy"]
    assert len(samples) == 3  # SAMPLE_N=5, so all 3 fit
    assert "r1[fa]" in samples and "r2[fb]" in samples and "r3[fc]" in samples, samples


# ------------------------------------- lifecycle clears are not stale copies ()
# The stale-copy check above reads a tip that only nulls or drops keys as an old copy
# of the record. Two ordinary writes produce exactly that shape on purpose and must
# not hold the drain: a claim released without a recency stamp (the merge layer's
# terminal-status clear, coordination_merge._merge_goal), and the terminal normalizer
# (aspirations._normalize_terminal_goal), which nulls a closed goal's defer and
# blocker fields at EVERY write, whatever goal that write was for.
def _goal_line(*goals):
    return {"id": "asp-1", "goals": list(goals)}


def test_a_claim_release_alone_clears():
    """A closed goal still carrying its claim triple on main; the Body's write
    released it and changed nothing else. That is the claim lifecycle, not an
    old copy: it must clear as delivered."""
    claimed = {"id": "g-1", "status": "completed", "claimed_by": "alpha",
               "claimed_at": "2026-12-17T10:00:00", "claimed_by_sid": "s-1"}
    released = {"id": "g-1", "status": "completed"}
    base = pre = jl(_goal_line(claimed))
    tip = merged = jl(_goal_line(released))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["changed"]["delivered"] == 1, rep
    assert "stale_copy" not in rep["changed"]["content"], rep


def test_the_terminal_normalizer_on_an_ordinary_write_clears():
    """The Body claimed g-2, an ordinary write. The store write ran the terminal
    normalizer, which nulled the defer and blocker fields main's copy of the
    closed g-1 still carried, without stamping g-1. g-1 must not read as a stale
    copy, and the run must clear."""
    g1_main = {"id": "g-1", "status": "completed", "defer_reason": "waiting on x",
               "defer_reason_set_at": "2026-12-01T00:00:00", "deferred_until": "2026-12-02",
               "blocker_ref": "b-1", "blocked_since": "2026-12-01T00:00:00"}
    g1_tip = dict(g1_main, defer_reason=None, defer_reason_set_at=None,
                  deferred_until=None, blocker_ref=None, blocked_since=None)
    g2 = {"id": "g-2", "status": "pending"}
    g2_tip = dict(g2, status="in-progress", last_modified="2026-12-18T09:00:00")
    base = pre = jl(_goal_line(g1_main, g2))
    tip = merged = jl(_goal_line(g1_tip, g2_tip))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["changed"]["delivered"] == 2, rep
    assert "stale_copy" not in rep["changed"]["content"], rep


def test_a_lifecycle_clear_beside_a_real_drop_is_still_a_stale_copy():
    """CONTROL: the exemption covers the lifecycle keys only. A tip that also
    drops a key main added (the g-306-760 shape) is still a stale copy, and the
    sample names the key that matters, not the released claim."""
    base = pre = jl(rec(1, v=0, status="completed", claimed_by="alpha", spark_answers={"q": "a"}))
    tip = merged = jl(rec(1, v=0, status="completed"))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"] == {"stale_copy": 1}, rep
    assert rep["samples"]["stale_copy"] == ["r1[spark_answers]"], rep


def test_an_old_copy_cannot_wipe_a_live_claim_on_an_open_goal():
    """CONTROL: the exemption is for closed goals only. On an open goal the claim
    is live work; a tip that only drops it is an old copy from before the claim,
    and main holds the drain on it today. It must stay a stale copy."""
    claimed = {"id": "g-1", "status": "in-progress", "claimed_by": "alpha",
               "claimed_at": "2026-12-17T10:00:00", "claimed_by_sid": "s-1"}
    old = {"id": "g-1", "status": "in-progress"}
    base = pre = jl(_goal_line(claimed))
    tip = merged = jl(_goal_line(old))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"].get("stale_copy") == 1, rep


def test_an_old_copy_cannot_wipe_a_human_hold_on_an_open_goal():
    """CONTROL: a human hold on an open goal (defer_reason and blocker_ref) is not
    something the closed-goal normalizer touches. A tip that nulls it is an old
    copy, and it must stay a stale copy."""
    held = {"id": "g-1", "status": "pending",
            "defer_reason": "human_blocked: owner approval", "defer_reason_set_at": "2026-12-17T10:00:00",
            "blocker_ref": "b-1", "blocked_since": "2026-12-17T10:00:00"}
    old = dict(held, defer_reason=None, defer_reason_set_at=None,
               blocker_ref=None, blocked_since=None)
    base = pre = jl(_goal_line(held))
    tip = merged = jl(_goal_line(old))
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["changed"]["content"].get("stale_copy") == 1, rep


def test_the_exempt_keys_cover_what_the_normalizer_and_release_clear():
    """Drift guard: the exempt set is a mirror of two writers in other files. Run
    the real normalizer, and read the claim triple the merge layer pops, so a new
    field either writer starts clearing fails here instead of in a live drain."""
    import aspirations
    goal = {"id": "g-1", "status": "completed", "completed_at": "2026-12-01T00:00:00",
            "defer_reason": "x", "defer_reason_set_at": "t", "deferred_until": "t",
            "blocker_ref": "b", "blocked_since": "t", "blocked_by": ["g-0"]}
    before = dict(goal)
    aspirations._normalize_terminal_goal(goal)
    nulled = {k for k in before if goal.get(k) is None and before[k] is not None}
    assert nulled, "the normalizer cleared nothing: the fixture no longer exercises it"
    assert nulled <= cma.LIFECYCLE_CLEAR_KEYS, nulled - cma.LIFECYCLE_CLEAR_KEYS
    src = (SCRIPTS / "coordination_merge.py").read_text(encoding="utf-8")
    popped = set(re.findall(r'out\.pop\("(claimed_[a-z_]+)", None\)', src))
    assert popped == {"claimed_by", "claimed_at", "claimed_by_sid"}, popped
    assert popped <= cma.LIFECYCLE_CLEAR_KEYS
    assert cma.CLOSED_GOAL_STATUSES == set(aspirations.TERMINAL_GOAL_STATUSES)


# ---------------------------------------------------------------------- keying
def test_records_without_an_id_are_keyed_by_canonical_json():
    """A re-serialised record is the same record; an edited one is a died + invented."""
    a, b = {"ts": 1, "msg": "x"}, {"ts": 2, "msg": "y"}
    pre = jl(a, b)
    reordered = jl({"msg": "x", "ts": 1}, b)
    same = run_audit(pre, reordered, reordered, pre)
    assert same["verdict"] == "CLEARS" and same["keying"] == {"json": 2}, same
    edited = jl({"ts": 1, "msg": "x2"}, b)
    rep = run_audit(pre, edited, edited, pre)
    assert rep["died"]["tip_deleted"] == 1 and rep["verdict"] == "NOT CLEARED", rep


def test_aspirations_are_audited_per_goal_not_per_line():
    """guard-6539: the line holds every goal, so a stale rewrite of it reverts them
    all. The line-level key (asp-1) is present on both sides in every case below;
    only the goal-level unit can name the goal that moved."""
    def asp(g1, g2):
        return {"id": "asp-1", "goals": [{"id": "g-1", "status": g1}, {"id": "g-2", "status": g2}]}

    base = jl(asp("pending", "pending"))
    # The Body completed g-1; main did not touch the line. Delivered.
    ok = run_audit(base, jl(asp("completed", "pending")), jl(asp("completed", "pending")), base)
    assert ok["verdict"] == "CLEARS" and ok["changed"]["delivered"] == 1, ok
    assert ok["keying"] == {"goal": 2, "id": 1}
    # Main completed g-2 meanwhile; the merge took the Body's whole line. g-2 reverted.
    pre = jl(asp("pending", "completed"))
    tip = merged = jl(asp("completed", "pending"))
    bad = run_audit(pre, tip, merged, base)
    assert bad["verdict"] == "NOT CLEARED", bad
    assert bad["changed"]["content"] == {"reverted": 1}, bad
    assert bad["samples"]["reverted"] == ["g-2[status]"], bad
    # And the whole-line view this replaces: one line on each side, same id.
    assert bad["lines"] == {"pre": 1, "tip": 1, "merged": 1, "base": 1}


# --------------------------------------- mirror ledger: one check body edited ()
MIRROR = cma.MIRROR_LEDGER


def chk(x, k, raw):
    """One line of the mirror ledger: no id and no goals list, and the check id `x` that every
    line of one check shares."""
    return {"k": k, "raw": raw, "s": 1, "x": x}


KEEP = [chk("OK1", "check", "keep-a"), chk("OK1", "prose", "keep-b")]
OLD_FS2 = [chk("FS2", "check", "old-a"), chk("FS2", "prose", "old-b"),
           chk("FS2", "prose", "old-c"), chk("FS2", "prose", "old-d")]
NEW_FS2 = [chk("FS2", "why", "new-a"), chk("FS2", "prose", "new-b"), chk("FS2", "check", "new-c")]


def mirror_audit(pre, tip, merged, base=cma.UNKNOWN):
    return cma.audit(pre, tip, merged, base, MIRROR)


def test_an_in_place_rewrite_of_one_check_body_clears_and_names_the_check_and_counts():
    """The measured shape ( occ430): the tip replaces 4 lines of check FS2 with 3 and main
    never touched the file since the base, so every deleted line is main's untouched copy."""
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP, *NEW_FS2)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["rewritten"] == {"FS2": [4, 3]}, rep
    assert rep["died"] == {"main_lost": 0, "tip_deleted": 0, "tip_only": 0}, rep
    assert (rep["invented"], rep["twins"], rep["tip_adds"]) == (0, 0, 3), rep
    text = cma.render(rep)
    assert text[0] == "audit %s: CLEARS" % MIRROR, text
    assert any("rewritten check body" in ln and "FS2 -4 +3" in ln for ln in text), text
    assert not any("NON-DISCRIMINATING" in ln for ln in text), text


def test_the_same_edit_on_any_other_path_still_reads_as_a_loss():
    """CONTROL (guard-1562): the reclassification covers the one ledger measured to carry a check
    id, so identical bytes at another path keep the old reading."""
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP, *NEW_FS2)
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["tip_deleted"] == 4, rep
    assert "rewritten" not in rep, rep


def test_without_the_base_a_rewrite_cannot_be_told_from_a_loss():
    """CONTROL: only the base says main never touched the deleted lines."""
    pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP, *NEW_FS2)
    rep = mirror_audit(pre, tip, merged)
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["main_lost"] == 4, rep
    assert "rewritten" not in rep, rep


def test_a_check_removed_with_no_replacement_stays_not_cleared():
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["died"]["tip_deleted"] == 4 and "rewritten" not in rep, rep
    assert len(rep["samples"]["tip_deleted"]) == 4, rep


def test_a_replacement_the_merge_never_delivered_does_not_excuse_the_deleted_lines():
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = jl(*KEEP, *NEW_FS2)
    merged = jl(*KEEP)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["died"] == {"main_lost": 0, "tip_deleted": 4, "tip_only": 3}, rep
    assert "rewritten" not in rep, rep


def test_one_rewritten_check_does_not_excuse_a_check_the_tip_deleted():
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*NEW_FS2)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["rewritten"] == {"FS2": [4, 3]} and rep["died"]["tip_deleted"] == 2, rep
    text = cma.render(rep)
    assert any("FS2 -4 +3" in ln for ln in text), text
    assert any("NOT CLEARED because" in ln for ln in text), text


def test_a_replaced_line_with_no_check_id_is_never_reclassified():
    """Only a line that carries a check id can be one body of a rewritten check ():
    replacing a header line is a deletion plus an addition and stays NOT CLEARED beside the
    excused rewrite."""
    old_head, new_head = {"k": "outside", "raw": "header-1"}, {"k": "outside", "raw": "header-2"}
    base = pre = jl(old_head, *KEEP, *OLD_FS2)
    tip = merged = jl(new_head, *KEEP, *NEW_FS2)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED", rep
    assert rep["rewritten"] == {"FS2": [4, 3]} and rep["died"]["tip_deleted"] == 1, rep
    assert "header-1" in rep["samples"]["tip_deleted"][0], rep


def test_deleting_some_lines_of_a_check_without_adding_any_stays_not_cleared():
    """A replacement is a NEW line of the check. The lines of FS2 the tip left untouched are not one,
    or every partial delete would read as a rewrite."""
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP, *OLD_FS2[:2])
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["tip_deleted"] == 2, rep
    assert "rewritten" not in rep, rep


def test_new_lines_under_another_check_id_do_not_replace_a_deleted_check():
    """A rewrite replaces lines of the SAME check: a check removed beside a new check of another id
    is a loss plus an addition."""
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = merged = jl(*KEEP, chk("NEW9", "check", "n-1"), chk("NEW9", "prose", "n-2"))
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["tip_deleted"] == 4, rep
    assert "rewritten" not in rep, rep


def test_main_work_in_the_same_check_still_counts_beside_a_rewrite():
    """Main appended a line to FS2 while the Body rewrote it. The rewrite is excused; losing main's
    line is not."""
    mine = chk("FS2", "prose", "main-added")
    base = jl(*KEEP, *OLD_FS2)
    pre = jl(*KEEP, *OLD_FS2, mine)
    tip = jl(*KEEP, *NEW_FS2)
    kept = mirror_audit(pre, tip, jl(*KEEP, *NEW_FS2, mine), base)
    assert kept["verdict"] == "CLEARS" and kept["rewritten"] == {"FS2": [4, 3]}, kept
    lost = mirror_audit(pre, tip, jl(*KEEP, *NEW_FS2), base)
    assert lost["verdict"] == "NOT CLEARED" and lost["died"]["main_lost"] == 1, lost
    assert lost["rewritten"] == {"FS2": [4, 3]}, lost


def test_the_positive_control_still_dies_on_a_rewrite():
    """The control (merged = pre) must keep dying on exactly the records the tip adds, or the
    reclassification would leave the audit unable to fail."""
    base = pre = jl(*KEEP, *OLD_FS2)
    tip = jl(*KEEP, *NEW_FS2)
    rep = mirror_audit(pre, tip, tip, base)
    ctl = mirror_audit(pre, tip, pre, base)
    assert rep["verdict"] == "CLEARS" and rep["tip_adds"] == 3, rep
    assert ctl["verdict"] == "NOT CLEARED" and sum(ctl["died"].values()) == rep["tip_adds"], ctl
    assert "rewritten" not in ctl, ctl


def test_several_rewritten_checks_are_all_named_and_the_list_is_capped():
    old = [chk("C%d" % i, "check", "old") for i in range(1, 8)]
    new = [chk("C%d" % i, "check", "new") for i in range(1, 8)]
    base = pre = jl(*old)
    tip = merged = jl(*new)
    rep = mirror_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS" and sorted(rep["rewritten"]) == ["C%d" % i for i in range(1, 8)], rep
    line = next(ln for ln in cma.render(rep) if "rewritten check body" in ln)
    assert "7 check(s)" in line and "C1 -1 +1" in line and "C5 -1 +1" in line, line
    assert "C6" not in line and line.endswith("(+2 more)"), line


# ------------------------------------- rows rotated to the archive sibling ()
LEDGER_ARCHIVE = "agents/alpha/ledger-archive.jsonl"


def _arch(record, **kw):
    """The archive's copy of a row: rotation stamps these two keys onto it."""
    return {**record, "archived": True, "archived_date": "2026-12-22", **kw}


def _rotated(archive, rows=FIVE):
    """The tip deletes the first two live rows and the merge honoured it."""
    base = pre = jl(*rows)
    tip = merged = jl(*rows[2:])
    return cma.audit(pre, tip, merged, base, PATH, archive)


def test_rows_the_tip_moved_into_the_archive_sibling_clear_and_are_counted():
    # A live row is written with both rotation stamps already on it (experience.py).
    rows = [rec(1, archived=False, archived_date=None), rec(2, archived=False, archived_date=None), *FIVE[2:]]
    rep = _rotated(jl(_arch(rows[0]), _arch(rows[1]), _arch(rec(9))), rows)
    assert rep["verdict"] == "CLEARS", rep
    assert rep["moved"] == 2 and rep["died"]["tip_deleted"] == 0, rep
    lines = cma.render(rep)
    assert any("moved to the archive sibling" in ln and "r1, r2" in ln for ln in lines), lines


def test_a_deleted_row_the_archive_lacks_still_blocks():
    rep = _rotated(jl(_arch(rec(1))))
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["tip_deleted"] == 1, rep
    assert rep["moved"] == 1 and rep["samples"]["tip_deleted"] == ["r2"], rep


def test_an_archive_copy_that_misses_a_value_main_holds_is_not_a_move():
    """The two files overlap, so the archive can hold an older copy (guard-3092)."""
    rows = [rec(1, note="only the live row has this"), *FIVE[1:]]
    rep = _rotated(jl(_arch(rec(1)), _arch(rec(2))), rows)
    assert rep["verdict"] == "NOT CLEARED" and rep["moved"] == 1, rep
    assert rep["samples"]["tip_deleted"] == ["r1[note]"] and rep["archive_lacks"] == 1, rep
    assert any("the archive copy lacks" in ln for ln in cma.render(rep)), cma.render(rep)


def test_every_version_main_holds_of_a_row_must_be_in_the_archive():
    rows = [rec(1), rec(1, v=1), *FIVE[1:]]
    rep = _rotated(jl(_arch(rec(1))), rows)
    assert rep["verdict"] == "NOT CLEARED" and rep["samples"]["tip_deleted"] == ["r1[v]"], rep


def test_a_richer_archive_copy_with_older_counters_is_a_move():
    """The overlap measured on real ledgers: the live row holds null where the archive holds a
    value, and the usage counters differ."""
    rows = [rec(1, goal_id=None, retrieval_stats={"n": 7}), *FIVE[1:]]
    rep = _rotated(jl(_arch(rec(1, goal_id="g-1", retrieval_stats={"n": 2})), _arch(rec(2))), rows)
    assert rep["verdict"] == "CLEARS" and rep["moved"] == 2, rep


def test_without_an_archive_sibling_the_delete_reads_as_before():
    rep = _rotated(None)
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["tip_deleted"] == 2, rep
    assert "moved" not in rep and "moved" not in rep["samples"], rep


def test_the_archive_never_excuses_a_row_the_merge_itself_lost():
    b = jl(*FIVE)
    rep = cma.audit(b, b, jl(*FIVE[1:]), b, PATH, jl(_arch(rec(1))))
    assert rep["verdict"] == "NOT CLEARED" and rep["died"]["main_lost"] == 1, rep
    assert "moved" not in rep, rep


# ------------------------------------------------------------ tip adds ()
def _ctr(i, n):
    """A record carrying a usage counter, the one key a DRIFT difference may touch."""
    return rec(i, retrieval_stats={"n": n})


def fx_adds():
    """A clean three-way merge in which the tip ADDS r6 and r7 and edits r5. Shaped so
    several existing counts are non-zero (a duplicate line in pre, one drift, one
    delivered edit) and a byte-identity pin therefore compares something."""
    base = jl(rec(1), rec(2), _ctr(3, 1), rec(4), rec(5))
    pre = jl(rec(1, v=9), rec(2), rec(2), _ctr(3, 2), rec(4), rec(5))
    tip = jl(rec(1), rec(2), _ctr(3, 3), rec(4), rec(5, v=1), rec(6), rec(7))
    merged = jl(rec(1, v=9), rec(2), _ctr(3, 3), rec(4), rec(5, v=1), rec(6), rec(7))
    return pre, tip, merged, base


def fx_zero():
    """A clean three-way merge in which the tip adds NOTHING main lacks: main appended
    r6 and the Body only edited r2, an id main already holds."""
    base = jl(*FIVE)
    pre = jl(*FIVE, rec(6))
    tip = jl(rec(1), rec(2, v=1), *FIVE[2:])
    merged = jl(rec(1), rec(2, v=1), *FIVE[2:], rec(6))
    return pre, tip, merged, base


def fx_stale():
    """The stale-snapshot regression: the tip adds nothing, main edited r2 after the fork,
    and the merge put the old r2 back. The tip adds 0 here too, and the audit has found
    something."""
    base = tip = merged = jl(*FIVE)
    pre = jl(rec(1), rec(2, v=5), *FIVE[2:])
    return pre, tip, merged, base


# The module's output BEFORE , captured from the unmodified code on the three
# fixtures above (render() lines and the audit() report). Outcome 2 lets exactly the new
# lines and the new key differ from these.
GOLDEN_TEXT = {
    "adds": [
        "audit agents/alpha/ledger.jsonl: CLEARS",
        "  keyed by 7 id; lines pre 6 / tip 7 / merged 7; base 5 lines",
        "  duplicate lines pre 1 / tip 0 / merged 0",
        "  died 0 (main-lost 0, tip-deleted 0, tip-only 0) | invented 0 | twins 0 | changed 2 (delivered 1, drift 1, content 0)",
    ],
    "zero": [
        "audit agents/alpha/ledger.jsonl: CLEARS",
        "  keyed by 6 id; lines pre 6 / tip 5 / merged 6; base 5 lines",
        "  died 0 (main-lost 0, tip-deleted 0, tip-only 0) | invented 0 | twins 0 | changed 1 (delivered 1, drift 0, content 0)",
    ],
    "stale": [
        "audit agents/alpha/ledger.jsonl: NOT CLEARED",
        "  keyed by 5 id; lines pre 5 / tip 5 / merged 5; base 5 lines",
        "  died 0 (main-lost 0, tip-deleted 0, tip-only 0) | invented 0 | twins 0 | changed 1 (delivered 0, drift 0, content 1)",
        "  changed, reverted (main edited, the merge restored the old copy) 1: r2[v]",
        "  NOT CLEARED because: 1 of main's records are altered by the merge",
    ],
}
_NO_SAMPLES = {"invented": [], "main_lost": [], "tip_deleted": [], "tip_only": [], "twins": []}
GOLDEN_REPORT = {
    "adds": {"base": "known", "changed": {"content": {}, "delivered": 1, "drift": 1},
             "died": {"main_lost": 0, "tip_deleted": 0, "tip_only": 0},
             "dup_lines": {"merged": 0, "pre": 1, "tip": 0}, "invented": 0, "keying": {"id": 7},
             "keys": {"merged": 7, "pre": 5, "tip": 7}, "lines": {"base": 5, "merged": 7, "pre": 6, "tip": 7},
             "path": PATH, "reasons": [], "samples": _NO_SAMPLES, "twins": 0,
             "unparsed": {"merged": 0, "pre": 0, "tip": 0}, "verdict": "CLEARS"},
    "zero": {"base": "known", "changed": {"content": {}, "delivered": 1, "drift": 0},
             "died": {"main_lost": 0, "tip_deleted": 0, "tip_only": 0},
             "dup_lines": {"merged": 0, "pre": 0, "tip": 0}, "invented": 0, "keying": {"id": 6},
             "keys": {"merged": 6, "pre": 6, "tip": 5}, "lines": {"base": 5, "merged": 6, "pre": 6, "tip": 5},
             "path": PATH, "reasons": [], "samples": _NO_SAMPLES, "twins": 0,
             "unparsed": {"merged": 0, "pre": 0, "tip": 0}, "verdict": "CLEARS"},
    "stale": {"base": "known", "changed": {"content": {"reverted": 1}, "delivered": 0, "drift": 0},
              "died": {"main_lost": 0, "tip_deleted": 0, "tip_only": 0},
              "dup_lines": {"merged": 0, "pre": 0, "tip": 0}, "invented": 0, "keying": {"id": 5},
              "keys": {"merged": 5, "pre": 5, "tip": 5}, "lines": {"base": 5, "merged": 5, "pre": 5, "tip": 5},
              "path": PATH, "reasons": ["1 of main's records are altered by the merge"],
              "samples": {**_NO_SAMPLES, "reverted": ["r2[v]"]}, "twins": 0,
              "unparsed": {"merged": 0, "pre": 0, "tip": 0}, "verdict": "NOT CLEARED"},
}
NEW_LINE_PREFIXES = ("  tip adds ", "  NON-DISCRIMINATING")
TIP_ADDS = "  tip adds %d record(s) the pre-merge head lacks"
NON_DISCRIMINATING = "  NON-DISCRIMINATING: nothing here could have died"


def old_lines(rep):
    """render() minus the lines  added: what the module printed before."""
    return [ln for ln in cma.render(rep) if not ln.startswith(NEW_LINE_PREFIXES)]


def old_report(rep):
    return {k: v for k, v in rep.items() if k != "tip_adds"}


def control_died(pre, tip, base=cma.UNKNOWN):
    """Died total of the POSITIVE CONTROL: the same audit with the merged tree set to the
    pre-merge head. It dies on exactly the records the tip adds."""
    return sum(run_audit(pre, tip, pre, base)["died"].values())


@pytest.mark.parametrize("n", [1, 2, 6])
def test_tip_adds_equals_the_positive_controls_died_count(n):
    """Outcome 1. n=2 and n=6 are the net +2 and +6 merges measured at occurrence 310."""
    base = pre = jl(*FIVE)
    tip = merged = jl(*FIVE, *[rec(10 + i) for i in range(n)])
    rep = run_audit(pre, tip, merged, base)
    assert rep["verdict"] == "CLEARS" and rep["tip_adds"] == n, rep
    assert control_died(pre, tip, base) == n
    assert TIP_ADDS % n in cma.render(rep)
    assert not any("NON-DISCRIMINATING" in ln for ln in cma.render(rep))


def test_tip_adds_counts_what_the_tip_added_not_what_failed_to_arrive():
    """The nearest existing figure, tip-only, counts records that never arrived and reads 0
    on a clean merge that delivered two adds. The new figure is the control's answer."""
    pre, tip, merged, base = fx_adds()
    rep = run_audit(pre, tip, merged, base)
    assert rep["died"]["tip_only"] == 0 and rep["tip_adds"] == 2, rep
    assert control_died(pre, tip, base) == 2
    # CONTROL: the merge that drops both adds has tip-only 2, and the figure does not move
    # with the merge: it is computed from pre, tip and base alone.
    dropped = run_audit(pre, tip, pre, base)
    assert dropped["died"]["tip_only"] == 2 and dropped["tip_adds"] == 2, dropped


def test_a_record_main_added_after_the_fork_is_not_a_tip_add():
    """rb-12672: what the tip lacks is not what the tip adds."""
    base = jl(*FIVE)
    pre = jl(*FIVE, rec(20), rec(21))
    tip = jl(*FIVE, rec(6))
    merged = jl(*FIVE, rec(20), rec(21), rec(6))
    rep = run_audit(pre, tip, merged, base)
    assert rep["tip_adds"] == 1 == control_died(pre, tip, base), rep
    # CONTROL: the same pre with a tip that adds none reads 0, so r20 and r21 never leak in.
    assert run_audit(pre, jl(*FIVE), pre, base)["tip_adds"] == 0


def test_a_record_main_deleted_and_the_tip_kept_untouched_is_not_a_tip_add():
    base = jl(*FIVE)
    pre = jl(*FIVE[:4])
    with_base = run_audit(pre, base, pre, base)
    assert with_base["tip_adds"] == 0 == control_died(pre, base, base), with_base
    # CONTROL: with no base the same bytes cannot be explained, and the control dies on r5 too.
    blind = run_audit(pre, base, pre)
    assert blind["tip_adds"] == 1 == control_died(pre, base), blind


def test_an_id_keyed_edit_is_not_a_tip_add_but_a_json_keyed_edit_is():
    """The figure is the control's answer, and the control cannot die on an edit of an id
    main already holds: that record is present by key. A record keyed by its JSON has no
    such key, so the Body's edited copy is a new key and the control dies on it."""
    base = pre = jl(*FIVE)
    tip = jl(rec(1), rec(2, v=1), *FIVE[2:])
    by_id = run_audit(pre, tip, tip, base)
    assert by_id["tip_adds"] == 0 == control_died(pre, tip, base), by_id
    a, b = {"ts": 1, "msg": "x"}, {"ts": 2, "msg": "y"}
    base2 = pre2 = jl(a, b)
    tip2 = jl({"ts": 1, "msg": "x2"}, b)
    by_json = run_audit(pre2, tip2, tip2, base2)
    assert by_json["tip_adds"] == 1 == control_died(pre2, tip2, base2), by_json


def test_a_goal_the_tip_adds_to_a_line_main_holds_is_one_tip_add():
    """guard-6539: the line holds every goal, so the unit that can be added is the goal."""
    def asp(*goals):
        return {"id": "asp-1", "goals": [{"id": g, "status": "pending"} for g in goals]}

    base = pre = jl(asp("g-1", "g-2"))
    tip = merged = jl(asp("g-1", "g-2", "g-3"))
    rep = run_audit(pre, tip, merged, base)
    assert rep["tip_adds"] == 1 == control_died(pre, tip, base), rep


def test_a_tip_that_adds_nothing_prints_zero_and_says_the_audit_cannot_discriminate():
    """Outcome 2."""
    pre, tip, merged, base = fx_zero()
    rep = run_audit(pre, tip, merged, base)
    lines = cma.render(rep)
    assert rep["verdict"] == "CLEARS" and rep["tip_adds"] == 0, rep
    assert TIP_ADDS % 0 in lines and NON_DISCRIMINATING in lines, lines
    # What the line says, measured: the positive control CLEARS too.
    assert run_audit(pre, tip, pre, base)["verdict"] == "CLEARS"
    # CONTROL: a tip that adds records prints the figure and no such line.
    adds = cma.render(run_audit(*fx_adds()))
    assert TIP_ADDS % 2 in adds and not any("NON-DISCRIMINATING" in ln for ln in adds), adds


def test_a_finding_is_never_captioned_non_discriminating():
    """The stale-snapshot regression adds 0 too, but the audit found a reverted record. A
    caption reading 'nothing here could have died' under that finding would disclaim it."""
    rep = run_audit(*fx_stale())
    lines = cma.render(rep)
    assert rep["verdict"] == "NOT CLEARED" and rep["tip_adds"] == 0, rep
    assert TIP_ADDS % 0 in lines, lines
    assert not any("NON-DISCRIMINATING" in ln for ln in lines), lines
    # CONTROL: the same figure under a clean verdict prints the caption, so the gap is the verdict.
    assert NON_DISCRIMINATING in cma.render(run_audit(*fx_zero()))


@pytest.mark.parametrize("name,fx", [("adds", fx_adds), ("zero", fx_zero), ("stale", fx_stale)])
def test_every_existing_line_and_count_is_byte_identical_to_the_output_before_the_change(name, fx):
    """Outcome 2's invariance half. An invariance test is green by default when it is
    broken (guard-2903), so it carries all three controls."""
    rep = run_audit(*fx())
    assert old_lines(rep) == GOLDEN_TEXT[name]
    assert old_report(rep) == GOLDEN_REPORT[name]
    # DETERMINISM: the unchanged arm, run twice, reads the same.
    assert cma.render(run_audit(*fx())) == cma.render(rep)
    # SENSITIVITY: the same comparator on another fixture of the same module reads DIFFERS.
    other = next(k for k in GOLDEN_TEXT if k != name)
    assert old_lines(rep) != GOLDEN_TEXT[other] and old_report(rep) != GOLDEN_REPORT[other]
    # EFFECT: the change took hold, measured on its own terms. This is the line that fails on
    # the code before , with the comparisons above green on it.
    assert "tip_adds" in rep and any(ln.startswith("  tip adds ") for ln in cma.render(rep))


# --------------------------------------------------------------- failure modes
def test_render_is_ascii_and_leads_with_the_verdict():
    b = jl({"id": "réè", "v": 0})
    rep = run_audit(b, b, jl(), b)
    text = "\n".join(cma.render(rep))
    text.encode("ascii")
    assert text.splitlines()[0] == "audit %s: NOT CLEARED" % PATH
    assert "NOT CLEARED because:" in text


def test_unmeasured_renders_without_pretending_to_clear():
    rep = {"path": PATH, "verdict": "UNMEASURED", "reasons": ["blob over budget"]}
    assert cma.render(rep) == ["audit %s: UNMEASURED (blob over budget)" % PATH]


# ----------------------------------------------------------------------- CLI
def _run(cmd, cwd=None, env=None):
    e = os.environ.copy()
    if env:
        e.update(env)
    return subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, timeout=120)


def _git(repo, *args):
    r = _run(["git", "-C", str(repo), *args])
    assert r.returncode == 0, "git %s failed: %s" % (args, r.stderr)
    return r.stdout.strip()


def _write(work, rel, text):
    p = Path(work) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def _init(tmp_path, name="work"):
    work = tmp_path / name
    assert _run(["git", "init", "-q", "--initial-branch=main", str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    return work


def _commit(work, msg):
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", msg)
    return _git(work, "rev-parse", "HEAD")


def _cli(work, pre, tip, merged, *extra):
    return _run([sys.executable, str(CLI), "--repo", str(work), "--path", PATH,
                 "--pre", pre, "--tip", tip, "--merged", merged, *extra])


@pytest.fixture()
def divergent(tmp_path):
    """base -> main edits r1; base -> tip edits r5 and appends r6. A clean merge."""
    work = _init(tmp_path)
    _write(work, PATH, _lines(*FIVE))
    base = _commit(work, "base")
    _git(work, "checkout", "-q", "-b", "tip")
    _write(work, PATH, _lines(*FIVE[:4], rec(5, v=1), rec(6)))
    tip = _commit(work, "tip edits r5 and appends r6")
    _git(work, "checkout", "-q", "main")
    _write(work, PATH, _lines(rec(1, v=9), *FIVE[1:]))
    pre = _commit(work, "main edits r1")
    merged = _git(work, "merge-tree", pre, tip).splitlines()[0]
    return {"work": work, "base": base, "pre": pre, "tip": tip, "merged": merged}


def test_cli_reports_a_clean_three_way_merge_by_record(divergent):
    d = divergent
    r = _cli(d["work"], d["pre"], d["tip"], d["merged"])
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert out.splitlines()[0] == "audit %s: CLEARS" % PATH, out
    assert "changed 1 (delivered 1, drift 0, content 0)" in out, out
    assert "base 5 lines" in out, out


def test_cli_json_mode_round_trips_the_same_verdict(divergent):
    d = divergent
    rep = json.loads(_cli(d["work"], d["pre"], d["tip"], d["merged"], "--json").stdout)
    assert rep["verdict"] == "CLEARS" and rep["changed"]["delivered"] == 1, rep
    assert rep["base"] == "known" and rep["path"] == PATH


def test_cli_swapped_inputs_are_the_positive_control(divergent):
    """Feeding the audit a merged tree that is NOT this merge's result must fail:
    main's own commit as the 'merge result' lacks the Body's r6 and r5 edit."""
    d = divergent
    r = _cli(d["work"], d["pre"], d["tip"], d["pre"])
    assert "NOT CLEARED" in r.stdout.splitlines()[0], r.stdout
    assert "tip-only" in r.stdout, r.stdout


def test_cli_json_carries_the_tip_adds_figure_the_text_prints_and_the_control_dies_on(divergent):
    """Outcome 3, through the CLI the consumers call: the tip appends r6 and edits r5."""
    d = divergent
    text = _cli(d["work"], d["pre"], d["tip"], d["merged"]).stdout
    rep = json.loads(_cli(d["work"], d["pre"], d["tip"], d["merged"], "--json").stdout)
    control = json.loads(_cli(d["work"], d["pre"], d["tip"], d["pre"], "--json").stdout)
    assert rep["tip_adds"] == 1 == sum(control["died"].values()), (rep, control)
    assert TIP_ADDS % 1 in text.splitlines(), text
    assert "NON-DISCRIMINATING" not in text


def test_cli_clears_an_in_place_check_rewrite_through_real_git_objects(tmp_path):
    """The path string the consumers pass, a clean merge-tree result and the JSON the drain plan
    reads: main appends a line while the tip rewrites check FS2."""
    work = _init(tmp_path)
    ctx = [chk("CTX", "prose", "ctx-%d" % i) for i in range(3)]
    _write(work, MIRROR, _lines(*KEEP, *OLD_FS2, *ctx))
    _commit(work, "base")
    _git(work, "checkout", "-q", "-b", "tip")
    _write(work, MIRROR, _lines(*KEEP, *NEW_FS2, *ctx))
    tip = _commit(work, "tip rewrites check FS2")
    _git(work, "checkout", "-q", "main")
    _write(work, MIRROR, _lines(*KEEP, *OLD_FS2, *ctx, chk("MAIN", "check", "main-appended")))
    pre = _commit(work, "main appends a check")
    merged = _git(work, "merge-tree", pre, tip).splitlines()[0]

    def run(merged_rev, *extra):
        return _run([sys.executable, str(CLI), "--repo", str(work), "--path", MIRROR,
                     "--pre", pre, "--tip", tip, "--merged", merged_rev, *extra])

    text = run(merged).stdout
    assert text.splitlines()[0] == "audit %s: CLEARS" % MIRROR, text
    assert "FS2 -4 +3" in text, text
    rep = json.loads(run(merged, "--json").stdout)
    assert rep["verdict"] == "CLEARS" and rep["rewritten"] == {"FS2": [4, 3]}, rep
    # CONTROL: main's own commit as the merge result never delivers the rewrite.
    ctl = run(pre).stdout
    assert "NOT CLEARED" in ctl.splitlines()[0] and "rewritten" not in ctl, ctl


def test_cli_reads_the_archive_sibling_from_the_merged_tree(tmp_path):
    """Rotation through real git objects: main appends a row while the tip moves r1 and r2 into
    the sibling. The audit of the live file clears from the sibling in the merge result."""
    work = _init(tmp_path)
    filler = [_arch(rec(i)) for i in range(100, 130)]
    _write(work, PATH, _lines(*FIVE))
    _write(work, LEDGER_ARCHIVE, _lines(*filler))
    _commit(work, "base")
    _git(work, "checkout", "-q", "-b", "tip")
    _write(work, PATH, _lines(*FIVE[2:]))
    _write(work, LEDGER_ARCHIVE, _lines(*filler, _arch(rec(1)), _arch(rec(2))))
    tip = _commit(work, "tip rotates r1 and r2")
    _git(work, "checkout", "-q", "main")
    _write(work, PATH, _lines(*FIVE, rec(6)))
    pre = _commit(work, "main appends r6")
    merged = _git(work, "merge-tree", pre, tip).splitlines()[0]
    r = _cli(work, pre, tip, merged, "--json")
    rep = json.loads(r.stdout)
    assert rep["verdict"] == "CLEARS" and rep["moved"] == 2, (rep, r.stderr)
    # A sibling over the read budget excuses nothing and says so.
    over = json.loads(_cli(work, pre, tip, merged, "--json", "--max-bytes", "1000").stdout)
    assert over["verdict"] == "NOT CLEARED" and "over the 1000-byte" in over["archive_unread"], over


def test_cli_without_a_common_base_still_reports_with_an_unknown_base(tmp_path):
    work = _init(tmp_path)
    _write(work, PATH, _lines(*FIVE))
    pre = _commit(work, "main root")
    _git(work, "checkout", "-q", "--orphan", "other")
    _git(work, "rm", "-rfq", ".")
    _write(work, PATH, _lines(*FIVE, rec(6)))
    tip = _commit(work, "unrelated root")
    r = _cli(work, pre, tip, tip)
    assert r.returncode == 0, r.stderr
    assert "merge base UNKNOWN" in r.stdout, r.stdout


def test_cli_over_budget_is_unmeasured_never_clear(divergent):
    d = divergent
    r = _cli(d["work"], d["pre"], d["tip"], d["merged"], "--max-bytes", "10")
    assert r.returncode == 0, r.stderr
    first = r.stdout.splitlines()[0]
    assert first.startswith("audit %s: UNMEASURED (" % PATH) and "audit budget" in first, r.stdout
    assert "CLEARS" not in r.stdout
    # CONTROL: the same inputs under the default budget measure.
    assert "CLEARS" in _cli(d["work"], d["pre"], d["tip"], d["merged"]).stdout


def test_cli_unresolvable_revision_is_unmeasured(divergent):
    d = divergent
    r = _cli(d["work"], d["pre"], d["tip"], "0" * 40)
    assert r.returncode == 0, r.stderr
    assert "UNMEASURED" in r.stdout and "does not resolve" in r.stdout, r.stdout
    assert "CLEARS" not in r.stdout


def test_cli_a_crash_inside_the_audit_is_unmeasured(divergent, monkeypatch, capsys):
    """A bug in the audit itself must not become a verdict or a traceback."""
    d = divergent
    monkeypatch.setattr(cma, "audit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    rc = cma.main(["--repo", str(d["work"]), "--path", PATH, "--pre", d["pre"],
                   "--tip", d["tip"], "--merged", d["merged"]])
    out = capsys.readouterr().out
    assert rc == 0 and "UNMEASURED (RuntimeError: boom)" in out, out
    assert "CLEARS" not in out and "Traceback" not in out


def test_merge_tree_blob_equals_a_real_merge_under_a_custom_driver(tmp_path):
    """The audit reads the merge-tree result as the merge result. That holds only if
    merge-tree runs the repo's merge drivers; assert it for a driver that is NOT a
    plain line merge (this one keeps the Body's whole file)."""
    work = _init(tmp_path)
    _write(work, ".gitattributes", "*.jsonl merge=taketip\n")
    _git(work, "config", "merge.taketip.driver", "cp %B %A")
    _write(work, PATH, _lines(*FIVE))
    _commit(work, "base")
    _git(work, "checkout", "-q", "-b", "tip")
    _write(work, PATH, _lines(*FIVE[:4], rec(5, v=1)))
    tip = _commit(work, "tip")
    _git(work, "checkout", "-q", "main")
    _write(work, PATH, _lines(rec(1, v=9), *FIVE[1:]))
    pre = _commit(work, "main")
    tree = _git(work, "merge-tree", pre, tip).splitlines()[0]
    predicted = _git(work, "rev-parse", "%s:%s" % (tree, PATH))
    _git(work, "merge", "-q", "--no-edit", tip)
    real = _git(work, "rev-parse", "HEAD:" + PATH)
    assert predicted == real
    # And the file really is the driver's output, not the default line merge:
    assert json.loads((work / PATH).read_text().splitlines()[0])["v"] == 0


# ------------------------------------------- worker-ref-consume.sh --check wiring
def _consume(work, *args, env=None):
    e = {k: v for k, v in os.environ.items() if k != "MIND_SID"}
    e.update({"STORAGE_BACKEND": "local", "MIND_AGENT": "alpha",
              "WORKER_REF_CARRY_LEDGER": str(Path(work).parent / "carries.jsonl")})
    e.update(env or {})
    return subprocess.run([BASH, CONSUME.as_posix(), "--repo", str(work), *args],
                          env=e, capture_output=True, text=True, timeout=120)


def _ref_block(stdout, sid):
    lines, block, seen = stdout.splitlines(), [], False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("refs/workers/"):
            if seen:
                break
            seen = stripped.endswith("/" + sid)
            continue
        if seen:
            block.append(line)
    return "\n".join(block)


def _push_ref(work, base, sid, files):
    for rel, text in files.items():
        _write(work, rel, text)
    sha = _commit(work, "carrier " + sid)
    _git(work, "push", "-q", "origin", "%s:refs/workers/alpha/%s" % (sha, sid))
    _git(work, "reset", "-q", "--hard", base)
    return sha


@pytest.fixture()
def carriers(tmp_path):
    """origin + work. main holds a 5-record ledger. Sibling carriers branch from it:
    delivers (edits r2, appends r6), deletes (drops r5, appends r6), appends (r6
    only), stale (rewrites the ledger shorter). All paths are under agents/, so
    framework_files is 0 and every ref reaches the agent-store report branch.
    `delivers` also appends one record to a SECOND ledger that deletes nothing:
    the audit must name the first path and leave the second alone."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "w"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    _write(work, PATH, _lines(*FIVE))
    _write(work, EVENTS, _lines({"id": "e1"}, {"id": "e2"}))
    base = _commit(work, "base")
    _git(work, "push", "-q", "origin", "main")
    _push_ref(work, base, "sid-delivers", {PATH: _lines(rec(1), rec(2, v=1), *FIVE[2:], rec(6)),
                                           EVENTS: _lines({"id": "e1"}, {"id": "e2"}, {"id": "e3"})})
    _push_ref(work, base, "sid-deletes", {PATH: _lines(*FIVE[:4], rec(6))})
    _push_ref(work, base, "sid-appends", {PATH: _lines(*FIVE, rec(6))})
    _push_ref(work, base, "sid-stale", {PATH: _lines(*FIVE[:2])})
    return {"work": work, "base": base, "tmp": tmp_path}


def test_check_prints_a_clearing_verdict_beside_the_mixed_flag(carriers):
    out = _consume(carriers["work"], "--check").stdout
    block = _ref_block(out, "sid-delivers")
    assert "MIXED: +3 / -1" in block, block
    lines = block.splitlines()
    mixed = next(i for i, l in enumerate(lines) if "MIXED:" in l)
    verdict = next(i for i, l in enumerate(lines) if l.strip() == "audit %s: CLEARS" % PATH)
    assert verdict > mixed, "the verdict must come AFTER the flag it explains\n" + block
    assert "changed 1 (delivered 1, drift 0, content 0)" in block, block
    # The second ledger only appends, so it cannot have lost or altered a record.
    assert "audit %s" % EVENTS not in block, block


def test_check_names_the_records_when_the_merge_does_not_clear(carriers):
    block = _ref_block(_consume(carriers["work"], "--check").stdout, "sid-deletes")
    assert "MIXED: +1 / -1" in block, block
    assert "audit %s: NOT CLEARED" % PATH in block, block
    assert "died, tip-deleted" in block and "r5" in block, block
    assert "CLEARS" not in block.replace("NOT CLEARED", ""), block


def test_check_prints_the_tip_adds_figure_after_each_audit_verdict(carriers):
    """guard-920: the figure reaches the reducer through the call shape production uses.
    Both audited carriers append r6, so each adds one record the pre-merge head lacks."""
    out = _consume(carriers["work"], "--check").stdout
    for sid, verdict in (("sid-delivers", "CLEARS"), ("sid-deletes", "NOT CLEARED")):
        lines = [ln.strip() for ln in _ref_block(out, sid).splitlines()]
        head = lines.index("audit %s: %s" % (PATH, verdict))
        assert "tip adds 1 record(s) the pre-merge head lacks" in lines[head:], lines
        assert not any("NON-DISCRIMINATING" in ln for ln in lines), lines


def test_check_says_non_discriminating_for_a_carrier_that_adds_nothing(tmp_path):
    """The carrier only edits r2, an id main already holds: MIXED (+1 / -1), the merge
    delivers the edit and CLEARS, and the positive control would CLEAR too."""
    origin, work = tmp_path / "origin.git", tmp_path / "w"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    _write(work, PATH, _lines(*FIVE))
    base = _commit(work, "base")
    _git(work, "push", "-q", "origin", "main")
    _push_ref(work, base, "sid-edits", {PATH: _lines(rec(1), rec(2, v=1), *FIVE[2:])})
    block = _ref_block(_consume(work, "--check").stdout, "sid-edits")
    lines = [ln.strip() for ln in block.splitlines()]
    assert "MIXED: +1 / -1" in block, block
    assert "audit %s: CLEARS" % PATH in lines, block
    assert "tip adds 0 record(s) the pre-merge head lacks" in lines, block
    assert "NON-DISCRIMINATING: nothing here could have died" in lines, block


def test_audit_is_scoped_to_mixed_refs_only(carriers):
    """The positive control for the wiring: the appending and the deletion-only refs
    run the same code path and must print NO audit line."""
    out = _consume(carriers["work"], "--check").stdout
    appends = _ref_block(out, "sid-appends")
    assert "append-only (+1 / -0): safe shape" in appends and "audit " not in appends, appends
    stale = _ref_block(out, "sid-stale")
    assert "DELETION-ONLY" in stale and "audit " not in stale, stale


def test_json_output_is_untouched_by_the_audit(carriers):
    r = _consume(carriers["work"], "--json")
    data = json.loads(r.stdout)
    assert {x["ref"].rsplit("/", 1)[-1] for x in data["refs"]} >= {"sid-delivers", "sid-deletes"}
    assert "audit " not in r.stdout


def test_a_failing_helper_prints_unmeasured_never_a_clear(carriers, tmp_path):
    fake = tmp_path / "boom.py"
    fake.write_text("import sys\nsys.exit(3)\n")
    out = _consume(carriers["work"], "--check", env={"WORKER_REF_AUDIT_PY": str(fake)}).stdout
    block = _ref_block(out, "sid-delivers")
    assert "audit %s: UNMEASURED (carrier_merge_audit.py exited non-zero)" % PATH in block, block
    assert "CLEARS" not in block, block


def test_a_helper_that_prints_nothing_is_not_read_as_a_clear(carriers, tmp_path):
    fake = tmp_path / "silent.py"
    fake.write_text("import sys\nsys.exit(0)\n")
    block = _ref_block(_consume(carriers["work"], "--check", env={"WORKER_REF_AUDIT_PY": str(fake)}).stdout,
                       "sid-delivers")
    assert "MIXED: +3 / -1" in block and "CLEARS" not in block, block


def test_a_mixed_ref_with_no_jsonl_deletion_says_there_is_nothing_to_measure(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "w"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    _write(work, "agents/alpha/notes.txt", "one\ntwo\nthree\n")
    base = _commit(work, "base")
    _git(work, "push", "-q", "origin", "main")
    _push_ref(work, base, "sid-notes", {"agents/alpha/notes.txt": "one\nTWO\nthree\nfour\n"})
    block = _ref_block(_consume(work, "--check").stdout, "sid-notes")
    assert "MIXED:" in block, block
    assert "no *.jsonl path in this merge deletes a line" in block, block
    assert "audit agents" not in block, block


def test_only_the_first_six_deleting_paths_are_audited_and_the_rest_are_counted(tmp_path):
    origin, work = tmp_path / "origin.git", tmp_path / "w"
    assert _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)]).returncode == 0
    assert _run(["git", "clone", "-q", str(origin), str(work)]).returncode == 0
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    _git(work, "checkout", "-q", "-b", "main")
    paths = ["agents/alpha/l%d.jsonl" % i for i in range(8)]
    for p in paths:
        _write(work, p, _lines(*FIVE))
    base = _commit(work, "base")
    _git(work, "push", "-q", "origin", "main")
    _push_ref(work, base, "sid-many", {p: _lines(*FIVE[:4], rec(6)) for p in paths})
    block = _ref_block(_consume(work, "--check").stdout, "sid-many")
    assert len(re.findall(r"^\s+audit agents/alpha/l\d\.jsonl: ", block, re.M)) == 6, block
    assert "(2 more *.jsonl path(s) that delete lines were NOT audited: cap 6 per ref)" in block, block


def test_audit_seam_default_is_the_real_sibling():
    src = CONSUME.read_text(encoding="utf-8")
    assert 'AUDIT_PY="${WORKER_REF_AUDIT_PY:-$SCRIPT_DIR/carrier_merge_audit.py}"' in src
    assert CLI.is_file()


def test_the_audit_calls_sit_inside_the_mixed_arms_only_in_source():
    """Source pin: each call belongs directly after its own MIXED line. Moving one out of its
    arm would audit append-only and deletion-only refs too (the scoped-wiring tests above catch
    the behaviour; this names the lines that have to stay put). Two sites since g-115-11718:
    the agent-store-only ladder and the non-framework half of a framework-bearing ref."""
    src = CONSUME.read_text(encoding="utf-8")
    call = 'merge_audit_paths "$tip_full" "$_mt"'
    assert src.count(call) == 2
    # The agent-store-only ladder.
    i = src.index('echo "      ⚠ MIXED:')
    j = src.index(call, i)
    k = src.index('elif [ "$mt_add" -gt 0 ] 2>/dev/null && [ "$mt_del" = 0 ]; then', i)
    assert i < j < k, (i, j, k)
    # The non-framework half of a framework-bearing ref (a different MIXED line, a different ladder).
    fi = src.index('echo "      ⚠ MIXED on those paths:')
    fj = src.index(call, fi)
    fk = src.index('elif [ "$_nf_add" -gt 0 ] 2>/dev/null && [ "$_nf_del" = 0 ]; then', fi)
    assert fi < fj < fk, (fi, fj, fk)
    assert fj != j, "the two arms must be two call sites, not one"
