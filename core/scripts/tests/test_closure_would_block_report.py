"""Pins closure-would-block-report.py (): the rate the enforcement decision reads.

The report is the only consumer of the observer's rows, so a wrong join here is a
wrong enforcement decision downstream. What it must get right:

  * the headline rate counts HOLDER closes only. Sweeps close foreign goals by
    design, and counting them would justify enforcing against work no agent did;
  * a close the real gate judged (a closure-evidence-gate firing for the same goal
    shortly before it) is GATED and does not enter the ungated rate;
  * outcome_class is joined from the stamp row that follows the close;
  * an empty window is NO-DATA, never a clean zero.

Fixtures write a tmp meta dir (a legacy store plus a dated segment, the shape
_gate_log.firings_paths reads) so no live firing is touched.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _gate_log  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "closure_would_block_report", CORE_SCRIPTS / "closure-would-block-report.py")
rpt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rpt)

NOW = datetime(2026, 11, 1, 12, 0, 0)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _h(goal_id):
    return _gate_log._hash_payload({"goal_id": goal_id})


def close_row(at, goal_id, *, path="update_goal", population="holder", would_block=False,
              no_table=False, has_outcomes=True, recurring=False, role="", hypothesis=False,
              origin_kind="", note_chars=None):
    row = {"schema_version": 1, "ts": iso(at), "gate_id": "closure-would-block",
           "decision": "pass", "payload_hash": _h(goal_id),
           "extra": {"event": "close", "closure_path": path, "population": population,
                     "would_block": would_block, "no_table": no_table,
                     "has_outcomes": has_outcomes, "recurring": recurring,
                     "closer_role": role, "hypothesis_goal": hypothesis,
                     "origin_kind": origin_kind}}
    if note_chars is not None:
        row["extra"]["note_chars"] = note_chars
    return row


def gate_row(at, goal_id, decision="pass"):
    return {"schema_version": 1, "ts": iso(at), "gate_id": "closure-evidence-gate",
            "decision": decision, "payload_hash": _h(goal_id)}


def stamp_row(at, goal_id, cls):
    return {"schema_version": 1, "ts": iso(at), "gate_id": "closure-would-block",
            "decision": "noop", "payload_hash": _h(goal_id),
            "extra": {"event": "outcome_class", "outcome_class": cls}}


def write_meta(tmp_path, *rows, split=True):
    """Half the rows in the legacy store, half in a dated segment: both are the store."""
    meta = tmp_path / "meta"
    meta.mkdir()
    legacy, segment = [], []
    for i, r in enumerate(rows):
        (legacy if (not split or i % 2 == 0) else segment).append(json.dumps(r))
    (meta / "gate-firings.jsonl").write_text("\n".join(legacy) + "\n", encoding="utf-8")
    if segment:
        (meta / "gate-firings-2026-10-31.jsonl").write_text("\n".join(segment) + "\n", encoding="utf-8")
    return meta


def report(tmp_path, *rows, days=30, split=True):
    meta = write_meta(tmp_path, *rows, split=split)
    loaded, malformed = rpt.read_rows(meta, NOW - timedelta(days=days) - rpt.GATE_LOOKBACK)
    return rpt.build_report(loaded, window_start=NOW - timedelta(days=days), now=NOW,
                            malformed=malformed)


T = NOW - timedelta(hours=10)


# ── the headline counts holders only ─────────────────────────────────────────

def test_sweeps_and_unattributed_closes_are_listed_but_never_enter_the_rate(tmp_path):
    rep = report(
        tmp_path,
        close_row(T, "g-001-01", would_block=True, no_table=True),                     # holder, ungated, blocked
        close_row(T, "g-001-02"),                                                      # holder, ungated, fine
        close_row(T, "g-001-03", population="non_holder", would_block=True, no_table=True),
        close_row(T, "g-001-04", population="non_holder", would_block=True, no_table=True),
        close_row(T, "g-001-05", population="unattributed", would_block=True, no_table=True))
    h = rep["holder"]
    assert (h["closes"], h["ungated"], h["would_block_ungated"]) == (2, 2, 1)
    assert h["rate_ungated"] == 0.5
    # Control: the excluded closes are visible, so the exclusion is a choice and not a loss.
    assert rep["populations"] == {"update_goal/holder": 2, "update_goal/non_holder": 2,
                                  "update_goal/unattributed": 1}


def test_control_the_same_rows_as_holders_would_have_moved_the_rate(tmp_path):
    rows = [close_row(T, f"g-002-0{i}", population="holder", would_block=True, no_table=True)
            for i in range(1, 5)] + [close_row(T, "g-002-09")]
    assert report(tmp_path, *rows)["holder"]["rate_ungated"] == 0.8


# ── gated vs ungated ─────────────────────────────────────────────────────────

def test_a_close_the_real_gate_judged_beforehand_is_gated_and_leaves_the_ungated_rate(tmp_path):
    rep = report(
        tmp_path,
        gate_row(T - timedelta(minutes=20), "g-003-01"),
        close_row(T, "g-003-01", would_block=True, no_table=True),     # --summary-only close: note lands later
        close_row(T, "g-003-02", would_block=True, no_table=True))     # nothing judged this one
    h = rep["holder"]
    assert (h["closes"], h["gated"], h["ungated"], h["would_block_ungated"]) == (2, 1, 1, 1)
    assert h["would_block_gated"] == 1 and rep["gated_sanity"]["gated_would_block"] == 1
    assert rep["gated_sanity"]["real_decisions"] == {"pass": 1}


@pytest.mark.parametrize("gate_offset, gated", [
    (timedelta(hours=-3), True),
    (timedelta(hours=-5, minutes=-59), True),
    (timedelta(hours=-7), False),      # older than the lookback
    (timedelta(minutes=5), False),     # AFTER the close: it judged a different close
])
def test_the_gate_join_is_bounded_in_time_and_in_direction(tmp_path, gate_offset, gated):
    rep = report(tmp_path, gate_row(T + gate_offset, "g-004-01"), close_row(T, "g-004-01"))
    assert rep["holder"]["gated"] == (1 if gated else 0)


def test_a_gate_firing_for_another_goal_does_not_gate_this_close(tmp_path):
    rep = report(tmp_path, gate_row(T - timedelta(minutes=5), "g-004-99"), close_row(T, "g-004-02"))
    assert rep["holder"]["gated"] == 0


# ── a firing that judged nothing does not gate the close (guard-4178) ────────

@pytest.mark.parametrize("decision, judged", [
    ("pass", True), ("block", True), ("override", True),
    ("noop", False), ("fail_open", False),      # nothing to evidence / the gate faulted open
])
def test_only_a_firing_that_judged_the_close_gates_it(tmp_path, decision, judged):
    rep = report(tmp_path, gate_row(T - timedelta(minutes=5), "g-014-01", decision),
                 close_row(T, "g-014-01", would_block=True, no_table=True))
    h = rep["holder"]
    assert (h["gated"], h["ungated"]) == ((1, 0) if judged else (0, 1))
    assert h["would_block_ungated"] == (0 if judged else 1)


def test_a_recurring_close_the_gate_noopped_on_is_in_the_ungated_rate(tmp_path):
    """The real gate no-ops every recurring close (it closes through complete-by), so a firing
    exists and nothing was judged (g-115-5159). Measured 2026-11-08 with this report, --days 30
    (g-115-5159): 512 of 988 holder closes. Counting them as judged put the headline UNGATED
    count at 1 while 138 of the 437 unjudged closes with outcomes would have been refused."""
    rows = []
    for i in (1, 2, 3):
        rows += [gate_row(T - timedelta(minutes=2), f"g-015-0{i}", "noop"),
                 close_row(T, f"g-015-0{i}", path="complete_by", recurring=True,
                           would_block=(i != 3), no_table=(i != 3))]
    rows += [gate_row(T - timedelta(minutes=2), "g-015-04", "pass"), close_row(T, "g-015-04"),
             close_row(T, "g-015-05", has_outcomes=False)]                 # no firing at all
    rep = report(tmp_path, *rows)
    h = rep["holder"]
    assert (h["closes"], h["gated"], h["ungated"], h["ungated_with_outcomes"]) == (5, 1, 4, 3)
    assert h["would_block_ungated"] == 2 and h["rate_ungated_with_outcomes"] == round(2 / 3, 3)
    assert rep["by_path"]["complete_by"]["gated"] == 0
    # guard-4178: the not-applicable outcome is its own field, never folded into the judged count.
    san = rep["gated_sanity"]
    assert san["unjudged_by"] == {"noop": 3, "no_firing": 1}
    assert san["real_decisions"] == {"pass": 1}


def test_the_empty_note_skew_is_split_out_of_the_judged_would_block(tmp_path):
    rep = report(
        tmp_path,
        gate_row(T - timedelta(minutes=2), "g-017-01"),
        close_row(T, "g-017-01", would_block=True, no_table=True, note_chars=0),      # the note lands later
        gate_row(T - timedelta(minutes=2), "g-017-02"),
        close_row(T, "g-017-02", would_block=True, no_table=False, note_chars=900),   # a real table defect
        gate_row(T - timedelta(minutes=2), "g-017-03"),
        close_row(T, "g-017-03", would_block=True, no_table=True))                   # an older row, no note_chars
    san = rep["gated_sanity"]
    assert san["gated_would_block"] == 3
    assert san["gated_would_block_empty_note"] == 1, "a row that never recorded note_chars is unknown, not empty"


# ── outcome_class and the other dimensions ───────────────────────────────────

def test_outcome_class_is_joined_from_the_stamp_that_follows_the_close(tmp_path):
    rep = report(
        tmp_path,
        close_row(T, "g-005-01", would_block=True, no_table=True),
        stamp_row(T + timedelta(seconds=30), "g-005-01", "deep"),
        close_row(T, "g-005-02", would_block=True, no_table=True),                      # never stamped
        close_row(T, "g-005-03"),
        stamp_row(T + timedelta(hours=3), "g-005-03", "routine"))                      # too late to be this close's
    by = rep["by_outcome_class"]
    assert by["deep"]["would_block_ungated"] == 1
    assert by["unstamped"]["closes"] == 2
    assert "routine" not in by


def test_a_stamp_before_the_close_is_not_this_closes_stamp(tmp_path):
    rep = report(tmp_path, stamp_row(T - timedelta(minutes=1), "g-005-04", "deep"), close_row(T, "g-005-04"))
    assert list(rep["by_outcome_class"]) == ["unstamped"]


def test_breakdowns_by_path_verification_role_kind_and_origin(tmp_path):
    rep = report(
        tmp_path,
        close_row(T, "g-006-01", path="update_goal", would_block=True, no_table=True, role="worker",
                  hypothesis=True, origin_kind="pending_question"),
        close_row(T, "g-006-02", path="complete_by", recurring=True, has_outcomes=False),
        close_row(T, "g-006-03", path="complete_by", recurring=True, would_block=True, no_table=True))
    assert set(rep["by_path"]) == {"update_goal", "complete_by"}
    assert rep["by_path"]["complete_by"]["closes"] == 2
    assert rep["by_has_outcomes"]["no_outcomes"]["closes"] == 1
    assert rep["by_has_outcomes"]["with_outcomes"]["would_block_ungated"] == 2
    assert rep["by_closer_role"]["worker"]["closes"] == 1
    assert rep["by_hypothesis_goal"]["hypothesis"]["would_block_ungated"] == 1
    assert rep["by_origin_kind"]["pending_question"]["closes"] == 1
    # The rate comparable to the 73 percent fear divides by closes that HAVE outcomes.
    cb = rep["by_path"]["complete_by"]
    assert (cb["ungated"], cb["ungated_with_outcomes"]) == (2, 1)
    assert (cb["rate_ungated"], cb["rate_ungated_with_outcomes"]) == (0.5, 1.0)


# ── the window and the store ─────────────────────────────────────────────────

def test_a_close_outside_the_window_is_not_counted(tmp_path):
    old = NOW - timedelta(days=40)
    rep = report(tmp_path, close_row(old, "g-007-01", would_block=True), close_row(T, "g-007-02"), days=30)
    assert rep["rows"]["close"] == 1


def test_both_the_legacy_store_and_a_dated_segment_are_read(tmp_path):
    rows = [close_row(T, f"g-008-0{i}") for i in range(1, 5)]
    assert report(tmp_path, *rows, split=True)["rows"]["close"] == 4


def test_observer_faults_are_counted_not_dropped(tmp_path):
    fault = {"schema_version": 1, "ts": iso(T), "gate_id": "closure-would-block",
             "decision": "fail_open", "gate_error": "RuntimeError: boom"}
    rep = report(tmp_path, close_row(T, "g-009-01"), fault)
    assert rep["rows"]["fail_open"] == 1 and rep["rows"]["close"] == 1


def test_unrelated_gate_rows_are_ignored(tmp_path):
    other = {"schema_version": 1, "ts": iso(T), "gate_id": "closure-something-else",
             "decision": "pass", "payload_hash": _h("g-010-01")}
    assert report(tmp_path, other)["rows"] == {"close": 0, "fail_open": 0, "real_gate": 0, "malformed": 0}


# ── the CLI ──────────────────────────────────────────────────────────────────

def test_an_empty_window_is_no_data_and_exit_3_never_a_clean_rate(tmp_path, capsys):
    meta = write_meta(tmp_path, gate_row(T, "g-011-01"))
    rc = rpt.main(["--meta-dir", str(meta), "--now", iso(NOW)])
    cap = capsys.readouterr()
    assert rc == rpt.EXIT_NO_DATA == 3
    assert "NO-DATA" in cap.err and "recycled" in cap.err
    assert "1 real-gate firing" in cap.out, "control: the store WAS read; it just holds no close rows"


def test_malformed_rows_are_counted_and_warned_and_do_not_stop_the_report(tmp_path, capsys):
    meta = write_meta(tmp_path, close_row(T, "g-012-01"), split=False)
    with open(meta / "gate-firings.jsonl", "a", encoding="utf-8") as f:
        f.write('{"gate_id": "closure-would-block", torn line\n')
    rc = rpt.main(["--meta-dir", str(meta), "--now", iso(NOW), "--output", "json"])
    cap = capsys.readouterr()
    assert rc == 0
    assert "malformed" in cap.err
    assert json.loads(cap.out)["rows"]["malformed"] == 1


def test_json_output_carries_the_same_numbers_as_the_text(tmp_path, capsys):
    meta = write_meta(tmp_path, close_row(T, "g-013-01", would_block=True, no_table=True),
                      close_row(T, "g-013-02"))
    assert rpt.main(["--meta-dir", str(meta), "--now", iso(NOW), "--output", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["holder"]["closes"] == 2 and data["holder"]["rate_ungated"] == 0.5
    assert rpt.main(["--meta-dir", str(meta), "--now", iso(NOW)]) == 0
    text = capsys.readouterr().out
    assert "HOLDER CLOSES: 2" in text and "UNGATED: 2" in text


def test_the_text_says_what_ungated_is_made_of(tmp_path, capsys):
    meta = write_meta(tmp_path, gate_row(T - timedelta(minutes=2), "g-018-01", "noop"),
                      close_row(T, "g-018-01", path="complete_by", recurring=True,
                                would_block=True, no_table=True, note_chars=0))
    assert rpt.main(["--meta-dir", str(meta), "--now", iso(NOW)]) == 0
    text = capsys.readouterr().out
    assert "UNGATED: 1" in text and "the gate's own firing was: noop 1" in text
    assert "sanity: judged closes the structural verdict would refuse: 0" in text


# ── the join key is a contract with the real gate ────────────────────────────

def test_the_real_gate_logs_the_payload_shape_the_join_hashes():
    """The join is payload_hash equality. If closure-evidence-gate.py ever changes its payload
    from {"goal_id": ...}, every close reads as ungated and the rate silently inflates."""
    src = (CORE_SCRIPTS / "closure-evidence-gate.py").read_text(encoding="utf-8")
    assert 'payload={"goal_id": goal_id}' in src
    assert rpt.REAL_GATE_ID == "closure-evidence-gate"
    assert _h("g-000-00") == _gate_log._hash_payload({"goal_id": "g-000-00"})


def test_the_gate_still_calls_nothing_to_evidence_a_noop():
    """NOT_A_JUDGMENT rests on the gate's decision vocabulary. If evaluate() renames "noop",
    every recurring close would read as judged again and the ungated rate would silently collapse."""
    src = (CORE_SCRIPTS / "gates" / "closure_evidence.py").read_text(encoding="utf-8")
    assert src.count('"decision": "noop"') >= 2      # a recurring goal, and no verification outcomes
    assert "noop" in rpt.NOT_A_JUDGMENT


def test_not_a_judgment_names_only_decisions_the_store_can_hold():
    """The store holds _gate_log's vocabulary, not the words a gate emits: the gate's own "error"
    is not a valid decision, so _gate_log stores it as "fail_open". A member the store can never
    hold gates nothing, and the live store read 92 fail_open firings in 30 days (g-115-5159,
    2026-11-08)."""
    assert set(rpt.NOT_A_JUDGMENT) <= set(_gate_log._VALID_DECISIONS)
    assert "error" not in _gate_log._VALID_DECISIONS and "fail_open" in rpt.NOT_A_JUDGMENT
    gate = (CORE_SCRIPTS / "closure-evidence-gate.py").read_text(encoding="utf-8")
    assert '_emit("error"' in gate, "the gate still emits error, which is what lands as fail_open"


def test_the_daemon_logs_the_same_payload_shape():
    daemon = (CORE_SCRIPTS.parent.parent / "mind_api" / "src" / "endpoints" / "aspirations_write.py")
    src = daemon.read_text(encoding="utf-8")
    start = src.index("def _cwb_record(")
    assert 'payload={"goal_id": goal_id}' in src[start:start + 1400]


# --- the game-character loop's closes ---------------------------------------------------------
#
# That loop claims nothing, so every close it makes is unattributed and stays out of the holder
# rate. Its record sends X-Mind-Body-Role: character on complete-by, and the report counts those
# closes in their own block: the share of game goals recorded done with no body-log proof (or proven on a goal
# whose several outcomes one entry cannot prove).

def _character_rows(at):
    return [
        # proven: the evidence row passed
        close_row(at, "g-001-01", path="complete_by", population="unattributed", role="character"),
        # recorded done on the Mind's word: no table
        close_row(at, "g-001-02", path="complete_by", population="unattributed", role="character",
                  would_block=True, no_table=True),
        close_row(at, "g-001-03", path="complete_by", population="unattributed", role="character",
                  would_block=True, no_table=True, recurring=True),
        # a goal with no verification outcomes: nothing to evidence, not in the rate
        close_row(at, "g-001-04", path="complete_by", population="unattributed", role="character",
                  has_outcomes=False),
        # another closer's close: never in the character block
        close_row(at, "g-002-01", path="complete_by", population="unattributed", role="worker",
                  would_block=True, no_table=True),
    ]


def test_the_character_loops_closes_are_counted_in_their_own_block(tmp_path):
    rep = report(tmp_path, *_character_rows(NOW - timedelta(hours=1)))
    assert rep["character"] == {"closes": 4, "with_outcomes": 3, "would_block": 2, "no_table": 2,
                                "populations": {"unattributed": 4},
                                "rate_would_block_with_outcomes": 0.667}
    # they are unattributed, so the holder rate never saw them
    assert rep["holder"]["closes"] == 0


def test_a_window_with_no_character_close_has_no_character_rate(tmp_path):
    rep = report(tmp_path, close_row(NOW - timedelta(hours=1), "g-002-01", role="worker"))
    assert rep["character"]["closes"] == 0 and rep["character"]["rate_would_block_with_outcomes"] is None


def test_the_text_and_json_carry_the_character_block(tmp_path, capsys):
    meta = write_meta(tmp_path, *_character_rows(NOW - timedelta(hours=1)))
    assert rpt.main(["--meta-dir", str(meta), "--now", iso(NOW)]) == 0
    text = capsys.readouterr().out
    assert "CHARACTER LOOP CLOSES (closer_role character; the game loop claims nothing" in text
    assert "with verification outcomes: 3" in text
    assert ("would-block among them: 2 = 67% (done with no body-log proof, or proven on a goal with several outcomes); 2 of them had NO table") in text
    assert rpt.main(["--meta-dir", str(meta), "--now", iso(NOW), "--output", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["character"]["would_block"] == 2


def test_the_character_role_is_the_one_the_game_loop_sends():
    spec = importlib.util.spec_from_file_location("character_loop_for_role", CORE_SCRIPTS / "character-loop.py")
    loop = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loop)
    assert rpt.CHARACTER_ROLE == loop.CLOSER_ROLE == "character"
