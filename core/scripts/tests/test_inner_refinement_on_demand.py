"""The Inner Refinement loop loads on demand (LLM-reduction item 421).

/aspirations-execute Phase 4 carried the whole Self-Refine loop (g-306-10) on
every execute, though it runs only when a goal carries `inner_refinement`. The
body moved verbatim to core/config/execute-branches/inner-refinement.md; the
skill keeps the opt-in test and the clamp, so recognising the case never needs
the branch file. Phase 4.7 kept its call and the advice the model acts on, and
lost the text the recommender banner and the full-suite rule already say.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from aspirations import INNER_REFINEMENT_MAX_ITERS_CAP  # noqa: E402

SKILL = ROOT / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"
BRANCH = ROOT / "core" / "config" / "execute-branches" / "inner-refinement.md"
BUDGET = ROOT / "core" / "config" / "hot-path-budget.yaml"


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def _branch() -> str:
    return BRANCH.read_text(encoding="utf-8")


def _phase(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


def test_skill_reads_the_branch_file_under_the_opt_in_test():
    s = _skill()
    lines = s.splitlines()
    gate = [i for i, ln in enumerate(lines) if ln.strip() == "IF goal.inner_refinement is not null:"]
    assert len(gate) == 1, gate
    body = "\n".join(lines[gate[0] + 1:gate[0] + 3])
    assert "Read core/config/execute-branches/inner-refinement.md and follow it" in body
    # The opt-in sits after the primary action, inside Phase 4's block.
    assert s.index("result = invoke goal.skill with goal.args") < s.index(
        "IF goal.inner_refinement is not null:") < s.index("## Phase 4.04")


def test_skill_keeps_the_clamp_and_the_off_default():
    s = _skill()
    m = re.search(r"clamped to INNER_REFINEMENT_MAX_ITERS_CAP = (\d+)", s)
    assert m, "the skill must state the clamp beside the Read"
    assert int(m.group(1)) == INNER_REFINEMENT_MAX_ITERS_CAP
    assert "ABSENT or null = OFF" in s


def test_skill_no_longer_carries_the_loop():
    s = _skill()
    for literal in ("FOR pass_n", "SATISFICED", "INNER-REFINEMENT", "max_passes",
                    "# ── End Inner Refinement"):
        assert literal not in s, literal


def test_branch_file_holds_the_loop():
    b = _branch()
    assert b.startswith("<!-- Body of /aspirations-execute's Phase 4 Inner Refinement loop")
    for literal in ("IF goal.inner_refinement is not null:",
                    "cap = INNER_REFINEMENT_MAX_ITERS_CAP",
                    "max_passes = min(int(ir.max_iters), cap)",
                    "FOR pass_n in 1..max_passes:",
                    'IF critique == "SATISFICED":',
                    "result = LLM regenerate `result` addressing each gap named in `critique`",
                    "re-persist the final refined `result`",
                    "# ── End Inner Refinement"):
        assert literal in b, literal
    assert b.count("```") == 2, "one fenced pseudocode block"


def test_branch_file_fits_its_budget_set():
    sets = yaml.safe_load(BUDGET.read_text(encoding="utf-8"))
    found = [s for s in sets.get("sets", []) if s.get("name") == "execute-branches"]
    assert found, "execute-branches set missing from hot-path-budget.yaml"
    assert BRANCH.stat().st_size <= found[0]["new_file_cap"]


def test_phase_4_7_keeps_the_call_and_the_advice():
    p = _phase(_skill(), "### Phase 4.7:", "## Batched Execution")
    for literal in ('IF outcome_class != "routine":',
                    "Bash: bash core/scripts/full-suite-recommender.sh <goal.id> --outcome-class <outcome_class>",
                    "The LLM SHOULD run the recommended commands before Phase 5 verify",
                    "Skip only if the changes are clearly non-behavioral",
                    "core/config/rationale/aspirations-execute.md"):
        assert literal in p, literal
    for gone in ("Quiet skip", "short-circuits internally", "Companion rule:",
                 "Cross-reference: `world/conventions/post-execution.md`"):
        assert gone not in p, gone


def test_dropped_phase_4_7_text_is_still_said_where_it_acts():
    rec = (ROOT / "core" / "scripts" / "full-suite-recommender.py").read_text(encoding="utf-8")
    assert 'if outcome_class == "routine":' in rec
    assert 'print("Rule: .claude/rules/run-full-suite-after-deep-code.md")' in rec
    assert "post-execution.md Step 2.b.1 mandates this pre-push" in rec
    rule = (ROOT / ".claude" / "rules" / "run-full-suite-after-deep-code.md").read_text(encoding="utf-8")
    assert "`world/conventions/post-execution.md` Step 2.b.1 already mandates" in rule


def test_pre_apply_consult_comment_keeps_the_ssot_pointer():
    s = _skill()
    assert "SSOT for the predicate is the docstring in core/scripts/pre-apply-consult-gate.py" in s
    assert "re-sync this comment when it changes" in s
    assert "Bash: bash core/scripts/pre-apply-consult-gate.sh <goal.id>" in s
    gate = (ROOT / "core" / "scripts" / "pre-apply-consult-gate.py").read_text(encoding="utf-8")
    assert "g-115-4358 was filed HIGH to widen an" in gate
    assert "When this predicate changes, re-sync all five." in gate
