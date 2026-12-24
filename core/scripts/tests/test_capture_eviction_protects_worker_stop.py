""" - a worker stop relay no longer destroys its own lessons.

THE DEFECT. The stop relay writes its session-level notes under the goal id
`worker-stop` (core/config/conventions/worker-relay.md). That id is in no claim ledger
and no hand-off row, so with a capture lane over its cap each relay append evicted the
previous unflagged worker-stop note into capture-evictions-archive.jsonl, which nothing
replays. THE FIX: `worker-stop` is in the protected goal set of both append paths, so
the notes stay while the lane is under EVICTION_ARCHIVE_CEILING x its cap; past it the
bound wins. Every scenario runs on both the CLI twin and the daemon copy, N>=3 appends
(guard-4236), reusing the drivers of test_capture_eviction_protects_completed_goals.
"""
from __future__ import annotations

import pytest

import body_capture_carrier  # noqa: F401  (cache the real module before the in-process daemon file-loads one)
import test_capture_eviction_protects_completed_goals as base
from test_capture_eviction_protects_completed_goals import (  # noqa: F401  (fixture)
    drv, _e, _new, _worked_block, WM_SRC, DAEMON_SRC,
)

STOP = "worker-stop"


def _stop_seed(cap):
    return [_e(STOP, i) for i in range(cap)]


def test_a_stop_relay_keeps_every_note_through_three_more_appends_past_the_cap(drv, capsys):
    """THE OUTCOME: a lane full of unflagged worker-stop notes, then three more relay appends.
    Every note is read back from the lane and none reaches the archive. MUTATION (take
    worker-stop out of the protected set): the oldest notes are archived by append 1."""
    seed = _stop_seed(drv.cap)
    res = drv.run(seed, [], [_new(STOP), _new(STOP), _new(STOP)], capsys=capsys)
    assert res.lane.count(STOP) == drv.cap + 3, res.lane
    assert res.archived == [], f"a stop relay note reached the archive: {res.archived}"


def test_the_ceiling_still_bounds_a_lane_of_stop_notes(drv, capsys):
    """The bound still wins past EVICTION_ARCHIVE_CEILING x the cap, so a long lane of relay
    notes cannot grow without limit."""
    ceiling_n = int(drv.cap * base.wm.EVICTION_ARCHIVE_CEILING) + 2
    seed = _stop_seed(ceiling_n)
    res = drv.run(seed, [], [_new(STOP), _new(STOP), _new(STOP)], capsys=capsys)
    assert len(res.lane) < ceiling_n + 3, res.lane
    assert res.archived, "past the ceiling the bound must evict"


def test_other_unworked_goals_are_still_evicted_before_a_stop_note(drv, capsys):
    seed = _stop_seed(drv.cap - 1) + [_e("g-x-000", 99)]
    res = drv.run(seed, [], [_new("g-x-001"), _new("g-x-002"), _new("g-x-003")], capsys=capsys)
    assert "g-x-000" in res.archived, res.archived
    assert STOP not in res.archived, res.archived


def test_both_copies_protect_worker_stop_from_the_same_text():
    for src in (WM_SRC, DAEMON_SRC):
        assert any('_worked.add("worker-stop")' in l for l in _worked_block(src)), src


# ---- past the ceiling the bound wins: the evicted stop note is carried, not archived only ----

def _body_wm(tmp_path):
    p = tmp_path / "agents" / "alpha" / "sessions" / "5a5a5a5a-17248-4c02-8a00-000000000001" / "working-memory.yaml"
    p.parent.mkdir(parents=True)
    return p


@pytest.mark.parametrize("slot", ["spark_capture", "exp_capture"])
def test_an_evicted_stop_note_is_carried_to_the_reducer_from_any_capture_lane(tmp_path, slot):
    """MUTATION (restore the sq-013 and spark_capture only gate): the exp_capture row and a
    spark lesson with no trigger return None and the note sits only in the archive."""
    victim = {"goal_id": STOP, "observation": "a lesson written while stopping"}
    path = body_capture_carrier.record_evicted_relay(_body_wm(tmp_path), slot, victim,
                                                     world_dir=tmp_path / "world")
    assert path is not None and path.is_file()
    import json
    row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert row["entry"] == {**victim, "load_bearing": True} and row["slot"] == slot


def test_an_evicted_note_of_another_goal_is_still_declined(tmp_path):
    victim = {"goal_id": "g-x-001", "observation": "an ordinary lesson"}
    assert body_capture_carrier.record_evicted_relay(
        _body_wm(tmp_path), "exp_capture", victim, world_dir=tmp_path / "world") is None
