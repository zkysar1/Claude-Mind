"""`tree-read.sh --shrink-candidates`: the MERGE / PRUNE / RETIRE / interior-REVIEW
scan for /tree maintain (LLM-reduction item 314).

maintain.md had the model hand-find these candidates and Read every PRUNE/RETIRE
candidate's .md to count body lines against `prune_stub_line_threshold`. That
body-read gate is what stopped the g-115-398 sweep from pruning 25
content-bearing nodes (g-115-1534), so the code version must keep it exact:
non-blank lines, front matter excluded, `>=` threshold is content-bearing, and a
body it cannot read is never "empty".

Fixture tree + fixture .md files in a temp dir, resolved through the injected
`resolve_path` seam; thresholds from the REAL core/config/tree.yaml
(merge_threshold 1, prune_stub_line_threshold 10, retire_sessions_unused 5)
unless a test injects `config_dir`. Nothing reads a live world.
"""
import argparse
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
MODULE_PATH = SCRIPTS / "tree.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("tree_engine_shrink", MODULE_PATH)
tree_engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tree_engine)

FM = "---\ntopic: t\nlast_update_trigger:\n  type: consolidation\n  session: {s}\n---\n"


def _body(n, blank_between=True):
    """n non-blank lines, with blank lines between them (which must not count)."""
    sep = "\n\n" if blank_between else "\n"
    return sep.join("line %d" % i for i in range(n)) + "\n"


