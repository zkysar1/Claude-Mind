""": the world grooming ledger lands in day segments under telemetry/.

The own-cloud store has no append primitive, so every append re-PUTs the whole
object: one ever-growing candidate-grooming-ledger.jsonl re-uploaded its history
per row. World rows now go to telemetry/candidate-grooming-ledger-<date>.jsonl;
agent stores keep their one file. These pin the writer's name rule, the reader
rule that joins the older single file to the segments, the merge class of the
name the writer mints, and the readers that resolve through the rule. The bite,
the ledger wrapper and the kit readback are pinned in test_groom.py.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _paths  # noqa: E402
import coordination_merge as cm  # noqa: E402
import groom  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402


@pytest.fixture(autouse=True)
def _allow_ledger_writes(monkeypatch):
    # append_ledger waives its write under pytest unless this is set ().
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


def _day(n):
    return datetime.date(2026, 12, n)


def _put(path, *goal_ids):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(
        {"ts": "2026-12-01T00:00:00", "agent": "alpha", "goal_id": g, "verdict": "keep",
         "evidence": {}}) + "\n" for g in goal_ids), encoding="utf-8")


def _rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _ids(rows):
    return [r["goal_id"] for r in rows]


def test_a_world_row_lands_in_a_day_segment_and_not_in_the_single_file(tmp_path):
    assert ct.append_ledger(tmp_path, goal_id="g-1-01", new_status="pending", agent="alpha")
    (segment,) = (tmp_path / "telemetry").iterdir()
    (row,) = _rows(segment)
    # one clock: the segment's day is the day of the row it holds
    assert segment.name == "candidate-grooming-ledger-%s.jsonl" % row["ts"][:10]
    assert row["goal_id"] == "g-1-01"
    assert not ct.ledger_path(tmp_path).exists()


def test_an_agent_store_row_stays_in_its_single_file(tmp_path, monkeypatch):
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    store = tmp_path / "agents" / "alpha"
    store.mkdir(parents=True)
    assert ct.append_ledger(store, goal_id="g-2-01", new_status="pending", agent="alpha")
    assert _ids(_rows(ct.ledger_path(store))) == ["g-2-01"]
    assert not (store / "telemetry").exists()


def test_ledger_paths_is_the_single_file_then_the_segments_in_date_order(tmp_path):
    single = ct.ledger_path(tmp_path)
    late, early = ct.segment_path(tmp_path, _day(22)), ct.segment_path(tmp_path, _day(20))
    look_alikes = [tmp_path / "telemetry" / name for name in (
        "candidate-grooming-ledger-2.jsonl",  # a sibling that only shares the stem
        "candidate-grooming-ledger-2026-12-22.jsonl.bak",
        "candidate-grooming-ledger-2026-12-22-old.jsonl",
        "goal-duplication-overrides-2026-12-22.jsonl")]
    for path in (single, late, early, *look_alikes):
        _put(path, "g-3-01")
    (tmp_path / "telemetry" / "candidate-grooming-ledger-2026-12-21.jsonl").mkdir()  # not a file
    assert ct.ledger_paths(tmp_path) == [single, early, late]
    assert ct.ledger_paths(tmp_path / "a-world-with-none") == []


def test_the_name_the_writer_mints_merges_by_line_union(tmp_path):
    segment = ct.segment_path(tmp_path / "world", _day(22))
    for path in (str(segment), "world/telemetry/" + segment.name):
        assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl, path


def test_groom_reads_the_single_file_then_every_segment(tmp_path, monkeypatch):
    monkeypatch.setattr(groom, "WORLD_DIR", str(tmp_path))
    monkeypatch.setattr(_paths, "agents_root", lambda: tmp_path / "agents")
    _put(ct.segment_path(tmp_path, _day(21)), "g-4-02")
    _put(ct.segment_path(tmp_path, _day(22)), "g-4-03")
    _put(ct.ledger_path(tmp_path), "g-4-01")
    _put(tmp_path / "agents" / "alpha" / ct.LEDGER_NAME, "g-4-04")
    rows, malformed = groom.read_ledger()
    assert (_ids(rows), malformed) == (["g-4-01", "g-4-02", "g-4-03"], 0)
    assert _ids(groom.read_promote_ledger()[0]) == ["g-4-01", "g-4-02", "g-4-03", "g-4-04"]
    with open(ct.segment_path(tmp_path, _day(22)), "a", encoding="utf-8") as f:
        f.write("not json\n")
    assert groom.read_ledger()[1] == 1  # a bad line in a segment is still counted


def test_goal_flow_report_reads_every_segment(tmp_path):
    spec = importlib.util.spec_from_file_location("goal_flow_report_segments",
                                                  SCRIPTS / "goal-flow-report.py")
    report = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(report)
    _put(ct.segment_path(tmp_path, _day(22)), "g-5-02")
    _put(ct.ledger_path(tmp_path), "g-5-01")
    assert _ids(report.read_ledger_rows(tmp_path)) == ["g-5-01", "g-5-02"]
