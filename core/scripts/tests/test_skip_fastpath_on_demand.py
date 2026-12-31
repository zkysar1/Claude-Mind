"""Phase 4.0's SKIP fast-path body loads on demand (LLM-reduction item 585).

/aspirations-execute carried Phase 4.0's body (the skip-fastpath-eval.sh call and
its RETRY / PROVISION / CREATE_BLOCKER / NO_COMPONENT branches) and its
CREATE_BLOCKER Protocol section on every execute, though both run only when the
goal's skill returned INFRASTRUCTURE_UNAVAILABLE or RESOURCE_BLOCKED at
preflight. Both moved verbatim to core/config/execute-branches/skip-fastpath.md.
The skill keeps Phase 4.0's heading and its first paragraph (which still names
skip-fastpath-eval.sh and both markers), the CREATE_BLOCKER Protocol heading
between 4.0 and 4.1 (checklist AQ1), and one pointer line under each.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"
BRANCH = ROOT / "core" / "config" / "execute-branches" / "skip-fastpath.md"
BUDGET = ROOT / "core" / "config" / "hot-path-budget.yaml"
BRANCH_REL = "core/config/execute-branches/skip-fastpath.md"


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def _branch() -> str:
    return BRANCH.read_text(encoding="utf-8")


def _section(text: str, head: str, nxt: str) -> str:
    return text[text.index(head):text.index(nxt)]


def test_skill_keeps_both_headings_in_order_with_a_pointer_under_each():
    s = _skill()
    p40 = s.index("## Phase 4.0: Structured SKIP Fast-Path (with Recovery Attempt)")
    pcb = s.index("## CREATE_BLOCKER Protocol")
    p41 = s.index("## Phase 4.1: Post-Execution Guardrail Consultation")
    assert p40 < pcb < p41
    phase40 = s[p40:pcb]
    for kept in ("INFRASTRUCTURE_UNAVAILABLE", "RESOURCE_BLOCKED", "`skip-fastpath-eval.sh` maps",
                 "runs ONE recovery probe via"):
        assert kept in phase40, kept
    assert f"On either marker: Read `{BRANCH_REL}` and follow it." in phase40
    cb = s[pcb:p41]
    assert f"`{BRANCH_REL}` § CREATE_BLOCKER Protocol" in cb
    assert "`load-create-blocker-protocol.sh`" in cb


def test_skill_no_longer_carries_either_body():
    s = _skill()
    assert "create-blocker.sh \\" not in s
    assert "Bash: bash core/scripts/skip-fastpath-eval.sh" not in s
    for literal in ('next_action = "NO_COMPONENT"', "signal_count < 2", "Execution-diary breadcrumbs",
                    "Single source of truth for blocker creation.", "Both gates are non-negotiable"):
        assert literal not in s, literal


def test_branch_file_holds_both_bodies():
    b = _branch()
    assert b.startswith("<!-- Body of /aspirations-execute's Phase 4.0 Structured SKIP Fast-Path")
    assert b.count("```") == 4, "two fenced pseudocode blocks"
    phase40 = _section(b, "## Phase 4.0 body", "## CREATE_BLOCKER Protocol")
    for literal in ("Bash: bash core/scripts/skip-fastpath-eval.sh \\",
                    "--goal-skill {goal.skill} --skip-result {result}",
                    "[--retry-attempted]",
                    'next_action = "RETRY"', 'next_action = "PROVISION"',
                    'next_action = "CREATE_BLOCKER" → follow CREATE_BLOCKER protocol below',
                    'next_action = "NO_COMPONENT"',
                    "CREATE_BLOCKER with `signal_count < 2`, add an alternative probe",
                    "Execution-diary breadcrumbs"):
        assert literal in phase40, literal
    cb = b[b.index("## CREATE_BLOCKER Protocol"):]
    for literal in ("Single source of truth for blocker creation.",
                    "Bash: bash core/scripts/create-blocker.sh \\",
                    "--goal-id <id> --source <world|agent> --aspiration-id <asp-id>",
                    "--intended-participants agent",
                    "Read JSON: act on flags; perform each entry in next_steps_for_llm.",
                    "Both gates are non-negotiable: never skip `blocker-create-gate.py` or `capability-gate.py`.",
                    "`rb-226/246/258/245`"):
        assert literal in cb, literal
    # blocker-create-gate runs before capability-gate in the pipeline the section names.
    assert cb.index("blocker-create-gate →") < cb.index("capability-gate →")


def test_branch_file_fits_its_budget_set():
    sets = yaml.safe_load(BUDGET.read_text(encoding="utf-8"))
    found = [s for s in sets.get("sets", []) if s.get("name") == "execute-branches"]
    assert found, "execute-branches set missing from hot-path-budget.yaml"
    assert BRANCH.stat().st_size <= found[0]["new_file_cap"]
