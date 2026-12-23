"""tree-accuracy-sync.py: the accuracy of a category's hypotheses lands on the node that the
category registry names, and nowhere when it names none (g-395-03)."""
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import tree as tree_module  # noqa: E402

_spec = importlib.util.spec_from_file_location("tree_accuracy_sync_under_test", SCRIPTS / "tree-accuracy-sync.py")
tas = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tas)

LEVELS = {"EXPLORE": 0.0, "CALIBRATE": 0.5, "EXPLOIT": 0.75}


def category(n, label, **links):
    return {"id": "cat-%08x" % n, "label": label, "definition": None, **links}


class World:
    """Hypotheses, a registry and a tree index on disk."""

    def __init__(self, root):
        self.root, self.index = root, root / "knowledge" / "tree" / "_tree.yaml"
        self.registry = root / "config" / "categories.yaml"
        self.index.parent.mkdir(parents=True)
        self.registry.parent.mkdir()
        self.tree("calibration", "loop-hygiene", "memory", "memory-consolidation", "sol")

    def tree(self, *keys):
        nodes = {"root": {"children": list(keys), "confidence": 0.5, "capability_level": "CALIBRATE"}}
        nodes.update({key: {"parent": "root", "children": [], "summary": "about " + key, "confidence": 0.5,
                            "capability_level": "CALIBRATE"} for key in keys})
        self.save({"last_updated": "2026-01-01", "nodes": nodes, "entity_index": {}})

    def save(self, doc):
        self.index.write_bytes(yaml.safe_dump(doc, sort_keys=False).encode())

    def doc(self):
        return yaml.safe_load(self.index.read_bytes())

    def nodes(self):
        return self.doc()["nodes"]

    def resolved(self, **counts):
        """label=(confirmed, total); the first hypothesis is live, the others are archived."""
        rows = [{"category": label.replace("_", "-"), "stage": "resolved",
                 "outcome": "CONFIRMED" if n < confirmed else "CORRECTED"}
                for label, (confirmed, total) in counts.items() for n in range(total)]
        for name, part in (("pipeline", rows[:1]), ("pipeline-archive", rows[1:])):
            self.root.joinpath(name + ".jsonl").write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in part))

    def register(self, *rows):
        self.registry.write_bytes(yaml.safe_dump({"schema_version": 1, "categories": list(rows)}).encode())


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path)
    monkeypatch.setattr(tas._paths, "WORLD_DIR", tmp_path)
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setattr(tas, "LIVE_PATH", tmp_path / "pipeline.jsonl")
    monkeypatch.setattr(tas, "ARCHIVE_PATH", tmp_path / "pipeline-archive.jsonl")
    monkeypatch.setattr(tree_module, "_tree_path", lambda: str(made.index))
    monkeypatch.setattr(tas, "_tree_path", tree_module._tree_path)
    monkeypatch.setattr(tas, "_load_competence_config", lambda: LEVELS)
    return made


@pytest.fixture
def run(capsys):
    def call(*argv):
        code = tas.main(list(argv))
        out = capsys.readouterr()
        return code, json.loads(out.out) if out.out.startswith("{") else out.out, out.err
    return call


# --- which node -----------------------------------------------------------------

@pytest.mark.parametrize("links, target", [
    ({"tree_node": "loop-hygiene"}, "loop-hygiene"),
    ({"tree_node": "loop-hygiene", "accuracy_node": "calibration"}, "calibration"),
    ({"accuracy_node": "calibration"}, "calibration"),
])
def test_the_accuracy_lands_on_the_registered_node_and_on_no_other(world, run, links, target):
    world.resolved(framework_loop=(3, 4))
    world.register(category(1, "framework-loop", **links))
    before = world.nodes()
    code, out, _ = run()
    after = world.nodes()
    assert (code, out["nodes_updated"], out["batch_applied"]) == (0, 1, True)
    assert (after[target]["accuracy"], after[target]["sample_size"]) == (0.75, 4)
    assert after[target]["confidence"] == 0.5  # below floor 5: sync writes no confidence ()
    assert after[target]["calibration_updated_at"]  # accuracy changed → calibration stamped
    assert "progression_updated_at" not in after[target]  # no confidence change → no progression stamp
    untouched = set(before) - {target, "root"}
    assert {key: after[key] for key in untouched} == {key: before[key] for key in untouched}


