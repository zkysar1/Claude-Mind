"""The tree-growth bound reaches the script writers the gate's hook cannot see.

tree-growth-gate.py binds Edit-tool writes (PreToolUse). decision-rules-append.py
(Phase 8e, every deep goal) writes a node body itself, which is not a tool call, so
on 2026-10-22 it was the one code writer still appending past the gate.
_tree_growth_bound runs the gate's own decide() for such a writer. Pinned here:
  - near the cap a decision-rules append is refused with the gate's remedy, and
    nothing is written (a dry run reports the same refusal);
  - below the band the same append lands (the positive control);
  - a bound that cannot be evaluated never blocks the append;
  - the append keeps the node's own line endings, the bytes the bound measures.

The subprocess carries MIND_WORLD so WORLD_DIR is the tmp world (conftest pops it
from the pytest process only) and STORAGE_BACKEND=local (guard-955).
"""
from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
APPEND = SCRIPTS / "decision-rules-append.py"
sys.path.insert(0, str(SCRIPTS))

import _tree_growth_bound as bound  # noqa: E402

HEAD = """---
topic: "Test Node"
last_updated: '2026-08-01'
---

# Test Node

"""
RULES = ("\n## Decision Rules\n\n"
         "- IF the cache reads stale THEN re-read the store copy — source: g-000-00\n")
SHORT = '{"if":"a second probe returns zero","then":"positive-control that one too"}'
LONG = ('{"if":"a second probe returns zero","then":"positive-control that one too, '
        + "and record the control beside the reading " * 20 + '"}')
BAND = 47_000      # in the band: 80% of the Read cap is ~46,000 B, the cap ~57,500 B
OVER_CAP = 58_000


def _node_text(size):
    """A node of about `size` bytes (LF), its bulk in a plain body section."""
    filler = "Body text that a later reader needs.\n"
    n = max(0, (size - len(HEAD) - len(RULES)) // len(filler))
    return HEAD + filler * n + RULES


def _world(tmp_path, size, newline="\n"):
    node = tmp_path / "world" / "knowledge" / "tree" / "system" / "testnode" / "node.md"
    node.parent.mkdir(parents=True, exist_ok=True)
    node.write_bytes(_node_text(size).replace("\n", newline).encode("utf-8"))
    (tmp_path / "meta").mkdir(exist_ok=True)
    return node


def _run(tmp_path, node, stdin, *extra):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(tmp_path / "world"), "MIND_META": str(tmp_path / "meta"),
                "MIND_AGENT": "alpha", "MIND_SID": "caeb1579-54b2-4fdc-b99f-fd23b4ebbba2",
                "STORAGE_BACKEND": "local"})  # guard-955: never own-cloud in a test
    return subprocess.run(
        [sys.executable, str(APPEND), "--goal", "g-000-01", "--node-path", str(node), *extra],
        input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=60, env=env,
    )


# ------------------------------------------------------------- the helper


def test_the_helper_returns_the_gates_rule_and_its_own_refusal_text(tmp_path):
    node = _world(tmp_path, OVER_CAP)
    refused = bound.check(node, node.read_bytes().decode("utf-8") + "- x\n")
    assert refused is not None and refused[0] == "ceiling"
    assert refused[1].startswith("REFUSED: tree-growth gate.")
    assert "tree-add-child-node.sh --parent-file" in refused[1]


def test_a_file_outside_the_tree_is_never_bounded(tmp_path):
    f = tmp_path / "notes" / "big.md"
    f.parent.mkdir()
    f.write_bytes(_node_text(OVER_CAP).encode("utf-8"))
    assert bound.check(f, f.read_bytes().decode("utf-8") + "- x\n") is None


# ------------------------------------------- decision-rules-append, bounded


@pytest.mark.parametrize("extra", [(), ("--dry-run",)], ids=["write", "dry-run"])
def test_a_long_rule_on_a_node_in_the_band_is_refused_and_nothing_is_written(tmp_path, extra):
    node = _world(tmp_path, BAND)
    before = node.read_bytes()
    r = _run(tmp_path, node, LONG, *extra)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "▸ DECISION RULE: refused (tree-growth band): - IF a second probe" in r.stdout
    assert "tree-add-child-node.sh --parent-file" in r.stdout        # the gate's remedy
    assert "These rules go to the child of this node" in r.stdout
    assert r.stdout.rstrip().endswith("appended=0 skipped=0 refused=1")
    assert "appended: - IF" not in r.stdout
    assert node.read_bytes() == before


def test_a_short_rule_on_a_node_in_the_band_is_appended(tmp_path):
    node = _world(tmp_path, BAND)
    r = _run(tmp_path, node, SHORT)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "appended=1" in r.stdout
    assert "positive-control that one too" in node.read_bytes().decode("utf-8")


def test_any_rule_on_a_node_over_the_cap_is_refused(tmp_path):
    node = _world(tmp_path, OVER_CAP)
    before = node.read_bytes()
    r = _run(tmp_path, node, SHORT)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "refused (tree-growth ceiling)" in r.stdout
    assert "/tree split-overcap" in r.stdout          # the node is already past the cap
    assert node.read_bytes() == before


def test_a_long_rule_on_a_small_node_is_appended(tmp_path):
    """Positive control: the bound binds only near the cap."""
    node = _world(tmp_path, 2_000)
    r = _run(tmp_path, node, LONG)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "appended=1" in r.stdout
    assert "record the control beside the reading" in node.read_bytes().decode("utf-8")


def test_a_bound_that_cannot_be_evaluated_never_blocks_the_append(tmp_path, monkeypatch, capsys):
    node = _world(tmp_path, BAND)       # the real bound would refuse LONG here
    spec = importlib.util.spec_from_file_location("decision_rules_append", APPEND)
    dra = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dra)

    def broken(path, text):
        raise RuntimeError("tree-growth-gate.py did not load")

    monkeypatch.setattr(dra, "growth_bound", broken)
    monkeypatch.setattr(dra, "AGENT_DIR", None)        # no marker in a real agent dir
    monkeypatch.setattr(dra, "_stamp_front_matter", lambda p: None)
    monkeypatch.setattr(sys, "argv", ["decision-rules-append.py", "--goal", "g-000-01",
                                      "--node-path", str(node)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(LONG))
    dra.main()
    out = capsys.readouterr()
    assert "tree-growth bound not evaluated" in out.err
    assert "appended=1" in out.out
    assert "record the control beside the reading" in node.read_bytes().decode("utf-8")


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_append_keeps_the_nodes_line_endings(tmp_path, newline):
    node = _world(tmp_path, 2_000, newline)
    r = _run(tmp_path, node, SHORT)
    assert r.returncode == 0, (r.stdout, r.stderr)
    data = node.read_bytes()
    assert "positive-control that one too" in data.decode("utf-8")
    if newline == "\n":
        assert b"\r\n" not in data
    else:
        assert data.count(b"\r\n") == data.count(b"\n")
