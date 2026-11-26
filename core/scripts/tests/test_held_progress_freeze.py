"""A note written after the held-progress warning does not restart the count.

WHAT BROKE: the warning told a stuck worker Body to "write one line of what you did and
what is next into it now", and any write moved the record's last_modified, which was the
count's base. A Body that cannot move its goal still complies, so the count restarted and
the hand-back came six compactions later. Measured 2026-11-24 on the six hand-backs since
the trial began (transcript metadata and goal records): a write followed a warning in three
of them, and those three held their goals 7.7 h, 8.9 h and 13.8 h past the first warning's
hand-back point with no close or release. zc-08 on g-370-11943 wrote "resumed post-compaction,
last actions: reads" 14 minutes after its second warning and was handed back 8.9 h later.

THE FIX: the base is frozen at this claim's first warning (held_progress.check). Before any
warning a write still restarts the count, exactly as before; a marker written for another
claim of the goal (a different claimed_at) is ignored; an unreadable marker falls back to
the record's last change, which is the behaviour before the fix. All of it only with the
freeze trial on (held_progress.FREEZE_TRIAL_FILENAME in the agent's state dir); without it
every answer and every wording is the one before the fix.

Daemon-safe: no daemon, no store, no subprocess. Timestamps are relative to now (guard-566).

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_held_progress_freeze.py -q
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import held_progress as hp  # noqa: E402

GOAL, CLAIMED = "g-900-07", "2026-01-01T00:00:00"


def _at(hours_before):
    t = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_before)
    return t.strftime("%Y-%m-%dT%H:%M:%S")


def _log(sess, *hours_before):
    for h in hours_before:
        hp.record_compaction(sess, _at(h))


def _marker(sess):
    path = sess / hp.FREEZE_FILENAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_a_note_after_the_first_warning_does_not_restart_the_count(tmp_path):
    base = _at(8)
    _log(tmp_path, 7, 6, 5, 4)
    word, n, _hours, since = hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True)
    assert (word, n, since) == ("warn", 4, base)
    assert _marker(tmp_path)[GOAL]["since"] == base

    note = _at(3.5)  # the Body complies with the warning: the record changes
    _log(tmp_path, 3, 2)
    word, n, hours, since = hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso(), True)
    assert (word, n, since) == ("handback", 6, base), "counted from the frozen base"
    assert hours >= hp.HANDBACK_MIN_HOURS
    # positive control: the pre-fix count from the record's last change
    assert hp.verdict(hp.compactions_since(tmp_path, note), hp.hours_since(note, hp.now_iso())) == "ok"


def test_before_any_warning_a_write_still_restarts_the_count(tmp_path):
    _log(tmp_path, 7, 6, 5)
    word, n, _h, _s = hp.check(tmp_path, GOAL, CLAIMED, _at(8), hp.now_iso(), True)
    assert (word, n) == ("ok", 3)
    assert _marker(tmp_path) is None, "nothing is frozen below the warning count"
    note = _at(4.5)
    _log(tmp_path, 4, 3, 2)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso(), True)
    assert (word, n, since) == ("ok", 3, note)


def test_a_marker_for_another_claim_of_the_goal_is_ignored(tmp_path):
    (tmp_path / hp.FREEZE_FILENAME).write_text(json.dumps(
        {GOAL: {"since": _at(30), "claimed_at": "2025-12-31T00:00:00", "at": _at(29)}}), encoding="utf-8")
    note = _at(2)
    _log(tmp_path, 25, 20, 15, 10, 5, 1)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso(), True)
    assert (word, n, since) == ("ok", 1, note)


def test_an_unreadable_marker_falls_back_to_the_last_change_and_is_rewritten(tmp_path):
    (tmp_path / hp.FREEZE_FILENAME).write_text("not json", encoding="utf-8")
    base = _at(8)
    _log(tmp_path, 7, 6, 5, 4)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True)
    assert (word, n, since) == ("warn", 4, base)
    assert _marker(tmp_path)[GOAL] == {"since": base, "claimed_at": CLAIMED, "at": _marker(tmp_path)[GOAL]["at"]}


def test_the_first_frozen_base_is_kept(tmp_path):
    first = _at(9)
    _log(tmp_path, 8, 7, 6, 5)
    assert hp.check(tmp_path, GOAL, CLAIMED, first, hp.now_iso(), True)[0] == "warn"
    later = _at(4.5)
    _log(tmp_path, 4)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, later, hp.now_iso(), True)
    assert (word, n, since) == ("warn", 5, first)
    assert _marker(tmp_path)[GOAL]["since"] == first


def test_an_unparseable_base_is_unknown_and_freezes_nothing(tmp_path):
    _log(tmp_path, 3, 2, 1, 0.5)
    assert hp.check(tmp_path, GOAL, CLAIMED, None, hp.now_iso(), True)[0] == "ok"
    assert _marker(tmp_path) is None


def test_a_marker_write_that_fails_keeps_the_answer(tmp_path):
    (tmp_path / hp.FREEZE_FILENAME).mkdir()  # the marker path is a directory: writes fail
    base = _at(8)
    _log(tmp_path, 7, 6, 5, 4)
    assert hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True)[:2] == ("warn", 4)


def test_the_warning_says_a_note_does_not_stop_the_hand_back():
    text = hp.warning(GOAL, "world", 4, 5.0, _at(5), frozen=True)
    assert text.startswith(f"PROGRESS CHECK: {GOAL}, which this session holds")
    assert "through 4 compactions" in text and f"At {hp.HANDBACK_AFTER} compactions" in text
    assert "does not restart" in text
    assert f"goal-field-append.sh --source world {GOAL} progress_note" in text, "the note for the next holder stays"
    assert "aspirations-release.sh" in text and "guard-6678" in text


def test_the_frozen_note_marker_is_this_warnings_own():
    """goal-field-append keeps one note per marker: a present [appended:<marker>] line makes a
    later append with that marker a no-op that still reports ok. With the fixed marker
    `progress`, every note after the first on a goal was dropped (11 open goals already held
    [appended:progress] on 2026-11-24), so the next holder never got it. The frozen warning's
    marker is unique to its base and its count, and the same on a retry of that warning."""
    def marker(text):
        return text.split(f"{GOAL} progress_note ", 1)[1].split(" ", 1)[0]
    base = _at(5)
    four = marker(hp.warning(GOAL, "world", 4, 5.0, base, frozen=True))
    assert four == marker(hp.warning(GOAL, "world", 4, 5.3, base, frozen=True)), "a retry reuses it"
    five = marker(hp.warning(GOAL, "world", 5, 6.0, base, frozen=True))
    other_claim = marker(hp.warning(GOAL, "world", 4, 5.0, _at(9), frozen=True))
    assert len({four, five, other_claim}) == 3, "a later warning or another claim gets its own"
    assert four != "progress" and "\n" not in four and not four.startswith("[appended:")
    # the wording without the freeze carries the same marker (2026-11-25: 6 of 18 appends in a
    # day reused its fixed `progress`); test_held_progress.py pins that wording on its own
    assert marker(hp.warning(GOAL, "world", 4, 5.0, base)) == four


# --- the freeze trial is off: the answer before the freeze, unchanged -------------------


def test_without_the_freeze_trial_a_note_after_a_warning_still_restarts_the_count(tmp_path):
    base = _at(8)
    _log(tmp_path, 7, 6, 5, 4)
    assert hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso())[:2] == ("warn", 4)
    note = _at(3.5)
    _log(tmp_path, 3, 2)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso())
    assert (word, n, since) == ("ok", 2, note)
    assert _marker(tmp_path) is None, "nothing is written with the trial off"


def test_without_the_freeze_trial_a_marker_is_not_read(tmp_path):
    base = _at(8)
    (tmp_path / hp.FREEZE_FILENAME).write_text(json.dumps(
        {GOAL: {"since": base, "claimed_at": CLAIMED, "at": _at(5)}}), encoding="utf-8")
    note = _at(3.5)
    _log(tmp_path, 7, 6, 5, 4, 3, 2)
    assert hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso())[:2] == ("ok", 2)


def test_the_freeze_trial_is_a_file_in_the_agent_state_dir(tmp_path):
    assert hp.freeze_on(tmp_path) is False and hp.freeze_on(None) is False
    (tmp_path / hp.FREEZE_TRIAL_FILENAME).write_text("", encoding="utf-8")
    assert hp.freeze_on(tmp_path) is True


def test_without_the_freeze_trial_the_warning_keeps_its_old_words():
    text = hp.warning(GOAL, "world", 4, 5.0, _at(5))
    assert "Write one line of what you did and what is next into it now" in text
    assert "does not restart" not in text
