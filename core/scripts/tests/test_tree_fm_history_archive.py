"""Tests for tree_fm_history_archive.py -- moving a tree node's provenance
history out of its front matter into an append-only archive file.

The properties worth pinning are the ones whose failure would be silent:
  * nothing is lost: every moved line lands in the archive section verbatim and
    the archive block loads back to exactly the moved keys;
  * only history moves: type/source/session, superseded_by (a successor
    pointer, not history) and every other key stay byte-identical, and the body
    is untouched;
  * the tool refuses what it cannot do safely (flow-style trigger, duplicate
    keys, a node already dated today, mixed line endings) instead of guessing;
  * a CRLF node is moved like an LF one and keeps CRLF on every line, so its
    body stays byte-identical;
  * a re-run after a move finds nothing to move and leaves the archive alone.
Each detector is pinned with a positive and a negative case (guard-3845).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "tree_fm_history_archive", CORE_SCRIPTS / "tree_fm_history_archive.py")
fmh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmh)

TODAY = "2026-11-22"
NODE = """---
topic: Widget Retry
last_updated: '2026-11-01'
superseded_by: world/knowledge/tree/a/widget-retry-v2.md
prior_update_trigger_2:
  type: tree_growth
  source: an old trigger parked at the top level
last_update_trigger:
  type: knowledge_reconciliation
  prior_source_1: "first provenance line, long enough to wrap
    onto a second line of the scalar"
  source: current provenance
  prior_type_1: tree_growth
  session: s-current
  prior_session_1: s-old
sources:
- one
- two
confidence: 0.6
---
# Widget Retry

