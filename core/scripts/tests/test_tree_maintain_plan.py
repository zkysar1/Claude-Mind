"""`tree-read.sh --maintain-plan [--mode standard|backlog|stop]`: every /tree
maintain op's candidates and the mode's caps in one read (LLM-reduction item 400).

maintain.md had the model run four scans (--decompose-, --redistribute-,
--distill-, --shrink-candidates), read the whole index for SPLIT's
`growth_state: ready_to_split` nodes and SPROUT's `unmapped_categories`, and
work the backlog caps (standard x 1.5, ceil, bounded by `modifiable.max`) and
the stop caps (`stop_mode_caps`) out of tree.yaml by hand. The plan composes the
existing detectors, so its lists must EQUAL theirs; it decides nothing per node.

What this file pins:
  A. the four lists equal the single-op outputs on a fixture tree (with and
     without --include-skipped), and split / sprout carry the index facts;
  B. caps: standard from tree.yaml, backlog = ceil(1.5x) clamped at
     modifiable.<key>.max, stop = stop_mode_caps; a missing or non-integer cap
     is an error, never a null cap; the config overlay is honoured;
  C. failure: a part that cannot be read is null beside `<part>_error` and the
     CLI exits 2; an unreadable tree or tree config exits 2 with no stdout;
  D. the wrapper routes the flags to python, and maintain.md makes the call.

Fixture tree + temp copy of the REAL core/config/tree.yaml (K_max and
D_retrieval lowered so decompose and regroup fire) in a temp dir; module paths
are patched for the test's duration. Nothing reads or writes a live world.
"""
import argparse
import importlib.util
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parents[1]
MODULE_PATH = SCRIPTS / "tree.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402
spec = importlib.util.spec_from_file_location("tree_engine_maintain_plan", MODULE_PATH)
tree_engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tree_engine)
from _bash_helpers import BASH  # noqa: E402

REAL_CFG = yaml.safe_load((REPO_ROOT / "core" / "config" / "tree.yaml").read_text(encoding="utf-8"))


