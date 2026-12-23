"""Pins for _context_quality_rollup (experiential-index by_context_quality).

reflect-on-outcome kept by_context_quality by hand and recompute-index never
wrote it, so each recompute erased it. recompute-index now derives it from the
pipeline and the reflection makes one call instead of editing the file.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))
import _context_quality_rollup as cqr  # noqa: E402

SKILL = SCRIPTS_DIR.parent.parent / ".claude" / "skills" / "reflect-on-outcome" / "SKILL.md"


def rec(cat, usefulness=None, most=None, least=None, gaps=None, reflected=True,
        top_level_gaps=None, manifest=True):
    r = {"category": cat, "outcome": "CONFIRMED", "reflected": reflected}
    if manifest:
        cq = {}
        if usefulness:
            cq["usefulness"] = usefulness
        if most:
            cq["most_valuable_source"] = most
        if least:
            cq["least_valuable_source"] = least
        m = {"context_quality": cq}
        if gaps is not None:
            m["context_gaps_identified"] = gaps
        r["context_consulted"] = m
    if top_level_gaps is not None:
        r["context_gaps_identified"] = top_level_gaps
    return r


def test_counts_buckets_rate_and_layers():
    out = cqr.rollup([
        rec("a", "helpful", most="tree:execution", least="pattern:sig-3"),
        rec("a", "misleading", most="none", least="rb:rb-9"),
        rec("a", None),
        rec("b", "neutral", gaps=[{"type": "missed_tree_node"}, {"type": "missed_pattern"}]),
    ])
    a = out["a"]
    assert (a["total"], a["rated"], a["helpful"], a["misleading"], a["pending"]) == (3, 2, 1, 1, 1)
    assert a["helpful_rate"] == 0.5
    assert a["source_helpful"] == {"tree": 1}
    assert a["source_noise"] == {"pattern": 1, "rb": 1}
    assert (a["full_context"], a["context_gap_identified"]) == (3, 0)
    b = out["b"]
    assert b["context_gap_identified"] == 1 and b["full_context"] == 0
    assert b["gap_types"] == {"missed_tree_node": 1, "missed_pattern": 1}


def test_records_without_a_manifest_are_left_out():
    assert cqr.rollup([rec("a", manifest=False)]) == {}


def test_top_level_gaps_count_and_unreflected_is_not_full_context():
    out = cqr.rollup([rec("a", top_level_gaps=[{"type": "missed_pattern"}]),
                      rec("a", reflected=False)])["a"]
    assert out["context_gap_identified"] == 1
    assert out["reviewed"] == 1 and out["full_context"] == 0


def test_unknown_usefulness_is_pending_and_zero_rated_rate_is_zero():
    out = cqr.rollup([rec("a", "great")])["a"]
    assert out["pending"] == 1 and out["rated"] == 0 and out["helpful_rate"] == 0.0


def test_yaml_lines_parse_back_to_the_rollup():
    data = cqr.rollup([rec("a", "helpful", most="tree:x"), rec("b", gaps=[{"type": "t"}])])
    parsed = yaml.safe_load("\n".join(cqr.yaml_lines(data)) + "\n")
    assert parsed["by_context_quality"] == data


def test_empty_rollup_is_an_empty_map():
    assert yaml.safe_load("\n".join(cqr.yaml_lines({})) + "\n") == {"by_context_quality": {}}


def test_reflect_makes_one_recompute_call_and_no_hand_edits():
    # Step 7.7f lives in the hypothesis mode file the skill routes to; the
    # no-hand-edit checks cover the skill and every one of its mode files.
    mode = SCRIPTS_DIR.parent / "config" / "reflect-modes" / "outcome-hypothesis-2.md"
    skill = SKILL.read_text(encoding="utf-8")
    assert "core/config/reflect-modes/outcome-hypothesis-2.md" in skill
    text = mode.read_text(encoding="utf-8")
    part1 = text[text.index("# Part 1: Experiential Index"):text.index("# Part 2:")]
    assert "Bash: experience-recompute-index.sh" in part1
    every = "\n".join([skill] + [f.read_text(encoding="utf-8")
                                 for f in sorted(mode.parent.glob("outcome-*.md"))])
    assert "Read agents/<agent>/experiential-index.yaml" not in every
    assert "Write updated experiential-index.yaml" not in every
