"""Pins the disposition memory of closed-against-own-note-check.py ().

The seam is the pair-audit one (g-115-9438) ported to a detector whose corpus is the goal
store: an adjudicator records "this closure stands" in the goal's structured
`closure_stands` field (or `--known` for a one-off), and the report then shows the flag as
settled WITHOUT hiding it. Four decisions here are easy to "tidy" into something wrong:

1. THE VERDICT IS NOT A LINE IN THE NOTE. The notes are the surface the detector scans, so
   a verdict written there quotes the marker it dismisses and adds hits (guard-4649).
2. A SETTLED FLAG STAYS REPORTED AND COUNTED. It leaves only the `novel` count; hiding it
   would turn a wrong adjudication into a permanently invisible miss.
3. THE CLOSE-TIME GATE MUST NOT HONOR IT. close-review-gate.py shares the classifier, and a
   closer could quiet its own gate by writing the field.
4. AN UNUSABLE ENTRY IS NAMED, NEVER DROPPED. An adjudication that did not take must be
   visible to whoever wrote it, or they will believe the flag is settled.
"""
import importlib.util
import json
import os
import sys

import pytest

_SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _SCRIPTS)

from _goal_fields import is_known  # noqa: E402
from closed_against_own_note import (  # noqa: E402
    CLOSURE_STANDS_FIELD, KNOWN_LABELS, _MARKERS, adjudicate, classify_goal, dispositions,
)

_spec = importlib.util.spec_from_file_location(
    "closed_against_own_note_check", os.path.join(_SCRIPTS, "closed-against-own-note-check.py"))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

# The incident's own opening line (): three strong head markers.
INCIDENT = ("REOPENED BY ITS OWN CRITERIA - do not re-close on a diagnosis. "
            "iteration-close marked this completed and all three criteria are unmet.")
INCIDENT_LABELS = ("criteria-unmet", "do-not-close", "reopened")
# A strong head marker beside a QUOTED medium one: the quoted one scores `low`.
TIER_NOTE = "REOPENED by its own criteria. The earlier text said 'NOT YET APPLIED' and is stale."
WHY = "the reopen verb describes a different record"


def _goal(gid, status="completed", **fields):
    return {"id": gid, "status": status, "title": f"title of {gid}", "asp_id": "asp-1", **fields}


def _population():
    return {"completed": [
        _goal("g-1", outcome_note=INCIDENT),
        _goal("g-2", progress_note="SUPERSEDES the prior note, which ended 'NOT YET APPLIED'. "
                                   "That is no longer true."),
        _goal("g-3", outcome_note="This item remains open until the PR merges."),
        _goal("g-4", outcome_note="all clear; nothing to report"),
    ]}


def _run(monkeypatch, capsys, by_status, *argv):
    monkeypatch.setattr(check, "load_status", lambda status, timeout: by_status.get(status, []))
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", *argv])
    rc = check.main()
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _row(**fields):
    return classify_goal(_goal("g-1", **fields))


# --- the field: registered, one vocabulary, round-trips through the writer --------------

def test_the_field_the_reader_reads_is_registered_so_it_is_writable():
    # A reader with no writable field is an inert mechanism (guard-3625).
    assert CLOSURE_STANDS_FIELD == "closure_stands"
    assert is_known(CLOSURE_STANDS_FIELD)


def test_the_label_vocabulary_has_one_home():
    assert KNOWN_LABELS == {label for _pat, _strength, label in _MARKERS}
    assert set(INCIDENT_LABELS) <= KNOWN_LABELS


def test_the_documented_write_round_trips_through_the_writer_parse():
    from aspirations import parse_value
    written = parse_value('{"reopened": "%s"}' % WHY)
    assert written == {"reopened": WHY}
    assert dispositions({"closure_stands": written})["stands"] == {"reopened": WHY}
    # `closure_stands null` is the documented way to clear it after a reopen.
    assert dispositions({"closure_stands": parse_value("null")}) == {"stands": {}, "ignored": []}


# --- dispositions(): usable entries in, unusable entries NAMED ---------------------------

def test_an_absent_field_is_empty_and_not_an_error():
    assert dispositions({}) == {"stands": {}, "ignored": []}
    assert dispositions({"closure_stands": None}) == {"stands": {}, "ignored": []}


@pytest.mark.parametrize("raw, why", [
    ("reopened", "is a str"),
    (["reopened"], "is a list"),
    ({"bogus-label": "r"}, "not a marker label"),
    ({"reopened": ""}, "non-empty string"),
    ({"reopened": "   "}, "non-empty string"),
    ({"reopened": 3}, "non-empty string"),
])
def test_an_unusable_entry_is_named_never_dropped_silently(raw, why):
    out = dispositions({"closure_stands": raw})
    assert out["stands"] == {}
    assert len(out["ignored"]) == 1 and why in out["ignored"][0], out


