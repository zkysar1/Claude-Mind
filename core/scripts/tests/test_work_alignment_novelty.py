"""work-alignment.py novelty clock times the stamp the close writers emit ().

``compute_hours_since_novel`` keyed its non-recurring branch on ``achievedCount == 1`` and on
``completedAt`` / ``lastAchievedAt`` -- names no close writer emits (the writers stamp
``completed_at`` and ``completed_date``). Every non-recurring completion was therefore
invisible, and the Self-Alignment Check read a drought of 69 h to 972 h while goals closed.

Pins: a completed non-recurring goal counts through ``completed_at`` whatever its
achievedCount; a goal that did not complete does not; the recurring branch is unchanged; the
clock MOVES when a goal closes (guard-5329); and the writer side is read at runtime instead of
being restated here (guard-1220), so a renamed stamp turns a seam test red rather than leaving
a self-consistent reader green. Two writers, two seams: the tests here read the CLI normalizer
``aspirations._normalize_terminal_goal``, while the production close path is the daemon's
update-goal (the wrappers are daemon-only), which
``mind_api/tests/test_runtime_update_goal_cascade.py::test_status_completed_stamp_is_read_by_the_novelty_clock``
reads. A seam through the CLI twin alone stays green while the daemon renames the stamp.
"""
from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "work-alignment.py"
sys.path.insert(0, str(SCRIPT.parent))

import aspirations  # noqa: E402  (the writer: its terminal-status normalizer stamps completed_at)


@pytest.fixture(scope="module")
def wa():
    spec = importlib.util.spec_from_file_location("work_alignment_novelty_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _ago(hours):
    return (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")


def _asp(*goals):
    return {"id": "asp-900", "status": "active", "goals": list(goals)}


def _closed(hours_ago, **extra):
    goal = {"id": "g-900-01", "status": "completed", "recurring": False, "completed_at": _ago(hours_ago)}
    goal.update(extra)
    return goal


@pytest.mark.parametrize("extra", [{}, {"achievedCount": 0}, {"achievedCount": 1}, {"achievedCount": 4}])
def test_completed_nonrecurring_goal_counts_whatever_its_achieved_count(wa, extra):
    # The live close writers leave achievedCount unset on nearly every non-recurring goal.
    assert wa.compute_hours_since_novel([_asp(_closed(2, **extra))], []) == pytest.approx(2.0, abs=0.1)


def test_latest_completion_wins_across_active_and_archive(wa):
    active = [_asp(_closed(30))]
    archive = [_asp(_closed(5)), _asp(_closed(80))]
    assert wa.compute_hours_since_novel(active, archive) == pytest.approx(5.0, abs=0.1)


@pytest.mark.parametrize(
    "status",
    ["skipped", "expired", "decomposed", "superseded", "pending", "in-progress", "blocked"],
)
def test_a_goal_that_did_not_complete_is_not_new_work(wa, status):
    # skipped / expired goals are stamped completed_at at their terminal transition too.
    noise = _closed(1, status=status)
    assert wa.compute_hours_since_novel([_asp(noise)], []) is None
    assert wa.compute_hours_since_novel([_asp(noise, _closed(10))], []) == pytest.approx(10.0, abs=0.1)


def test_no_completed_goal_means_no_reading(wa):
    assert wa.compute_hours_since_novel([], []) is None
    open_goal = {"id": "g-900-02", "status": "pending", "recurring": False}
    assert wa.compute_hours_since_novel([_asp(open_goal)], []) is None


@pytest.mark.parametrize("shape", ["{day}", "{day}T00:00:00", "{day}T00:00:00Z", "{day}T00:00:00+00:00"])
def test_stamp_shapes_parse(wa, shape):
    day = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
    expected = (datetime.now() - datetime.fromisoformat(day)).total_seconds() / 3600
    goal = _closed(0, completed_at=shape.format(day=day))
    assert wa.compute_hours_since_novel([_asp(goal)], []) == pytest.approx(expected, abs=0.2)


def test_a_field_no_writer_emits_is_not_consumed(wa):
    # The defect was a reader keyed on names nobody writes; completedAt / lastAchievedAt on a
    # completed goal that lacks completed_at must not drive the clock.
    goal = {
        "id": "g-900-03", "status": "completed", "recurring": False, "achievedCount": 1,
        "completedAt": _ago(1), "lastAchievedAt": _ago(1),
    }
    assert wa.compute_hours_since_novel([_asp(goal)], []) is None


def test_recurring_branch_is_unchanged(wa):
    first_only = {"id": "g-900-10", "recurring": True, "achievedCount": 1, "lastAchievedAt": _ago(7)}
    assert wa.compute_hours_since_novel([_asp(first_only)], []) == pytest.approx(7.0, abs=0.1)
    # achievedCount > 1 without firstAchievedAt: the first achievement is unknown, so not counted.
    unknown_first = {"id": "g-900-11", "recurring": True, "achievedCount": 3, "lastAchievedAt": _ago(1)}
    assert wa.compute_hours_since_novel([_asp(unknown_first)], []) is None
    # achievedCount > 1 with firstAchievedAt: counted from the first achievement.
    known_first = {
        "id": "g-900-12", "recurring": True, "achievedCount": 3,
        "firstAchievedAt": _ago(9), "lastAchievedAt": _ago(1),
    }
    assert wa.compute_hours_since_novel([_asp(known_first)], []) == pytest.approx(9.0, abs=0.1)


def test_the_clock_reads_the_stamp_the_close_writer_emits(wa):
    goal = {"id": "g-900-20", "status": "completed", "recurring": False}
    aspirations._normalize_terminal_goal(goal)
    reading = wa.compute_hours_since_novel([_asp(goal)], [])
    assert reading is not None and 0 <= reading < 0.1  # 0 <=: a stamp ahead of the clock is not "fresh"


def test_a_date_only_legacy_close_is_read_through_the_writers_backfill(wa):
    day = (datetime.now() - timedelta(days=4)).strftime("%Y-%m-%d")
    goal = {"id": "g-900-21", "status": "completed", "recurring": False, "completed_date": day}
    aspirations._normalize_terminal_goal(goal)  # backfills completed_at from completed_date
    expected = (datetime.now() - datetime.fromisoformat(day)).total_seconds() / 3600
    assert wa.compute_hours_since_novel([_asp(goal)], []) == pytest.approx(expected, abs=0.2)


def test_the_clock_moves_when_a_goal_closes(wa):
    # guard-5329: a metric that schedules a remedy must move when the remedy runs. The live
    # defect: a recurring first achievement 69 h ago was the only reading, and finishing real
    # work did not move it.
    corpus = [_asp({"id": "g-900-30", "recurring": True, "achievedCount": 1, "lastAchievedAt": _ago(69)})]
    before = wa.compute_hours_since_novel(corpus, [])
    assert before == pytest.approx(69.0, abs=0.1)
    fresh = {"id": "g-900-31", "status": "completed", "recurring": False}
    aspirations._normalize_terminal_goal(fresh)
    corpus.append(_asp(fresh))
    after = wa.compute_hours_since_novel(corpus, [])
    assert after is not None and 0 <= after < 0.1
    assert after < before
