"""Tests for negation-sweep.py (exhaustive search before a negative claim). Injected runner, temp dirs."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ns", HERE.parent / "negation-sweep.py")
ns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ns)


def make_tree(tmp_path, hits=()):
    root, world = tmp_path / "proj", tmp_path / "world"
    for d in ns.CODE_DIRS + ns.TEST_DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    (world / "conventions").mkdir(parents=True)
    (world / "audit-reports" / "g-1").mkdir(parents=True)
    for rel in hits:
        p = (world if rel.startswith(("conventions", "audit-reports")) else root) / rel
        p.write_text("uses fixture-leak-scan here\n")
    return root, world


class Runner:
    def __init__(self, tree=None, adjacent=None, goals=None, peer=None, fail=()):
        self.tree = tree if tree is not None else []
        self.adjacent = adjacent if adjacent is not None else {}
        self.goals, self.peer, self.fail, self.calls = goals or {}, peer, set(fail), []

    def __call__(self, argv, script=False, timeout=0):
        self.calls.append(tuple(argv))
        name = argv[0]
        if name in self.fail:
            return 1, "", "down"
        if name == "grep":
            import subprocess
            p = subprocess.run(argv, capture_output=True, text=True)
            return p.returncode, p.stdout, p.stderr
        if name == "tree-find-node.sh":
            return 0, json.dumps(self.tree), ""
        if name == "retrieve.sh":
            return 0, json.dumps(self.adjacent), ""
        if name == "aspirations-query.sh":
            return 0, json.dumps(self.goals.get(argv[3], [])), ""
        if name == "peer-retrieve.sh":
            data = self.peer or {"worlds": [{"env_id": "self", "role": "self", "status": "empty"}], "verdict": "complete"}
            return (3 if data.get("verdict") == "partial" else 0), json.dumps(data), ""
        raise AssertionError(name)


def test_all_empty_licenses_the_negative(tmp_path):
    root, world = make_tree(tmp_path)
    res = ns.sweep(["a", "b", "c"], ["fixture-leak-scan"], run=Runner(), world_dir=world, project_root=root)
    assert {k: v["status"] for k, v in res["surfaces"].items()} == {
        "tree": "empty", "adjacent": "empty", "code": "empty", "conventions": "empty",
        "goal_queue": "empty", "tests": "empty", "audit_reports": "empty", "peer": "empty"}
    assert res["negative_licensed"] and res["tiers_used"] == "tree,adjacent,codebase"
    assert res["queries_count"] == 3 + 1 + 4 + 2 + 1 and res["advice"] == []


def test_hits_on_every_grep_surface(tmp_path):
    root, world = make_tree(tmp_path, ["core/scripts/x.py", "core/scripts/tests/test_x.py",
                                       "conventions/c.md", "audit-reports/g-1/reader.py", "audit-reports/g-1/notes.md"])
    res = ns.sweep(["t"], ["fixture-leak-scan"], run=Runner(), world_dir=world, project_root=root)
    s = res["surfaces"]
    assert s["code"]["paths"] == ["core/scripts/tests/test_x.py", "core/scripts/x.py"]
    assert s["tests"]["paths"] == ["core/scripts/tests/test_x.py"]
    assert s["conventions"]["paths"] == ["conventions/c.md"]
    assert s["audit_reports"]["paths"] == ["audit-reports/g-1/reader.py"]  # *.md is not an instrument
    assert not res["negative_licensed"] and res["advice"]


def test_goal_queue_searches_titles_and_descriptions_across_statuses(tmp_path):
    root, world = make_tree(tmp_path)
    r = Runner(goals={"--description-contains": [{"id": "g-115-1651", "source": "world", "status": "pending",
                                                  "title": "Recurring leak sweep"}]})
    res = ns.sweep(["t"], ["fixture-leak-scan"], run=r, world_dir=world, project_root=root)
    assert res["surfaces"]["goal_queue"]["goals"][0]["goal_id"] == "g-115-1651"
    queries = [c for c in r.calls if c[0] == "aspirations-query.sh"]
    assert {c[3] for c in queries} == {"--title-contains", "--description-contains"}
    assert all("completed" in c[2] for c in queries)


def test_failures_are_blind_never_empty(tmp_path):
    root, world = make_tree(tmp_path)
    r = Runner(fail={"tree-find-node.sh", "retrieve.sh", "aspirations-query.sh"},
               peer={"worlds": [], "verdict": "partial", "partial_envs": ["peer-b"]})
    res = ns.sweep(["t"], run=r, world_dir=world, project_root=root)
    s = res["surfaces"]
    assert s["tree"]["status"] == s["adjacent"]["status"] == s["goal_queue"]["status"] == "blind"
    assert s["peer"]["status"] == "partial"
    assert set(res["blind_surfaces"]) == {"tree", "adjacent", "goal_queue", "peer"}
    assert not res["negative_licensed"] and res["tiers_used"] == "codebase"
    missing = ns.sweep(["t"], run=Runner(), world_dir=tmp_path / "nope", project_root=root)
    assert missing["surfaces"]["conventions"]["status"] == "blind"


def test_tree_and_adjacent_hits_and_peer_hit(tmp_path):
    root, world = make_tree(tmp_path)
    r = Runner(tree=[{"key": "gpu-inference", "file": "world/knowledge/tree/x.md", "score": 0.8}],
               adjacent={"reasoning_bank": [{"id": "rb-1"}], "guardrails": []},
               peer={"worlds": [{"env_id": "peer-b", "role": "peer", "status": "hit"}], "verdict": "complete"})
    res = ns.sweep(["a", "b"], run=r, world_dir=world, project_root=root)
    s = res["surfaces"]
    assert s["tree"]["hits"] == [{"key": "gpu-inference", "file": "world/knowledge/tree/x.md", "score": 0.8}]
    assert s["adjacent"]["status"] == "hit" and s["adjacent"]["reasoning_bank"] == ["rb-1"]
    assert s["peer"]["status"] == "hit" and s["peer"]["hit_envs"] == ["peer-b"]


def test_needs_a_term():
    with pytest.raises(ValueError):
        ns.sweep([], run=Runner(), world_dir=Path("/tmp"))
    assert ns.main([]) == 2
