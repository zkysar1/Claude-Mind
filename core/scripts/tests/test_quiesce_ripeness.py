"""Tests for the quiesce-window ripeness evaluator ().

The cases that matter here are the ones where a WRONG implementation still
returns a plausible verdict: a stale manifest row summed into the batch, a
hold that cannot be told from a never-wired check, and the criterion-(b)
prefix trap where matching the marker the convention NAMES finds nothing
forever while the real population is non-empty.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quiesce_ripeness import (  # noqa: E402
    BATCH_FLOOR_MINUTES,
    STAMP_SENTINEL,
    TERMINAL,
    apply_stamp,
    evaluate,
    is_quiesce_frozen_defer,
    notify_decision,
    parse_master_markers,
    parse_minutes,
    parse_rows,
    pending_report_key,
    previous_report_key,
    render_stamp,
    report_key,
)
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv)

HEADER = (
    "| # | Item | Why quiesce is REQUIRED | Shape | Who | Est. | Window-ready? |\n"
    "|---|---|---|---|---|---|---|\n"
)


def row(qid, item, est, ready, why="because", shape="1", who="agent"):
    return f"| {qid} | {item} | {why} | {shape} | {who} | {est} | {ready} |\n"


# --------------------------------------------------------------------------
# estimate parsing
# --------------------------------------------------------------------------

def test_parse_minutes_takes_low_end_of_en_dash_range():
    # The convention writes ranges with an EN DASH. The low end is deliberate:
    # criterion (a) is a floor, and crossing it on the optimistic end is how a
    # half-batch gets a window called.
    assert parse_minutes("~70–90 min") == 70
    assert parse_minutes("~20–30 min (echo's estimate)") == 20


def test_parse_minutes_handles_ascii_hyphen_and_plain():
    assert parse_minutes("~70-90 min") == 70
    assert parse_minutes("~45 min") == 45
    assert parse_minutes("~5 min + restart observation") == 5


def test_parse_minutes_none_when_unscoreable():
    assert parse_minutes("TBD") is None
    assert parse_minutes("") is None


# --------------------------------------------------------------------------
# row parsing
# --------------------------------------------------------------------------

def test_two_column_outcome_rows_are_not_manifest_rows():
    """Outcome tables are keyed by the SAME Q-ids as the manifest.

    They are separated by COLUMN COUNT, not by position in the file -- position
    moves every time a window is held, so a positional rule would rot silently.
    """
    md = HEADER + row("Q1", "real item", "~45 min", "**YES**")
    md += "\n| item | outcome |\n|---|---|\n| Q1 | done, 4/4 passed |\n"
    rows = parse_rows(md)
    assert [r["qid"] for r in rows] == ["Q1"]
    assert rows[0]["est_minutes"] == 45


def test_goal_id_extracted_from_item_cell():
    md = HEADER + row("Q1", "**`g-115-2050` — prune**", "~45 min", "**YES**")
    assert parse_rows(md)[0]["goal_id"] == "g-115-2050"


def test_row_without_goal_id_is_allowed():
    # Q2 in the live file is a bare pytest subset with no goal behind it.
    md = HEADER + row("Q2", "**`daemon_integration` pytest subset**", "~10 min", "**YES**")
    r = parse_rows(md)[0]
    assert r["goal_id"] is None and r["ready_claimed"] is True


def test_done_beats_yes_in_the_same_cell():
    """A tombstone cell can carry BOTH tokens, and DONE must win.

    The fixture must actually contain "YES" or this test is vacuous -- an
    earlier version used a DONE-only cell, which passes whatever the ordering
    is, and survived a mutation that removed the guard entirely. The both-token
    shape is the natural one: a row annotated in place when its work ran, so
    the original readiness claim is still sitting there next to the tombstone.
    """
    cell = "**YES** — superseded; ✅ DONE 2026-07-26T20:14, tombstone, do not re-run."
    assert "YES" in cell and "DONE" in cell, "fixture must carry both tokens"
    md = HEADER + row("Q4", "item", "~30 min", cell)
    r = parse_rows(md)[0]
    assert r["done"] is True and r["ready_claimed"] is False
    # ...and it must not reach the ready set or the batch total.
    res = evaluate(md, {})
    assert res["counts"]["tombstoned"] == 1 and res["counts"]["ready"] == 0


# --------------------------------------------------------------------------
# the stale-row problem
# --------------------------------------------------------------------------

def test_terminal_goal_is_reported_stale_not_counted():
    md = HEADER + row("Q5", "**`g-115-4742` — wsl shutdown**", "~30 min", "**YES**")
    res = evaluate(md, {"g-115-4742": {"status": "completed", "priority": "MEDIUM"}})
    assert res["counts"]["stale_row"] == 1
    assert res["counts"]["ready"] == 0
    assert res["total_ready_minutes"] == 0
    assert res["verdict"] == "HOLD"
    assert res["stale_row"][0]["qid"] == "Q5"


def test_stale_rows_alone_cannot_manufacture_ripeness():
    """The failure this evaluator exists to prevent: summing YES cells whose
    work already ran, and calling a five-terminal window for an empty batch."""
    md = HEADER
    for q in ("Q1", "Q2", "Q3"):
        md += row(q, f"**`g-100-{q[1:]}` — done work**", "~45 min", "**YES**")
    done = {f"g-100-{q[1:]}": {"status": "completed"} for q in ("Q1", "Q2", "Q3")}
    assert evaluate(md, done)["verdict"] == "HOLD"
    # The naive reading would have said GO on 135 minutes. It is now unreachable
    # from an empty map by a SECOND defense: the wholesale-lookup-failure guard
    # refuses to score at all, rather than scoring optimistically. (This assertion
    # read `== "GO"` until that guard landed — it was demonstrating the failure
    # the guard now prevents, so it is updated, not deleted.)
    assert evaluate(md, {})["verdict"] == "CANNOT-EVALUATE"


def test_wholesale_lookup_failure_refuses_to_score():
    """Regression pin for a defect found by fresh-eyes on this module's own
    first version (2026-08-13), reproducing its exact measured numbers.

    Individually, an absent goal is "unknown, not terminal". But if the manifest
    names goals and NOT ONE resolved, the lookup FAILED — and scoring it as
    "nothing is terminal" counts every stale row. Measured on the live manifest:
    5 ready/95 min/2 stale became 7 ready/115 min/0 stale, still printing GO,
    indistinguishable from a healthy run.
    """
    md = HEADER
    md += row("Q1", "**`g-1-1` — live**", "~45 min", "**YES**")
    md += row("Q5", "**`g-1-5` — already done**", "~10 min", "**YES**")
    md += row("Q7", "**`g-1-7` — already done**", "~10 min", "**YES**")

    healthy = {"g-1-1": {"status": "pending"},
               "g-1-5": {"status": "completed"},
               "g-1-7": {"status": "completed"}}
    h = evaluate(md, healthy)
    assert h["counts"]["ready"] == 1 and h["counts"]["stale_row"] == 2

    broken = evaluate(md, {})  # every lookup failed
    assert broken["verdict"] == "CANNOT-EVALUATE"
    # It must NOT report the optimistic 3-ready/65-min reading.
    assert broken["counts"]["ready"] == 0
    assert broken["total_ready_minutes"] == 0
    assert "failed rather than finding nothing" in broken["reason"]


def test_wholesale_guard_does_not_fire_when_manifest_names_no_goals():
    """A manifest of goal-less rows (Q2 is one) legitimately has an empty status
    map. The guard must key on 'named goals did not resolve', never on 'the map
    is empty' — otherwise it refuses every valid goal-less manifest."""
    md = HEADER + row("Q2", "**`daemon_integration` pytest subset**", "~45 min", "**YES**")
    res = evaluate(md, {})
    # Scored, not refused. The row itself is unverifiable since  --
    # nothing can show its work has not already run -- so it is named, not
    # counted. (This asserted GO / ready 1 until then.)
    assert res["verdict"] == "HOLD"
    assert res["unverifiable"] == [
        {"qid": "Q2", "goal_id": None, "est_minutes": 45, "reason": "no goal id"}]


