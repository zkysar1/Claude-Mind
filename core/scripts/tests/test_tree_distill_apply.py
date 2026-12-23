"""Tests for tree-distill-apply.py (/tree distill steps 2-7) and the DISTILL row in
_growth_log.py. Temporary files and an injected runner only: no live tree."""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
spec = importlib.util.spec_from_file_location("tda", HERE.parent / "tree-distill-apply.py")
tda = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tda)
import _growth_log  # noqa: E402

NODE = """---
title: retry
last_updated: '2026-01-01'
last_update_trigger:
  session: old-sid
---

# Retry Handling

Long history paragraph one.

## History

- 2026-01-01 something
- 2026-02-01 something else

## Decision Rules

- IF a deploy fails twice THEN stop — source: g-1-01

## Notes

### Sub

detail

## Verified Values

- **Retry cap**: `3` attempts
"""


class Tree:
    def __init__(self, rc=0):
        self.rc, self.batches = rc, []

    def __call__(self, script, *args, stdin=None):
        self.batches.append((script, args, json.loads(stdin)))
        return self.rc, "", "" if self.rc == 0 else "locked"


def make_node(tmp_path, text=NODE):
    node = tmp_path / "retry.md"
    node.write_text(text, encoding="utf-8")
    return node, tmp_path / "archive"


def go(node, arch, run=None, **kw):
    return tda.distill("infra-retry", node, "Retry history rolled up; rules and values kept.",
                       run=run or Tree(), archive_dir=arch, today="2026-12-19", **kw)


def test_rewrite_keeps_rules_and_values_verbatim_and_drops_the_rest(tmp_path):
    node, arch = make_node(tmp_path)
    res, rc = go(node, arch, sid="new-sid")
    out = node.read_text()
    assert rc == 0 and res["kept_sections"] == ["## Decision Rules", "## Verified Values"]
    assert "# Retry Handling\n\nRetry history rolled up; rules and values kept.\n" in out
    assert "- IF a deploy fails twice THEN stop — source: g-1-01" in out
    assert "- **Retry cap**: `3` attempts" in out
    assert "## History" not in out and "## Notes" not in out and "Long history" not in out
    assert "session: new-sid" in out


def test_archive_holds_the_exact_original_with_front_matter(tmp_path):
    node, arch = make_node(tmp_path)
    res, _ = go(node, arch)
    archived = Path(res["archived_to"])
    assert archived.name == "infra-retry-2026-12-19.md"
    text = archived.read_text()
    assert text.startswith("---\ndistilled_from: infra-retry\ndistilled_date: 2026-12-19\n")
    assert "original_line_count: %d\n" % len(NODE.splitlines()) in text
    assert text.endswith(NODE)


def test_extra_keep_section_survives_with_its_subsections(tmp_path):
    node, arch = make_node(tmp_path)
    res, rc = go(node, arch, keep=["## Notes"])
    assert rc == 0 and "### Sub\n\ndetail" in node.read_text()
    assert res["kept_sections"] == ["## Decision Rules", "## Notes", "## Verified Values"]


def test_unknown_keep_section_touches_nothing(tmp_path):
    node, arch = make_node(tmp_path)
    _, rc = go(node, arch, keep=["## Missing"])
    assert rc == 1 and node.read_text() == NODE and not arch.exists()


def test_one_batch_sets_growth_state_and_propagates(tmp_path):
    node, arch = make_node(tmp_path)
    t = Tree()
    res, _ = go(node, arch, run=t)
    (script, args, ops), = t.batches
    assert script == "tree-update.sh" and args == ("--batch",)
    assert ops["operations"] == [
        {"op": "set", "key": "infra-retry", "field": "growth_state", "value": "distilled"},
        {"op": "propagate", "key": "infra-retry"}]
    assert res["metadata"]


def test_batch_failure_is_reported(tmp_path):
    node, arch = make_node(tmp_path)
    res, rc = go(node, arch, run=Tree(rc=1))
    assert rc == 1 and "re-run the batch" in res["errors"][0]


def test_existing_archive_for_today_refuses(tmp_path):
    node, arch = make_node(tmp_path)
    arch.mkdir()
    (arch / "infra-retry-2026-12-19.md").write_text("x")
    _, rc = go(node, arch)
    assert rc == 1 and node.read_text() == NODE


def test_dry_run_writes_nothing(tmp_path):
    node, arch = make_node(tmp_path)
    res, rc = go(node, arch, dry_run=True)
    assert rc == 0 and node.read_text() == NODE and not arch.exists() and res["distilled_lines"] < res["original_lines"]


def test_distill_row_recognized_from_the_batch():
    ops = [{"op": "set", "key": "infra-retry", "field": "growth_state", "value": "distilled"},
           {"op": "propagate", "key": "infra-retry"}]
    assert _growth_log.distill_rows(ops, "2026-12-19") == [{
        "op": "DISTILL", "node": "infra-retry", "children": [], "date": "2026-12-19",
        "reason": "batch distill: growth_state -> distilled"}]
    tree = {}
    assert _growth_log.record_batch(tree, ops, "2026-12-19") == 1
    assert tree["tree_growth_log"][0]["op"] == "DISTILL"


def test_other_growth_state_values_log_nothing():
    ops = [{"op": "set", "key": "k", "field": "growth_state", "value": "stable"}]
    assert _growth_log.distill_rows(ops, "2026-12-19") == []
