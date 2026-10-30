"""Pins the field-precedence rule of closed-against-own-note-check.py ().

A not-done marker found only in a progress_note scores `low` when nothing was written after
the close, because the outcome_note is then the newer field. The fixture TEXTS are real: the
discharged hold the goal was filed over (g-115-8692: a hold written mid-flight, closed
correctly once the checks it named had concluded) and a note from the live store on
2026-10-27 (g-374-992: an ask to reopen a DIFFERENT goal). Their WRITE HISTORIES are not. Both
real records were written to after the close (g-115-8692 by the adjudications the notes on
g-115-9150 describe; g-374-992 by an automated close-review append at 11:11:50, 4 h 39 min
after its close), so neither stays demoted: any later write, benign or not, puts the flag
back. test_a_write_after_the_close_keeps_the_flag pins that limit; the fixtures below model a
record nobody has written since its close. Four decisions here are easy to "tidy" into
something wrong:

1. ORDER COMES FROM THE RECORD'S TIMESTAMPS, NOT FROM READING PROSE. A hold that names the
   same guard ids as the closure would be matched by an identifier test, but a stale "partially
   verified, do not close as verified" names none, and a genuine reopen cites the very ids the
   closure claimed. `completed_at` against `last_modified` decides order without either error.
2. A DEMOTED HIT IS KEPT. It scores `low`, stays in `fields`, and a row that falls below the
   requested tier is NAMED (a record leaving a flagged set must be explainable from the output).
3. THE CLOSE-TIME GATE MUST NOT HONOR IT. close-review-gate.py scores scan_note's own output,
   which never carries the flag, so the gate refuses what it always refused.
4. WHAT CANNOT BE PLACED KEEPS ITS TIER and says why: a write after the close (the progress_note
   may hold the newer word), no closure statement, or a stamp that is missing or unreadable.
"""
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _SCRIPTS)

from closed_against_own_note import (  # noqa: E402
    CLOSE_WRITE_GRACE_SECONDS, FIELD_PRECEDENCE_RULE, adjudicate, classify_goal, confidence,
    progress_note_precedence, scan_note,
)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_SCRIPTS, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check = _load("closed_against_own_note_check", "closed-against-own-note-check.py")
slate = _load("cnc_slate_for_precedence", "completed-not-closed-slate.py")

# : the hold the author wrote to their future self, then the close that answers it.
HOLD = ("CI test check PENDING at time of writing; per guard-119 do NOT close until it "
        "concludes, and per guard-1548 verify the PR is MERGED (not merely open) before "
        "marking completed.")
DISCHARGE = ("DONE - shipped, merged, and verified running in production. PR #376 "
             "squash-merged to main at 2026-09-05T21:14:48Z (sha ed193c1c). Main CI: "
             "completed success (run 33992471660). guard-1548 (PR merged, not merely open) "
             "and guard-119 (CI concluded) both satisfied.")
# , 2026-10-27: a progress_note describing an ask to reopen a different goal.
OTHER_GOAL_ASK = ("Board post msg-1 is covered by this goal. Its ask in substance: reopen "
                  "g-374-815 or file its successor, and land the change as a PR against dev "
                  "before the goal closes again.")
CLOSURE_ROWS = "OUTCOME 1: MET - PR #1027 merged 2026-10-27T05:56:08Z. Source: git log origin/dev."
# The incident's own opening line (): three strong head markers.
INCIDENT = ("REOPENED BY ITS OWN CRITERIA - do not re-close on a diagnosis. "
            "iteration-close marked this completed and all three criteria are unmet.")
CLOSED_AT = datetime(2026, 9, 5, 21, 20, 36)


def _stamp(dt):
    return dt.isoformat(timespec="seconds")


def _goal(gid="g-1", status="completed", after=3, **fields):
    """A terminal goal whose last write came `after` seconds after its close."""
    return {"id": gid, "status": status, "title": f"title of {gid}", "asp_id": "asp-1",
            "completed_at": _stamp(CLOSED_AT),
            "last_modified": _stamp(CLOSED_AT + timedelta(seconds=after)), **fields}


def _discharged(gid="g-8692", **over):
    return _goal(gid, progress_note=HOLD, outcome_note=DISCHARGE, **over)


def _run(monkeypatch, capsys, by_status, *argv):
    monkeypatch.setattr(check, "load_status", lambda status, timeout: by_status.get(status, []))
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", *argv])
    rc = check.main()
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