def test_partial_lookup_success_still_scores():
    """Only a TOTAL failure refuses. One resolved goal proves the lookup works,
    so the rest are genuinely unknown -- named as unverifiable, never counted
    (g-115-7268; this asserted GO / ready 2 until then)."""
    md = HEADER + row("Q1", "**`g-1-1`**", "~20 min", "**YES**")
    md += row("Q2", "**`g-9-9` — unreadable**", "~20 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "pending"}})
    assert res["verdict"] == "HOLD" and res["total_ready_minutes"] == 20
    assert res["counts"]["ready"] == 1
    assert res["unverifiable"] == [{"qid": "Q2", "goal_id": "g-9-9", "est_minutes": 20,
                                    "reason": "goal id resolves to no record"}]


def test_unknown_goal_is_not_treated_as_terminal():
    """An unreadable goal is unknown, not done: it is never reported as a stale
    row. Nor is it counted, since nothing can check it (g-115-7268) -- and it is
    named rather than dropped, because a zero from a failed lookup reads exactly
    like a real zero (rb-245)."""
    # The map must be NON-empty (one other goal resolved), or the
    # wholesale-lookup-failure guard fires instead — that guard keys on "no
    # named goal resolved at all", which is a different condition from "this
    # one goal is unknown". Both defenses are wanted; this test isolates the
    # per-goal one.
    md = HEADER + row("Q1", "**`g-999-99` — unknown**", "~45 min", "**YES**")
    md += row("Q2", "**`g-1-1` — resolvable**", "~5 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "pending"}})
    assert res["verdict"] != "CANNOT-EVALUATE"
    assert res["counts"]["stale_row"] == 0
    assert res["counts"]["ready"] == 1 and res["total_ready_minutes"] == 5
    assert [u["goal_id"] for u in res["unverifiable"]] == ["g-999-99"]


def test_an_unverifiable_row_and_an_escaped_pipe_can_mask_each_other_in_the_total():
    """Why the check is row-by-row, not a total ().

    The two defects fixed together move minutes in OPPOSITE directions: a
    dangling id inflated the batch, an escaped pipe deflated it. On this pair
    the old parser and the new one agree on the total and the verdict, and
    disagree on WHICH row is ready -- so only a row-level assertion sees it.
    """
    md = HEADER + row("Q1", "**`g-1-1`** — power down", "~30 min", "**YES** for the next window",
                      why="`journalctl -o cat \\| grep print_timing` shows the fault")
    md += row("Q2", "**`g-9-9`** — typo'd id", "~30 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "pending"}})
    assert res["total_ready_minutes"] == 30 and res["verdict"] == "GO"
    assert [r["qid"] for r in res["ready"]] == ["Q1"]
    assert [u["qid"] for u in res["unverifiable"]] == ["Q2"]


# --------------------------------------------------------------------------
# criterion (a)
# --------------------------------------------------------------------------

# These rows name a live goal. A goal-less "item" row is unverifiable since
#  and never reaches the ready set, so it would pin nothing here.
LIVE = {"g-1-1": {"status": "pending"}, "g-1-9": {"status": "pending"}}


def test_criterion_a_fires_at_the_floor_not_above_it():
    md = HEADER + row("Q1", "**`g-1-1`** item", f"~{BATCH_FLOOR_MINUTES} min", "**YES**")
    assert evaluate(md, LIVE)["criterion_a"] is True


def test_criterion_a_holds_below_the_floor():
    md = HEADER + row("Q1", "**`g-1-1`** item", f"~{BATCH_FLOOR_MINUTES - 1} min", "**YES**")
    res = evaluate(md, LIVE)
    assert res["criterion_a"] is False and res["verdict"] == "HOLD"


def test_not_ready_rows_do_not_count_toward_the_floor():
    md = HEADER + row("Q1", "**`g-1-1`** item", "~10 min", "**YES**")
    md += row("Q9", "**`g-1-9`** item", "~90 min", "not yet — blocked on a measurement")
    res = evaluate(md, LIVE)
    assert res["total_ready_minutes"] == 10 and res["verdict"] == "HOLD"


def test_unscoreable_estimate_is_reported_not_silently_zero():
    md = HEADER + row("Q1", "**`g-1-1`** item", "TBD", "**YES**")
    res = evaluate(md, LIVE)
    assert res["counts"]["unscoreable_estimate"] == 1
    assert res["unscoreable_estimate"][0]["qid"] == "Q1"
    # It still sits in the ready set -- it is ready, just uncounted.
    assert res["counts"]["ready"] == 1


# --------------------------------------------------------------------------
# criterion (b) -- and the prefix trap
# --------------------------------------------------------------------------

def test_criterion_b_high_priority_overrides_the_floor():
    """The convention: '(b) overrides (a): do not hoard a window while
    blocking work waits.'"""
    md = HEADER + row("Q1", "**`g-1-1` — small but HIGH**", "~5 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "pending", "priority": "HIGH"}})
    assert res["criterion_a"] is False
    assert res["criterion_b"] is True
    assert res["verdict"] == "GO"


def test_criterion_b_defer_leg_fires_with_an_empty_manifest():
    """A goal frozen waiting on a window is grounds to call one even when no
    manifest row is ready -- otherwise the frozen goal waits forever."""
    res = evaluate(HEADER, {}, ["g-115-2050"])
    assert res["verdict"] == "GO" and res["criterion_b"] is True
    assert "g-115-2050" in res["reason"]


def test_criterion_b_reason_names_what_matched_not_the_nominal_marker():
    """Regression pin for the measured trap. The live frozen goal carries
    `human_blocked: requires a fleet-quiesced window ...`, NOT the
    `precondition_unmet:fleet_quiesced_window` prefix the convention names, so
    a verdict citing that prefix cites evidence it does not have."""
    res = evaluate(HEADER, {}, ["g-115-2050"])
    assert "precondition_unmet:fleet_quiesced_window" not in res["reason"]
    assert "g-115-2050" in res["reason"]


def test_high_priority_on_a_stale_row_does_not_fire_criterion_b():
    """A completed HIGH row must not keep calling windows forever."""
    md = HEADER + row("Q1", "**`g-1-1` — done**", "~5 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "completed", "priority": "HIGH"}})
    assert res["criterion_b"] is False and res["verdict"] == "HOLD"


# --------------------------------------------------------------------------
# criterion (b) -- the master is the window, and a mention is not a member
# --------------------------------------------------------------------------
# Measured 2026-11-23: GO on 4 frozen goals, with no end in sight. One was the
# master itself, whose own defer waits for the owner to set the window date; one
# was a long defer that named ANOTHER deployment's quiesced window in passing.
# Either alone holds criterion (b) true forever, and the sweep notifies the
# owner on every GO.

MASTER = "g-115-14883"
MASTER_DEFER = "human_blocked: the owner confirms the next quiet-window date"
REGISTERED = "human_blocked: quiet-window member of g-115-14883 — a host reboot"
INCIDENTAL = ("precondition_unmet: (a) another deployment adopts by pull in a "
              "quiesced window under its own goal g-36-22; (b) a quiet host")


def marked(gid=MASTER):
    return f"<!-- quiet-window-master: {gid} --> **Current master, machine-read.**\n" + HEADER


def test_the_master_frozen_on_its_own_window_does_not_fire_criterion_b():
    # Without its text, and when its defer names itself, nothing else would keep
    # the master out: the exclusion must hold on its own (a mutation run showed
    # the with-text case alone passes even when the exclusion is deleted).
    for text in ({MASTER: MASTER_DEFER}, {MASTER: f"{MASTER_DEFER} ({MASTER})"}, None):
        res = evaluate(marked(), {}, [MASTER], text)
        assert res["criterion_b"] is False and res["verdict"] == "HOLD", text
        assert res["master"]["frozen_not_counted"] is True
        assert f"master {MASTER} not counted" in res["reason"]
        assert "floor" in res["reason"]  # the HOLD still states its own reason


def test_CONTROL_without_the_marker_the_master_still_counts():
    # The exclusion comes from the marker alone: a world that never adopted the
    # marker gets the old verdict, unchanged.
    res = evaluate(HEADER, {}, [MASTER], {MASTER: MASTER_DEFER})
    assert res["verdict"] == "GO" and res["master"]["marker"] == "absent"
    assert res["quiesce_deferred_goals"] == [MASTER]


def test_a_registered_member_fires_criterion_b_beside_the_master():
    res = evaluate(marked(), {}, [MASTER, "g-1-2"],
                   {MASTER: MASTER_DEFER, "g-1-2": REGISTERED})
    assert res["verdict"] == "GO"
    assert res["quiesce_deferred_goals"] == ["g-1-2"]
    assert res["unregistered_quiesce_mentions"] == []


def test_a_mention_that_does_not_name_the_master_is_listed_not_counted():
    res = evaluate(marked(), {}, ["g-1-3"], {"g-1-3": INCIDENTAL})
    assert res["verdict"] == "HOLD" and res["criterion_b"] is False
    assert res["unregistered_quiesce_mentions"] == ["g-1-3"]
    assert "g-1-3" in res["reason"]  # listed, never silently dropped (rb-245)


def test_CONTROL_the_same_mention_counts_when_no_master_is_marked():
    res = evaluate(HEADER, {}, ["g-1-3"], {"g-1-3": INCIDENTAL})
    assert res["verdict"] == "GO" and res["unregistered_quiesce_mentions"] == []


def test_a_goal_whose_text_was_not_supplied_still_counts():
    # No text is no evidence the mention is incidental: fail toward counting.
    assert evaluate(marked(), {}, ["g-1-3"], {})["verdict"] == "GO"
    assert evaluate(marked(), {}, ["g-1-3"])["verdict"] == "GO"


def test_naming_the_master_is_a_whole_id_match():
    # g-1-10 does not name g-1-1 (guard-4516): a substring test would count it.
    near = evaluate(marked("g-1-1"), {}, ["g-2-2"], {"g-2-2": "quiet-window member of g-1-10 —"})
    assert near["unregistered_quiesce_mentions"] == ["g-2-2"]
    exact = evaluate(marked("g-1-1"), {}, ["g-2-2"], {"g-2-2": "quiet-window member of g-1-1 —"})
    assert exact["quiesce_deferred_goals"] == ["g-2-2"]


def test_two_different_master_ids_exclude_nothing_and_say_so():
    md = "<!-- quiet-window-master: g-1-1 -->\n<!-- quiet-window-master: g-2-2 -->\n" + HEADER
    res = evaluate(md, {}, ["g-1-1"], {"g-1-1": MASTER_DEFER})
    assert res["master"]["marker"] == "ambiguous" and res["verdict"] == "GO"
    assert "no master excluded" in res["reason"]


def test_a_repeated_marker_naming_one_id_is_one_master():
    assert parse_master_markers("<!-- quiet-window-master: g-1-1 -->\n" * 2) == ["g-1-1"]


def test_a_marker_quoted_mid_line_is_documentation_not_the_marker():
    # guard-6989: a document that explains the marker must not set it.
    doc = "The script reads `<!-- quiet-window-master: g-9-9 -->` from this file.\n"
    assert parse_master_markers(doc + HEADER) == []
    assert parse_master_markers(doc + "<!-- quiet-window-master: g-1-1 --> now\n") == ["g-1-1"]


def test_the_marker_and_the_manifest_read_one_goal_id_grammar():
    # rb-13175: a legal id parses in both readers and an illegal one in neither.
    assert parse_master_markers(f"<!-- quiet-window-master: {MASTER} -->\n") == [MASTER]
    assert parse_master_markers("<!-- quiet-window-master: g-12345-1 -->\n") == []
    assert parse_rows(HEADER + row("Q1", "**`g-12345-1`** item", "~5 min", "YES"))[0]["goal_id"] is None


# --------------------------------------------------------------------------
# hold is a real verdict, not an absence
# --------------------------------------------------------------------------

def test_empty_manifest_holds_with_a_stated_reason():
    """The whole point of wiring this: a HOLD must be DISTINGUISHABLE from a
    check that never ran. Both used to produce silence."""
    res = evaluate(HEADER, {})
    assert res["verdict"] == "HOLD"
    assert res["counts"]["rows_parsed"] == 0
    assert "floor" in res["reason"]


def test_stamp_is_written_on_HOLD_not_only_on_GO():
    """The load-bearing case, and the whole point of the stamp.

    The convention's no-chatter design makes a never-wired evaluator and a
    standing hold produce byte-identical silence. A stamp that only appeared
    when ripe would reproduce the original defect exactly (guard-2352).
    """
    res = evaluate(HEADER, {})
    assert res["verdict"] == "HOLD"
    stamp = render_stamp(res, "2026-08-13T05:00:00")
    assert "HOLD" in stamp and "2026-08-13T05:00:00" in stamp
    assert "floor" in stamp  # the reason travels with it, not just the verdict


def test_stamp_replaces_the_line_and_does_not_accumulate():
    md = f"# doc\n\n{STAMP_SENTINEL}\n**Last evaluated: (never)**\n\ntail\n"
    once = apply_stamp(md, "**Last evaluated: A**")
    twice = apply_stamp(once, "**Last evaluated: B**")
    assert twice.count("Last evaluated") == 1
    assert "**Last evaluated: B**" in twice
    assert twice.count("\n") == md.count("\n")  # no line growth
    assert twice.endswith("tail\n")             # content after the stamp survives


def test_stamp_refuses_to_create_its_own_write_target():
    """Absent sentinel returns None rather than inserting one.

    A tool that manufactures its write target will stamp a renamed, moved, or
    half-migrated document without complaint.
    """
    assert apply_stamp("# doc\n\nno sentinel here\n", "**x**") is None


def test_stamp_survives_sentinel_as_last_line():
    md = f"# doc\n{STAMP_SENTINEL}\n"
    out = apply_stamp(md, "**Last evaluated: A**")
    assert out is not None and "**Last evaluated: A**" in out


def test_stamp_write_keeps_the_synced_file_LF(tmp_path):
    """guard-7127: the checker rewrites a synced world file in place.

    Measured 2026-09-27 on desktop-host: one --update-verdict run left
    fleet-quiesce-window.md with 1,419 CRLF lines, a whole-file diff for a
    one-line stamp. The default text-mode write is the positive control: it
    writes os.linesep, which is CRLF on Windows.
    """
    import os
    import _fileops

    kept = tmp_path / "kept.md"
    _fileops.durable_write_text(kept, "a\nb\n", newline="")
    assert kept.read_bytes() == b"a\nb\n"

    default = tmp_path / "default.md"
    _fileops.durable_write_text(default, "a\nb\n")
    assert default.read_bytes() == ("a" + os.linesep + "b" + os.linesep).encode()


def test_stamp_reports_stale_row_count_so_the_lag_is_visible_without_running_it():
    md = HEADER + row("Q5", "**`g-1-1` — done**", "~45 min", "**YES**")
    res = evaluate(md, {"g-1-1": {"status": "completed"}})
    assert "1 stale-row" in render_stamp(res, "2026-08-13T05:00:00")


def test_tombstoned_rows_are_counted_separately_from_not_ready():
    md = HEADER + row("Q3", "item", "~70–90 min", "✅ DONE 2026-07-26")
    md += row("Q9", "item", "~30 min", "no — needs a measurement first")
    c = evaluate(md, {})["counts"]
    assert c["tombstoned"] == 1 and c["not_ready"] == 1 and c["ready"] == 0


def test_stamp_reports_unverifiable_rows():
    md = HEADER + row("Q2", "**`daemon_integration` pytest subset**", "~45 min", "**YES**")
    assert "1 unverifiable" in render_stamp(evaluate(md, {}), "2026-09-29T18:00:00")


# --- a GO is reported once (2026-11-23) --------------------------------------
# The sweep notifies the owner on every GO. Two registered host-reboot members
# made the verdict GO weeks before their window, so the same report would have
# been re-sent on every run, about 10.7 h apart. Narrowing who gets alerted is
# the silent direction (guard-3351), so every suppression case below sits beside
# a case that must still notify.

M1, M2 = "g-115-15682", "g-115-15698"


def _go(members=(M1,), ready_rows=()):
    md = marked() + "".join(row(q, f"**`{g}`**", "~30 min", "**YES**") for q, g in ready_rows)
    status = {g: {"status": "pending", "priority": "MEDIUM"} for _, g in ready_rows}
    return evaluate(md, status, list(members), {m: REGISTERED for m in members})


def test_a_GO_with_no_stamped_key_notifies():
    res = _go()
    assert res["verdict"] == "GO"
    assert notify_decision(res, None) == (True, report_key(res))


def test_the_same_GO_again_does_not_notify():
    res = _go()
    assert notify_decision(res, report_key(res)) == (False, report_key(res))


def test_a_new_member_notifies_again():
    before = report_key(_go(members=(M1,)))
    assert notify_decision(_go(members=(M1, M2)), before)[0] is True


def test_a_new_ready_row_notifies_again():
    before = report_key(_go())
    assert notify_decision(_go(ready_rows=(("Q9", "g-9-9"),)), before)[0] is True


def test_member_order_is_not_news():
    assert report_key(_go(members=(M1, M2))) == report_key(_go(members=(M2, M1)))


def test_a_HOLD_never_notifies_and_still_records_its_key():
    res = evaluate(marked(), {})
    assert res["verdict"] == "HOLD"
    notify, key = notify_decision(res, None)
    assert notify is False and key.startswith("HOLD;")


def test_a_GO_after_a_HOLD_notifies():
    hold_key = report_key(evaluate(marked(), {}))
    assert notify_decision(_go(), hold_key)[0] is True


def test_a_degraded_read_neither_silences_a_GO_nor_replaces_the_key():
    # The caller's defer scan read no goals: report anyway, keep the last sound key.
    res = _go()
    assert notify_decision(res, report_key(res), degraded=True) == (True, report_key(res))
    assert notify_decision(res, "older-key", degraded=True) == (True, "older-key")


def test_CANNOT_EVALUATE_keeps_the_stamped_key():
    res = evaluate(marked() + row("Q1", "**`g-1-1`**", "~30 min", "**YES**"), {})
    assert res["verdict"] == "CANNOT-EVALUATE"
    assert notify_decision(res, "GO;members=x;ready=") == (False, "GO;members=x;ready=")


def test_the_key_round_trips_through_the_stamp_line():
    res = _go()
    md = f"# doc\n\n{STAMP_SENTINEL}\n**Last evaluated: (never)**\n\ntail\n"
    assert previous_report_key(md) is None  # a stamp written before keys existed
    stamped = apply_stamp(md, render_stamp(res, "2026-11-23T16:00:00", report_key(res)))
    assert previous_report_key(stamped) == report_key(res)
    assert "report-key" not in render_stamp(res, "2026-11-23T16:00:00")


# --- readiness words are WHOLE words () ---------------------------
# As substrings, 'fresh-eyes' read as YES and 'UNDONE' as DONE.

def _flags(ready_cell):
    r = parse_rows(HEADER + row("Q1", "**`g-1-1`**", "~30 min", ready_cell))[0]
    return r["done"], r["ready_claimed"]


def test_eyes_is_not_yes():
    assert _flags("NO — needs a fresh-eyes review first") == (False, False)
    assert _flags("not until someone has eyes on the rollback") == (False, False)


def test_undone_is_not_done():
    # With a real YES beside it, the substring matcher tombstoned a READY row:
    # the wrong direction is not only false-ready.
    assert _flags("**YES** — re-run the UNDONE half") == (False, True)
    assert _flags("UNDONE") == (False, False)


def test_the_readiness_shapes_the_manifest_uses_still_match():
    # The true positives a narrowed predicate must keep (guard-4315).
    assert _flags("**YES** for the next window: nothing needs buying") == (False, True)
    assert _flags("`WINDOW-READY: YES`") == (False, True)
    assert _flags("DONE - do not re-run") == (True, False)
    assert _flags("✅ **DONE 2026-07-26 — tombstone, do not re-run.**") == (True, False)
    assert _flags("**YES** (2026-09-13) … ROW RETIRED / TOMBSTONE") == (True, False)
    assert _flags("tombstoned 2026-08-10, do not re-run") == (True, False)
    assert _flags("retired with the other tombstones") == (True, False)


def test_a_cell_whose_head_says_NO_is_not_ready_whatever_it_says_later():
    # Caught while writing a row (2026-11-23): a not-ready cell naturally names
    # the condition that would make it ready, and the word test read that as ready.
    assert _flags("NO — no target with room; set YES once one is chosen") == (False, False)
    assert _flags("**NO** (flip to **YES** when the drive lands)") == (False, False)
    assert _flags("not yet; YES after the read-back") == (False, False)
    # CONTROLS: only the head decides, and only the whole word NO or NOT.
    assert _flags("**YES** — but NO rush") == (False, True)
    assert _flags("NOTE: YES, nothing to buy") == (False, True)
    assert _flags("NONE needed — YES") == (False, True)


def test_abandoned_counts_as_done_on_purpose():
    # 'ABANDONED' holds DONE as a substring, so the old matcher tombstoned it by
    # accident. Kept deliberately: abandoned work is not window work, and a
    # false ready is the costly error.
    assert _flags("**YES** — ABANDONED 2026-09-01, superseded by Q12") == (True, False)


def test_an_underscore_separates_words():
    # guard-1679: `_` is a word character, so a \b boundary misses a snake_case
    # segment. The boundary class excludes it on purpose.
    assert _flags("WINDOW_READY_YES") == (False, True)
    assert _flags("status_DONE") == (True, False)


# --- escaped pipes () ----------------------------------------------

def test_an_escaped_pipe_stays_inside_its_cell():
    # Measured live 2026-09-29: an escaped pipe in an earlier column shifted
    # every later one, and a row whose readiness cell says YES was read from its
    # estimate cell as not-ready.
    md = HEADER + row("Q17", "**`g-1-1`** — power down", "~30 min", "**YES** for the next window",
                      why="`journalctl -o cat \\| grep print_timing` shows the fault")
    r = parse_rows(md)[0]
    assert (r["shape"], r["who"], r["est_minutes"]) == ("1", "agent", 30)
    assert r["ready_claimed"] is True


def test_an_escaped_backslash_does_not_escape_the_pipe_after_it():
    # GFM: `\\` is an escaped backslash, so the pipe after it still delimits.
    # A lookbehind for a backslash would glue the two cells together.
    md = HEADER + "| Q1 | **`g-1-1`** | why | 1 | C:\\\\| ~30 min | **YES** |\n"
    r = parse_rows(md)[0]
    assert (r["who"], r["est_minutes"], r["ready_claimed"]) == ("C:\\\\", 30, True)


# --- criterion (b) defer predicate (, 2026-09-05) -------------------
# The gap these pin: the detector matched the bare substring "quiesce" while the
# master goal's own registration prefix says "quiet-window member of <master>".
# Two goals with the IDENTICAL registered prefix landed on opposite sides,
# because one happened to also write "quiesced-fleet-window" in its prose.


def test_the_registered_membership_prefix_is_matched_without_the_word_quiesce():
    # Verbatim shape of a live member's defer. It contains NO "quiesce".
    defer = (
        "human_blocked: quiet-window member of g-000-000 — NEXT WINDOW "
        "2026-09-05..07. WINDOW-READY: YES for the delete (~45 min)."
    )
    assert "quiesce" not in defer.lower(), "fixture must not smuggle in the old token"
    assert is_quiesce_frozen_defer(defer)


def test_CONTROL_the_old_bare_token_still_matches():
    # The widening is ADDITIVE. A defer that only ever said "quiesce" -- the
    # prose form the 2026-08-13 comment measured -- must not regress.
    assert is_quiesce_frozen_defer(
        "human_blocked: requires a fleet-quiesced window only the user can create"
    )


def test_the_SPACED_form_is_NOT_matched_because_it_names_a_different_window():
    # A live goal uses "quiet window" for a HEAD-quiet window (no git merges for
    # N minutes so a long suite run is not voided). Admitting it would report a
    # goal as fleet-quiesce-frozen that its author never registered.
    assert not is_quiesce_frozen_defer(
        "precondition_unmet: ~187 min needed vs a 116 min longest HEAD-quiet "
        "quiet window today, with 7 Bodies active and merging at every turn-end."
    )


def test_an_unrelated_defer_and_an_absent_one_are_both_false():
    assert not is_quiesce_frozen_defer("precondition_unmet: waiting on PR #1 to merge")
    assert not is_quiesce_frozen_defer("")
    assert not is_quiesce_frozen_defer(None)


# ==========================================================================
# : the findings of the 2026-11-23 fresh-eyes review of this check
# ==========================================================================
# Every INVALIDATES finding has a test that fails on the code it was found in
# (quiesce_ripeness.py 151d205fd172, quiesce-ripeness-check.sh 0dab799761b6) and
# passes on the fix. Where a parser is under test the fixtures take shapes the fix
# itself did not need (guard-4319, rb-8323).


# --- finding 2: the terminal set is the engine's ------------------------------

def test_a_decomposed_or_superseded_goal_is_a_stale_row():
    # The engine counts five statuses as terminal. A row naming a goal that was
    # split into children, or replaced by another, has run as surely as a
    # completed one; a three-status set counted it as ready work.
    for status in ("decomposed", "superseded"):
        md = HEADER + row("Q1", "**g-1-1** split into children", "~45 min", "**YES**")
        md += row("Q2", "**g-1-9** live", "~5 min", "**YES**")
        res = evaluate(md, {"g-1-1": {"status": status}, "g-1-9": {"status": "pending"}})
        assert [r["qid"] for r in res["stale_row"]] == ["Q1"], status
        assert res["total_ready_minutes"] == 5 and res["verdict"] == "HOLD", status


def test_the_terminal_set_is_the_engines():
    # A LITERAL in the module (it is stdlib-only, like pointer_freshness.py), so the
    # drift a literal invites is pinned here.
    import aspirations

    assert set(TERMINAL) == set(aspirations.TERMINAL_GOAL_STATUSES)


# --- finding 3: the head of a cell, and struck-through text --------------------

def test_a_NO_behind_any_decoration_is_still_the_head():
    # The decoration an author puts before a verdict is not a fixed list: an
    # hourglass, a warning sign with its variation selector, a dash, brackets, a
    # date, or N/A in place of NO. The head is the first WORD of the cell.
    for cell in (
        "⏳ NO — waiting on the drive; set YES once it lands",
        "⚠️ NO — blocked; YES after the read-back",
        "— NO, not this window (YES next time)",
        "(NO) flip to YES when the host exists",
        "**⏳ NO** (YES after the restart)",
        "2026-11-23: NO — needs a target; YES then",
        "no — lower case, YES once chosen",
        "N/A — YES once the host exists",
        "NOT yet — YES after the read-back",
    ):
        assert _flags(cell) == (False, False), cell


def test_CONTROL_decoration_before_a_YES_is_still_ready():
    # The widened head test keeps every cell that does not say NO.
    assert _flags("⏳ **YES** — next window") == (False, True)
    assert _flags("⚠️ NOTE: YES, nothing to buy") == (False, True)
    assert _flags("(NONE needed) YES") == (False, True)
    assert _flags("2026-11-23 YES — window-ready") == (False, True)


def test_a_struck_through_YES_is_not_a_readiness_claim():
    assert _flags("~~YES~~ superseded — see Q9") == (False, False)
    assert _flags("~~**YES**~~ re-scoped: waiting on the drive") == (False, False)
    assert _flags("<del>YES</del> retired by the owner") == (False, False)
    assert _flags("<s>YES</s> pending the owner") == (False, False)
    # ...and a live claim beside a struck one still counts.
    assert _flags("~~NO~~ **YES** — unblocked 2026-11-23") == (False, True)
    assert _flags("**YES** <strike>after the restart</strike> now") == (False, True)


def test_a_struck_through_DONE_does_not_tombstone_a_reopened_row():
    assert _flags("**YES** — ~~DONE 2026-07-26~~ re-opened, the fix regressed") == (False, True)
    assert _flags("<s>DONE</s> **YES**") == (False, True)
    # CONTROL: an unstruck DONE still wins over a YES.
    assert _flags("**YES** — DONE 2026-07-26, do not re-run") == (True, False)


# --- finding 9: the stamp sentinel is a whole line, and the slot is a stamp ----

PROSE = "The stamp is rewritten under " + STAMP_SENTINEL + " on every run.\n"


def test_a_sentinel_quoted_in_prose_is_documentation_not_the_stamp_slot():
    md = "# doc\n\n" + PROSE + "A sentence the stamp must not replace.\n\n"
    md += STAMP_SENTINEL + "\n**Last evaluated: (never)**\n\ntail\n"
    out = apply_stamp(md, "**Last evaluated: A**")
    assert "A sentence the stamp must not replace." in out
    assert out.count("**Last evaluated") == 1 and "(never)" not in out
    assert out.endswith("tail\n")
    # The slot has two guards, and each is pinned on its own fixture: the line after the
    # quote above is not a stamp, which the next-line check alone would catch. Here it IS a
    # stamp (a documented example of one), so only the whole-line sentinel keeps it safe.
    example = "**Last evaluated: 2026-01-01T00:00:00 — HOLD** (an example line in the docs)\n"
    md = "# doc\n\n" + PROSE + example + "\n" + STAMP_SENTINEL + "\n**Last evaluated: (never)**\n"
    out = apply_stamp(md, "**Last evaluated: A**")
    assert example in out and "(never)" not in out


def test_the_report_key_is_read_from_the_whole_line_sentinel_only():
    key = "GO;members=g-1-1;ready="
    md = "# doc\n\n" + PROSE + "<!-- report-key: bogus -->\n\n"
    md += STAMP_SENTINEL + "\n**Last evaluated: x — GO** <!-- report-key: " + key + " -->\n"
    assert previous_report_key(md) == key
    # ...and when the line after the quote is itself a documented example of a stamp line,
    # with a key of its own, only the whole-line sentinel keeps that key from being read.
    md = "# doc\n\n" + PROSE + "**Last evaluated: x — GO** <!-- report-key: bogus -->\n\n"
    md += STAMP_SENTINEL + "\n**Last evaluated: x — GO** <!-- report-key: " + key + " -->\n"
    assert previous_report_key(md) == key


def test_the_stamp_only_replaces_a_line_that_is_a_stamp():
    # The line after the sentinel is the stamp's slot. Anything else there means the
    # document was edited, and overwriting it destroys prose this tool does not own.
    md = "# doc\n" + STAMP_SENTINEL + "\nA paragraph that is not a stamp.\n"
    assert apply_stamp(md, "**Last evaluated: A**") is None
    assert previous_report_key(md) is None


def test_a_sentinel_that_ends_the_file_without_a_newline_keeps_its_own_line():
    out = apply_stamp("# doc\n" + STAMP_SENTINEL, "**Last evaluated: A**")
    assert out == "# doc\n" + STAMP_SENTINEL + "\n**Last evaluated: A**\n"
    # The sentinel is still a whole line, so the next run finds its slot.
    assert apply_stamp(out, "**Last evaluated: B**") is not None


# --- finding 7: columns are found by header name -------------------------------

def _table(columns, *records):
    out = "| " + " | ".join(columns) + " |\n|" + "---|" * len(columns) + "\n"
    for rec in records:
        out += "| " + " | ".join(rec) + " |\n"
    return out


LIVE_COLUMNS = ["#", "Item", "Why quiesce is REQUIRED (evidence)", "Shape", "Owner",
                "Est.", "Window-ready?"]


def test_columns_are_found_by_header_name_not_position():
    # Reordered, with one column inserted: a positional read takes the estimate from
    # the shape cell and the readiness claim from the owner cell, without a word.
    cols = ["#", "Item", "Priority", "Window-ready?", "Est.", "Shape", "Who",
            "Why quiesce is REQUIRED"]
    md = _table(cols, ["Q1", "**g-1-1** item", "high", "**YES**", "~40 min", "1", "agent", "because"])
    r = parse_rows(md)[0]
    assert (r["qid"], r["goal_id"], r["est_minutes"], r["ready_claimed"]) == ("Q1", "g-1-1", 40, True)
    assert (r["shape"], r["who"]) == ("1", "agent")
    res = evaluate(md, {"g-1-1": {"status": "pending"}})
    assert res["verdict"] == "GO" and res["total_ready_minutes"] == 40


def test_the_live_header_wording_reads_like_the_fixture_wording():
    # CONTROL: the live manifest says Owner where the fixtures say Who.
    md = _table(LIVE_COLUMNS, ["Q1", "**g-1-1** item", "because", "1", "agent", "~30 min", "**YES**"])
    r = parse_rows(md)[0]
    assert (r["who"], r["est_minutes"], r["ready_claimed"]) == ("agent", 30, True)


def test_a_header_that_names_no_readiness_column_is_CANNOT_EVALUATE():
    md = _table(["#", "Item", "Why", "Shape", "Who", "Est.", "Go?"],
                ["Q1", "**g-1-1** item", "because", "1", "agent", "~45 min", "**YES**"])
    res = evaluate(md, {"g-1-1": {"status": "pending"}})
    assert res["verdict"] == "CANNOT-EVALUATE" and "window-ready" in res["reason"]
    assert res["counts"]["ready"] == 0 and res["total_ready_minutes"] == 0


def test_a_row_narrower_than_its_header_is_CANNOT_EVALUATE():
    cols = ["#", "Item", "Priority", "Why", "Shape", "Who", "Est.", "Window-ready?"]
    md = _table(cols,
                ["Q1", "**g-1-1** item", "high", "because", "1", "agent", "~45 min", "**YES**"],
                ["Q2", "**g-1-2** item", "because", "1", "agent", "~45 min", "**YES**"])
    res = evaluate(md, {"g-1-1": {"status": "pending"}, "g-1-2": {"status": "pending"}})
    assert res["verdict"] == "CANNOT-EVALUATE" and "Q2" in res["reason"]


def test_a_bold_or_suffixed_Q_id_is_a_row_not_a_silent_drop():
    md = HEADER + row("**Q5**", "**g-1-1** item", "~30 min", "**YES**")
    md += row("Q6b", "**g-1-9** item", "~5 min", "**YES**")
    md += row("_Q7_", "**g-1-8** item", "~5 min", "DONE 2026-11-23")
    assert [r["qid"] for r in parse_rows(md)] == ["Q5", "Q6b", "Q7"]


# --- the real wrapper, run against a stub query script -------------------------
# The wrapper is the unit that decides what a failed query means, and its old
# tests only grepped its text (guard-1943). These run the real file under bash in
# a scratch tree: _paths.sh, _python_launcher.sh and aspirations-query.sh are stubs,
# everything else is the checkout under test. They replace four tests that pinned
# the wrapper's source text.

_SCRIPTS = Path(__file__).resolve().parents[1]
_WRAPPER = _SCRIPTS / "quiesce-ripeness-check.sh"

needs_bash = pytest.mark.skipif(
    shutil.which("bash") is None,
    reason="runs the real wrapper under bash")

_STUB_PATHS = r'''
SCRIPT_DIR="$(cd "$(dirname "$BASH_SOURCE")" && pwd)"
WORLD_PATH="$QUIESCE_TEST_WORLD"
agent_dir() { echo "$QUIESCE_TEST_ROOT/agents/$1"; }
'''

_STUB_LAUNCHER_LIB = r'''
rt_python_launcher() { echo "$QUIESCE_TEST_LAUNCHER"; }
'''

_LAUNCHER = r'''#!/bin/bash
exec "$QUIESCE_TEST_PYTHON" "$@"
'''

# The launcher hands Python the wrapper's PYTHONPATH untouched, as `py -3` does, so a
# path the wrapper gets wrong is wrong here too. This file, written into the wrapper's
# own scripts dir, then puts the checkout's scripts dir LAST: Python reads it only when
# it can read the wrapper's entry. Appending ":<dir>" in the launcher instead mixes a
# /c/... entry with a C:\ one, which Git Bash cannot convert, so the 14 tests skipped
# on Windows, the platform where this wrapper once ran broken for three weeks.
_SITECUSTOMIZE = r'''import os, sys
sys.path.append(os.environ["QUIESCE_TEST_SCRIPTS"])
'''

_STUB_QUERY = r'''#!/bin/bash
# Stands in for aspirations-query.sh: serves the fixtures in $QUIESCE_STUB_DIR.
D="$QUIESCE_STUB_DIR"
case "$1" in
  --goal-field) key="goal-$3" ;;
  --goal-status) key="status-$2" ;;
  *) echo "stub query: unexpected arguments: $*" >&2; exit 64 ;;
esac
[ -f "$D/fail-$key" ] && { echo "stub query: forced failure for $key" >&2; exit 1; }
[ -f "$D/garbage-$key" ] && { echo "<html>not json"; exit 0; }
if [ -f "$D/$key.json" ]; then cat "$D/$key.json"; else echo "[]"; fi
'''


class _Box:
    """A scratch tree holding the real wrapper beside stub support scripts."""

    def __init__(self, tmp_path, conv_text):
        self.root = tmp_path / "box"
        scripts = self.root / "core" / "scripts"
        self.stub = self.root / "stub"
        self.conv = self.root / "world" / "conventions" / "fleet-quiesce-window.md"
        for d in (scripts, self.stub, self.conv.parent):
            d.mkdir(parents=True)
        shutil.copy(_WRAPPER, scripts / "quiesce-ripeness-check.sh")
        (scripts / "_paths.sh").write_text(_STUB_PATHS, encoding="utf-8")
        (scripts / "_python_launcher.sh").write_text(_STUB_LAUNCHER_LIB, encoding="utf-8")
        (scripts / "aspirations-query.sh").write_text(_STUB_QUERY, encoding="utf-8")
        (scripts / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
        launcher = self.root / "pylaunch"
        launcher.write_text(_LAUNCHER, encoding="utf-8")
        launcher.chmod(0o755)
        self.conv.write_bytes(conv_text.encode("utf-8"))
        self.wrapper = scripts / "quiesce-ripeness-check.sh"
        self.env = dict(
            os.environ,
            STORAGE_BACKEND="local",
            QUIESCE_TEST_ROOT=str(self.root),
            QUIESCE_TEST_WORLD=str(self.root / "world"),
            QUIESCE_TEST_LAUNCHER=str(launcher),
            QUIESCE_TEST_SCRIPTS=str(_SCRIPTS),
            QUIESCE_TEST_PYTHON=sys.executable,
            QUIESCE_STUB_DIR=str(self.stub),
        )

    def put(self, name, value):
        """Serve value as the JSON the stub query prints for name."""
        (self.stub / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")

    def fail(self, name):
        (self.stub / ("fail-" + name)).write_text("x", encoding="utf-8")

    def heal(self, name):
        (self.stub / ("fail-" + name)).unlink()

    def run(self, *flags):
        p = subprocess.run([BASH, self.wrapper.as_posix(), *flags], env=self.env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", timeout=120)
        return p.returncode, p.stdout, p.stderr

    def text(self):
        return self.conv.read_bytes().decode("utf-8")

    def stamp_line(self):
        return self.text().split(STAMP_SENTINEL + "\n", 1)[1].split("\n", 1)[0]


def _conv(rows=""):
    return marked() + rows + "\n" + STAMP_SENTINEL + "\n**Last evaluated: (never)**\n\ntail\n"


def _standing_go(tmp_path, rows=""):
    """A box whose sound read is GO on one registered member of the master."""
    box = _Box(tmp_path, _conv(rows))
    box.put("status-pending", [{"goal_id": "g-9-1", "status": "pending", "defer_reason": None}])
    box.put("status-blocked", [{"goal_id": M1, "status": "blocked", "defer_reason": REGISTERED}])
    box.put("status-in-progress", [])
    return box


GO_KEY = "GO;members=" + M1 + ";ready="


# --- a report counts once its send is confirmed () ------------------
# The sweep notifies the owner after the checker runs. The old run stamped the key
# before that send, so a notification that failed was never reported again.

ACK = "--ack-report '%s'" % GO_KEY


@needs_bash
def test_a_GO_is_reported_again_until_its_send_is_acknowledged(tmp_path):
    box = _standing_go(tmp_path)
    for run in range(3):  # nobody confirmed the send, so every run says it again
        rc, out, err = box.run("--quiet", "--update-verdict")
        assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (run, rc, out, err)
    assert ACK in out, out
    assert previous_report_key(box.text()) is None


@needs_bash
def test_an_acknowledged_GO_is_not_reported_again(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    rc, out, err = box.run("--ack-report", GO_KEY)
    assert rc == 0 and "acknowledged" in out, (rc, out, err)
    assert previous_report_key(box.text()) == GO_KEY
    assert "pending-report-key" not in box.text()
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 0 and "already reported" in out and "RIPE" not in out, (rc, out, err)
    after = box.conv.read_bytes()
    rc, out, err = box.run("--ack-report", GO_KEY)  # a repeated ack is harmless
    assert rc == 0 and "already acknowledged" in out, (rc, out, err)
    assert box.conv.read_bytes() == after


@needs_bash
@pytest.mark.parametrize("other", ["GO;members=" + M2 + ";ready=", "HOLD;members=;ready="])
def test_an_ack_for_another_key_changes_nothing(tmp_path, other):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    before = box.conv.read_bytes()
    rc, out, err = box.run("--ack-report", other)
    assert rc == 1 and "nothing acknowledged" in out, (rc, out, err)
    assert box.conv.read_bytes() == before
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)


@needs_bash
def test_an_ack_for_a_report_the_verdict_has_since_replaced_changes_nothing(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    box.put("status-blocked", [])  # the member is gone: HOLD, and nothing waits
    assert box.run("--quiet", "--update-verdict")[0] == 1
    assert "pending-report-key" not in box.text()
    assert box.run("--ack-report", GO_KEY)[0] == 1


@needs_bash
def test_a_run_that_stamps_nothing_offers_no_ack(tmp_path):
    box = _standing_go(tmp_path)
    rc, out, err = box.run("--quiet")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)
    assert "--ack-report" not in out


@needs_bash
def test_a_partial_read_keeps_a_report_that_waits_for_its_ack(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    box.fail("status-pending")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)
    assert "--ack-report" not in out
    assert pending_report_key(box.text()) == GO_KEY
    assert box.run("--ack-report", GO_KEY)[0] == 0
    assert previous_report_key(box.text()) == GO_KEY


@needs_bash
def test_the_ack_changes_one_line_by_an_atomic_replace_and_keeps_the_file_LF(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    old = box.text().split("\n")
    inode = os.stat(box.conv).st_ino
    assert box.run("--ack-report", GO_KEY)[0] == 0
    raw = box.conv.read_bytes()
    assert b"\r" not in raw
    new = raw.decode("utf-8").split("\n")
    assert len(new) == len(old)
    assert [i for i, (a, b) in enumerate(zip(old, new)) if a != b] == [old.index(STAMP_SENTINEL) + 1]
    assert os.stat(box.conv).st_ino != inode


@needs_bash
def test_a_scan_that_fails_is_not_a_scan_that_found_nothing(tmp_path):
    # The shape measured on the code under test: the blocked scan carries the
    # registered member and the other two read fine, so a partial read flipped the
    # verdict to HOLD and the HOLD key REPLACED the stamped GO key. The next sound
    # run then reported the same GO again, and the report-once guard was defeated.
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    assert box.run("--ack-report", GO_KEY)[0] == 0
    box.fail("status-blocked")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 2, (rc, out, err)  # could not evaluate: never a HOLD
    assert "blocked" in err
    assert previous_report_key(box.text()) == GO_KEY
    assert "— HOLD**" not in box.stamp_line()
    box.heal("status-blocked")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 0 and "already reported" in out, (rc, out, err)


@needs_bash
def test_a_scan_that_prints_no_json_is_a_failed_scan(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    assert box.run("--ack-report", GO_KEY)[0] == 0
    (box.stub / "garbage-status-blocked").write_text("x", encoding="utf-8")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 2, (rc, out, err)
    assert previous_report_key(box.text()) == GO_KEY


@needs_bash
def test_scans_that_read_no_goal_at_all_are_not_a_hold(tmp_path):
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    assert box.run("--ack-report", GO_KEY)[0] == 0
    box.put("status-pending", [])
    box.put("status-blocked", [])
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 2, (rc, out, err)
    assert previous_report_key(box.text()) == GO_KEY


@needs_bash
def test_a_goal_lookup_that_fails_is_not_a_goal_that_does_not_exist(tmp_path):
    rows = row("Q1", "**g-1-1** urgent", "~5 min", "**YES**")
    rows += row("Q2", "**g-1-2** other", "~5 min", "**YES**")
    box = _Box(tmp_path, _conv(rows))
    box.put("goal-g-1-1", [{"goal_id": "g-1-1", "status": "pending", "priority": "HIGH"}])
    box.put("goal-g-1-2", [{"goal_id": "g-1-2", "status": "pending", "priority": "MEDIUM"}])
    box.put("status-pending", [{"goal_id": "g-9-1", "status": "pending", "defer_reason": None}])
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)  # Q1 is HIGH
    key = "GO;members=;ready=Q1,Q2"
    assert box.run("--ack-report", key)[0] == 0
    assert previous_report_key(box.text()) == key
    box.fail("goal-g-1-1")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 2, (rc, out, err)
    assert "g-1-1" in err and previous_report_key(box.text()) == key


@needs_bash
def test_CONTROL_a_goal_with_no_record_is_unverifiable_not_a_failed_read(tmp_path):
    # An EMPTY answer for one goal id is a real answer (no such record), so it must
    # not wedge the check into exit 2: it is named, never counted.
    rows = row("Q1", "**g-1-1** urgent", "~5 min", "**YES**")
    rows += row("Q2", "**g-1-2** other", "~5 min", "**YES**")
    box = _Box(tmp_path, _conv(rows))
    box.put("goal-g-1-1", [])
    box.put("goal-g-1-2", [{"goal_id": "g-1-2", "status": "pending", "priority": "MEDIUM"}])
    box.put("status-pending", [{"goal_id": "g-9-1", "status": "pending", "defer_reason": None}])
    rc, out, err = box.run("--update-verdict")
    assert rc == 1 and "UNVERIFIABLE Q1" in out, (rc, out, err)
    assert "— HOLD**" in box.stamp_line()


@needs_bash
def test_CONTROL_a_GO_seen_on_a_partial_read_is_still_reported(tmp_path):
    # A failed query can only HIDE evidence, so a GO that survives it is a GO.
    box = _standing_go(tmp_path)
    box.fail("status-pending")
    rc, out, err = box.run("--quiet")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)


@needs_bash
def test_a_GO_seen_on_a_partial_read_is_not_taken_for_one_already_reported(tmp_path):
    # With the key already stamped, a sound run says "unchanged". A read that lost a
    # scan cannot vouch that nothing changed, so it reports the GO again and leaves
    # the stamped key as it found it.
    box = _standing_go(tmp_path)
    assert box.run("--quiet", "--update-verdict")[0] == 0
    assert box.run("--ack-report", GO_KEY)[0] == 0
    box.fail("status-pending")
    rc, out, err = box.run("--quiet", "--update-verdict")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)
    assert previous_report_key(box.text()) == GO_KEY


@needs_bash
def test_a_record_the_check_cannot_read_exits_2_never_as_a_hold(tmp_path):
    # A frozen goal with no goal_id raised KeyError on the code under test, and a
    # Python traceback exits 1: the contract's HOLD, the healthy common outcome.
    box = _standing_go(tmp_path)
    box.put("status-blocked", [{"defer_reason": REGISTERED}])
    rc, out, err = box.run("--quiet")
    assert rc == 2, (rc, out, err)


@needs_bash
def test_a_module_that_cannot_be_loaded_is_exit_2_never_a_hold(tmp_path):
    # Python exits 1 on an uncaught exception, which is the contract's HOLD, and main()
    # cannot catch what goes wrong before it runs. The old wrapper had this guard by
    # accident (its manifest-parse step exited 2 on any failure); the single call that
    # replaced it needs its own. The wrapper puts its own scripts dir first.
    box = _standing_go(tmp_path)
    (box.root / "core" / "scripts" / "quiesce_ripeness.py").write_text("def broken(:\n", encoding="utf-8")
    rc, out, err = box.run("--quiet")
    assert rc == 2, (rc, out, err)
    assert "CANNOT EVALUATE" in err and "quiesce_ripeness" in err, err


@needs_bash
def test_the_checker_runs_when_the_caller_turned_msys_path_conversion_off(tmp_path):
    # A caller that sourced _platform.sh exports MSYS_NO_PATHCONV=1, and native Windows
    # Python cannot read the /c/... path the wrapper takes from pwd: every such run exited
    # 2, "cannot load quiesce_ripeness", with the pre-fix wrapper and the  one
    # alike (measured 2026-11-24, desktop-host, live inputs; rb-12359 names both
    # shapes). It can fail only on Git Bash; elsewhere the variable does nothing.
    box = _standing_go(tmp_path)
    box.env["MSYS_NO_PATHCONV"] = "1"
    rc, out, err = box.run("--quiet")
    assert rc == 0 and out.startswith("QUIESCE WINDOW RIPE:"), (rc, out, err)


@needs_bash
def test_the_stamp_is_published_by_an_atomic_replace(tmp_path):
    # An in-place rewrite truncates the live file first, so a reader (or a crash) in
    # the middle sees half a document. A replace gives the file a new identity in
    # one step.
    box = _standing_go(tmp_path)
    before = os.stat(box.conv).st_ino
    assert box.run("--quiet", "--update-verdict")[0] == 0
    assert "(never)" not in box.text()  # it WAS rewritten
    assert os.stat(box.conv).st_ino != before


@needs_bash
def test_the_stamp_changes_one_line_and_keeps_the_file_LF(tmp_path):
    box = _standing_go(tmp_path)
    old = box.text().split("\n")
    assert box.run("--quiet", "--update-verdict")[0] == 0
    raw = box.conv.read_bytes()
    assert b"\r" not in raw
    new = raw.decode("utf-8").split("\n")
    assert len(new) == len(old)
    changed = [i for i, (a, b) in enumerate(zip(old, new)) if a != b]
    assert changed == [old.index(STAMP_SENTINEL) + 1]


@needs_bash
def test_the_check_judges_membership_from_the_defer_text(tmp_path):
    box = _Box(tmp_path, _conv())
    box.put("status-blocked", [
        {"goal_id": MASTER, "status": "blocked", "defer_reason": MASTER_DEFER},
        {"goal_id": "g-1-3", "status": "blocked", "defer_reason": INCIDENTAL},
    ])
    box.put("status-pending", [{"goal_id": "g-9-1", "status": "pending", "defer_reason": None}])
    rc, out, err = box.run("--json")
    res = json.loads(out)
    assert rc == 1 and res["verdict"] == "HOLD", (rc, out, err)
    assert res["quiesce_deferred_goals"] == []
    assert res["unregistered_quiesce_mentions"] == ["g-1-3"]
    assert res["master"]["frozen_not_counted"] is True


@needs_bash
def test_the_scan_uses_the_registration_vocabulary_not_a_private_copy(tmp_path):
    assert "quiesce" not in REGISTERED.lower(), "fixture must not smuggle in the old token"
    box = _standing_go(tmp_path)
    rc, out, err = box.run("--json")
    assert rc == 0 and json.loads(out)["quiesce_deferred_goals"] == [M1], (rc, out, err)


# --- the I/O edge, driven in process ---------------------------------------------

def test_a_crash_in_the_check_is_exit_2_not_a_hold(tmp_path, capsys):
    from quiesce_ripeness import main

    conv = tmp_path / "c.md"
    conv.write_text(_conv(row("Q1", "**g-1-1** x", "~30 min", "**YES**")), encoding="utf-8")
    before = conv.read_bytes()

    def boom(args):
        raise RuntimeError("query exploded")

    assert main(["--conv", str(conv), "--json", "--update-verdict"], query=boom) == 2
    cap = capsys.readouterr()
    assert "query exploded" in cap.err and cap.out == ""
    assert conv.read_bytes() == before


def test_an_evicted_goal_is_finished_work_not_ready_work(tmp_path, capsys):
    # The goal store answers an evicted goal with a tombstone that has no `status`,
    # only the status it ended with (). Read as still open, a finished row
    # counted as ready and called a window for work already done ().
    from quiesce_ripeness import main

    conv = tmp_path / "c.md"
    conv.write_text(_conv(row("Q1", "**g-1-1** x", "~45 min", "**YES**")), encoding="utf-8")

    def evicted_store(args):
        if args[0] == "--goal-field":
            return 0, json.dumps([{"disposition": "evicted", "goal_id": args[2], "asp_id": "asp-1",
                                   "terminal_status": "completed",
                                   "source": "world:archived_census"}])
        return 0, json.dumps([{"goal_id": "g-9-1", "status": args[1], "defer_reason": None}])

    rc = main(["--conv", str(conv), "--json"], query=evicted_store)
    res = json.loads(capsys.readouterr().out)
    assert rc == 1 and res["verdict"] == "HOLD", res
    assert res["counts"]["stale_row"] == 1 and res["counts"]["ready"] == 0, res


STAMP_BASE = "# doc\n\n" + STAMP_SENTINEL + "\n**Last evaluated: (never)**\n\ntail\n"


def test_the_stamp_lands_on_the_file_as_it_is_now(tmp_path):
    from quiesce_ripeness import stamp_convention

    conv = tmp_path / "c.md"
    conv.write_text(STAMP_BASE + "an edit made after the verdict was computed\n", encoding="utf-8")
    assert stamp_convention(conv, "**Last evaluated: A**") == "written"
    text = conv.read_text(encoding="utf-8")
    assert "an edit made after the verdict was computed" in text
    assert "**Last evaluated: A**" in text and "(never)" not in text


def test_the_stamp_waits_for_the_lock_and_keeps_an_edit_made_while_it_waited(tmp_path):
    # The overlap is made certain (rb-100358): the lock is held, the writer is parked
    # behind it, and the edit lands in the gap.
    import _fileops
    from quiesce_ripeness import stamp_convention

    conv = tmp_path / "c.md"
    conv.write_text(STAMP_BASE, encoding="utf-8")
    lock = conv.with_suffix(".lock")
    result = []
    worker = threading.Thread(
        target=lambda: result.append(stamp_convention(conv, "**Last evaluated: A**")))
    _fileops.acquire_lock(lock)
    try:
        worker.start()
        time.sleep(0.5)
        assert result == []  # parked at the lock: nothing written yet
        assert "(never)" in conv.read_text(encoding="utf-8")
        conv.write_text(STAMP_BASE + "an edit made under the lock\n", encoding="utf-8")
    finally:
        _fileops.release_lock(lock)
    worker.join(timeout=30)
    assert result == ["written"]
    text = conv.read_text(encoding="utf-8")
    assert "an edit made under the lock" in text and "**Last evaluated: A**" in text


def test_the_ack_waits_for_the_lock_too(tmp_path):
    import _fileops
    from quiesce_ripeness import acknowledge_report

    conv = tmp_path / "c.md"
    pending = apply_stamp(STAMP_BASE, "**Last evaluated: A** <!-- pending-report-key: K -->")
    conv.write_text(pending, encoding="utf-8")
    lock = conv.with_suffix(".lock")
    result = []
    worker = threading.Thread(target=lambda: result.append(acknowledge_report(conv, "K")))
    _fileops.acquire_lock(lock)
    try:
        worker.start()
        time.sleep(0.5)
        assert result == []  # parked at the lock: nothing written yet
        conv.write_text(pending + "an edit made under the lock\n", encoding="utf-8")
    finally:
        _fileops.release_lock(lock)
    worker.join(timeout=30)
    assert result == ["acknowledged"]
    text = conv.read_text(encoding="utf-8")
    assert "an edit made under the lock" in text
    assert previous_report_key(text) == "K" and "pending-report-key" not in text


def test_the_stamp_refuses_a_file_with_no_stamp_slot(tmp_path):
    from quiesce_ripeness import stamp_convention

    conv = tmp_path / "c.md"
    body = "# doc\n\nno sentinel here\n"
    conv.write_text(body, encoding="utf-8")
    assert stamp_convention(conv, "**Last evaluated: A**").startswith("STAMP TARGET NOT FOUND")
    assert conv.read_text(encoding="utf-8") == body
