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