# --- the control: the fixture IS the HIGH-tier false-positive shape -----------------------

def test_the_hold_alone_is_the_high_tier_shape_the_goal_was_filed_over():
    hits = scan_note(HOLD)
    assert confidence(hits) == "high"
    assert [h["label"] for h in hits if h["strength"] == "strong"] == ["do-not-close"]


# --- the rule: a progress_note older than the close scores low ----------------------------

def test_a_discharged_hold_scores_low_when_nothing_was_written_after_the_close():
    row = classify_goal(_discharged())
    assert row["confidence"] == "low"
    assert row["precedence"]["progress_note_older_than_close"] is True
    assert row["precedence"]["confidence_without_precedence"] == "high"
    assert "nothing was written after the close" in row["precedence"]["why"]


def test_the_demoted_hits_are_kept_not_dropped():
    row = classify_goal(_discharged())
    hits = row["fields"]["progress_note"]
    assert hits and all(h["superseded"] is True for h in hits)
    assert row["hit_count"] == len(hits)


def test_a_note_about_a_different_goal_with_a_closure_on_record_scores_low():
    row = classify_goal(_goal("g-374-992", progress_note=OTHER_GOAL_ASK, outcome_note=CLOSURE_ROWS))
    assert [h["label"] for h in row["fields"]["progress_note"]] == ["reopened"]
    assert row["precedence"]["confidence_without_precedence"] == "high"
    assert row["confidence"] == "low"


def test_adjudicate_sees_the_demotion_through_the_shared_hit_flags():
    row = classify_goal(_discharged())
    assert adjudicate(row, {})["novel_confidence"] == "low"


# --- what cannot be placed keeps its tier, and says why -----------------------------------

def test_a_write_after_the_close_keeps_the_flag():
    # The progress_note may hold the newer word -- the incident this detector exists for.
    row = classify_goal(_discharged(after=3600))
    assert row["confidence"] == "high"
    assert row["precedence"]["progress_note_older_than_close"] is False
    assert "3600 s after completed_at" in row["precedence"]["why"]
    assert all("superseded" not in h for h in row["fields"]["progress_note"])


@pytest.mark.parametrize("outcome", [None, "", "   \n"])
def test_no_closure_statement_keeps_the_flag(outcome):
    row = classify_goal(_goal(progress_note=HOLD, outcome_note=outcome))
    assert row["confidence"] == "high"
    assert "no outcome_note" in row["precedence"]["why"]


@pytest.mark.parametrize("fields", [
    {"completed_at": None},
    {"last_modified": None},
    {"completed_at": "", "last_modified": ""},
    {"completed_at": "yesterday"},
    {"last_modified": 1790000000},
    {"completed_at": "2026-13-05T21:20:36"},       # shaped like a stamp, not a date
])
def test_a_missing_or_unreadable_stamp_keeps_the_flag(fields):
    goal = {**_discharged(), **fields}
    row = classify_goal(goal)
    assert row["confidence"] == "high"
    assert "missing or unreadable" in row["precedence"]["why"]


def test_the_outcome_notes_own_marker_is_never_demoted():
    row = classify_goal(_goal(progress_note=HOLD, outcome_note=INCIDENT))
    assert row["confidence"] == "high"
    assert row["precedence"]["progress_note_older_than_close"] is True
    assert all("superseded" not in h for h in row["fields"]["outcome_note"])
    assert all(h["superseded"] for h in row["fields"]["progress_note"])


def test_a_retraction_appended_after_the_close_is_the_incident_and_stays_high():
    row = classify_goal(_goal(outcome_note=DISCHARGE, progress_note=INCIDENT, after=86400))
    assert row["confidence"] == "high"


# --- the window ---------------------------------------------------------------------------

@pytest.mark.parametrize("after, older", [
    (-344, True),                                # last write stamped before the close stamp
    (0, True),
    (CLOSE_WRITE_GRACE_SECONDS, True),
    (CLOSE_WRITE_GRACE_SECONDS + 1, False),
])
def test_the_window_edges(after, older):
    assert progress_note_precedence(_discharged(after=after))["older"] is older


# --- the close-time gate is untouched -----------------------------------------------------