def test_usable_and_unusable_entries_are_split_per_entry():
    out = dispositions({"closure_stands": {"reopened": f"  {WHY}  ", "nope": "x"}})
    assert out["stands"] == {"reopened": WHY}          # stripped
    assert len(out["ignored"]) == 1


# --- adjudicate(): coverage is by label, across both note fields -------------------------

def test_full_coverage_leaves_nothing_novel():
    row = _row(outcome_note=INCIDENT)
    v = adjudicate(row, {label: WHY for label in INCIDENT_LABELS})
    assert v["novel_confidence"] == "none"
    assert list(v["adjudicated"]) == list(INCIDENT_LABELS)       # sorted, stable


def test_a_label_the_disposition_does_not_name_stays_novel():
    row = _row(outcome_note=INCIDENT)
    v = adjudicate(row, {"reopened": WHY})
    assert list(v["adjudicated"]) == ["reopened"]
    assert v["novel_confidence"] == "high"        # do-not-close / criteria-unmet still strong


def test_coverage_spans_both_note_fields():
    row = _row(outcome_note="REOPENED by its own criteria.", progress_note="Reopened again.")
    assert set(row["fields"]) == {"outcome_note", "progress_note"}
    v = adjudicate(row, {"reopened": WHY})
    assert v["novel_confidence"] == "none" and v["adjudicated"] == {"reopened": WHY}


def test_a_disposition_for_a_label_with_no_hit_changes_nothing():
    row = _row(outcome_note=INCIDENT)
    v = adjudicate(row, {"still-open": WHY})
    assert v["adjudicated"] == {} and v["novel_confidence"] == row["confidence"]


def test_adjudicate_does_not_mutate_the_row():
    row = _row(outcome_note=INCIDENT)
    before = json.dumps(row, sort_keys=True)
    adjudicate(row, {"reopened": WHY})
    assert json.dumps(row, sort_keys=True) == before


def test_the_classifier_ignores_the_field_so_the_close_gate_cannot_be_quieted():
    base = _goal("g-1", outcome_note=INCIDENT)
    with_field = {**base, "closure_stands": {label: WHY for label in KNOWN_LABELS}}
    assert classify_goal(with_field) == classify_goal(base)
    # And the gate imports the low-level scanner only, never the report layer.
    with open(os.path.join(_SCRIPTS, "close-review-gate.py"), encoding="utf-8") as fh:
        gate_src = fh.read()
    for name in ("adjudicate", "dispositions", "closure_stands"):
        assert name not in gate_src, f"close-review-gate.py must not honor {name}"


# --- the CLI: undispositioned output is EXACTLY as before --------------------------------

# Captured from the pre-change script over _population() at --min-confidence medium.
GOLDEN_MEDIUM = "\n".join([
    "[closed-against-own-note] completed: scanned=4 with_note=4 any_marker=3 flagged(>=medium)=2",
    "[closed-against-own-note] skipped: scanned=0 with_note=0 any_marker=0 flagged(>=medium)=0",
    "[closed-against-own-note] expired: scanned=0 with_note=0 any_marker=0 flagged(>=medium)=0",
    "[closed-against-own-note] superseded: scanned=0 with_note=0 any_marker=0 flagged(>=medium)=0",
    "[closed-against-own-note] TOTAL flagged=2 (report-only — no apply path by design)",
    "  [  high] g-1            completed  title of g-1",
    "           reopened @head: …REOPENED BY ITS OWN CRITERIA - do not re-close on a diagnosis. "
    "iteration-close marked this completed and all t…",
    "  [medium] g-3            completed  title of g-3",
    "           remains-open @head: …This item remains open until the PR merges.…",
]) + "\n"


def test_undispositioned_text_output_is_byte_identical_to_the_pre_change_golden(
        monkeypatch, capsys):
    rc, out, err = _run(monkeypatch, capsys, _population(), "--min-confidence", "medium")
    assert (rc, err) == (0, "")
    assert out == GOLDEN_MEDIUM


def test_undispositioned_json_rows_carry_only_the_uniform_additive_keys(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "low", "--json")
    d = json.loads(out)
    assert d["flagged_total"] == 3 and d["novel"] == 3 and d["adjudicated"] == 0
    assert d["known_goals"] == [] and d["apply_path"] is None
    for r in d["flagged"]:
        assert r["adjudicated"] == {} and r["known"] is False and r["novel"] is True


