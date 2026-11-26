"""The held-progress check's time arm: the hours since the count's base count on their own.

WHAT BROKE: the count sees only the main session's compactions, and a worker Body whose work
runs in sub-agents, or in long calls, compacts rarely. Measured 2026-11-25 on one worker Body
(transcript metadata and the goal record): it held its goal 7.1 h, its 4 sub-agents ran 317
tool calls, none wrote to the record, and 3 compactions came after the record's last change,
so no warning and no hand-back could come. held_progress.py has the 48 h fleet measurement.

THE FIX: with the time trial on (held_progress.WALL_TRIAL_FILENAME in the agent's state dir),
held_progress.verdict also warns from WARN_AFTER_HOURS and hands back from
HANDBACK_AFTER_HOURS since the base, however few the compactions. The freeze keys off the
first warning whichever arm raised it. Without the trial every answer and every wording is
the one before the arm. The walk and the banner are pinned through their entry points in
test_worker_select_walk.py and test_postcompact_restore_worker_banner.py.

Daemon-safe: no daemon, no store, no subprocess. Timestamps are relative to now (guard-566).

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_held_progress_wall.py -q
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("n, hours, word", [
    (0, hp.WARN_AFTER_HOURS - 0.1, "ok"),
    (0, hp.WARN_AFTER_HOURS, "warn"),
    (2, hp.HANDBACK_AFTER_HOURS - 0.1, "warn"),
    (0, hp.HANDBACK_AFTER_HOURS, "handback"),
    (3, 6.9, "handback"),  # the 2026-11-25 hold: 3 compactions, 6.9 h since the last write
    (hp.WARN_AFTER, 0.5, "warn"),  # the count's own arms still answer
    (hp.HANDBACK_AFTER, hp.HANDBACK_MIN_HOURS - 0.1, "warn"),
    (hp.HANDBACK_AFTER, hp.HANDBACK_MIN_HOURS, "handback"),
    (None, 9.0, "ok"),
    (0, None, "ok"),
])
def test_the_time_arm_thresholds(n, hours, word):
    assert hp.verdict(n, hours, wall=True) == word


@pytest.mark.parametrize("n, hours", [(0, 20.0), (3, 6.9), (2, 5.0)])
def test_without_the_time_trial_hours_alone_never_warn(n, hours):
    """Positive control: the count alone answers 'ok' for every one of these holds."""
    assert hp.verdict(n, hours) == "ok"


def test_six_hours_unmoved_hand_back_however_few_the_compactions(tmp_path):
    base = _at(6.5)
    _log(tmp_path, 5)
    assert hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True, True)[:2] == ("handback", 1)
    assert _marker(tmp_path)[GOAL]["since"] == base


def test_a_note_after_a_time_warning_does_not_restart_the_hours(tmp_path):
    base = _at(5)
    _log(tmp_path, 4, 2)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True, True)
    assert (word, n, since) == ("warn", 2, base)
    assert _marker(tmp_path)[GOAL]["since"] == base, "the time warning freezes the base too"
    note = _at(0.2)  # the Body complies with the warning: the record changes
    word, _n, hours, since = hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso(), True, True)
    assert (word, since) == ("warn", base) and hours >= 4.9
    # positive control: without the freeze the note restarts the hours
    assert hp.check(tmp_path, GOAL, CLAIMED, note, hp.now_iso(), False, True)[0] == "ok"


def test_without_the_time_trial_check_answers_as_before(tmp_path):
    base = _at(7)
    _log(tmp_path, 6, 4, 1.5)
    word, n, _h, since = hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True)
    assert (word, n, since) == ("ok", 3, base)
    assert _marker(tmp_path) is None, "nothing is frozen below the count's warning"
    # positive control: the same hold with the time trial on is due for a hand-back
    assert hp.check(tmp_path, GOAL, CLAIMED, base, hp.now_iso(), True, True)[0] == "handback"


def test_the_time_trial_is_a_file_in_the_agent_state_dir(tmp_path):
    assert hp.wall_on(tmp_path) is False and hp.wall_on(None) is False
    (tmp_path / hp.WALL_TRIAL_FILENAME).write_text("", encoding="utf-8")
    assert hp.wall_on(tmp_path) is True
    assert hp.freeze_on(tmp_path) is False, "its own file, not the freeze trial's"


@pytest.mark.parametrize("frozen, word", [(False, "since"), (True, "from")])
def test_the_warning_names_the_hours_only_with_the_time_trial(frozen, word):
    base = _at(5)
    text = hp.warning(GOAL, "world", 2, 5.0, base, frozen=frozen, wall=True)
    assert (f"(or {hp.HANDBACK_AFTER_HOURS:g} h {word} it, however few the compactions)"
            in text)
    assert f"At {hp.HANDBACK_AFTER} compactions" in text, "the count's limit is still named"
    before = hp.warning(GOAL, "world", 2, 5.0, base, frozen=frozen)
    assert "however few" not in before
    assert hp.warning(GOAL, "world", 2, 5.0, base, frozen=frozen, wall=False) == before