def test_scan_note_never_sets_the_flag_so_the_gate_scores_what_it_always_scored():
    for text in (HOLD, INCIDENT, OTHER_GOAL_ASK, DISCHARGE):
        assert all("superseded" not in h for h in scan_note(text))
    # The gate unions both fields and scores them with confidence() alone.
    hits = scan_note(HOLD) + scan_note(DISCHARGE)
    assert confidence(hits) == "high"


def test_the_flag_is_what_demotes_and_precedence_false_ignores_it():
    hits = scan_note(HOLD)
    for h in hits:
        h["superseded"] = True
    assert confidence(hits) == "low"
    assert confidence(hits, precedence=False) == "high"


def test_the_gate_imports_the_scanner_and_scorer_only():
    with open(os.path.join(_SCRIPTS, "close-review-gate.py"), encoding="utf-8") as fh:
        gate_src = fh.read()
    assert "from closed_against_own_note import scan_note, confidence" in gate_src
    for name in ("classify_goal", "progress_note_precedence", "superseded", "CLOSE_WRITE_GRACE"):
        assert name not in gate_src, f"close-review-gate.py must not honor {name}"


# --- the CLI: a row that falls below the tier is NAMED -------------------------------------

def _population():
    return {"completed": [
        _discharged("g-8692"),
        _goal("g-9", outcome_note=INCIDENT),             # a flag that must stay high
    ]}


def test_the_cli_names_the_row_precedence_moved_below_the_tier(monkeypatch, capsys):
    rc, out, err = _run(monkeypatch, capsys, _population(), "--min-confidence", "high")
    lines = out.splitlines()
    assert (rc, err) == (0, "")
    assert "TOTAL flagged=1 " in out
    assert not any(ln.startswith("  [  high] g-8692") for ln in lines)
    named = next(ln for ln in lines if ln.startswith("[closed-against-own-note] precedence:"))
    assert "1 row(s) fell below >=high" in named and "g-8692 (high -> low)" in named
    assert named.endswith(FIELD_PRECEDENCE_RULE)


def test_the_cli_lists_the_row_tagged_at_the_low_tier(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "low")
    assert "[closed-against-own-note] precedence:" not in out    # nothing fell below low
    row = next(ln for ln in out.splitlines() if ln.startswith("  [   low] g-8692"))
    assert row.endswith(" [progress_note older than the close: high -> low]")


def test_the_cli_json_carries_the_rule_and_the_membership(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "high", "--json")
    d = json.loads(out)
    assert d["field_precedence_rule"] == FIELD_PRECEDENCE_RULE
    assert [(r["goal_id"], r["status"], r["was"], r["now"]) for r in d["precedence_reconciled"]] \
        == [("g-8692", "completed", "high", "low")]
    assert "nothing was written after the close" in d["precedence_reconciled"][0]["why"]
    assert [r["goal_id"] for r in d["flagged"]] == ["g-9"]


def test_a_population_with_no_dated_progress_note_prints_no_precedence_line(monkeypatch, capsys):
    pop = {"completed": [_goal("g-1", outcome_note=INCIDENT),
                         _goal("g-2", progress_note=HOLD, outcome_note=DISCHARGE, after=7200)]}
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high")
    assert "precedence:" not in out and "TOTAL flagged=2 " in out
    _, jout, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "high", "--json")
    assert json.loads(jout)["precedence_reconciled"] == []


def test_the_cli_help_states_the_rule(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", "--help"])
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 0
    assert " ".join(capsys.readouterr().out.split()).count(FIELD_PRECEDENCE_RULE) == 1


# --- one sentence, two readers --------------------------------------------------------------

def test_both_readers_print_the_same_sentence_from_one_source(monkeypatch, capsys):
    assert slate.FIELD_PRECEDENCE_RULE is FIELD_PRECEDENCE_RULE
    shown = slate.render_show({"id": "g-1", "status": "pending", "title": "t",
                               "progress_note": "a newer word", "outcome_note": "an older one"})
    assert FIELD_PRECEDENCE_RULE in shown
    _, out, _ = _run(monkeypatch, capsys, _population(), "--json")
    assert json.loads(out)["field_precedence_rule"] in shown


def test_the_rule_says_neither_field_wins_by_name():
    # The slate used to tell its reader the progress_note is "often NEWER" and the checker unioned
    # the fields; the sentence they now share must not pick a winner by field name.
    assert "neither wins by name" in FIELD_PRECEDENCE_RULE
    assert "the newer one governs" in FIELD_PRECEDENCE_RULE
