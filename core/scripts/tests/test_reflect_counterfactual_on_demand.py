"""Hypothesis-mode Step 2.6c's body loads only past its gate (LLM-reduction item 457).

/reflect-on-outcome's Hypothesis mode read outcome-hypothesis-1.md whole on every
full-path run, including Step 2.6c's SIMULATE, LABELING and EXTRACT parts, which
run only when the high-surprise / high-cost gate passes. Those parts moved
verbatim to core/config/reflect-modes/outcome-hypothesis-counterfactual.md; the
gate stays inline and names the file. Three blocks of history moved word for
word to core/config/rationale/reflect-on-outcome.md: the CORRECTED-exemption
subsection (Step 0.5), the goal_id history in Step 2.6b's template, and Step
7.5b's retirement paragraphs. Every live rule stays in the mode files.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
MODES = ROOT / "core" / "config" / "reflect-modes"
PART1 = MODES / "outcome-hypothesis-1.md"
PART2 = MODES / "outcome-hypothesis-2.md"
BODY = MODES / "outcome-hypothesis-counterfactual.md"
RATIONALE = ROOT / "core" / "config" / "rationale" / "reflect-on-outcome.md"
BUDGET = ROOT / "core" / "config" / "hot-path-budget.yaml"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


def test_gate_stays_inline_and_the_read_follows_it():
    step = _section(_read(PART1), "## Step 2.6c:", "## Step 2.7:")
    for literal in ("high_surprise = abc_chain.consequence.surprise_level >= 7",
                    "IF NOT (high_surprise OR high_cost):",
                    "SKIP to Step 2.7"):
        assert literal in step, literal
    read = "Gate passed: Read core/config/reflect-modes/outcome-hypothesis-counterfactual.md"
    assert read in step
    assert step.index("SKIP to Step 2.7") < step.index(read)
    assert "A failed Read: say so and record nothing." in step


def test_part1_no_longer_carries_the_gated_body():
    step = _section(_read(PART1), "## Step 2.6c:", "## Step 2.7:")
    for literal in ("# SIMULATE", "# LABELING (MANDATORY", "# EXTRACT", "reasoning-bank-add.sh",
                    "COUNTERFACTUAL ROLLOUT:"):
        assert literal not in step, literal


def test_body_file_says_when_to_read_it_and_holds_the_three_parts():
    body = _read(BODY)
    head = body.splitlines()[0]
    assert head.startswith("<!-- Body of /reflect-on-outcome's Hypothesis mode Step 2.6c")
    assert "Read only once the Step 2.6c gate in outcome-hypothesis-1.md passes" in head
    for literal in ("# SIMULATE — hold the Antecedent (Step 2 abc_chain.antecedents) FIXED",
                    "# LABELING (MANDATORY",
                    "A simulated delta MUST NOT enter the accuracy stats (Step 7)",
                    "echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh",
                    'tags (MUST include "simulated",',
                    'Log: "COUNTERFACTUAL ROLLOUT:',
                    'Log: "Step 2.6c: counterfactual(s) explored, no transferable lesson'):
        assert literal in body, literal
    assert body.count("```") == 2


def test_body_file_sits_under_the_reflect_modes_cap():
    sets = yaml.safe_load(_read(BUDGET))["sets"]
    cap = next(s["new_file_cap"] for s in sets if s.get("name") == "reflect-modes")
    assert len(BODY.read_bytes()) < cap


def test_corrected_exemption_stays_inline_and_its_history_moved():
    text = _read(PART1)
    gate = _section(text, 'IF horizon == "session":', 'IF horizon == "short"')
    assert "EXCEPT when" in gate and "CORRECTED" in gate
    assert "core/config/rationale/reflect-on-outcome.md" in gate
    assert "### Why CORRECTED is exempt" not in text
    rationale = _read(RATIONALE)
    assert "## Why CORRECTED is exempt from the surprise gate (Step 0.5" in rationale
    assert "A rail that only fires when someone reaches past their own path is" in rationale


def test_goal_id_field_keeps_its_live_rules_and_its_history_moved():
    step = _section(_read(PART1), "## Step 2.6b:", "## Step 2.6c:")
    assert '    goal_id: "{goal.id}"   # CANONICAL join key' in step
    for literal in ("ENCLOSING loop goal whose iteration invoked this reflection, NOT the hypothesis.",
                    "experience-read --goal and the recurring-close Phase 4.25 canary match on it.",
                    "NO enclosing goal (a bare /reflect outside a goal iteration)? OMIT the field.",
                    "Do not fabricate one."):
        assert literal in step, literal
    assert "Measured live 2026-07-31" not in step
    section = _section(_read(RATIONALE), "(Step 2.6b goal_id)", "## Why counterfactual rollout")
    assert "Measured live 2026-07-31 (echo, g-001-08)" in section
    assert "a wrong one would satisfy a gate falsely." in section


def test_step_7_5b_keeps_its_skip_rule_and_its_history_moved():
    step = _section(_read(PART2), "## Step 7.5b:", "## Step 7.6:")
    assert "**Skip this step; do not attempt an entity_index write.**" in step
    assert "Decision (g-115-2047)" not in step
    rationale = _read(RATIONALE)
    assert "## Why Step 7.5b is retired (Step 7.5b, g-115-2047)" in rationale
    assert "Decision (g-115-2047): **retire, do not implement.**" in rationale