Body text.
"""


def _plan(text=NODE, **kw):
    return fmh.plan(text, "widget-retry", "world/knowledge/tree/a/widget-retry.md", TODAY, "agent-a", "sid-1", **kw)


def _fm(text):
    lines = text.split("\n")
    return yaml.safe_load("\n".join(lines[1:lines.index("---", 1)]))


def test_moves_history_verbatim_and_keeps_everything_else():
    p = _plan()
    new = _fm(p["new_text"])
    old = _fm(NODE)
    trig = new["last_update_trigger"]
    # Current provenance and every non-history key survive unchanged.
    assert trig["type"] == "knowledge_reconciliation"
    assert trig["source"] == "current provenance"
    assert trig["session"] == "s-current"
    for k in ("topic", "superseded_by", "sources", "confidence"):
        assert new[k] == old[k]
    # History left the node; one pointer names the archive; the date moved.
    assert not [k for k in trig if k.startswith("prior_") and k != fmh.POINTER]
    assert "prior_update_trigger_2" not in new
    assert trig[fmh.POINTER].startswith("knowledge/archive/widget-retry-trigger-history.md:")
    assert new["last_updated"] == TODAY
    # Body byte-identical.
    assert p["new_text"].split("\n---\n", 1)[1] == NODE.split("\n---\n", 1)[1]
    # Every moved line is in the section verbatim, and the block loads back.
    for line in NODE.split("\n"):
        if "prior_" in line or "onto a second line" in line or "an old trigger parked" in line:
            assert line in p["section"]
    block = p["section"].split("```yaml\n", 1)[1].rsplit("\n```", 1)[0]
    assert yaml.safe_load(block) == {
        "prior_update_trigger_2": old["prior_update_trigger_2"],
        "last_update_trigger": {k: old["last_update_trigger"][k]
                                for k in ("prior_source_1", "prior_type_1", "prior_session_1")}}
    assert "`last_updated: '2026-11-01'`" in p["section"]
    assert sorted(p["moved"]) == sorted([
        "prior_update_trigger_2", "last_update_trigger.prior_source_1",
        "last_update_trigger.prior_type_1", "last_update_trigger.prior_session_1"])


def test_nothing_to_move_returns_none():
    plain = NODE.replace("prior_update_trigger_2:\n  type: tree_growth\n  source: an old trigger parked at the top level\n", "")
    plain = "\n".join(l for l in plain.split("\n")
                      if "prior_" not in l and "onto a second line" not in l)
    assert _plan(plain) is None


def test_existing_pointer_moves_into_the_section_and_is_replaced():
    text = NODE.replace("  session: s-current\n",
                        "  session: s-current\n  prior_triggers_archived: \"an older archive, md5 abc\"\n")
    p = _plan(text)
    assert "  prior_triggers_archived: \"an older archive, md5 abc\"" in p["section"]
    trig = _fm(p["new_text"])["last_update_trigger"]
    assert trig[fmh.POINTER].startswith("knowledge/archive/widget-retry-trigger-history.md")


def test_refuses_flow_style_trigger_but_not_block_style():
    flow = NODE.replace(
        NODE[NODE.index("last_update_trigger:"):NODE.index("sources:")],
        "last_update_trigger: {type: x, source: y, prior_source_1: z}\n")
    with pytest.raises(fmh.Refuse, match="not a block mapping"):
        _plan(flow)
    assert _plan() is not None


def test_refuses_duplicate_keys_but_not_distinct_ones():
    dup = NODE.replace("  prior_type_1: tree_growth\n", "  prior_type_1: tree_growth\n  source: a second source\n")
    with pytest.raises(fmh.Refuse, match="duplicate key"):
        _plan(dup)
    assert _plan() is not None


def test_refuses_same_day_unless_allowed():
    same = NODE.replace("last_updated: '2026-11-01'", "last_updated: '%s'" % TODAY)
    with pytest.raises(fmh.Refuse, match="dated today"):
        _plan(same)
    assert _plan(same, allow_same_day=True) is not None


def _cli(tmp_path, *extra):
    env = dict(os.environ, WORLD_PATH=str(tmp_path), MIND_WORLD=str(tmp_path), STORAGE_BACKEND="local",
               MIND_AGENT="agent-a", MIND_SID="sid-1")
    r = subprocess.run([sys.executable, str(CORE_SCRIPTS / "tree_fm_history_archive.py"), *extra],
                       capture_output=True, text=True, encoding="utf-8", env=env)
    return r.returncode, r.stdout, r.stderr


def test_cli_apply_is_lossless_and_a_rerun_is_a_no_op(tmp_path):
    node = tmp_path / "knowledge" / "tree" / "a" / "widget-retry.md"
    node.parent.mkdir(parents=True)
    node.write_bytes(NODE.encode("utf-8"))
    args = ("--key", "widget-retry", "--node-path", str(node), "--today", TODAY)
    rc, out, err = _cli(tmp_path, *args)                     # dry run writes nothing
    assert rc == 0 and json.loads(out)["status"] == "dry run", err
    assert node.read_bytes() == NODE.encode("utf-8")
    rc, out, err = _cli(tmp_path, *args, "--apply")
    res = json.loads(out)
    assert rc == 0 and res["status"] == "moved" and res["archive_write"] == "created", err
    archive = tmp_path / "knowledge" / "archive" / "widget-retry-trigger-history.md"
    text = archive.read_text(encoding="utf-8")
    assert text.startswith("# Provenance history: widget-retry")
    assert "  prior_source_1: \"first provenance line, long enough to wrap" in text
    after = node.read_bytes()
    rc, out, err = _cli(tmp_path, *args, "--apply", "--allow-same-day")
    assert rc == 0 and json.loads(out)["status"] == "nothing to move", err
    assert node.read_bytes() == after
    assert archive.read_text(encoding="utf-8") == text


def test_scan_lists_only_nodes_over_the_threshold(tmp_path):
    tree = tmp_path / "knowledge" / "tree"
    tree.mkdir(parents=True)
    # write_bytes, not write_text: write_text emits CRLF on Windows, and these fixtures are LF.
    (tree / "big.md").write_bytes(NODE.replace("s-old", "s-old " + "x" * 3000).encode("utf-8"))
    (tree / "small.md").write_bytes(NODE.encode("utf-8"))
    rc, out, err = _cli(tmp_path, "--scan", "--min-bytes", "2048", "--json", "--today", TODAY)
    assert rc == 0, err
    keys = [r["key"] for r in json.loads(out)["top"]]
    assert keys == ["big"]


def test_crlf_node_moves_like_lf_and_keeps_crlf_on_every_line():
    crlf = NODE.replace("\n", "\r\n")
    p, lf = _plan(crlf), _plan()
    assert p["moved"] == lf["moved"]
    assert p["new_text"] == lf["new_text"].replace("\n", "\r\n")
    t = p["new_text"]
    assert t.count("\r") == t.count("\r\n") == t.count("\n")
    assert t.endswith(crlf[crlf.index("\r\n---\r\n"):])          # body byte-identical
    pre = crlf.encode("utf-8")                                   # the receipt names the stored bytes
    assert p["receipt_line"] == "- node before the move: %d B, md5 %s" % (len(pre), hashlib.md5(pre).hexdigest())
    assert p["bytes_before"] == len(pre) and p["bytes_after"] == len(t.encode("utf-8"))
    assert "lines end in CRLF" in p["section"] and "lines end in CRLF" not in lf["section"]


def test_refuses_mixed_or_bare_cr_line_endings():
    with pytest.raises(fmh.Refuse, match="line endings"):
        _plan(NODE.replace("\n", "\r\n", 3))
    with pytest.raises(fmh.Refuse, match="line endings"):
        _plan(NODE.replace("Body text.", "Body\rtext."))


def test_cli_apply_on_a_crlf_node_writes_crlf_and_keeps_the_body(tmp_path):
    crlf = NODE.replace("\n", "\r\n").encode("utf-8")
    node = tmp_path / "knowledge" / "tree" / "a" / "widget-retry.md"
    node.parent.mkdir(parents=True)
    node.write_bytes(crlf)
    rc, out, err = _cli(tmp_path, "--key", "widget-retry", "--node-path", str(node), "--today", TODAY, "--apply")
    assert rc == 0 and json.loads(out)["status"] == "moved", err
    after = node.read_bytes()
    assert after.count(b"\r") == after.count(b"\r\n") == after.count(b"\n")
    assert after.endswith(crlf[crlf.index(b"\r\n---\r\n"):])
    archive = tmp_path / "knowledge" / "archive" / "widget-retry-trigger-history.md"
    assert b"lines end in CRLF" in archive.read_bytes()