class PlanFixture(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        cfg = yaml.safe_load(yaml.safe_dump(REAL_CFG))
        cfg["config"]["K_max"] = 2          # regroup: more than 2 children
        cfg["config"]["D_retrieval"] = 2    # decompose: leaf cap 2^1 = 2
        self.cfg_dir = self.dir / "config"
        self.cfg_dir.mkdir()
        (self.cfg_dir / "tree.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
        (self.dir / "meta").mkdir()
        (self.dir / "world").mkdir()
        for name, value in (("TREE_CONFIG", str(self.cfg_dir / "tree.yaml")),
                            ("CONFIG_DIR", self.cfg_dir),
                            ("META_DIR", self.dir / "meta"),
                            ("resolve_file_path", lambda v: self.dir / v)):
            patcher = mock.patch.object(tree_engine, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        leaf = {"article_count": 2, "retrieval_count": 3, "children": []}
        self.nodes = {
            "root": {"depth": 0, "children": ["dom"]},
            "dom": {"depth": 1, "parent": "root", "children": ["hub", "solo"]},
            "hub": {"depth": 2, "parent": "dom", "children": ["a", "b", "c"]},
            "a": dict(leaf, depth=3, parent="hub", file="world/a.md"),
            "b": dict(leaf, depth=3, parent="hub", file="world/b.md",
                      growth_state="ready_to_split", article_count=5),
            "c": dict(leaf, depth=3, parent="hub", file="world/c.md",
                      retrieval_count=10, times_helpful=0, times_noise=4,
                      utility_ratio=0.0, last_retrieved=date.today().isoformat()),
            "solo": dict(leaf, depth=2, parent="dom", file="world/solo.md",
                         article_count=0, retrieval_count=0),
        }
        for key in ("a", "b", "c", "solo"):
            body = "line\n" * (2 if key == "solo" else 30)
            (self.dir / "world" / ("%s.md" % key)).write_text(body, encoding="utf-8")
        self.tree = {"nodes": self.nodes, "unmapped_categories": ["new-topic"]}

    def plan(self, mode="standard", include_skipped=False, tree=None):
        return tree_engine.get_maintain_plan(
            tree if tree is not None else self.tree, tree_engine._merged_config(),
            mode=mode, include_skipped=include_skipped, current_session=100)


class ListsTest(PlanFixture):

    def test_lists_equal_the_single_op_scans(self):
        for skipped in (False, True):
            with self.subTest(include_skipped=skipped):
                plan = self.plan(include_skipped=skipped)
                self.assertEqual(plan["decompose"], tree_engine.get_decompose_candidates(
                    self.tree, include_skipped=skipped))
                self.assertEqual(plan["redistribute"], tree_engine.get_redistribute_candidates(
                    self.tree, include_skipped=skipped))
                self.assertEqual(plan["distill"], tree_engine.get_distill_candidates(
                    self.tree, include_skipped=skipped))
                self.assertEqual(plan["shrink"], tree_engine.get_shrink_candidates(
                    self.tree, include_skipped=skipped, current_session=100))
                self.assertFalse([k for k in plan if k.endswith("_error")])

    def test_fixture_is_not_trivially_empty(self):
        # Equality with an empty list proves nothing: each scan finds a row.
        plan = self.plan()
        self.assertIn("dom", {r["key"] for r in plan["decompose"]})
        self.assertEqual([r["key"] for r in plan["redistribute"]], ["hub"])
        self.assertIn("c", {r["key"] for r in plan["distill"]})
        self.assertIn("solo", {r["key"] for r in plan["shrink"]["merge"]})

    def test_split_rows_carry_the_depths_and_sprout_the_categories(self):
        plan = self.plan()
        self.assertEqual(plan["split"], [{
            "key": "b", "file": "world/b.md", "depth": 3, "parent": "hub",
            "parent_depth": 2, "article_count": 5, "child_count": 0}])
        self.assertEqual(plan["sprout"], ["new-topic"])
        self.assertEqual(plan["limits"], {
            k: REAL_CFG["config"][k] if k != "K_max" else 2
            for k in ("D_max", "K_max", "split_threshold", "min_articles_per_child")})

    def test_absent_unmapped_is_empty_and_a_bad_shape_is_an_error(self):
        plan = self.plan(tree={"nodes": self.nodes})
        self.assertEqual(plan["sprout"], [])
        self.assertNotIn("sprout_error", plan)
        plan = self.plan(tree={"nodes": self.nodes, "unmapped_categories": "x"})
        self.assertIsNone(plan["sprout"])
        self.assertIn("not a list", plan["sprout_error"])
        self.assertEqual(plan["redistribute"][0]["key"], "hub")

    def test_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            self.plan(mode="bogus")


class CapsTest(PlanFixture):

    def test_standard_caps_come_from_tree_yaml(self):
        caps = self.plan()["caps"]
        self.assertEqual(caps["decompose"], {
            "cap": REAL_CFG["config"]["max_decompose_per_invocation"],
            "source": "config.max_decompose_per_invocation"})
        self.assertEqual(caps["redistribute"]["cap"],
                         REAL_CFG["config"]["max_redistribute_per_invocation"])
        self.assertEqual(caps["distill"]["cap"],
                         REAL_CFG["pruning"]["max_distill_per_invocation"])
        for op in ("split", "sprout", "merge", "prune", "retire"):
            self.assertEqual(caps[op], {"cap": None, "source": None}, op)

    def test_backlog_is_ceil_one_and_a_half_clamped_at_modifiable_max(self):
        caps = self.plan(mode="backlog")["caps"]
        for op, section in (("decompose", "config"), ("redistribute", "config"),
                            ("distill", "pruning")):
            key = "max_%s_per_invocation" % op
            std = REAL_CFG[section][key]
            ceiling = REAL_CFG["modifiable"][key]["max"]
            self.assertEqual(caps[op], {
                "cap": min(math.ceil(std * 1.5), ceiling), "source": "%s.%s" % (section, key),
                "standard": std, "standard_x1_5_ceil": math.ceil(std * 1.5),
                "modifiable_max": ceiling}, op)
        self.assertEqual(caps["merge"], {"cap": None, "source": None})

    def test_backlog_arithmetic_on_synthetic_values(self):
        cfg = {"config": {"max_decompose_per_invocation": 7,
                          "max_redistribute_per_invocation": 5},
               "pruning": {"max_distill_per_invocation": 3},
               "modifiable": {"max_decompose_per_invocation": {"max": 20},
                              "max_redistribute_per_invocation": {"max": 6},
                              "max_distill_per_invocation": {"max": 10}}}
        caps, errors = tree_engine._maintain_plan_caps(cfg, "backlog")
        self.assertEqual(errors, [])
        self.assertEqual(caps["decompose"]["cap"], 11)     # ceil(10.5)
        self.assertEqual(caps["redistribute"]["cap"], 6)   # ceil(7.5)=8, clamped
        self.assertEqual(caps["distill"]["cap"], 5)        # ceil(4.5)

    def test_stop_caps_are_stop_mode_caps(self):
        caps = self.plan(mode="stop")["caps"]
        self.assertEqual(set(caps), set(tree_engine.MAINTAIN_CAP_OPS))
        for op, row in caps.items():
            key = "max_%s_per_invocation" % op
            self.assertEqual(row, {"cap": REAL_CFG["stop_mode_caps"][key],
                                   "source": "stop_mode_caps." + key}, op)

    def test_missing_or_non_integer_cap_is_an_error_not_a_null_cap(self):
        cfg = yaml.safe_load(yaml.safe_dump(REAL_CFG))
        del cfg["stop_mode_caps"]["max_merge_per_invocation"]
        cfg["stop_mode_caps"]["max_prune_per_invocation"] = True
        caps, errors = tree_engine._maintain_plan_caps(cfg, "stop")
        self.assertIsNone(caps["merge"]["cap"])
        self.assertEqual(len(errors), 2)
        self.assertIn("stop_mode_caps.max_merge_per_invocation", errors[0])
        del cfg["modifiable"]["max_distill_per_invocation"]
        caps, errors = tree_engine._maintain_plan_caps(cfg, "backlog")
        self.assertIsNone(caps["distill"]["cap"])
        self.assertIn("modifiable.max_distill_per_invocation.max", errors[0])
        plan = tree_engine.get_maintain_plan(self.tree, cfg, mode="backlog")
        self.assertIn("caps_error", plan)

    def test_config_overlay_is_honoured(self):
        # The same overlay K_max and the leaf cap already read (_merged_config).
        (self.dir / "meta" / "config-overrides.yaml").write_text(
            "overrides:\n  tree.config.max_decompose_per_invocation:\n    value: 12\n",
            encoding="utf-8")
        self.assertEqual(self.plan()["caps"]["decompose"]["cap"], 12)


class FailureTest(PlanFixture):

    def test_one_failed_scan_is_null_with_error_and_the_rest_print(self):
        with mock.patch.object(tree_engine, "get_distill_candidates",
                               side_effect=OSError("disk gone")):
            plan = self.plan()
        self.assertIsNone(plan["distill"])
        self.assertEqual(plan["distill_error"], "OSError: disk gone")
        self.assertEqual(plan["redistribute"][0]["key"], "hub")

    def test_unreadable_shrink_config_is_an_error_not_empty(self):
        (self.cfg_dir / "tree.yaml").write_text("config: [unclosed\n", encoding="utf-8")
        cfg = yaml.safe_load(yaml.safe_dump(REAL_CFG))
        plan = tree_engine.get_maintain_plan(self.tree, cfg)
        self.assertIsNone(plan["shrink"])
        self.assertIn("ShrinkConfigError", plan["shrink_error"])

    def _cli(self, mode=None, include_skipped=False, **over):
        args = argparse.Namespace(maintain_plan=True, mode=mode, include_skipped=include_skipped)
        out, err = io.StringIO(), io.StringIO()
        patchers = [mock.patch.object(tree_engine, "_meta_session_count", return_value=100)]
        patchers += [mock.patch.object(tree_engine, n, v) for n, v in over.items()]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        code = None
        with redirect_stdout(out), redirect_stderr(err):
            try:
                tree_engine.cmd_read(args)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_cli_hands_the_plan_its_mode_flag_and_session_count(self):
        # Without the session count RETIRE is empty for good, and nothing in the plan says so.
        seen, real = [], tree_engine.get_maintain_plan

        def spy(tree, cfg, **kw):
            seen.append(kw)
            return real(tree, cfg, **kw)

        for mode, skipped in (("stop", True), (None, False)):
            self._cli(mode=mode, include_skipped=skipped, safe_read_tree=lambda: self.tree,
                      get_maintain_plan=spy)
        self.assertEqual(seen, [
            {"mode": "stop", "include_skipped": True, "current_session": 100},
            {"mode": "standard", "include_skipped": False, "current_session": 100}])

    def test_cli_prints_the_plan_and_returns(self):
        code, out, _ = self._cli(mode="backlog", safe_read_tree=lambda: self.tree)
        self.assertIsNone(code)
        plan = json.loads(out)
        self.assertEqual(plan["mode"], "backlog")
        self.assertEqual(plan["split"][0]["key"], "b")

    def test_cli_prints_ten_rows_per_list_and_the_full_counts(self):
        # 2.7 MB on the fleet's index: only the first list's head was ever shown.
        nodes = dict(self.nodes)
        for i in range(40):
            nodes["m%02d" % i] = dict(self.nodes["solo"])
        tree = {"nodes": nodes, "unmapped_categories": ["c%02d" % i for i in range(40)]}
        full = self.plan(tree=tree)
        merge = full["shrink"]["merge"]
        self.assertGreater(len(merge), 10)
        _, out, _ = self._cli(safe_read_tree=lambda: tree)
        shown = json.loads(out)
        self.assertEqual(shown["shrink"]["merge"], merge[:10])
        self.assertEqual(shown["counts"]["shrink.merge"], len(merge))
        self.assertEqual(shown["sprout"], full["sprout"][:10])
        self.assertEqual(shown["counts"]["sprout"], 40)
        self.assertEqual(shown["distill"], full["distill"][:10])
        self.assertEqual(set(shown) - {"counts"}, set(full))

    def test_cli_exits_2_with_no_stdout_on_unreadable_tree_or_config(self):
        code, out, err = self._cli(safe_read_tree=lambda: None)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Tree unreadable", err)
        code, out, err = self._cli(safe_read_tree=lambda: self.tree,
                                   TREE_CONFIG=str(self.dir / "nowhere.yaml"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Config unreadable", err)

    def test_cli_exits_2_when_a_part_failed(self):
        code, out, err = self._cli(
            safe_read_tree=lambda: self.tree,
            get_decompose_candidates=mock.Mock(side_effect=KeyError("K_max")))
        self.assertEqual(code, 2)
        plan = json.loads(out)
        self.assertIsNone(plan["decompose"])
        self.assertIn("decompose_error", err)


class WrapperTest(unittest.TestCase):

    def test_wrapper_accepts_flags_and_routes_them_to_python(self):
        text = (SCRIPTS / "tree-read.sh").read_text(encoding="utf-8")
        accepted = text.split('_ACCEPTED_FLAGS="')[1].split('"')[0]
        for flag in ("--maintain-plan", "--mode standard|backlog|stop"):
            self.assertIn(flag, accepted)
        arm = [ln for ln in text.splitlines() if "--shrink-candidates|" in ln]
        self.assertEqual(len(arm), 1)
        self.assertIn("--maintain-plan|", arm[0])
        mode_arm = text.split("        --mode)\n")[1].split(";;")[0]
        self.assertIn("FORCE_FALLBACK=1", mode_arm)

    def test_end_to_end_through_the_wrapper(self):
        # The direct-python path only: --maintain-plan never reaches a daemon.
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, True)
        world, meta = base / "world", base / "meta"
        (world / "knowledge" / "tree").mkdir(parents=True)
        meta.mkdir()
        (world / "knowledge" / "tree" / "_tree.yaml").write_text(yaml.safe_dump({
            "nodes": {"root": {"depth": 0, "children": ["x"]},
                      "x": {"depth": 1, "parent": "root", "children": [],
                            "growth_state": "ready_to_split", "article_count": 4}},
            "unmapped_categories": ["later"]}), encoding="utf-8")
        env = dict(os.environ, MIND_WORLD=str(world), MIND_META=str(meta),
                   MIND_AGENT="alpha", STORAGE_BACKEND="local")
        proc = subprocess.run(
            [BASH, (SCRIPTS / "tree-read.sh").as_posix(), "--maintain-plan", "--mode", "stop"],
            env=env, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        plan = json.loads(proc.stdout)
        self.assertEqual(plan["mode"], "stop")
        self.assertEqual(plan["caps"]["sprout"]["cap"],
                         REAL_CFG["stop_mode_caps"]["max_sprout_per_invocation"])
        self.assertEqual([r["key"] for r in plan["split"]], ["x"])
        self.assertEqual(plan["sprout"], ["later"])


class ModeFileTest(unittest.TestCase):

    def test_maintain_md_reads_the_plan(self):
        text = (REPO_ROOT / "core" / "config" / "tree-modes" / "maintain.md").read_text(
            encoding="utf-8")
        for call in ("tree-read.sh --maintain-plan --mode <standard|backlog|stop>",
                     "tree-read.sh --maintain-plan --mode backlog",
                     "tree-read.sh --maintain-plan --mode stop"):
            self.assertIn(call, text)
        for gone in ("Compute elevated caps", "Read `stop_mode_caps` from",
                     "1. Scan: `Bash: tree-read.sh --decompose-candidates`"):
            self.assertNotIn(gone, text)


if __name__ == "__main__":
    unittest.main()
