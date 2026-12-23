"""Pins for reflect-bookkeeping.py encoding-score's two lookups (--violation-cause,
--domain-class-of).

Hypothesis reflection Step 2.7 had the model read world/knowledge/patterns/violations.md
to count one root cause (repetition_count) and look goal.category up in the tree index
(domain_class) before the call. The script now does both, through the helpers that
already exist: source-reliability-record.py's violation_count (the count Step 5 prints)
and learning-ratio.py's load_tree_classes (exact node key, never classify()'s prefix
guess). An explicit --repetition-count or --domain-class still wins. A lookup that
cannot answer never becomes a confident 0 or a guessed class: an unreadable
violations.md exits 3 with repetition_count null and no score, and a missing or
unreadable tree scores neutral with domain_class null, so the model looks it up by hand.
Without the two new flags the output is byte-identical to before.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "reflect-bookkeeping.py"
MODE = SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-hypothesis-1.md"

GATE = {"encoding_gate": {"encode_threshold": 0.40, "skip_threshold": 0.15,
                          "category_class_multiplier": {"framework-meta": 0.60}}}


def _import():
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location("reflect_bookkeeping_lookups", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["reflect_bookkeeping_lookups"] = mod
    spec.loader.exec_module(mod)
    return mod


MOD = _import()


@pytest.fixture()
def world(tmp_path, monkeypatch):
    w = tmp_path / "world"
    (w / "knowledge" / "patterns").mkdir(parents=True)
    (w / "knowledge" / "tree").mkdir(parents=True)
    monkeypatch.setattr(MOD, "WORLD_DIR", w)
    # learning-ratio.py (and the reasoning-bank.py it loads) read _paths.WORLD_DIR at import.
    monkeypatch.setattr(sys.modules["_paths"], "WORLD_DIR", w)
    monkeypatch.setattr(MOD, "_load_memory_pipeline", lambda: (GATE, {}))
    monkeypatch.setattr(MOD, "log_script_decision", lambda *a, **k: None)
    return w


def _violations(w, text):
    (w / "knowledge" / "patterns" / "violations.md").write_text(text, encoding="utf-8")


def _tree(w, nodes_yaml):
    (w / "knowledge" / "tree" / "_tree.yaml").write_text("nodes:\n" + nodes_yaml, encoding="utf-8")


def _run(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["reflect-bookkeeping.py", "encoding-score", *argv])
    with pytest.raises(SystemExit) as exc:
        MOD.main()
    return exc.value.code, json.loads(capsys.readouterr().out)


ENTRY = "### 2026-12-01: slug\n- **Root cause category**: {}\n- **Lesson**: x\n"


# --- without the new flags: byte-identical to the output before this change -------------

# Captured from main (c936f5d873) with the same GATE, through main()'s parser.
BASELINE = [
    ([], '{"subcommand": "encoding-score", "components": {"novelty": 0.5, "outcome_impact": 0.5, '
         '"surprise": 0.0, "goal_relevance": 0.5, "repetition": 0.0}, "base_score": 0.35, '
         '"domain_class": null, "domain_multiplier": 1.0, "precision_items": 0, "precision_bonus": 0.0, '
         '"final_score": 0.35, "encode_threshold": 0.4, "encode_decision": false, "skip_threshold": 0.15, '
         '"band": "review", "summary": "score=0.35 (base=0.35 × mul=1.0 + prec=0.0) → REVIEW '
         '(threshold=0.4)"}\n'),
    (["--novelty", "0.7", "--outcome-impact", "0.5", "--surprise", "6", "--goal-relevance", "1.0",
      "--repetition-count", "3", "--precision-items", "2", "--domain-class", "framework-meta"],
     '{"subcommand": "encoding-score", "components": {"novelty": 0.7, "outcome_impact": 0.5, '
     '"surprise": 0.6, "goal_relevance": 1.0, "repetition": 0.3}, "base_score": 0.635, '
     '"domain_class": "framework-meta", "domain_multiplier": 0.6, "precision_items": 2, '
     '"precision_bonus": 0.05, "final_score": 0.431, "encode_threshold": 0.4, "encode_decision": true, '
     '"skip_threshold": 0.15, "band": "encode", "summary": "score=0.431 (base=0.635 × mul=0.6 + '
     'prec=0.05) → ENCODE (threshold=0.4)"}\n'),
    (["--repetition-count", "0", "--domain-class", "", "--precision-items", "5"],
     '{"subcommand": "encoding-score", "components": {"novelty": 0.5, "outcome_impact": 0.5, '
     '"surprise": 0.0, "goal_relevance": 0.5, "repetition": 0.0}, "base_score": 0.35, '
     '"domain_class": "", "domain_multiplier": 1.0, "precision_items": 5, "precision_bonus": 0.1, '
     '"final_score": 0.45, "encode_threshold": 0.4, "encode_decision": true, "skip_threshold": 0.15, '
     '"band": "encode", "summary": "score=0.45 (base=0.35 × mul=1.0 + prec=0.1) → ENCODE '
     '(threshold=0.4)"}\n'),
]


@pytest.mark.parametrize("argv,expected", BASELINE)
def test_output_without_new_flags_is_byte_identical(world, monkeypatch, capsys, argv, expected):
    # An unreadable violations.md and a broken tree prove neither is read without the flags.
    (world / "knowledge" / "patterns" / "violations.md").mkdir()
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(": : :\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["reflect-bookkeeping.py", "encoding-score", *argv])
    with pytest.raises(SystemExit) as exc:
        MOD.main()
    assert exc.value.code == 0
    assert capsys.readouterr().out == expected


# --- --violation-cause --------------------------------------------------------------------

def test_counts_the_named_cause(world, monkeypatch, capsys):
    _violations(world, ENTRY.format("overconfidence") * 2 + ENTRY.format("`overconfidence`")
                + ENTRY.format("model-error"))
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "overconfidence")
    assert rc == 0
    assert out["repetition_count"] == 3 and out["repetition_source"] == "counted"
    assert out["components"]["repetition"] == 0.3
    assert "repetition_count=3 (counted)" in out["summary"]
    assert "notes" not in out


def test_explicit_repetition_count_wins_and_reads_nothing(world, monkeypatch, capsys):
    (world / "knowledge" / "patterns" / "violations.md").mkdir()  # unreadable if it were read
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "overconfidence", "--repetition-count", "5")
    assert rc == 0
    assert out["repetition_count"] == 5 and out["repetition_source"] == "flag"
    assert out["components"]["repetition"] == 0.5


def test_missing_violations_file_counts_zero_as_absent(world, monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "black-swan")
    assert rc == 0
    assert out["repetition_count"] == 0 and out["repetition_source"] == "absent"
    assert any("violations.md not found" in n for n in out["notes"])


@pytest.mark.parametrize("kind", ["directory", "undecodable"])
def test_unreadable_violations_file_exits_3_with_no_count(world, monkeypatch, capsys, kind):
    path = world / "knowledge" / "patterns" / "violations.md"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"- **Root cause category**: overconfidence\n\xff\xfe\n")
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "overconfidence")
    assert rc == 3
    assert out["repetition_count"] is None and out["repetition_source"] == "unknown"
    assert "final_score" not in out and "band" not in out
    assert any(str(path) in n for n in out["notes"])
    assert "--repetition-count" in out["summary"]


def test_unset_world_is_unknown_not_zero(world, monkeypatch, capsys):
    monkeypatch.setattr(MOD, "WORLD_DIR", None)
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "overconfidence")
    assert rc == 3 and out["repetition_count"] is None and out["repetition_source"] == "unknown"


def test_unknown_cause_is_an_input_error(world, monkeypatch, capsys):
    _violations(world, ENTRY.format("overconfidence"))
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "not-a-cause")
    assert rc == 2 and "not-a-cause" in out["error"] and "final_score" not in out


# --- --domain-class-of --------------------------------------------------------------------

TREE = ("  framework-maintenance:\n    domain_class: framework-meta\n"
        "  blended:\n    domain_class: mixed\n"
        "  untagged:\n    summary: no class\n")


def test_tagged_node_gives_its_class(world, monkeypatch, capsys):
    _tree(world, TREE)
    rc, out = _run(monkeypatch, capsys, "--novelty", "1", "--outcome-impact", "1", "--surprise", "10",
                   "--goal-relevance", "1", "--domain-class-of", "framework-maintenance")
    assert rc == 0
    assert out["domain_class"] == "framework-meta" and out["domain_class_source"] == "tree"
    assert out["domain_multiplier"] == 0.6
    assert "domain_class='framework-meta' (tree)" in out["summary"]


@pytest.mark.parametrize("key,cls,src", [
    ("blended", "mixed", "tree"),          # passed through as the node holds it (multiplier 1.00)
    ("untagged", "", "absent"),
    ("no-such-node", "", "absent"),
    ("framework-other", "", "absent"),     # no prefix guess: classify() would say framework-meta
])
def test_untagged_or_unknown_key_is_neutral(world, monkeypatch, capsys, key, cls, src):
    _tree(world, TREE)
    rc, out = _run(monkeypatch, capsys, "--domain-class-of", key)
    assert rc == 0
    assert out["domain_class"] == cls and out["domain_class_source"] == src
    assert out["domain_multiplier"] == 1.0


def test_explicit_domain_class_wins_and_reads_nothing(world, monkeypatch, capsys):
    (world / "knowledge" / "tree" / "_tree.yaml").write_text(": : :\n", encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, "--domain-class-of", "framework-maintenance",
                   "--domain-class", "framework-meta")
    assert rc == 0
    assert out["domain_class"] == "framework-meta" and out["domain_class_source"] == "flag"
    assert out["domain_multiplier"] == 0.6


@pytest.mark.parametrize("kind", ["missing", "malformed"])
def test_missing_or_unreadable_tree_is_unknown_and_neutral(world, monkeypatch, capsys, kind):
    if kind == "malformed":
        (world / "knowledge" / "tree" / "_tree.yaml").write_text("nodes: [unclosed\n", encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, "--domain-class-of", "framework-maintenance")
    assert rc == 0
    assert out["domain_class"] is None and out["domain_class_source"] == "unknown"
    assert out["domain_multiplier"] == 1.0
    assert any("_tree.yaml" in n for n in out["notes"])
    assert "by hand" in out["summary"] and "--domain-class" in out["summary"]


def test_both_lookups_in_one_call(world, monkeypatch, capsys):
    _violations(world, ENTRY.format("timing-error"))
    _tree(world, TREE)
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "timing-error",
                   "--domain-class-of", "framework-maintenance")
    assert rc == 0
    assert (out["repetition_count"], out["repetition_source"]) == (1, "counted")
    assert (out["domain_class"], out["domain_class_source"]) == ("framework-meta", "tree")


def test_unreadable_violations_with_tree_still_names_the_class(world, monkeypatch, capsys):
    (world / "knowledge" / "patterns" / "violations.md").mkdir()
    _tree(world, TREE)
    rc, out = _run(monkeypatch, capsys, "--violation-cause", "timing-error",
                   "--domain-class-of", "framework-maintenance")
    assert rc == 3 and out["repetition_count"] is None
    assert out["domain_class"] == "framework-meta" and "final_score" not in out


# --- the mode file --------------------------------------------------------------------------

def test_step_27_passes_the_lookup_flags_and_keeps_the_by_hand_fallback():
    text = MODE.read_text(encoding="utf-8")
    step = text[text.index("## Step 2.7:"):text.index("## Step 2.8:")]
    assert '--domain-class-of "{goal.category}"' in step
    assert "--violation-cause" in step
    assert "lookup_tree_node" not in step
    assert "from violations.md" not in step
    # When the script cannot answer, the model still has today's lookup and the explicit flags.
    assert "Exit 3" in step and 'domain_class_source "unknown"' in step
    assert "--repetition-count R" in step and "--domain-class CLS" in step
