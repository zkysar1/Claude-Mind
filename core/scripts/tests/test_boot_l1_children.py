"""boot Step 2 lists the depth-1 nodes with tree-read.sh --children root.

Step 2 read the whole knowledge-tree index (every node) only to pick out
the depth-1 nodes whose .md files it reads next. `--children root` returns
just those nodes, each with its `file`, so the step no longer loads the
whole index into context.
"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"


def _step2():
    text = BOOT.read_text(encoding="utf-8")
    start = text.index("## Step 2: Gather All State")
    return text[start:text.index("\n## ", start + 5)]


def test_step2_lists_l1_nodes_without_the_whole_index():
    step = _step2()
    assert "tree-read.sh --children root" in step
    assert "world-cat.sh knowledge/tree/_tree.yaml" not in step
    assert "For each depth-1 node: read its .md file" in step


def test_wrapper_accepts_children():
    text = (ROOT / "core" / "scripts" / "tree-read.sh").read_text(encoding="utf-8")
    line = next(l for l in text.splitlines() if l.startswith("_ACCEPTED_FLAGS="))
    assert "--children <key>" in line


def _tree_module():
    spec = importlib.util.spec_from_file_location(
        "tree_for_boot_test", ROOT / "core" / "scripts" / "tree.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_children_of_root_are_the_depth1_nodes_with_their_files():
    tree = {"nodes": {
        "root": {"depth": 0, "children": ["alpha", "beta"]},
        "alpha": {"depth": 1, "file": "alpha.md", "children": ["alpha-x"],
                  "capability_level": "CALIBRATE"},
        "beta": {"depth": 1, "file": "beta.md", "children": []},
        "alpha-x": {"depth": 2, "file": "alpha/alpha-x.md", "children": []},
    }}
    got = _tree_module().get_children(tree, "root")
    assert [(c["key"], c["file"]) for c in got] == [("alpha", "alpha.md"), ("beta", "beta.md")]
    assert all(c["depth"] == 1 for c in got)
