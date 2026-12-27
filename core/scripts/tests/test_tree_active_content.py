"""`tree-read.sh --active-content k1,k2,...`: every primary node's active content
in one call (LLM-reduction item 451).

The execute digest's Step 3 ran one `tree-read.sh --active-content {node_key}`
per primary node. The flag now also takes a comma-joined list. One key with no
comma prints today's object byte for byte, with today's exit codes. Two or more
print a JSON list, one row per key in the given order (duplicates once), each
with its `file`. A key that cannot be read is a row naming its reason and never
carries `active_content`, so it is never taken for a node with no active
sections; the call prints every row, then exits 1.

Fixture tree + fixture .md files in a temp dir, through the real `main()`
parser with `read_tree` and `resolve_file_path` patched. Nothing reads a live
world.
"""
import importlib.util
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("tree_engine_active", SCRIPTS / "tree.py")
tree_engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tree_engine)

NODE_A = (
    "---\ntopic: a\n---\n"
    "# A\n\n## Key Insights\n\npassive\n\n"
    "## Decision Rules\n\n- do X\n\n---\n\n"
    "## Verified Values\n\n- port 1 — \u00e9\n\n## Notes\n\nlater\n"
)
NODE_PLAIN = "---\ntopic: p\n---\n# P\n\n## Key Insights\n\nnothing active\n"