@pytest.mark.parametrize("rows, why", [
    ([], "no category has this id, label or alias"),
    ([category(1, "memory")], "no category has this id, label or alias"),
    ([category(1, "memory-consolidation")], "no tree node is registered for this category"),
    ([category(1, "memory-consolidation", tree_node="gone")], "the registered tree_node gone is not in the tree index"),
    ([category(1, "memory-consolidation", tree_node="memory", accuracy_node="gone")],
     "the registered accuracy_node gone is not in the tree index"),
])
def test_a_category_without_a_node_writes_nothing_and_says_why(world, run, rows, why):
    # The index holds a node of the same name, one named by a part of it, and one ("sol")
    # whose key is a piece of a word in it. None of them is a link.
    world.resolved(memory_consolidation=(3, 4))
    world.register(*rows)
    before = world.index.read_bytes()
    code, out, _ = run()
    assert (code, out["nodes_updated"], out["batch_applied"]) == (0, 0, False)
    assert out["unresolved_categories"] == {"memory-consolidation": why}
    assert out["categories_without_node"] == 1
    assert world.index.read_bytes() == before


def test_categories_that_share_a_node_are_counted_together(world, run):
    # n=5 = floor, so confidence IS written ().
    world.resolved(framework_loop=(1, 1), Framework_Loop=(1, 2), main_loop=(0, 1), self_check=(1, 1))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene", aliases=["main-loop"]),
                   category(2, "self-check", tree_node="loop-hygiene"))
    _, out, _ = run()
    node = world.nodes()["loop-hygiene"]
    assert (node["accuracy"], node["sample_size"]) == (0.6, 5)
    assert node["confidence"] is not None  # at floor, confidence written
    assert sorted(out["updates"][0]["categories"]) == ["Framework-Loop", "framework-loop", "main-loop", "self-check"]


def test_confidence_waits_for_the_evidence_floor(world, run):
    # : the floor is 5. Below it, accuracy and sample_size are written
    # but confidence is not — the level claims nothing measured yet.
    world.resolved(framework_loop=(2, 2))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene"))
    run()
    node = world.nodes()["loop-hygiene"]
    assert (node["accuracy"], node["sample_size"], node.get("confidence")) == (1.0, 2, 0.5)


# --- writing --------------------------------------------------------------------

def test_a_second_run_changes_nothing(world, run):
    world.resolved(framework_loop=(3, 4))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene"))
    run()
    once = world.index.read_bytes()
    _, out, _ = run()
    assert (out["nodes_updated"], out["nodes_unchanged"]) == (0, 1)
    assert world.index.read_bytes() == once


def test_a_dry_run_shows_the_update_and_writes_nothing(world, run):
    world.resolved(framework_loop=(3, 4))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene"))
    before = world.index.read_bytes()
    _, out, _ = run("--dry-run")
    assert (out["nodes_updated"], out["updates"][0]["node_key"], out["batch_applied"]) == (1, "loop-hygiene", False)
    assert world.index.read_bytes() == before


def test_what_another_writer_changed_after_the_read_is_kept(world, run, monkeypatch):
    world.resolved(framework_loop=(3, 4))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene"))
    stale = world.doc()
    newer = copy.deepcopy(stale)
    newer["nodes"]["calibration"]["summary"] = "written by another box"
    world.save(newer)
    monkeypatch.setattr(tas, "read_tree", lambda: stale)
    run()
    assert world.nodes()["calibration"]["summary"] == "written by another box"
    assert world.nodes()["loop-hygiene"]["accuracy"] == 0.75


def test_a_registry_that_cannot_be_read_is_an_error_and_writes_nothing(world, run):
    world.resolved(framework_loop=(3, 4))
    world.registry.write_bytes(b"categories: [")
    before = world.index.read_bytes()
    code, out, err = run("--quiet")
    assert (code, out) == (1, "") and "cannot parse" in err
    assert world.index.read_bytes() == before


# --- --quiet --------------------------------------------------------------------

