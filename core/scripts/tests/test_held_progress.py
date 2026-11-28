#!/usr/bin/env python3
"""Pins for held_progress.py, the held-goal progress check's shared half (2026-11-21).

A worker Body that compacts again and again while the record of the goal it holds stays
unchanged hands that goal back. The post-compaction banner logs each compaction and the
select walk counts the ones after the record's last change. These pins hold the count,
the thresholds and the box's hand-back ledger; the banner and the walk are pinned
through their own entry points in test_postcompact_restore_worker_banner.py and
test_worker_select_walk.py (8c).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import held_progress as hp  # noqa: E402

NOW = "2026-11-21T18:00:00"


def _at(hours_before):
    t = datetime.fromisoformat(NOW) - timedelta(hours=hours_before)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def test_only_compactions_after_the_last_change_count(tmp_path):
    for h in (6, 4.5, 4, 3.5):
        hp.record_compaction(tmp_path, _at(h))
    assert hp.compactions_since(tmp_path, _at(5)) == 3, "the one before the change is not counted"
    assert hp.compactions_since(tmp_path, _at(1)) == 0
    assert hp.compactions_since(tmp_path, _at(7)) == 4


def test_no_log_is_no_compaction_and_an_unreadable_change_time_is_unknown(tmp_path):
    assert hp.compactions_since(tmp_path, _at(5)) == 0
    assert hp.compactions_since(tmp_path, None) is None
    assert hp.compactions_since(tmp_path, "not a time") is None


def test_a_malformed_line_is_skipped_not_counted(tmp_path):
    hp.record_compaction(tmp_path, _at(2))
    with open(tmp_path / hp.COMPACTIONS_FILENAME, "a", encoding="utf-8") as fh:
        fh.write("not json\n" + json.dumps({"at": "garbage"}) + "\n" + json.dumps([1]) + "\n")
    assert hp.compactions_since(tmp_path, _at(5)) == 1


def test_an_aware_timestamp_compares_as_utc(tmp_path):
    hp.record_compaction(tmp_path, _at(2))
    aware = (datetime.fromisoformat(_at(3)).replace(tzinfo=timezone.utc)
             .astimezone(timezone(timedelta(hours=-5))).isoformat())
    assert hp.compactions_since(tmp_path, aware) == 1
    assert hp.hours_since(aware, NOW) == pytest.approx(3.0)


@pytest.mark.parametrize("n, hours, word", [
    (3, 20.0, "ok"),
    (hp.WARN_AFTER, 0.5, "warn"),
    (hp.HANDBACK_AFTER, hp.HANDBACK_MIN_HOURS - 0.1, "warn"),
    (hp.HANDBACK_AFTER, hp.HANDBACK_MIN_HOURS, "handback"),
    (14, 12.6, "handback"),
    (None, 9.0, "ok"),
    (9, None, "ok"),
])
def test_the_thresholds(n, hours, word):
    """The measured shape: 38 of 39 closed goals went at most 4 compactions without a
    write; the goals held longest went 12 and 14."""
    assert hp.verdict(n, hours) == word


def test_the_warning_names_the_goal_the_count_and_the_way_out():
    text = hp.warning("g-900-07", "world", 5, 4.25, _at(4.25))
    assert "g-900-07" in text and "5 compactions" in text and "4.2 h" in text
    assert "goal-field-append.sh --source world g-900-07 progress_note" in text
    assert f"At {hp.HANDBACK_AFTER} compactions" in text


def test_the_warning_note_marker_is_this_warnings_own():
    """goal-field-append stores nothing for a marker already on the field and still exits 0.
    The fixed marker `progress` therefore dropped every note after the first on a goal (6 of
    18 appends by worker Bodies in the 24 h to 2026-11-25T13:45 reused it), and a dropped
    note here also fails to restart the hand-back count. Each warning names its own marker:
    the same on a retry, new for a later warning or another base."""
    def marker(text):
        return text.split("g-900-07 progress_note ", 1)[1].split(" ", 1)[0]
    four = marker(hp.warning("g-900-07", "world", 4, 4.0, _at(4)))
    assert four == marker(hp.warning("g-900-07", "world", 4, 4.4, _at(4))), "a retry reuses it"
    five = marker(hp.warning("g-900-07", "world", 5, 5.0, _at(4)))
    moved = marker(hp.warning("g-900-07", "world", 4, 4.0, _at(2)))
    assert len({four, five, moved}) == 3, "a later warning or a new base gets its own"
    assert "progress" not in {four, five, moved}
    assert "\n" not in four and not four.startswith("[appended:")


def test_the_ledger_answers_for_this_box_inside_the_cooldown(tmp_path):
    hp.record_handback(tmp_path, "g-900-01", "box-a", _at(1))
    hp.record_handback(tmp_path, "g-900-02", "box-b", _at(1))
    assert hp.handed_back_here(tmp_path, "box-a", NOW) == {"g-900-01"}
    assert hp.handed_back_here(tmp_path, "box-b", NOW) == {"g-900-02"}
    assert hp.handed_back_here(tmp_path, "", NOW) == set(), "no box name drops nothing"
    later = (datetime.fromisoformat(NOW) + timedelta(hours=hp.COOLDOWN_HOURS)).isoformat()
    assert hp.handed_back_here(tmp_path, "box-a", later) == set(), "it ages out"


def test_a_write_drops_entries_past_the_cooldown(tmp_path):
    hp.record_handback(tmp_path, "g-900-01", "box-a", _at(hp.COOLDOWN_HOURS + 2))
    hp.record_handback(tmp_path, "g-900-02", "box-a", _at(1))
    hp.record_handback(tmp_path, "g-900-03", "box-a", NOW)
    doc = json.loads((tmp_path / hp.HANDBACKS_FILENAME).read_text(encoding="utf-8"))
    assert sorted(doc) == ["g-900-02", "g-900-03"]
    assert doc["g-900-03"] == {"at": NOW, "box": "box-a"}


@pytest.mark.parametrize("body", ["not json", "[1, 2]", json.dumps({"g-900-01": "x"})])
def test_an_unreadable_ledger_is_empty(tmp_path, body):
    (tmp_path / hp.HANDBACKS_FILENAME).write_text(body, encoding="utf-8")
    assert hp.handed_back_here(tmp_path, "box-a", NOW) == set()
    assert hp.handed_back_times(tmp_path, "box-a", NOW) == {}


def test_the_ledger_gives_each_goal_its_hand_back_time(tmp_path):
    hp.record_handback(tmp_path, "g-900-01", "box-a", _at(3))
    hp.record_handback(tmp_path, "g-900-02", "box-a", _at(1))
    hp.record_handback(tmp_path, "g-900-03", "box-b", _at(1))
    assert hp.handed_back_times(tmp_path, "box-a", NOW) == {"g-900-01": _at(3), "g-900-02": _at(1)}
    assert hp.handed_back_here(tmp_path, "box-a", NOW) == {"g-900-01", "g-900-02"}


def test_not_yours_names_each_goal_and_takes_its_steps_off_the_plan():
    """2026-11-24, one worker Body: 60 of 129 calls after a hand-back worked the old goal,
    whose 61 plan steps outlived the release."""
    one = hp.not_yours({"g-900-01": "2026-11-21T17:05:09"})
    assert one.startswith("NOT YOURS ANY MORE: this box handed back g-900-01 (at 17:05Z).")
    assert "Remove its steps from your plan, do not work it" in one and "next holder" in one
    two = hp.not_yours({"g-900-02": "2026-11-21T09:00:00", "g-900-01": "2026-11-21T17:05:09"})
    assert "g-900-01 (at 17:05Z), g-900-02 (at 09:00Z)" in two
    assert "Remove their steps from your plan, do not work them" in two


# --- the content base (2026-11-28): a write that changes nothing does not restart the count ---
# 2026-11-27, one worker Body: it re-sent "status in-progress" on the goal it held 23 times in
# 18 h. Each write moved last_modified, the count started over, never passed 3 of the session's
# 8 compactions, and a goal whose wait had ended a day earlier was never handed back.

REC = {"id": "g-900-01", "status": "in-progress", "progress_note": "unit 1: PR opened"}
CLAIM = "2026-11-21T06:06:58"


def test_the_fingerprint_reads_every_field_but_the_volatile_ones():
    stamped = dict(REC, last_modified=_at(1), amended_fields={"blocked_by": _at(1)})
    assert hp.fingerprint(stamped) == hp.fingerprint(dict(REC, last_modified=_at(9)))
    assert hp.fingerprint(dict(REC, progress_note="unit 1: PR opened; unit 2: merged")) \
        != hp.fingerprint(REC), "a note is a change"
    assert hp.fingerprint(dict(REC, status="pending")) != hp.fingerprint(REC)
    assert hp.fingerprint(None) is None and hp.fingerprint([REC]) is None


def test_a_write_that_changes_nothing_keeps_the_content_base(tmp_path):
    fp = hp.fingerprint(REC)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp, _at(18), NOW) == _at(18)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp, _at(2), NOW) == _at(18), \
        "the same content written again: the base stays where the content last changed"
    moved = hp.fingerprint(dict(REC, progress_note="unit 2: merged"))
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, moved, _at(1), NOW) == _at(1)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, moved, _at(0.5), NOW) == _at(1)


def test_each_site_and_each_claim_keeps_its_own_content_base(tmp_path):
    """The banner reads the local queue and the walk the store: two copies that can differ."""
    fp_local, fp_store = hp.fingerprint(REC), hp.fingerprint(dict(REC, progress_note="newer"))
    assert hp.content_base(tmp_path, "banner", "g-900-01", CLAIM, fp_local, _at(9), NOW) == _at(9)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp_store, _at(8), NOW) == _at(8)
    assert hp.content_base(tmp_path, "banner", "g-900-01", CLAIM, fp_local, _at(3), NOW) == _at(9)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp_store, _at(2), NOW) == _at(8)
    assert hp.content_base(tmp_path, "walk", "g-900-01", "2026-11-21T12:00:00", fp_store, _at(2),
                           NOW) == _at(2), "another claim of the goal starts from its own read"


@pytest.mark.parametrize("fp, changed", [(None, _at(2)), ("abc", "not a time")],
                         ids=["no-fingerprint", "unparseable-change"])
def test_without_a_fingerprint_the_base_is_the_last_write(tmp_path, fp, changed):
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp, changed, NOW) == changed
    assert not (tmp_path / hp.BASES_FILENAME).exists()


@pytest.mark.parametrize("body", ["", "not json", "[1, 2]", '{"walk:g-900-01": "x"}'])
def test_an_unreadable_base_file_falls_back_to_the_last_write(tmp_path, body):
    (tmp_path / hp.BASES_FILENAME).write_text(body, encoding="utf-8")
    fp = hp.fingerprint(REC)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp, _at(5), NOW) == _at(5)
    assert hp.content_base(tmp_path, "walk", "g-900-01", CLAIM, fp, _at(1), NOW) == _at(5)