def test_there_is_no_apply_path(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["closed-against-own-note-check.py", "--apply"])
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 2          # argparse: unrecognized argument


# --- the CLI: a settled flag stays reported and leaves only the novel count --------------

def test_a_settled_flag_stays_reported_tagged_and_counted(monkeypatch, capsys):
    pop = _population()
    pop["completed"][0]["closure_stands"] = {label: WHY for label in INCIDENT_LABELS}
    _, out, err = _run(monkeypatch, capsys, pop, "--min-confidence", "medium")
    lines = out.splitlines()
    assert err == ""
    assert "TOTAL flagged=2 " in out                       # nothing hidden
    assert ("[closed-against-own-note] novel=1 adjudicated=1 (adjudicated rows stay listed "
            "and counted in flagged; they leave only novel)") in lines
    row = next(ln for ln in lines if ln.startswith("  [  high] g-1"))
    assert row.endswith(" [adjudicated: criteria-unmet do-not-close reopened]")
    for label in INCIDENT_LABELS:
        assert f"           closure stands ({label}): {WHY}" in lines
    assert out.index("g-3") < out.index("g-1  ")           # novel row listed first


def test_settled_rows_sort_after_novel_ones_and_never_crowd_them_out_of_the_limit(
        monkeypatch, capsys):
    pop = _population()
    pop["completed"][0]["closure_stands"] = {label: WHY for label in INCIDENT_LABELS}
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "medium",
                     "--limit", "1", "--json")
    d = json.loads(out)
    assert [r["goal_id"] for r in d["flagged"]] == ["g-3"]
    assert d["truncated"] == 1 and d["flagged_total"] == 2
    assert d["novel"] + d["adjudicated"] == d["flagged_total"]


def test_partial_coverage_is_judged_against_the_tier_asked_for(monkeypatch, capsys):
    pop = {"completed": [_goal("g-1", outcome_note=TIER_NOTE,
                               closure_stands={"reopened": WHY})]}
    # medium: the uncovered remainder (a QUOTED marker) scores low -> the row is settled.
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "medium", "--json")
    d = json.loads(out)
    assert (d["novel"], d["adjudicated"]) == (0, 1)
    # low: the same remainder now reaches the tier -> the row still needs a reader.
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "low")
    assert "[partly adjudicated: reopened]" in out
    assert "novel=" not in out          # no settled rows at this tier -> summary line gated off


def test_a_flag_after_a_settled_one_in_the_same_run_is_still_novel(monkeypatch, capsys):
    pop = _population()
    pop["completed"][0]["closure_stands"] = {label: WHY for label in INCIDENT_LABELS}
    _, out, _ = _run(monkeypatch, capsys, pop, "--min-confidence", "medium", "--json")
    by_id = {r["goal_id"]: r for r in json.loads(out)["flagged"]}
    assert by_id["g-1"]["novel"] is False and by_id["g-3"]["novel"] is True


# --- the CLI: --known ---------------------------------------------------------------------

def test_known_normalises_ids_and_keeps_the_row_listed(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "medium",
                     "--known", " G-1 ,, nonexistent ")
    row = next(ln for ln in out.splitlines() if ln.startswith("  [  high] g-1"))
    assert row.endswith(" [known]")
    assert "[closed-against-own-note] novel=1 adjudicated=1 " in out
    _, jout, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "medium",
                      "--known", " G-1 ,, nonexistent ", "--json")
    assert json.loads(jout)["known_goals"] == ["g-1", "nonexistent"]


def test_known_that_matches_nothing_still_prints_the_summary(monkeypatch, capsys):
    _, out, _ = _run(monkeypatch, capsys, _population(), "--min-confidence", "medium",
                     "--known", "nonexistent")
    assert "[closed-against-own-note] novel=2 adjudicated=0 " in out


# --- the CLI: an adjudication that did not take is named on stderr -----------------------

@pytest.mark.parametrize("raw", ["reopened", ["reopened"], {"bogus-label": WHY},
                                 {"reopened": ""}])
def test_an_unusable_disposition_warns_and_leaves_the_flag_novel(monkeypatch, capsys, raw):
    pop = _population()
    pop["completed"][0]["closure_stands"] = raw
    _, out, err = _run(monkeypatch, capsys, pop, "--min-confidence", "medium", "--json")
    d = json.loads(out)
    assert (d["novel"], d["adjudicated"]) == (2, 0)
    assert err.startswith("[closed-against-own-note] WARN g-1: closure_stands"), err
