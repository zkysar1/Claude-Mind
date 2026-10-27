"""The fleet deletion record is merge-protected and syncs (tree-conservation plan, Phase 3).

world/deletions.jsonl only works if every box ends up holding every row. Three
things would quietly break that, and each test below pins one:
- an unregistered basename is write-class (b): the first both-diverged conflict
  freezes the file on every box (rb-3150);
- a machine-local basename (for instance a world `*-log.jsonl`) is never pushed,
  so each box would keep its deletes to itself;
- an eager-pull exclusion would leave a peer reading a stale copy of the record
  until something opened it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import coordination_merge as cm  # noqa: E402
import owncloud_sync as osync  # noqa: E402

ROW_A = b'{"ts": "2026-10-22T20:00:00", "path": "knowledge/tree/a.md"}\n'
ROW_B = b'{"ts": "2026-10-22T20:01:00", "path": "knowledge/tree/b.md"}\n'


def test_the_record_takes_the_line_union_handler():
    assert cm.merge_handler_for("world/deletions.jsonl") is cm.merge_append_only_jsonl


def test_the_record_syncs_and_is_pulled_eagerly():
    assert not osync._is_machine_local("deletions.jsonl", "world")
    assert not osync._is_eager_pull_excluded("deletions.jsonl", "world")


def test_each_boxs_rows_survive_the_merge_in_either_order():
    left = cm.merge_append_only_jsonl(ROW_A, ROW_B)
    right = cm.merge_append_only_jsonl(ROW_B, ROW_A)
    assert left == right
    assert left == ROW_A + ROW_B


def test_a_row_both_boxes_already_hold_is_kept_once():
    merged = cm.merge_append_only_jsonl(ROW_A + ROW_B, ROW_A)
    assert merged == ROW_A + ROW_B
