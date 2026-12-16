"""test_goal_duplication_overrides_ledger.py -- .

Pins the file-name contract of the goal-duplication override audit ledger
(_goal_duplication_overrides): the writer's segment name and the reader's matcher
are two halves of one contract, and the failure when they drift is silent -- the
report reads a short window and presents it as the whole one (rb-8558, guard-6907).
It also pins the MERGE CLASS of the name the writer mints, through the real
merge_handler_for: a registry row for the legacy name says nothing about a new
file name (guard-6907).
"""
import datetime
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _goal_duplication_overrides as L  # noqa: E402
import coordination_merge as cm  # noqa: E402

DAY = datetime.date(2026, 12, 12)


def _touch(path, text="{}\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_segment_name_is_the_exact_date_shape():
    assert L.segment_name(DAY) == "goal-duplication-overrides-2026-12-12.jsonl"
    assert L._SEGMENT_RE.match(L.segment_name(DAY))
    assert L._SEGMENT_RE.match(L.segment_name())  # the default day mints a matching name too


def test_segment_path_sits_under_telemetry(tmp_path):
    assert L.segment_path(tmp_path, DAY) == tmp_path / "telemetry" / L.segment_name(DAY)


def test_ledger_paths_is_legacy_first_then_segments_chronological(tmp_path):
    legacy = _touch(tmp_path / L.LEGACY_NAME)
    # created out of order on purpose: the order must come from the names
    s3 = _touch(L.segment_path(tmp_path, datetime.date(2026, 12, 12)))
    s1 = _touch(L.segment_path(tmp_path, datetime.date(2026, 11, 30)))
    s2 = _touch(L.segment_path(tmp_path, datetime.date(2026, 12, 1)))
    assert L.ledger_paths(tmp_path) == [legacy, s1, s2, s3]


def test_ledger_paths_reads_back_every_name_the_writer_can_mint(tmp_path):
    # guard-6907: the reader recognises EVERY name the writer mints, month and
    # year boundaries and a leap day included.
    days = [datetime.date(2026, 1, 1), datetime.date(2026, 2, 28),
            datetime.date(2028, 2, 29), datetime.date(2026, 12, 31),
            datetime.date(2027, 1, 1)]
    for d in days:
        _touch(L.segment_path(tmp_path, d))
    assert [p.name for p in L.ledger_paths(tmp_path)] == \
        [L.segment_name(d) for d in sorted(days)]


def test_ledger_paths_ignores_files_that_only_share_the_stem(tmp_path):
    seg = _touch(L.segment_path(tmp_path, DAY))
    tel = tmp_path / "telemetry"
    for name in ["goal-duplication-overrides-archive.jsonl",
                 "goal-duplication-overrides-2026-12-1.jsonl",
                 "goal-duplication-overrides-2026-12-12.jsonl.bak",
                 "goal-duplication-overrides-2026-12-12.jsonl.tmp",
                 "goal-duplication-overrides-2026-12-12.lock"]:
        _touch(tel / name)
    (tel / "goal-duplication-overrides-2026-12-13.jsonl").mkdir()  # a DIRECTORY named like a segment
    assert L.ledger_paths(tmp_path) == [seg]


def test_ledger_paths_of_a_world_with_nothing_is_empty_not_an_error(tmp_path):
    assert L.ledger_paths(tmp_path) == []
    legacy = _touch(tmp_path / L.LEGACY_NAME)
    assert L.ledger_paths(tmp_path) == [legacy]  # legacy present, no telemetry/ directory


@pytest.mark.parametrize("form", ["absolute", "world-relative"])
def test_the_minted_segment_merges_by_line_union(tmp_path, form):
    # guard-6907: classify the filename the writer WILL MINT, built by the
    # writer's own helper. A rotation or an unregistered store would instead
    # freeze or resurrect rows across boxes.
    p = L.segment_path(tmp_path, DAY)
    path = str(p) if form == "absolute" else "world/telemetry/" + p.name
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
