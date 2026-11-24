"""worker_execute.py entry brief (): guard-7076's cheap entry path, in code.

A worker reads its goal record whole (worker-loop Phase 2.9). An oversized record costs a
131k-window Body most of its window, and its harness shows an output past 30,000 chars only
as its first 2,000 plus a saved file. Measured 2026-11-23: a Body held a 109,812-char record,
read it 2-3 times a segment, and compacted after 7, 16 and 31 calls. The brief prints the
record whole at or under ENTRY_BRIEF_WHOLE_MAX chars; over it, each long field's start and
END (append-ordered: the END is the current ledger, guard-2043), `verification` whole, the
newest release_negatives, and every skipped span named with the command that prints it.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

GID = "g-900-77"


def _blocks(marker_mid, marker_end, n_blocks=12, block_chars=2_600):
    """An append-ordered note: an original text, then [appended:...] blocks, the middle one
    carrying marker_mid and the last one carrying marker_end."""
    parts = ["original text of the note. " * 40]
    for i in range(n_blocks):
        body = ("filler %02d " % i) * (block_chars // 10)
        if i == n_blocks // 2:
            body = marker_mid + " " + body
        if i == n_blocks - 1:
            body = body + " " + marker_end
        parts.append(f"[appended:block-{i:02d}-20261123]\n{body}")
    return "\n\n".join(parts)


def _big_record():
    return {
        "id": GID, "title": "a long-held goal", "status": "in-progress", "priority": "HIGH",
        "description": "SPEC-START the goal's own text. " + "spec words " * 2_000 + " SPEC-TAIL",
        "progress_note": _blocks("MIDDLE-BLOCK-MARKER", "CURRENT-LEDGER-MARKER"),
        "outcome_note": "banked outcome 1",
        "release_negatives": [{"agent": "alpha", "at": f"2026-11-2{i % 10}T00:00:00",
                               "kind": "other", "reason": f"RELEASE-{i:02d} " + "why " * 120}
                              for i in range(12)],
        "verification": {"outcomes": [f"OUTCOME-TEXT-{i} " + "criterion " * 300
                                      for i in range(5)]},
    }


def _skipped_command(brief, field):
    m = re.search(rf"\.\.\. SKIPPED {field}\[(\d+):(\d+)\].*?Print (?:it|them): (.+)$",
                  brief, re.M)
    assert m, f"no SKIPPED line for {field}"
    return int(m.group(1)), int(m.group(2)), m.group(3)


def test_a_record_at_or_under_the_bound_prints_whole():
    rec = {"id": GID, "title": "small", "progress_note": "x" * 1_000}
    out = we.entry_brief(rec, "world")
    assert json.loads(out) == rec, "at or under the bound, the record is read whole, as before"
    assert "ENTRY BRIEF" not in out


def test_an_oversized_record_prints_each_end_and_skips_the_middle():
    rec = _big_record()
    assert len(json.dumps(rec, ensure_ascii=False)) > we.ENTRY_BRIEF_WHOLE_MAX
    out = we.entry_brief(rec, "world")
    assert out.startswith(f"ENTRY BRIEF {GID}:") and "NOT the whole record" in out
    assert "CURRENT-LEDGER-MARKER" in out, "the END of an append-ordered note is printed"
    assert "MIDDLE-BLOCK-MARKER" not in out, "the middle is skipped, not printed"
    assert "SPEC-START" in out and "SPEC-TAIL" in out, "a long field shows its start and its END"
    assert len(out) <= we.ENTRY_BRIEF_TARGET


def test_verification_prints_whole_and_release_negatives_keep_the_newest():
    out = we.entry_brief(_big_record(), "world")
    for i in range(5):
        assert f"OUTCOME-TEXT-{i}" in out, "every outcome the close is checked against"
    assert "RELEASE-11" in out and "RELEASE-10" in out, "the newest two releases, whole"
    assert "RELEASE-00" not in out, "older releases are skipped and named"
    lo, hi, cmd = _skipped_command(out, "release_negatives")
    assert (lo, hi) == (0, 10) and f"entry-brief {GID} --source world --field release_negatives" in cmd


def test_a_skipped_span_command_prints_exactly_that_span(capsys):
    rec = _big_record()
    lo, hi, cmd = _skipped_command(we.entry_brief(rec, "world"), "progress_note")
    assert f"--field progress_note --range {lo}:{hi}" in cmd
    assert we._print_field_span(rec, "progress_note", f"{lo}:{hi}") == 0
    printed = capsys.readouterr().out
    assert printed.rstrip("\n") == rec["progress_note"][lo:hi]
    assert "MIDDLE-BLOCK-MARKER" in printed, "the skipped span holds what the brief left out"


def test_the_brief_steps_down_until_it_fits():
    rec = _big_record()
    for k in range(2):
        rec[f"note_{k}"] = (f"NOTE-{k} " + "words " * 1_600)
    for step in we.ENTRY_BRIEF_STEPS[:-1]:
        assert len(we._entry_brief_at(rec, GID, 1, "world", *step)) > we.ENTRY_BRIEF_TARGET, \
            "the fixture must overflow every step but the last"
    assert len(we.entry_brief(rec, "world")) <= we.ENTRY_BRIEF_TARGET


def test_field_span_refuses_a_missing_field_and_a_bad_range(capsys):
    rec = _big_record()
    assert we._print_field_span(rec, "no_such_field", "0:5") == 2
    assert we._print_field_span(rec, "progress_note", "five") == 2
    assert we._print_field_span(rec, "release_negatives", "10:") == 0
    assert "RELEASE-11" in capsys.readouterr().out


def test_claim_output_briefs_a_big_response_and_keeps_a_small_one():
    small = json.dumps({"goal": {"id": GID, "status": "in-progress"}})
    assert we._claim_output(small, "world") == small
    big = json.dumps({"goal": _big_record(), "claimed": True})
    out = we._claim_output(big, "world")
    assert "ENTRY BRIEF " + GID in out and "CURRENT-LEDGER-MARKER" in out
    assert 'CLAIM RESPONSE without the record: {"claimed": true}' in out
    assert "MIDDLE-BLOCK-MARKER" not in out
    assert we._claim_output("not json " * 9_000, "world").startswith("not json"), "fails open"


def test_the_entry_brief_command_reads_the_store_record(monkeypatch, capsys):
    rec = _big_record()
    monkeypatch.setattr(we, "_fresh_goal_record", lambda gid, source: rec if gid == GID else {})
    assert we._main(["entry-brief", GID]) == 0
    assert capsys.readouterr().out.startswith(f"ENTRY BRIEF {GID}:")
    assert we._main(["entry-brief", "g-900-00"]) == 3
    assert we._main(["entry-brief", GID, "--field", "outcome_note"]) == 0
    assert capsys.readouterr().out.strip() == "banked outcome 1"
