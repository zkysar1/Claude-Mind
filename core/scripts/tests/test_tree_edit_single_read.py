"""/tree edit reads the node's metadata once (LLM-reduction item 539).

Step 1 runs `tree-read.sh --node <key>`, which returns the node's `summary`.
Q2 (SUMMARY DRIFT) used to run the same call again to see that summary. Between
the two, only the caller's Edits and the Layer A hook run, and the hook never
writes `summary` (tree-front-matter-sync.py), so Q2 now uses step 1's value and
re-runs step 1 only when it printed none.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "tree" / "SKILL.md"
HOOK = REPO / "core" / "scripts" / "tree-front-matter-sync.py"


def _edit_section():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("## Sub-Command: /tree edit <key>\n")
    return text[start:text.index("\n## ", start + 1)]


def test_edit_reads_the_node_metadata_once():
    sec = _edit_section()
    assert sec.count("tree-read.sh --node <key>") == 1
    assert "# 1. Get node metadata\nnode=$(bash core/scripts/tree-read.sh --node <key>)" in sec


def test_q2_uses_step_1_summary_and_keeps_the_fallback():
    sec = _edit_section()
    q2 = sec[sec.index("Q2 — SUMMARY DRIFT"):sec.index("Q3 — EDIT CATEGORIZATION")]
    assert "step 1's `summary`" in q2
    assert "re-run step 1 once" in q2
    assert "tree-update.sh --set <key> summary" in q2


def test_layer_a_hook_never_writes_summary():
    hook = HOOK.read_text(encoding="utf-8")
    doc = hook.split('"""')[1]
    assert "Layer A NEVER touches semantic fields" in doc and "_tree.yaml summary" in doc
    assert '["summary"]' not in hook and "'summary'" not in hook and '"summary":' not in hook