def test_quiet_prints_an_update_without_the_list_of_categories_that_have_no_node(world, run):
    world.resolved(framework_loop=(3, 4), outage_log=(1, 1))
    world.register(category(1, "framework-loop", tree_node="loop-hygiene"))
    _, out, _ = run("--quiet")
    assert (out["nodes_updated"], out["categories_without_node"]) == (1, 1)
    assert "unresolved_categories" not in out
    assert run("--quiet") == (0, "", "")  # nothing left to update


@pytest.mark.parametrize("registered", [False, True])
def test_quiet_still_says_that_there_are_no_categories_to_go_by(world, run, registered):
    world.resolved(framework_loop=(3, 4))
    if registered:
        world.register()
    code, out, _ = run("--quiet")
    assert code == 0 and "no categories" in out and "category-registry.md" in out


# --- ancestors ------------------------------------------------------------------

def _tree():
    return {"nodes": {
        "root": {"children": ["a", "b"], "confidence": 0.5, "capability_level": "EXPLORE"},
        "a": {"parent": "root", "confidence": 0.5, "capability_level": "EXPLORE"},
        "b": {"parent": "root", "confidence": 0.3, "capability_level": "EXPLORE"},
    }}


def test_a_new_confidence_regrades_the_parent(world):
    tree = _tree()
    tas.apply_plan([("a", {"confidence": 0.9})], tree)
    assert tree["nodes"]["root"]["confidence"] == 0.6  # the mean of 0.9 and 0.3
    assert tree["nodes"]["root"]["progression_updated_at"]  # stamped for a merge


@pytest.mark.parametrize("plan", [
    [("root", {"confidence": 0.8}), ("a", {"confidence": 0.9})],
    [("a", {"confidence": 0.9}), ("root", {"confidence": 0.8})],
])
def test_a_parent_that_takes_accuracy_itself_keeps_its_own_confidence(world, plan):
    tree = _tree()
    tas.apply_plan(plan, tree)
    assert tree["nodes"]["root"]["confidence"] == 0.8


def test_an_empty_plan_changes_nothing(world):
    tree = _tree()
    tas.apply_plan([], tree)
    assert tree == _tree()


# --- pooling below the evidence floor () ---------------------------------

def test_a_below_floor_category_pools_into_its_at_floor_parent(world, run):
    # parent category has n=6 (at floor), child has n=2 (below floor).
    # The child's counts fold into the parent's node; summary says so.
    world.resolved(memory=(4, 6), memory_consolidation=(1, 2))
    world.register(category(1, "memory", tree_node="memory"),
                   category(2, "memory-consolidation", tree_node="memory-consolidation", parent="memory"))
    _, out, _ = run()
    # The child's own node gets no write (it was below floor and pooled away).
    nodes = world.nodes()
    assert nodes["memory"]["sample_size"] == 8  # 6 + 2 pooled
    assert out["below_floor"] == 1
    assert any(p["from_category"] == "memory-consolidation" for p in out["pooled"])


def test_a_below_floor_category_with_no_parent_gets_no_pooling(world, run):
    # The category resolves to a node but has no registry parent, so nothing pools.
    world.resolved(outage_log=(1, 1))
    world.register(category(1, "outage-log", tree_node="loop-hygiene"))
    _, out, _ = run()
    assert out["below_floor"] == 1
    assert out["pooled"] == []
    # The node still gets accuracy/sample_size written (it resolved), just no confidence.
    node = world.nodes()["loop-hygiene"]
    assert node["sample_size"] == 1
    assert "confidence" not in node or node["confidence"] == 0.5  # unchanged default


def test_pooling_stops_at_a_parent_that_is_also_below_floor(world, run):
    # grandparent n=1 (below floor), parent n=2 (below floor), leaf n=1 (below floor).
    # No node is at floor, so nothing pools.
    world.resolved(a=(0, 1), b=(1, 2), c=(0, 1))
    world.register(category(1, "a", tree_node="memory"),
                   category(2, "b", tree_node="loop-hygiene", parent="a"),
                   category(3, "c", tree_node="sol", parent="b"))
    _, out, _ = run()
    assert out["below_floor"] == 3
    assert out["pooled"] == []
