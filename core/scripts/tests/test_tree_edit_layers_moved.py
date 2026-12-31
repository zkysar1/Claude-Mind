"""/tree's explanation prose lives in rationale (LLM-reduction item 574).

The edit sub-command's three-layer note and the Constraints' growth-log history
parenthetical moved word for word to core/config/rationale/tree-edit-layers.md.
The one fact only the Layer A bullet carried, that the hook also stamps
`last_updated` in `_tree.yaml`, stays in step 3's comment, and the hook does
write it (tree-front-matter-sync.py `_bump_tree_yaml_last_updated`).
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "tree" / "SKILL.md"
WHY = REPO / "core" / "config" / "rationale" / "tree-edit-layers.md"
HOOK = REPO / "core" / "scripts" / "tree-front-matter-sync.py"
POINTER = "Which fields the hook owns and why: `core/config/rationale/tree-edit-layers.md`."


def _edit_section(text):
    start = text.index("## Sub-Command: /tree edit <key>\n")
    return text[start:text.index("\n## ", start + 1)]


def test_edit_keeps_a_pointer_and_step_3_names_the_tree_yaml_write():
    text = SKILL.read_text(encoding="utf-8")
    sec = _edit_section(text)
    assert "Three-layer consistency model" not in text and "guard-503" not in text
    assert sec.index("Layer A cannot do mechanically.") < sec.index(POINTER) < sec.index("# 1. Get node metadata")
    step3 = sec[sec.index("# 3. (Caller makes edits"):sec.index("# 4. Layer B")]
    flat = " ".join(step3.replace("#", " ").split())
    assert "last_updated (front matter and `_tree.yaml`) + trigger.session + trigger.source" in flat
    assert "Do NOT manually re-stamp those fields — the hook owns them." in flat
    assert "def _bump_tree_yaml_last_updated(" in HOOK.read_text(encoding="utf-8")


def test_growth_log_rule_stays_and_its_history_moved():
    text = SKILL.read_text(encoding="utf-8")
    cons = text[text.index("## Constraints\n"):text.index("\n## ", text.index("## Constraints\n") + 1)]
    assert "`tree_growth_log` is written BY THE SCRIPTS, not by hand (g-115-3210)" in cons
    assert "add it to `core/scripts/_growth_log.py` so BOTH the CLI and the daemon get\n  it.\n" in cons
    assert "This line previously read" not in text


def test_rationale_holds_both_blocks():
    why = WHY.read_text(encoding="utf-8")
    assert "## The three-layer consistency model" in why
    assert "## Why tree_growth_log is written by the scripts" in why
    for moved in ("- **Layer A** (`tree-sync-check.sh` PostToolUse hook → `tree-front-matter-sync.py`)",
                  "in-flight goal if missing), and `_tree.yaml.<key>.last_updated`.",
                  "- **Layer C** (`guard-503`) reminds direct-Edit callers (those who skip",
                  "(This line previously read \"Always append ... for every structural",
                  "3.7 months.)"):
        assert moved in why, moved
