"""Tests for the category registry (): lookups, unreadable stores, changes, the merge
of two boxes' copies, and the command line behind category-resolve.sh and category-registry.sh."""
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
from itertools import permutations
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import _fileops  # noqa: E402,F401  binds the real get_backend before a test patches it (guard-6882)
import _category_registry as reg  # noqa: E402
import _paths  # noqa: E402
import coordination_merge  # noqa: E402
import storage_backend  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

_spec = importlib.util.spec_from_file_location("category_registry_cli", SCRIPTS / "category-registry.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

NODES = {"release-process", "loop-hygiene", "network-rules"}
OLD, NEW, NEWEST = "2026-01-01T00:00:00", "2026-01-02T00:00:00", "2026-01-03T00:00:00"
SAYS = "Every outage and its cause"


def row(n, label, **fields):
    return {"id": "cat-%08x" % n, "label": label, "definition": None, **fields}


ROWS = [
    row(1, "release-notes", definition="What each release changed", tree_node="release-process",
        aliases=["changelog", "What Changed", "cat-0000000f"], updated=OLD),
    row(2, "framework-loop", parent="cat-0000000f", updated=OLD),
    row(3, "loop hygiene", tree_node="a-node-that-is-gone", updated=OLD),
]


def rows_copy():
    return copy.deepcopy(ROWS)


def answer(query, rows=ROWS, nodes=NODES):
    return reg.resolve(reg.Index(rows), query, nodes)


def document(*rows, **top):
    return yaml.safe_dump({"schema_version": 1, "categories": list(rows), **top}, sort_keys=False).encode()


@pytest.fixture
def path(tmp_path):
    (tmp_path / "config").mkdir()
    return tmp_path / "config" / "categories.yaml"


# --- lookups --------------------------------------------------------------------

@pytest.mark.parametrize("query, how", [
    ("release-notes", "exact"), ("  release-notes ", "exact"), ("changelog", "exact"), ("What Changed", "exact"),
    ("cat-00000001", "id"), ("cat-0000000f", "exact"),  # its own id, and the id of a category it absorbed
    ("Release Notes", "normalised"), ("release_notes", "normalised"), ("what/changed", "normalised"),
])
def test_a_label_an_alias_and_an_id_lead_to_one_category(query, how):
    out = answer(query)
    assert (out["category"], out["matched_by"]) == ("cat-00000001", how)
    assert (out["answer"], out["tree_node"]) == ("node", "release-process")


@pytest.mark.parametrize("query", [
    "release", "notes", "loop", "framework", "releasenotes", "release-notes-draft", "framework loop hygiene",
    "cat-000000", "", "  ", "-", None,
])
def test_a_part_of_a_name_or_a_longer_name_is_no_category(query):
    out = answer(query)
    assert (out["answer"], out["category"], out["tree_node"]) == ("no-category", None, None)
    assert out["reason"]


def test_a_shared_name_gives_the_candidates_and_picks_none():
    rows = [row(1, "framework-loop"), row(2, "framework/loop")]
    shared = answer("Framework Loop", rows)
    assert (shared["answer"], shared["category"]) == ("no-category", None)
    assert [c["id"] for c in shared["candidates"]] == ["cat-00000001", "cat-00000002"]
    assert answer("framework/loop", rows)["category"] == "cat-00000002"  # its exact spelling is not shared


def test_only_a_registered_node_that_exists_is_an_answer():
    none = answer("framework-loop")
    assert (none["answer"], none["category"], none["tree_node"]) == ("no-node", "cat-00000002", None)
    # loop-hygiene is a node too, and the name of this category: a name is not a link
    stale = answer("loop hygiene")
    assert (stale["answer"], stale["category"], stale["tree_node"]) == ("no-node", "cat-00000003", None)
    assert "a-node-that-is-gone" in stale["reason"]


@pytest.mark.parametrize("links, scored, why", [
    ({}, None, "no tree node is registered"),
    ({"tree_node": "release-process"}, "release-process", None),
    ({"tree_node": "release-process", "accuracy_node": "loop-hygiene"}, "loop-hygiene", None),
    ({"accuracy_node": "loop-hygiene"}, "loop-hygiene", "no tree node is registered"),
    ({"tree_node": "gone"}, None, "tree_node gone is not in the tree index"),
    ({"tree_node": "release-process", "accuracy_node": "gone"}, None, "accuracy_node gone is not in the tree index"),
])
def test_the_accuracy_of_a_category_has_a_node_of_its_own_or_goes_to_its_tree_node(links, scored, why):
    out, home = answer("a", [row(1, "a", **links)]), links.get("tree_node")
    assert (out["tree_node"], out["accuracy_node"]) == (home if home in NODES else None, scored)
    assert why in out["reason"] if why else "reason" not in out


def test_a_lookup_says_whether_the_category_was_reviewed_and_what_its_parent_is():
    assert answer("changelog")["definition_status"] == "stated"
    child = answer("framework-loop")
    assert child["definition_status"] == "unreviewed"
    assert child["parent"] == "cat-00000001"  # the row names an absorbed id


@pytest.mark.parametrize("rows, says", [
    ([row(1, "a"), row(1, "b")], "the id of 2 rows"),
    ([{**row(1, "a"), "id": "7"}], "not a category id"),
    ([row(1, "a"), row(2, "b", aliases=["a"])], "'a' names"),
    ([row(1, "a"), row(2, "b", aliases=["cat-00000001"])], "is a category, and also a name of"),
    ([row(1, "a b c", definition="A, b/c")], "does not define it"),
    ([row(1, "a", parent="cat-00000009")], "names no category"),
    ([row(1, "a", parent="cat-00000002"), row(2, "b", parent="cat-00000001")], "loop"),
    ([row(1, "a", tree_node="gone")], "the tree_node gone, which is not in the tree index"),
    ([row(1, "a", accuracy_node="gone")], "the accuracy_node gone, which is not in the tree index"),
])
def test_the_check_names_each_problem(rows, says):
    assert any(says in problem for problem in reg.problems(rows, NODES))


def test_the_check_is_silent_on_a_sound_registry():
    assert reg.problems(ROWS[:2], NODES) == []


# --- unreadable stores ----------------------------------------------------------

def test_the_tree_keys_are_those_a_yaml_parser_finds():
    nodes = {"a-node": {"summary": "nodes:\n  not-a-key:\n  " + "long text " * 30, "children": ["b: node"]},
             "b: node": {"children": []}, "2026": {"depth": 1}, "yes": {"depth": 1}}
    text = yaml.safe_dump({"last_updated": "x", "nodes": nodes, "zz_index": {"not-a-node": {"a": 1}}}, sort_keys=False)
    assert reg.tree_keys(text) == set(yaml.safe_load(text)["nodes"]) == set(nodes)
    assert reg.tree_keys("nodes: {}\nentity_index: {}\n") == set()
    with pytest.raises(reg.RegistryError):
        reg.tree_keys("entity_index: {}\n")


def test_a_node_gives_the_file_and_the_type_that_the_index_states():
    nodes = {"bare": {"children": []},
             "a-node": {"file": "world/knowledge/tree/a/a-node.md", "node_type": "leaf",
                        "summary": "file: not-this\n  node_type: nor-this", "children": ["b: node"]},
             "b: node": {"node_type": "interior", "file": "world/knowledge/tree/b.md", "meta": {"file": "deeper"}}}
    text = yaml.safe_dump({"nodes": nodes, "zz_index": {"elsewhere": {"file": "x.md"}}}, sort_keys=False)
    for key, node in nodes.items():
        assert reg.tree_node(text, key) == {"file": node.get("file"), "node_type": node.get("node_type")}
    for key in ("a", "elsewhere", "no-such-node"):
        assert reg.tree_node(text, key) == {"file": None, "node_type": None}
    quoted = 'nodes:\n  "q k":\n    file: "world/q.md"\n'
    assert reg.tree_node(quoted, "q k") == {"file": "world/q.md", "node_type": None}


@pytest.mark.parametrize("text", [
    "categories: [", "", "- a\n", "schema_version: 1\n", "categories: {}\n", "categories:\n- just-a-label\n",
    "categories:\n- label: no-id\n",
    "categories:\n- {id: cat-00000001, label: 5}\n",
    "categories:\n- {id: cat-00000001, label: ' '}\n",
    "categories:\n- {id: cat-00000001, label: a, aliases: b}\n",
    "categories:\n- {id: cat-00000001, label: a, parent: 7}\n",
    "categories:\n- {id: cat-00000001, label: a, updated: 2026-13-45}\n",
])
def test_a_registry_that_cannot_be_used_is_an_error_and_never_an_empty_one(path, text):
    path.write_bytes(text.encode())
    with pytest.raises(reg.RegistryError):
        reg.read(path)
    with pytest.raises(reg.RegistryError):
        reg.write(path, lambda rows: reg.add(rows, "outage-log", SAYS))
    assert path.read_bytes() == text.encode()


def test_a_registry_that_does_not_exist_is_absent(path):
    assert reg.read(path) == ([], "absent")


def test_a_box_without_a_copy_fetches_it_before_it_says_absent(path, monkeypatch):
    class Backend:
        def ensure_local(self, wanted):
            wanted.write_bytes(document(*ROWS))
    monkeypatch.setattr(storage_backend, "get_backend", Backend)
    rows, state = reg.read(path)
    assert (len(rows), state) == (3, "present")


def test_a_store_that_does_not_answer_is_not_an_absent_registry(path, monkeypatch):
    class Backend:
        def ensure_local(self, wanted):
            raise OSError("the store is offline")
    monkeypatch.setattr(storage_backend, "get_backend", Backend)
    with pytest.raises(reg.RegistryError, match="offline"):
        reg.read(path)


# --- changes --------------------------------------------------------------------

@pytest.mark.parametrize("label, definition", [
    ("outage-log", None), ("outage-log", ""), ("outage-log", "  "), ("outage-log", "two words"),
    ("incident review log", "Incident Review Log"),
])
def test_a_category_without_a_definition_is_refused_and_the_file_is_untouched(path, label, definition):
    path.write_bytes(document(*ROWS))
    with pytest.raises(reg.Refused, match="needs a definition"):
        reg.write(path, lambda rows: reg.add(rows, label, definition))
    assert path.read_bytes() == document(*ROWS)


@pytest.mark.parametrize("label, aliases", [
    ("release-notes", []), ("Release Notes", []), ("changelog", []), ("cat-0000000f", []),
    ("outage-log", ["what changed"]), ("outage-log", ["framework_loop"]), ("-", []), (" ", []), ("cat-12345678", []),
])
def test_a_name_that_is_taken_or_is_no_name_is_refused(label, aliases):
    rows = rows_copy()
    with pytest.raises(reg.Refused):
        reg.add(rows, label, SAYS, aliases)
    assert rows == ROWS


def test_add_registers_the_category_with_its_links():
    rows = rows_copy()
    cid = reg.add(rows, "outage-log", SAYS, ["incidents"], NODES, parent="changelog", tree_node="network-rules",
                  accuracy_node="loop-hygiene")["category"]
    assert rows[:-1] == ROWS
    assert rows[-1] == {"id": cid, "label": "outage-log", "definition": SAYS, "aliases": ["incidents"],
                        "parent": "cat-00000001", "tree_node": "network-rules", "accuracy_node": "loop-hygiene"}
    assert reg.ID_RE.fullmatch(cid)


def test_two_boxes_mint_one_id_for_a_label_and_a_taken_id_is_passed_over():
    first = reg.mint_id("outage-log", set())
    assert reg.mint_id("outage-log", set()) == first
    assert reg.mint_id("outage-log", {first}) != first


def test_an_alias_is_one_more_name_and_giving_it_twice_changes_nothing(path):
    path.write_bytes(document(*ROWS))
    reg.write(path, lambda rows: reg.add_aliases(rows, "framework-loop", ["main loop"]))
    once = path.read_bytes()
    assert answer("Main Loop", reg.read(path)[0])["category"] == "cat-00000002"
    reg.write(path, lambda rows: reg.add_aliases(rows, "framework-loop", ["main loop"]))
    assert path.read_bytes() == once


@pytest.mark.parametrize("name", ["changelog", "Changelog", "cat-00000001", "cat-0000000f"])
def test_a_name_that_only_is_an_alias_of_another_category_stays_with_it(name):
    rows = rows_copy()
    with pytest.raises(reg.Refused):
        reg.add_aliases(rows, "framework-loop", [name])
    assert rows == ROWS


def test_absorbing_a_category_keeps_its_names_its_id_and_its_children(path):
    path.write_bytes(document(
        row(1, "release-notes"), row(2, "changelog", aliases=["changes"], definition="What changed, by version"),
        row(3, "hotfix-notes", parent="cat-00000002")))
    out = reg.write(path, lambda rows: reg.add_aliases(rows, "release-notes", ["changelog"]))
    assert [(r["id"], r["definition"]) for r in out["absorbed"]] == [("cat-00000002", "What changed, by version")]
    rows = reg.read(path)[0]
    assert [r["label"] for r in rows] == ["hotfix-notes", "release-notes"]
    assert {answer(name, rows)["category"] for name in ("changelog", "changes", "cat-00000002")} == {"cat-00000001"}
    assert answer("hotfix-notes", rows)["parent"] == "cat-00000001"


def test_absorbing_the_parent_takes_its_place():
    rows = [row(1, "release-notes", parent="cat-00000002"), row(2, "old-docs", parent="cat-00000003"), row(3, "docs")]
    reg.add_aliases(rows, "release-notes", ["old-docs"])
    assert rows[0]["parent"] == "cat-00000003"
    assert reg.problems(rows) == []


def test_two_categories_that_got_one_label_are_joined_by_alias(path):
    path.write_bytes(document(row(1, "outage-log"), row(2, "outage-log")))
    assert "candidates" in answer("outage-log", reg.read(path)[0])
    reg.write(path, lambda rows: reg.add_aliases(rows, "cat-00000001", ["outage-log"]))
    rows = reg.read(path)[0]
    assert answer("outage-log", rows)["category"] == answer("cat-00000002", rows)["category"] == "cat-00000001"
    assert reg.problems(rows) == []


def test_set_changes_what_it_is_given_and_an_empty_value_clears_a_link():
    rows = rows_copy()
    reg.set_fields(rows, "changelog", tree_node="")
    reg.set_fields(rows, "framework-loop", parent="")
    reg.set_fields(rows, "loop hygiene", SAYS, NODES, parent="framework-loop", tree_node="loop-hygiene",
                   accuracy_node="network-rules")
    assert not rows[0]["tree_node"] and rows[0]["definition"] == ROWS[0]["definition"]
    assert not rows[1]["parent"]
    assert (rows[2]["definition"], rows[2]["parent"]) == (SAYS, "cat-00000002")
    assert (rows[2]["tree_node"], rows[2]["accuracy_node"]) == ("loop-hygiene", "network-rules")
    with pytest.raises(TypeError):
        reg.set_fields(rows, "loop hygiene", nodes=NODES, tree_nodes="release-process")


@pytest.mark.parametrize("ref, change", [
    ("no-such-category", {"definition": SAYS}), ("changelog", {"definition": ""}),
    ("changelog", {"parent": "no-such-category"}), ("changelog", {"tree_node": "no-such-node"}),
    ("changelog", {"accuracy_node": "no-such-node"}),
])
def test_set_refuses_what_it_cannot_point_at(ref, change):
    rows = rows_copy()
    with pytest.raises(reg.Refused):
        reg.set_fields(rows, ref, nodes=NODES, **change)
    assert rows == ROWS


def test_a_change_stamps_only_the_rows_it_touches_and_keeps_what_it_does_not_know(path):
    path.write_bytes(document(*ROWS[:2], {**ROWS[2], "reviewed_by": "a-newer-version"}, added_later=True))
    reg.write(path, lambda rows: reg.set_fields(rows, "framework-loop", definition=SAYS))
    doc = yaml.safe_load(path.read_bytes())
    stamps = {r["label"]: r["updated"] for r in doc["categories"]}
    assert stamps.pop("framework-loop") > OLD and set(stamps.values()) == {OLD}
    assert doc["added_later"] is True
    assert [r["reviewed_by"] for r in doc["categories"] if "reviewed_by" in r] == ["a-newer-version"]


def test_a_problem_that_was_there_does_not_block_a_change_and_a_new_one_is_refused(path):
    path.write_bytes(document(*ROWS, row(4, "orphan", parent="cat-00000009")))
    reg.write(path, lambda rows: reg.set_fields(rows, "orphan", definition=SAYS))
    before = path.read_bytes()
    with pytest.raises(reg.Refused, match="loop"):
        reg.write(path, lambda rows: reg.set_fields(rows, "release-notes", parent="framework-loop"))
    assert path.read_bytes() == before


def test_seed_gives_each_label_that_names_no_category_a_row_of_its_own():
    rows, labels = rows_copy(), {"release-notes", "changelog", "network-rules", "network rules", "loop"}
    assert reg.seed(rows, labels, NODES) == {"labels": 5, "added": 3, "linked": 1, "categories": 6}
    added = {r["label"]: (r["definition"], r["tree_node"]) for r in rows[3:]}
    assert added == {"loop": (None, None), "network rules": (None, None), "network-rules": (None, "network-rules")}
    assert len({answer(label, rows)["category"] for label in labels}) == 4  # changelog is release-notes
    assert reg.seed(rows, labels, NODES)["added"] == 0


# --- two boxes ------------------------------------------------------------------

def merge(a, b):
    out = coordination_merge.merge_category_registry(a, b)
    assert out == coordination_merge.merge_category_registry(b, a)  # each box runs it its own way round
    assert out == coordination_merge.merge_category_registry(out, out)
    return out


def test_the_backend_finds_the_merge_by_the_name_of_the_file():
    assert (coordination_merge.merge_handler_for("/data/world/config/categories.yaml")
            is coordination_merge.merge_category_registry)


def test_a_merge_takes_the_newest_copy_of_a_row_and_every_alias():
    mine = document(row(1, "release-notes", definition=SAYS, aliases=["a"], updated=NEW), row(2, "mine", updated=OLD))
    theirs = document(row(1, "release-notes", aliases=["b"], updated=OLD), row(3, "theirs", updated=OLD))
    rows = {r["label"]: r for r in reg.rows_of(yaml.safe_load(merge(mine, theirs)))}
    assert set(rows) == {"release-notes", "mine", "theirs"}
    assert (rows["release-notes"]["definition"], rows["release-notes"]["aliases"]) == (SAYS, ["a", "b"])


def test_a_merge_does_not_bring_an_absorbed_category_back_and_loses_none_of_its_names():
    mine = document(row(1, "release-notes", aliases=["changelog", "cat-00000002"], updated=NEW))
    theirs = document(row(1, "release-notes", updated=OLD), row(2, "changelog", aliases=["changes"], updated=NEWEST))
    rows = reg.rows_of(yaml.safe_load(merge(mine, theirs)))
    assert [r["id"] for r in rows] == ["cat-00000001"]
    assert {answer(name, rows)["category"] for name in ("changelog", "changes", "cat-00000002")} == {"cat-00000001"}


def test_absorptions_made_on_two_boxes_end_in_one_category():
    mine = document(row(1, "a", aliases=["b", "cat-00000002"], updated=NEW), row(3, "c", updated=OLD))
    theirs = document(row(1, "a", updated=OLD), row(2, "b", aliases=["c", "cat-00000003"], updated=NEW))
    rows = reg.rows_of(yaml.safe_load(merge(mine, theirs)))
    assert [(r["id"], r["aliases"]) for r in rows] == [("cat-00000001", ["b", "c", "cat-00000002", "cat-00000003"])]


def test_of_two_categories_that_absorbed_each_other_the_newer_one_stays():
    mine = document(row(1, "a", aliases=["b", "cat-00000002"], updated=OLD))
    theirs = document(row(2, "b", aliases=["a", "cat-00000001"], updated=NEW))
    rows = reg.rows_of(yaml.safe_load(merge(mine, theirs)))
    assert [(r["id"], r["aliases"]) for r in rows] == [("cat-00000002", ["a", "cat-00000001"])]


def test_three_boxes_agree_whatever_the_order():
    boxes = [document(row(1, "a", aliases=["x"], updated=OLD), row(2, "b", updated=OLD)),
             document(row(1, "a", definition=SAYS, updated=NEW), row(2, "b", aliases=["y"], updated=NEW)),
             document(row(1, "a", aliases=["b", "cat-00000002"], updated=NEWEST), row(3, "c", updated=OLD))]
    outcomes = {merge(merge(*order[:2]), order[2]) for order in permutations(boxes)}
    assert len(outcomes) == 1
    assert [r["label"] for r in reg.rows_of(yaml.safe_load(outcomes.pop()))] == ["a", "c"]


@pytest.mark.parametrize("other", [b"categories: [", b"categories: {}\n", b"categories:\n- label: no-id\n"])
def test_a_merge_with_something_that_is_no_registry_is_declined(other):
    assert coordination_merge.merge_category_registry(document(*ROWS), other) is None
    assert coordination_merge.merge_category_registry(other, document(*ROWS)) is None


def test_a_merge_with_an_empty_file_keeps_the_registry():
    assert len(reg.rows_of(yaml.safe_load(merge(document(*ROWS), b"")))) == 3


# --- the command line -----------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    """A world with a tree index and one labelled record in each store that the seed reads."""
    monkeypatch.setattr(_paths, "WORLD_DIR", tmp_path)
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    tree = tmp_path / "knowledge" / "tree"
    tree.mkdir(parents=True)
    tree.joinpath("_tree.yaml").write_bytes(yaml.safe_dump({"nodes": {key: {"children": []} for key in NODES}}).encode())
    for name, record in (("reasoning-bank", {"category": "network-rules"}),
                         ("guardrails", {"category": "outage-log", "status": "retired"}),
                         ("pipeline", {"category": "network rules"}),
                         ("pipeline-archive", {"category": "old-rollouts"}),
                         ("aspirations", {"goals": [{"category": "outage-log"}, {"title": "no label"}]})):
        tmp_path.joinpath(name + ".jsonl").write_bytes(json.dumps(record).encode() + b"\n")
    (tmp_path / "config").mkdir()
    return tmp_path


@pytest.fixture
def run(capsys):
    def call(*argv):
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, [json.loads(line) for line in out.out.splitlines()], out.err
    return call


def test_a_category_is_added_and_then_found(world, run):
    code, (added,), _ = run("add", "--label", "outage-log", "--definition", SAYS, "--alias", "incidents",
                            "--tree-node", "network-rules", "--accuracy-node", "loop-hygiene")
    assert (code, added["answer"], added["definition_status"]) == (0, "node", "stated")
    code, (found, unknown), _ = run("resolve", "--label", "Incidents", "--label", "outage")
    assert (code, found["category"], found["tree_node"]) == (0, added["category"], "network-rules")
    assert found["accuracy_node"] == "loop-hygiene"
    assert (unknown["answer"], unknown["registry"]) == ("no-category", "present")


def test_a_found_node_comes_with_its_file_and_an_answer_without_a_tree_node_has_none(world, run):
    index = {key: {"file": "world/knowledge/tree/%s.md" % key, "node_type": "leaf"} for key in NODES}
    world.joinpath("knowledge", "tree", "_tree.yaml").write_bytes(yaml.safe_dump({"nodes": index}).encode())
    code, (added,), _ = run("add", "--label", "outage-log", "--definition", SAYS, "--tree-node", "network-rules",
                            "--accuracy-node", "loop-hygiene")
    assert (code, added["file"], added["node_type"]) == (0, "world/knowledge/tree/network-rules.md", "leaf")
    run("add", "--label", "old-rollouts", "--definition", SAYS, "--accuracy-node", "loop-hygiene")
    code, (found, unlinked, unknown), _ = run("resolve", "--label", "outage-log", "--label", "old-rollouts",
                                              "--label", "nothing")
    assert (found["answer"], found["file"], found["node_type"]) == ("node", added["file"], "leaf")
    assert (unlinked["answer"], unlinked["accuracy_node"], unknown["answer"]) == ("no-node", "loop-hygiene", "no-category")
    assert not {"file", "node_type"} & (unlinked.keys() | unknown.keys())


def test_a_refused_change_exits_1_and_creates_no_file(world, run):
    code, out, err = run("add", "--label", "outage-log")
    assert (code, out) == (1, []) and "needs a definition" in err
    assert not (world / "config" / "categories.yaml").exists()


def test_a_store_that_cannot_be_read_exits_2_and_answers_nothing(world, run):
    registry = world / "config" / "categories.yaml"
    registry.write_bytes(document(*ROWS))
    (world / "knowledge" / "tree" / "_tree.yaml").unlink()
    code, out, err = run("resolve", "--label", "release-notes")
    assert (code, out) == (2, []) and "tree index" in err
    registry.write_bytes(b"categories: [")
    code, out, err = run("resolve", "--label", "release-notes")
    assert (code, out) == (2, []) and "cannot parse" in err


# review-hypotheses resolve.md, Tree Steps 2-4 (LLM-reduction item 474): one call, three labels.
TREE_LABELS = ("performance-tracking", "hypothesis-accuracy")


def test_three_labels_in_one_call_are_answered_in_order_each_with_its_own_query(world, run):
    (world / "config" / "categories.yaml").write_bytes(
        document(*ROWS, row(4, "performance-tracking", tree_node="loop-hygiene")))
    code, out, _ = run("resolve", *[a for label in ("loop hygiene", *TREE_LABELS) for a in ("--label", label)])
    assert code == 0
    assert [(o["query"], o["answer"]) for o in out] == [
        ("loop hygiene", "no-node"), ("performance-tracking", "node"), ("hypothesis-accuracy", "no-category")]
    # each unanswered label says why on its own line; the answered one still names its node
    assert "a-node-that-is-gone is not in the tree index" in out[0]["reason"]
    assert out[1]["tree_node"] == "loop-hygiene" and "reason" not in out[1]
    assert out[2]["reason"] == "no category has this id, label or alias"


def test_an_unreadable_tree_index_exits_2_even_after_an_earlier_label_was_answered(world, run):
    """A label with no category asks the tree index nothing, so it is printed before a later label
    meets the missing index. The exit, not the lines, says the call failed (resolve.md: exit 2)."""
    (world / "config" / "categories.yaml").write_bytes(document(*ROWS))
    (world / "knowledge" / "tree" / "_tree.yaml").unlink()
    code, out, err = run("resolve", "--label", "mystery", "--label", "release-notes", "--label", TREE_LABELS[1])
    assert (code, [o["query"] for o in out]) == (2, ["mystery"]) and "tree index" in err


def test_resolve_md_tree_steps_2_to_4_ask_the_registry_once_and_each_reads_its_own_line():
    text = (SCRIPTS.parent / "config" / "review-hypotheses-modes" / "resolve.md").read_text(encoding="utf-8")
    steps = text[text.index("#### Tree Step 2:"):text.index("#### Tree Step 5:")]
    step2, step3, step4 = (steps[steps.index(h):] for h in ("Tree Step 2:", "Tree Step 3:", "Tree Step 4:"))
    calls = re.findall(r"category-resolve\.sh[^\n]*", steps)
    assert calls == ['category-resolve.sh --label "{category}" --label performance-tracking '
                     '--label hypothesis-accuracy)']
    assert "found, perf, acc = $(bash core/scripts/category-resolve.sh" in step2
    assert "Exit 2" in step2[:step2.index("found, perf, acc")]
    assert "IF found.accuracy_node is null:" in step2 and "{found.reason}" in step2
    assert 'IF perf.answer == "node":' in step3 and "Read perf.file" in step3
    assert 'IF acc.answer == "node":' in step4 and "Read acc.file" in step4
    assert "Read found.file" not in steps


@pytest.mark.parametrize("change", [("set", "--category", "release-notes", "--definition", SAYS),
                                    ("alias", "--category", "release-notes", "--name", "notes")])
def test_a_change_that_cannot_be_answered_exits_2_and_writes_nothing(world, run, change):
    """The answer to a change names the node of its category, so a tree index that cannot be read
    is met before the write. Met after it, the change landed and the exit said that it had not."""
    registry = world / "config" / "categories.yaml"
    registry.write_bytes(document(*ROWS))
    before = registry.read_bytes()
    (world / "knowledge" / "tree" / "_tree.yaml").unlink()
    code, out, err = run(*change)
    assert (code, out) == (2, []) and "tree index" in err
    assert registry.read_bytes() == before
    # The control: a category without a node asks the index nothing, and its change lands.
    code, (changed,), _ = run("set", "--category", "framework-loop", "--definition", SAYS)
    assert (code, changed["definition"]) == (0, SAYS)


def test_the_check_exits_1_only_when_it_finds_something(world, run):
    registry = world / "config" / "categories.yaml"
    registry.write_bytes(document(*ROWS[:2]))
    assert run("resolve", "--check")[:2] == (0, [{"registry": "present", "categories": 2, "problems": []}])
    registry.write_bytes(document(*ROWS))
    code, (out,), _ = run("resolve", "--check")
    assert code == 1 and len(out["problems"]) == 1


def test_seed_counts_first_and_writes_only_when_told(world, run):
    registry = world / "config" / "categories.yaml"
    code, (dry,), _ = run("seed")
    assert (code, dry) == (0, {"labels": 4, "added": 4, "linked": 1, "categories": 4, "written": False})
    assert not registry.exists()
    assert run("seed", "--apply")[1] == [{**dry, "written": True}]
    assert [r["label"] for r in reg.read(registry)[0]] == ["network rules", "network-rules", "old-rollouts", "outage-log"]
    before = registry.read_bytes()
    assert run("seed", "--apply")[1][0]["added"] == 0
    assert registry.read_bytes() == before


@pytest.mark.parametrize("store", ["pipeline.jsonl", "pipeline-archive.jsonl"])
def test_seed_writes_nothing_when_a_store_is_missing(world, run, store):
    (world / store).unlink()
    code, out, err = run("seed", "--apply")
    assert (code, out) == (2, []) and store in err
    assert not (world / "config" / "categories.yaml").exists()


def test_a_test_cannot_write_the_registry_of_a_world_it_did_not_name(run, monkeypatch):
    monkeypatch.delenv("MIND_WORLD", raising=False)
    # without a definition this is refused whatever the guard does, so a broken guard writes nothing here
    code, _, err = run("add", "--label", "outage-log")
    assert code == 1 and "MIND_WORLD" in err


def test_the_wrappers_write_and_read_one_registry(world):
    def shell(script, *args):
        env = {**os.environ, "MIND_WORLD": world.as_posix(), "MIND_META": (world / "meta").as_posix(),
               "STORAGE_BACKEND": "local"}
        return subprocess.run([BASH, (SCRIPTS / script).as_posix(), *args], env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=300)

    added = shell("category-registry.sh", "add", "--label", "outage-log", "--definition", SAYS)
    assert added.returncode == 0, added.stderr
    found = shell("category-resolve.sh", "--label", "Outage Log", "--label", "outage")
    assert found.returncode == 0, found.stderr
    assert [json.loads(line)["answer"] for line in found.stdout.splitlines()] == ["no-node", "no-category"]
    assert shell("category-registry.sh", "add", "--label", "another").returncode == 1
    assert shell("category-resolve.sh").returncode == 2


def test_a_new_world_starts_with_an_empty_registry():
    script = (SCRIPTS / "init-world.sh").read_text(encoding="utf-8")
    stub = re.search(r"config/categories\.yaml\" << 'EOF'\n(.*?)\nEOF\n", script, re.S).group(1)
    assert reg.rows_of(yaml.safe_load(stub)) == []
