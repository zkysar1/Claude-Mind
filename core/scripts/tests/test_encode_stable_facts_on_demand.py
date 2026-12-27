"""The Encode-Stable-Facts Gate's text loads on demand (LLM-reduction item 534).

/aspirations-execute Phase 4 carried the gate's whole 24-line block (G17) on every
execute, though it matters only when a goal is about to issue the Nth discovery
probe for one external resource. The block moved verbatim to
core/config/execute-branches/encode-stable-facts.md. The skill keeps the gate call
itself, at the same place (retrieval-triggers.md G17), so the gate still runs
without the branch file, and points at the file on exit 1 or doubt.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-execute" / "SKILL.md"
BRANCH = ROOT / "core" / "config" / "execute-branches" / "encode-stable-facts.md"
BUDGET = ROOT / "core" / "config" / "hot-path-budget.yaml"
GATE_PY = ROOT / "core" / "scripts" / "encode-stable-facts-gate.py"
BRANCH_REL = "core/config/execute-branches/encode-stable-facts.md"


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def _branch() -> str:
    return BRANCH.read_text(encoding="utf-8")


def _pointer(s: str) -> list[str]:
    lines = s.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith("# Encode-Stable-Facts Gate (G17):"))
    return lines[i:i + 4]


def test_skill_keeps_the_gate_call_where_g17_wired_it():
    s = _skill()
    assert s.count("encode-stable-facts-gate.sh") == 1
    # retrieval-triggers.md G17: Phase 4 pre-execution, before the Intelligent Retrieval Protocol.
    at = s.index("# Encode-Stable-Facts Gate (G17):")
    assert s.index("## Phase 4: Execute") < s.index("ran in Phase 4-pre.") < at
    assert at < s.index("# ── Intelligent Retrieval Protocol")
    p = _pointer(s)
    assert "the Nth discovery probe" in p[0] and "for one external resource" in p[1]
    call = p[2].strip()
    assert call.startswith("#   Bash: bash core/scripts/encode-stable-facts-gate.sh ")
    assert "--resource-id" in call and "--probe-count <N>" in call
    assert "IF exit 1" in p[3] and f"Read {BRANCH_REL} and follow it" in p[3]


def test_the_inline_call_uses_only_flags_the_gate_parses():
    tree = ast.parse(GATE_PY.read_text(encoding="utf-8"))
    flags = {a.value for node in ast.walk(tree) if isinstance(node, ast.Call)
             and getattr(node.func, "attr", "") == "add_argument"
             for a in node.args[:1] if isinstance(a, ast.Constant)}
    used = set(re.findall(r"--[a-z][a-z-]+", _pointer(_skill())[2]))
    assert used and used <= flags, used - flags
    required = {a.args[0].value for a in ast.walk(tree) if isinstance(a, ast.Call)
                and getattr(a.func, "attr", "") == "add_argument"
                and any(k.arg == "required" and getattr(k.value, "value", False) for k in a.keywords)}
    assert required <= used, required - used  # the call is runnable as written


def test_skill_no_longer_carries_the_block():
    s = _skill()
    for literal in ("# ── Encode-Stable-Facts Gate (G17)", "# ── End Encode-Stable-Facts Gate",
                    "Contract: --resource-id", "advisory-loud", "resource-locators.md"):
        assert literal not in s, literal


def test_branch_file_holds_the_block():
    b = _branch()
    assert b.startswith("<!-- Body of /aspirations-execute's Phase 4 Encode-Stable-Facts Gate (G17)")
    assert b.count("```") == 2, "one fenced pseudocode block"
    body = b[b.index("```\n") + 4:b.rindex("```")]
    lines = body.splitlines()
    assert lines[0].startswith("# ── Encode-Stable-Facts Gate (G17) ")
    assert lines[-1].startswith("# ── End Encode-Stable-Facts Gate ")
    assert len(lines) == 24 and all(ln.startswith("#") for ln in lines)
    for literal in ("enforce the three-probe threshold from .claude/rules/encode-stable-facts.md.",
                    '# Contract: --resource-id <canonical id> --probe-count <int> [--override "<text>"]',
                    "# Exit 0 = pass (below threshold, locator found, or override). Exit 1 = block.",
                    "# world/conventions/ before continuing. See core/config/conventions/resource-locators.md.",
                    "#   Bash: bash core/scripts/encode-stable-facts-gate.sh \\",
                    "#   IF exit 1: encode the value discovered so far as a locator, then",
                    "# Fail-open: gate errors (missing world dir, script crash) exit 0 —"):
        assert literal in body, literal


def test_branch_file_fits_its_budget_set():
    sets = yaml.safe_load(BUDGET.read_text(encoding="utf-8"))
    found = [s for s in sets.get("sets", []) if s.get("name") == "execute-branches"]
    assert found, "execute-branches set missing from hot-path-budget.yaml"
    assert BRANCH.stat().st_size <= found[0]["new_file_cap"]
