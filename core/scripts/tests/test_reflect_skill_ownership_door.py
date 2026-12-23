"""The /reflect --full-cycle path asks the shared ownership door ().

review-hypotheses Step 1.6 and the close nudge call core/scripts/reflection-ownership-split.py, which holds a
live owner's records (test_reflection_ownership_split_cli.py pins that behaviour). /reflect Phase A step 2 carried
the same rule as prose only, and on 2026-11-19 a full-cycle pass reflected two records a live owner had resolved an
hour before. These tests pin that the Phase A text names the script, so the rule cannot drift back into a hand check.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CALL = "py -3 core/scripts/reflection-ownership-split.py"


def _phase_a() -> str:
    # The --full-cycle body moved out of the skill into its own file (LLM reduction, item 43).
    text = (ROOT / "core" / "config" / "reflect-modes" / "full-cycle.md").read_text(encoding="utf-8")
    start = text.index("# Phase A: Outcome Reflection")
    return text[start:text.index("# Phase B: Self-Model Reflection", start)]


def test_phase_a_calls_the_shared_ownership_door():
    assert CALL in _phase_a()


def test_phase_a_chains_only_the_owned_buckets_and_abstains_on_held():
    a = _phase_a()
    assert "split.mine + split.unowned + split.reclaimable" in a
    assert "split.held is an ABSTENTION" in a


def test_the_script_the_skill_names_exists():
    assert (ROOT / "core" / "scripts" / "reflection-ownership-split.py").is_file()