class ActiveContent(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "world").mkdir()
        self.nodes = {"root": {"depth": 0, "children": []}}

    def add(self, key, text=None, **fields):
        node = {"depth": 1, "parent": "root", "file": "world/%s.md" % key}
        node.update(fields)
        self.nodes[key] = node
        if text is not None:
            (self.dir / node["file"]).write_text(text, encoding="utf-8")
        return node

    def run_cli(self, value):
        out, err = io.StringIO(), io.StringIO()
        rc = 0
        argv = ["tree.py", "read", "--active-content", value]
        with mock.patch.object(tree_engine, "read_tree",
                               return_value={"nodes": self.nodes}), \
                mock.patch.object(tree_engine, "resolve_file_path",
                                  side_effect=lambda v: self.dir / v), \
                mock.patch.object(sys, "argv", argv), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                tree_engine.main()
            except SystemExit as e:
                rc = e.code if isinstance(e.code, int) else 1
        return rc, out.getvalue(), err.getvalue()

    # --- one key: today's object, byte for byte -------------------------------

    def test_single_key_prints_todays_object_byte_for_byte(self):
        self.add("a", NODE_A)
        rc, out, err = self.run_cli("a")
        expected = (
            '{\n'
            '  "key": "a",\n'
            '  "active_content": "## Decision Rules\\n\\n- do X\\n\\n---\\n\\n'
            '## Verified Values\\n\\n- port 1 \u2014 \u00e9",\n'
            '  "sections_found": [\n'
            '    "## Decision Rules",\n'
            '    "## Verified Values"\n'
            '  ]\n'
            '}\n'
        )
        self.assertEqual((rc, out, err), (0, expected, ""))

    def test_single_key_unknown_and_missing_file_unchanged(self):
        self.add("gone")  # registered, file never written
        self.assertEqual(self.run_cli("nope"), (1, "", "Node not found: nope\n"))
        rc, out, _ = self.run_cli("gone")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out),
                         {"key": "gone", "active_content": None, "sections_found": []})

    # --- several keys ---------------------------------------------------------

    def test_three_keys_give_three_rows_in_order_with_file(self):
        self.add("a", NODE_A)
        self.add("p", NODE_PLAIN)
        self.add("b", "---\nt: b\n---\n## Verified Values\n\nv\n")
        rc, out, err = self.run_cli(" p, a ,p,b,")
        self.assertEqual((rc, err), (0, ""))
        rows = json.loads(out)
        self.assertEqual([r["key"] for r in rows], ["p", "a", "b"])
        self.assertEqual([r["file"] for r in rows], ["world/p.md", "world/a.md", "world/b.md"])
        single = json.loads(self.run_cli("a")[1])
        self.assertEqual(rows[1]["active_content"], single["active_content"])
        self.assertEqual(rows[1]["sections_found"], single["sections_found"])
        self.assertEqual(rows[2]["active_content"], "## Verified Values\n\nv")

    def test_one_key_with_a_trailing_comma_is_a_list_of_one_row(self):
        """execute-retrieve.sh --active-content sends "<keys>," (item 531)."""
        self.add("a", NODE_A)
        self.add("gone")  # registered, file never written
        rc, out, err = self.run_cli("a,")
        self.assertEqual((rc, err), (0, ""))
        rows = json.loads(out)
        self.assertEqual([(r["key"], r["file"]) for r in rows], [("a", "world/a.md")])
        rc, out, _ = self.run_cli("gone,")
        self.assertEqual((rc, json.loads(out)),
                         (1, [{"key": "gone", "file": "world/gone.md", "error": "file_missing"}]))

    def test_node_with_no_active_sections_is_null_not_an_error(self):
        self.add("p", NODE_PLAIN)
        self.add("a", NODE_A)
        rc, out, _ = self.run_cli("p,a")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)[0], {"key": "p", "file": "world/p.md",
                                              "active_content": None, "sections_found": []})

    def test_unknown_key_is_an_error_row_and_the_others_still_print(self):
        self.add("a", NODE_A)
        self.add("b", NODE_PLAIN)
        rc, out, err = self.run_cli("a,nope,b")
        self.assertEqual(rc, 1)
        rows = json.loads(out)
        self.assertEqual([r["key"] for r in rows], ["a", "nope", "b"])
        self.assertEqual(rows[1], {"key": "nope", "error": "node_not_found"})
        self.assertIsNotNone(rows[0]["active_content"])
        self.assertIn("nope (node_not_found)", err)
        self.assertIn("1 of 3", err)

    def test_unreadable_nodes_are_never_empty_content(self):
        self.add("a", NODE_A)
        self.add("dir")
        (self.dir / "world" / "dir.md").mkdir()          # open() raises OSError
        self.add("bad")
        (self.dir / "world" / "bad.md").write_bytes(b"---\nx: 1\n---\n\xff\xfe\n")
        self.add("gone")                                  # file never written
        self.add("nofile", file="")
        rc, out, err = self.run_cli("dir,bad,gone,nofile,a")
        self.assertEqual(rc, 1)
        rows = {r["key"]: r for r in json.loads(out)}
        for key in ("dir", "bad", "gone", "nofile"):
            self.assertNotIn("active_content", rows[key], key)
        self.assertTrue(rows["dir"]["error"].startswith("unreadable: "))
        self.assertTrue(rows["bad"]["error"].startswith("unreadable: UnicodeDecodeError"))
        self.assertEqual(rows["gone"], {"key": "gone", "file": "world/gone.md",
                                        "error": "file_missing"})
        self.assertEqual(rows["nofile"], {"key": "nofile", "error": "no_file"})
        self.assertIn("## Decision Rules", rows["a"]["active_content"])
        self.assertIn("4 of 5", err)

    def test_a_list_with_no_key_exits_2(self):
        rc, out, err = self.run_cli(" , ,")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("no node key", err)

    # --- wrapper, digest and checklist ----------------------------------------

    def test_wrapper_forwards_the_list_on_the_python_path(self):
        text = (SCRIPTS / "tree-read.sh").read_text(encoding="utf-8")
        accepted = re.search(r'_ACCEPTED_FLAGS="([^"]*)"', text).group(1)
        self.assertIn("--active-content <key>[,<key>...]", accepted)
        arm = text[text.index("        --active-content)"):]
        arm = arm[:arm.index(";;") + 2]
        self.assertIn("FORCE_FALLBACK=1", arm)
        self.assertIn('PASSTHROUGH+=("$1" "${2-}")', arm)

    def test_digest_step3_reads_every_key_in_one_call(self):
        text = (REPO / "core" / "config" / "execute-protocol-digest.md").read_text(
            encoding="utf-8")
        step3 = text[text.index("# Step 3: Read tree node"):text.index("# Step 4:")]
        self.assertIn("Bash: tree-read.sh --active-content {primary_nodes, comma-joined}",
                      step3)
        self.assertNotIn("--active-content {node_key}", step3)
        self.assertIn("an error row", step3)
        self.assertIn("Read {node.file}", step3)
        self.assertIn('Output: "\u25b8 Tree nodes: {keys} ({N} loaded', step3)
        checklist = (REPO / "core" / "config" / "verification-checklist.md").read_text(
            encoding="utf-8")
        self.assertIn("18. `core/config/execute-protocol-digest.md` emits "
                      "`\u25b8 Tree nodes: {keys} ({N} loaded)` after Step 3", checklist)


if __name__ == "__main__":
    unittest.main()
