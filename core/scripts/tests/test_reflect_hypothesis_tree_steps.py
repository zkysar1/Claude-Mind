"""Hypothesis reflection Steps 8.25 and 8.5 (LLM-reduction item 343).

Both steps dumped the whole tree index (`world-cat.sh knowledge/tree/_tree.yaml`) and
neither used it: 8.25 works on the nodes consulted "from context", whose `file` the
retrieval already returned. 8.5 re-ran the growth check that /reflect-tree-update runs
after counting the article, and told the model to add a category to `_tree.yaml`
`unmapped_categories` by hand, which settings.json denies and no script writes. 8.5 now
asks the category registry instead.
"""
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
import _category_registry as reg  # noqa: E402

MODE = ROOT / "core" / "config" / "reflect-modes" / "outcome-hypothesis-2.md"
TREE_UPDATE = ROOT / ".claude" / "skills" / "reflect-tree-update" / "SKILL.md"


def _text():
    return MODE.read_text(encoding="utf-8")


def _step(start, end):
    text = _text()
    return text[text.index(start):text.index(end)]


def test_neither_step_nor_the_tail_dumps_the_tree_index():
    tail = _text()[_text().index("## Step 8.25: Knowledge Reconciliation Sweep"):]
    assert "world-cat.sh knowledge/tree/_tree.yaml" not in tail
    assert "Read core/config/tree.yaml" not in tail


def test_step_8_25_keeps_its_gate_and_its_judgment():
    step = _step("## Step 8.25: Knowledge Reconciliation Sweep", "## Step 8.5")
    assert "IF hypothesis was CORRECTED or had surprise >= 5 or encoding_score >= 0.6:" in step
    assert "For each node consulted during this hypothesis lifecycle (from context):" in step
    assert '"post-reflection-reconciliation"' in step
    assert "wm-append.sh knowledge_debt" in step


def test_step_8_5_leaves_the_growth_check_to_reflect_tree_update():
    step = _step("## Step 8.5: Tree Growth Trigger", "## Tree Update Protocol")
    for gone in ("tree-read.sh --decompose-candidates", "ready_to_split", "split_threshold"):
        assert gone not in step, gone
    assert "/reflect-tree-update" in step
    # The check it defers to is still there, after the article count is incremented ...
    skill = TREE_UPDATE.read_text(encoding="utf-8")
    assert skill.index('"field": "article_count"') < skill.index("Bash: tree-growth-check.sh <node-key> --apply")
    # ... and this mode file still invokes that skill after Step 8.5.
    text = _text()
    protocol = text[text.index("## Tree Update Protocol"):]
    assert text.index("## Step 8.5") < text.index("## Tree Update Protocol")
    assert "invoke `/reflect-tree-update`" in protocol


def test_step_8_5_asks_the_registry_and_writes_no_unmapped_category():
    step = _step("## Step 8.5: Tree Growth Trigger", "## Tree Update Protocol")
    assert 'bash core/scripts/category-resolve.sh --label "<category>"' in step
    assert "no-node or no-category" in step
    assert "core/config/conventions/category-registry.md" in step
    assert "Add to _tree.yaml unmapped_categories" not in step
    assert "unmapped_categories added" not in step


def test_the_two_answers_the_step_names_are_what_the_registry_returns():
    rows = [{"id": "cat-00000001", "label": "release-notes", "definition": "What changed",
             "tree_node": None, "updated": "2026-01-01T00:00:00"},
            {"id": "cat-00000002", "label": "loop-hygiene", "definition": None,
             "tree_node": "loop-hygiene", "updated": "2026-01-01T00:00:00"}]
    index = reg.Index(rows)
    nodes = {"loop-hygiene"}
    assert reg.resolve(index, "release-notes", nodes)["answer"] == "no-node"   # known, no node
    assert reg.resolve(index, "outage-log", nodes)["answer"] == "no-category"  # unknown
    assert reg.resolve(index, "loop-hygiene", nodes)["answer"] == "node"
    json.dumps(reg.resolve(index, "release-notes", nodes))                     # one JSON object per label


def test_checklist_and_reflect_skill_point_at_the_mode_file():
    checklist = (ROOT / "core" / "config" / "verification-checklist.md").read_text(encoding="utf-8")
    assert ("`core/config/reflect-modes/outcome-hypothesis-2.md` (read by `/reflect-on-outcome "
            "--on-hypothesis`) has Step 8.25 post-reflection reconciliation") in checklist
    assert "`reflect/SKILL.md` has Step 8.25" not in checklist
    # Item 479 moved /reflect's Integration Points list, this line included, word for word
    # into the rationale file the skill points at.
    skill = (ROOT / ".claude" / "skills" / "reflect" / "SKILL.md").read_text(encoding="utf-8")
    assert "Integration points and the decay formula: `core/config/rationale/reflect-skill-notes.md`" in skill
    reflect = (ROOT / "core" / "config" / "rationale" / "reflect-skill-notes.md").read_text(encoding="utf-8")
    line = next(x for x in reflect.splitlines() if x.startswith("- **Calls `/tree maintain`**"))
    assert "(Step 8.5)" not in line and "/reflect-tree-update" in line


def test_step_0_35_origin_lives_in_the_rationale_file():
    # Item 546 moved Step 0.35's origin paragraph word for word into the rationale file;
    # the skill keeps the step's code block and one pointer line.
    skill = (ROOT / ".claude" / "skills" / "reflect" / "SKILL.md").read_text(encoding="utf-8")
    step = skill[skill.index("## Step 0.35:"):skill.index("## Step 0.36:")]
    assert "Why the trigger is automated: `core/config/rationale/reflect-skill-notes.md` § Step 0.35." in step
    assert "PreCompact-gate release-scope bug" not in skill
    assert "IF adversarial_review FIRED:" in step
    notes = (ROOT / "core" / "config" / "rationale" / "reflect-skill-notes.md").read_text(encoding="utf-8")
    sec = notes[notes.index("## Step 0.35: why the trigger is automated"):notes.index("## Step 0.36:")]
    assert "Originated from the PreCompact-gate release-scope bug: tests passed 15/15 while" in sec