class ShrinkFixture(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.resolved = []
        self.nodes = {
            "root": {"depth": 0, "children": ["dom"]},
            "dom": {"depth": 1, "parent": "root", "children": []},
        }

    def resolve(self, virtual):
        self.resolved.append(virtual)
        return self.dir / virtual

    def add(self, key, text=None, **fields):
        node = {"depth": 2, "parent": "dom", "children": [], "article_count": 0,
                "retrieval_count": 3, "file": "world/%s.md" % key}
        node.update(fields)
        self.nodes[key] = node
        self.nodes[node["parent"]]["children"].append(key)
        if text is not None:
            (self.dir / "world").mkdir(exist_ok=True)
            (self.dir / node["file"]).write_text(text, encoding="utf-8")
        return node

    def scan(self, op=None, current_session=100, **kw):
        return tree_engine.get_shrink_candidates(
            {"nodes": self.nodes}, op=op, include_skipped=True,
            resolve_path=self.resolve, current_session=current_session, **kw)

    @staticmethod
    def keys(rows, verdict=None):
        return {r["key"] for r in rows if verdict is None or r["verdict"] == verdict}

    @staticmethod
    def skips(res, op):
        return {s["node_key"]: s for s in res["skipped"][op]}


class PruneTest(ShrinkFixture):

    def test_short_body_prunes_long_body_is_content_bearing(self):
        self.add("stub", _body(9))
        self.add("content", _body(11))
        res = self.scan("prune")
        self.assertEqual(self.keys(res["prune"]), {"stub"})
        self.assertEqual(res["prune"][0]["body_lines"], 9)
        skip = self.skips(res, "prune")["content"]
        self.assertEqual(skip["skip_reason"], "content_bearing")
        self.assertEqual(skip["body_lines"], 11)

    def test_threshold_itself_is_content_bearing(self):
        # `>= prune_stub_line_threshold` (10) keeps the node.
        self.add("ten", _body(10))
        res = self.scan("prune")
        self.assertEqual(res["prune"], [])
        self.assertEqual(self.skips(res, "prune")["ten"]["skip_reason"], "content_bearing")

    def test_front_matter_and_blank_lines_not_counted(self):
        # 9 body lines + a 4-line front matter + blanks: still a stub. The same
        # body with a `---` rule inside it keeps the rule as a body line.
        self.add("fm", FM.format(s=1) + "\n\n" + _body(9))
        self.add("rule", FM.format(s=1) + _body(8) + "---\nafter\n")
        res = self.scan("prune")
        rows = {r["key"]: r for r in res["prune"]}
        self.assertEqual(rows["fm"]["body_lines"], 9)
        self.assertEqual(self.skips(res, "prune")["rule"]["body_lines"], 10)

    def test_l1_growing_and_articled_nodes_excluded(self):
        self.add("l1", _body(1), depth=1, parent="root")
        self.add("grow", _body(1), growth_state="growing")
        self.add("arts", _body(1), article_count=2)
        res = self.scan("prune")
        self.assertEqual(res["prune"], [])
        skips = self.skips(res, "prune")
        self.assertEqual(skips["l1"]["skip_reason"], "l1_domain")
        self.assertEqual(skips["grow"]["skip_reason"], "growing")
        self.assertEqual(skips["arts"]["skip_reason"], "articles_present")
        self.assertEqual(skips["dom"]["skip_reason"], "has_children")

    def test_missing_body_is_never_empty(self):
        # A body the scan cannot read (absent locally, or no `file`) is skipped,
        # never pruned: a read failure is not an empty node.
        self.add("gone")
        self.add("nofile", file="")
        res = self.scan("prune")
        self.assertEqual(res["prune"], [])
        skips = self.skips(res, "prune")
        self.assertEqual(skips["gone"]["skip_reason"], "body_unreadable")
        self.assertEqual(skips["nofile"]["skip_reason"], "body_unreadable")


class RetireTest(ShrinkFixture):

    def test_old_unretrieved_stub_retires(self):
        self.add("dead", FM.format(s=90) + _body(3), retrieval_count=0)
        res = self.scan("retire")
        row = res["retire"][0]
        self.assertEqual((row["key"], row["verdict"]), ("dead", "retire"))
        self.assertEqual((row["age_sessions"], row["age_source"]), (10, "front_matter"))

    def test_never_retrieved_content_node_becomes_review(self):
        self.add("gap", FM.format(s=90) + _body(40), retrieval_count=0)
        res = self.scan("retire")
        self.assertEqual(self.keys(res["retire"], "retire"), set())
        row = res["retire"][0]
        self.assertEqual((row["verdict"], row["reason"]), ("review", "retrieval_indexing_gap"))
        self.assertEqual(row["body_lines"], 40)

    def test_unknown_age_is_never_eligible(self):
        # No session in front matter, a non-integer session, or no current
        # session: none of them may retire.
        self.add("nofm", _body(2), retrieval_count=0)
        self.add("strsess", "---\nlast_update_trigger: consolidation\n---\nx\n",
                 retrieval_count=0)
        res = self.scan("retire")
        self.assertEqual(res["retire"], [])
        skips = self.skips(res, "retire")
        for key in ("nofm", "strsess"):
            self.assertEqual(skips[key]["skip_reason"], "age_unknown")
            self.assertEqual(skips[key]["age_source"], "unknown")
        self.add("dated", FM.format(s=1) + _body(2), retrieval_count=0)
        res = self.scan("retire", current_session=None)
        self.assertEqual(res["retire"], [])
        self.assertEqual(self.skips(res, "retire")["dated"]["skip_reason"], "age_unknown")

    def test_young_retrieved_l1_and_growing_excluded(self):
        self.add("young", FM.format(s=97) + _body(2), retrieval_count=0)
        self.add("used", FM.format(s=1) + _body(2), retrieval_count=1)
        self.add("l1", FM.format(s=1) + _body(2), retrieval_count=0, depth=1, parent="root")
        self.add("grow", FM.format(s=1) + _body(2), retrieval_count=0, growth_state="growing")
        res = self.scan("retire")
        self.assertEqual(res["retire"], [])
        skips = self.skips(res, "retire")
        self.assertEqual(skips["young"]["skip_reason"], "too_young")
        self.assertEqual(skips["used"]["skip_reason"], "retrieved")
        self.assertEqual(skips["l1"]["skip_reason"], "l1_domain")
        self.assertEqual(skips["grow"]["skip_reason"], "growing")


class MergeAndReviewTest(ShrinkFixture):

    def test_merge_is_sparse_childless_not_growing(self):
        self.add("one", article_count=1)
        self.add("two", article_count=2)
        self.add("grow", article_count=0, growth_state="growing")
        res = self.scan("merge")
        self.assertEqual(self.keys(res["merge"]), {"one"})
        skips = self.skips(res, "merge")
        self.assertEqual(skips["two"]["skip_reason"], "above_merge_threshold")
        self.assertEqual(skips["grow"]["skip_reason"], "growing")
        # MERGE reads no body: the sibling choice stays with the model.
        self.assertEqual(self.resolved, [])

    def test_interior_review_needs_every_child_low_and_measured(self):
        self.add("hub", children=[])
        self.add("a", parent="hub", depth=3, utility_ratio=0.1)
        self.add("b", parent="hub", depth=3, utility_ratio=0.2)
        self.add("hub2", children=[])
        self.add("c", parent="hub2", depth=3, utility_ratio=0.1)
        self.add("d", parent="hub2", depth=3, utility_ratio=0.3)
        self.add("hub3", children=[])
        self.add("e", parent="hub3", depth=3, utility_ratio=None)
        res = self.scan("review")
        self.assertEqual(self.keys(res["review"]), {"hub"})
        row = res["review"][0]
        self.assertEqual((row["reason"], row["child_count"]), ("all_children_low_utility", 2))
        self.assertNotIn("review", res["skipped"])

    def test_unknown_op_is_refused(self):
        # An unknown op must not fall through to the RETIRE branch.
        with self.assertRaises(ValueError):
            self.scan("bogus")

    def test_all_ops_and_no_skipped_without_flag(self):
        self.add("stub", _body(1))
        res = tree_engine.get_shrink_candidates(
            {"nodes": self.nodes}, resolve_path=self.resolve, current_session=100)
        self.assertEqual(set(tree_engine.SHRINK_OPS) | {"thresholds", "current_session"},
                         set(res))
        self.assertEqual(res["thresholds"]["prune_stub_line_threshold"], 10)
        self.assertIn("stub", self.keys(res["prune"]))


class SeamTest(ShrinkFixture):

    def _config(self, text):
        cdir = self.dir / "config"
        cdir.mkdir()
        (cdir / "tree.yaml").write_text(text, encoding="utf-8")
        return cdir

    def test_injected_config_dir_and_resolver_are_used(self):
        # A daemon caller passes its own ctx paths (as for distill, ):
        # the injected thresholds decide, and the injected resolver reads bodies.
        cdir = self._config("config:\n  merge_threshold: 1\npruning:\n"
                            "  prune_stub_line_threshold: 3\n  retire_sessions_unused: 5\n")
        self.add("four", _body(4))
        with mock.patch.object(tree_engine, "resolve_file_path",
                               side_effect=AssertionError("CLI resolver used")):
            res = self.scan("prune", config_dir=cdir)
        self.assertEqual(res["prune"], [])
        self.assertEqual(self.skips(res, "prune")["four"]["skip_reason"], "content_bearing")
        self.assertEqual(self.resolved, ["world/four.md"])

    def test_unreadable_config_raises_not_empty(self):
        for text in (None, "config: [unclosed\n", "config:\n  merge_threshold: 1\n"):
            with self.subTest(text=text):
                cdir = self.dir / "cfg-missing"
                if text is not None:
                    shutil.rmtree(self.dir / "config", True)
                    cdir = self._config(text)
                with self.assertRaises(tree_engine.ShrinkConfigError):
                    self.scan(config_dir=cdir)

    def _cli(self, **over):
        args = argparse.Namespace(shrink_candidates=True, op=None, include_skipped=False)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(tree_engine, "_meta_session_count", return_value=None), \
                redirect_stdout(out), redirect_stderr(err):
            for name, value in over.items():
                stack = mock.patch.object(tree_engine, name, value)
                stack.start()
                self.addCleanup(stack.stop)
            with self.assertRaises(SystemExit) as cm:
                tree_engine.cmd_read(args)
        return cm.exception.code, out.getvalue(), err.getvalue()

    def test_cli_exits_2_on_unreadable_tree_or_config(self):
        code, out, err = self._cli(safe_read_tree=lambda: None)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Tree unreadable", err)
        code, out, err = self._cli(safe_read_tree=lambda: {"nodes": {}},
                                   CONFIG_DIR=self.dir / "nowhere")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Config unreadable", err)


class WrapperTest(unittest.TestCase):

    def test_wrapper_accepts_flags_and_routes_them_to_python(self):
        text = (SCRIPTS / "tree-read.sh").read_text(encoding="utf-8")
        accepted = text.split('_ACCEPTED_FLAGS="')[1].split('"')[0]
        for flag in ("--shrink-candidates", "--op", "--include-skipped"):
            self.assertIn(flag, accepted)
        # Both flags sit in arms that set FORCE_FALLBACK: the daemon path
        # would silently drop them ().
        arm = [ln for ln in text.splitlines() if "--shrink-candidates|" in ln]
        self.assertEqual(len(arm), 1)
        self.assertIn("--include-skipped", arm[0])
        op_arm = text.split("        --op)\n")[1].split(";;")[0]
        self.assertIn("FORCE_FALLBACK=1", op_arm)


if __name__ == "__main__":
    unittest.main()
