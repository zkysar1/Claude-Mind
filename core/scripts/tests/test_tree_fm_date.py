"""test_tree_fm_date.py — .

Unit tests for core/scripts/_tree_fm_date.py, the front-matter `last_updated`
reader shared by the add-child registration paths (core/scripts/tree.py,
mind_api/src/world/tree_write.py) and the drift audit
(core/scripts/tree-last-updated-drift-check.py).

The behaviour pinned here is the bug's fix: a node registered from a file that
is already on disk takes the FILE's front-matter date for its index
`last_updated`, not the registration day's. The 2026-10-22 orphan registration
stamped the day it ran on 30 nodes whose files dated 2026-08-24 onward; 14 of
them read index-AHEAD, which no backward write can repair (NEWER-wins merge).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _tree_fm_date as fmd  # noqa: E402

TODAY = "2026-11-10"
OLD = "2026-08-24"


def _md(tmp_path, text, name="node.md"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def _fm(date_line):
    return "---\n" + date_line + "\nsummary: x\n---\n# body\n"


# --- fm_last_updated_from_text ---------------------------------------------

def test_reads_unquoted_date():
    assert fmd.fm_last_updated_from_text(_fm("last_updated: " + OLD)) == (OLD, None)


def test_reads_quoted_date():
    assert fmd.fm_last_updated_from_text(
        _fm("last_updated: '" + OLD + "'")) == (OLD, None)


def test_a_datetime_value_is_cut_to_its_date():
    assert fmd.fm_last_updated_from_text(
        _fm("last_updated: " + OLD + "T10:30:00")) == (OLD, None)


def test_crlf_front_matter_is_read():
    raw = ("---\r\nlast_updated: " + OLD + "\r\nsummary: x\r\n---\r\n# b\r\n")
    assert fmd.fm_last_updated_from_text(raw) == (OLD, None)


def test_missing_key_is_named():
    assert fmd.fm_last_updated_from_text(
        "---\ntype: series-shard\ncreated: " + OLD + "\n---\n") == (
            None, "no_last_updated_field")


def test_no_front_matter_is_named():
    assert fmd.fm_last_updated_from_text("just a body\n") == (
        None, "no_front_matter")


def test_front_matter_that_is_not_a_mapping_is_a_parse_error_not_a_crash():
    assert fmd.fm_last_updated_from_text("---\n- a\n- b\n---\n") == (
        None, "fm_parse_error")


def test_broken_yaml_is_a_parse_error():
    assert fmd.fm_last_updated_from_text("---\nkey: [unclosed\n---\n") == (
        None, "fm_parse_error")


# --- fm_last_updated (file) -------------------------------------------------

def test_reads_a_file(tmp_path):
    p = _md(tmp_path, _fm("last_updated: " + OLD))
    assert fmd.fm_last_updated(p) == (OLD, None)


def test_a_missing_file_is_a_read_error(tmp_path):
    assert fmd.fm_last_updated(tmp_path / "absent.md") == (None, "read_error")


@pytest.mark.skipif(os.name != "nt", reason="MAX_PATH exists only on Windows")
def test_a_node_past_max_path_is_read_on_windows(tmp_path):
    # The desktop audit read 121 deep nodes (261-378 chars) as read_error, because a plain
    # open fails past 260 characters (fresh-eyes review, 2026-12-06). The caller hands in
    # the plain path, as the audit and the registration paths do.
    from _long_path import long_path
    deep = tmp_path.joinpath(*(["d" * 40] * 7))
    md = deep / "node.md"
    assert len(os.path.abspath(md)) > 260, "the case needs a path past MAX_PATH"
    long_path(deep, force=True).mkdir(parents=True)
    long_path(md, force=True).write_text(_fm("last_updated: " + OLD), encoding="utf-8")
    try:
        with open(md, "rb"):
            pytest.skip("this host opens long paths natively; the case cannot be reproduced")
    except OSError:
        pass  # the control: the plain path really fails here
    assert fmd.fm_last_updated(md) == (OLD, None)


# --- registration_last_updated: the fix -------------------------------------

def test_a_file_already_on_disk_wins_over_today(tmp_path):
    p = _md(tmp_path, _fm("last_updated: " + OLD))
    assert fmd.registration_last_updated(TODAY, md_path=p) == OLD


def test_no_file_means_today(tmp_path):
    # The register-then-author flow: nothing on disk yet, the Layer A hook
    # syncs the index when the body is written. This is the prior behaviour.
    assert fmd.registration_last_updated(
        TODAY, md_path=tmp_path / "absent.md") == TODAY


def test_no_path_and_no_body_means_today():
    assert fmd.registration_last_updated(TODAY) == TODAY


def test_a_file_with_no_date_means_today(tmp_path):
    p = _md(tmp_path, "---\ntype: series-shard\ncreated: " + OLD + "\n---\n")
    assert fmd.registration_last_updated(TODAY, md_path=p) == TODAY


def test_a_value_that_is_not_an_iso_date_is_never_copied_into_the_index(tmp_path):
    p = _md(tmp_path, _fm("last_updated: sometime last week"))
    assert fmd.registration_last_updated(TODAY, md_path=p) == TODAY


def test_an_add_child_body_wins_over_the_file_it_will_replace(tmp_path):
    p = _md(tmp_path, _fm("last_updated: 2026-01-01"))
    body = _fm("last_updated: " + OLD)
    assert fmd.registration_last_updated(TODAY, md_path=p, body_text=body) == OLD


def test_a_body_without_a_date_means_today_even_when_the_old_file_has_one(tmp_path):
    # The body replaces the file, so the file's date describes bytes that are
    # about to be gone.
    p = _md(tmp_path, _fm("last_updated: " + OLD))
    assert fmd.registration_last_updated(
        TODAY, md_path=p, body_text="no front matter\n") == TODAY


def test_a_date_after_today_passes_through(tmp_path):
    # The index mirrors the file; it is never AHEAD of it, whatever the clock says.
    p = _md(tmp_path, _fm("last_updated: 2026-12-01"))
    assert fmd.registration_last_updated(TODAY, md_path=p) == "2026-12-01"


def test_a_body_that_is_not_text_falls_back_to_today():
    assert fmd.registration_last_updated(TODAY, body_text=12345) == TODAY
