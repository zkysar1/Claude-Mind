"""Tests for tree-freshness-scan.py (encoding digest Section C2). Injected runner, temp node files."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("tfs", HERE.parent / "tree-freshness-scan.py")
tfs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tfs)

BODY = """---
key: history-store-gc-cadence
cross_refs: [g-115-2792-b]
---
# History store GC
**NOTHING invokes it** yet; implements-into g-115-2792-b.
Status: Open (unfiled) since the audit.
Counted 26 stale stores as of 2026-11-02.

## 2026-10-01
first live fire.

## 2026-11-02
second live fire.
"""


class Runner:
    def __init__(self, files, find=None, fail=()):
        self.files, self.find, self.fail, self.calls = files, find or [], set(fail), []

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "tree-read.sh":
            key = args[1]
            if key in self.fail or key not in self.files:
                return 1, "", "node not found"
            return 0, json.dumps({"key": key, "file": f"world/knowledge/tree/{key}.md",
                                  "summary": self.files[key][1]}), ""
        if script == "tree-find-node.sh":
            if "find" in self.fail:
                return 1, "", "down"
            return 0, json.dumps(self.find), ""
        raise AssertionError(script)


class Gap:
    """The real module's pure parts, with an injected goal index."""
    def __init__(self, statuses):
        self.real = tfs._gap_module()
        self.statuses, self.index_calls = statuses, 0
        self.split_front_matter, self.scan_node, self.classify = (
            self.real.split_front_matter, self.real.scan_node, self.real.classify)

    def build_goal_status_index(self):
        self.index_calls += 1
        return {g: {"status": s} for g, s in self.statuses.items()}, {}, {}


def make_world(tmp_path, files):
    world = tmp_path / "world"
    (world / "knowledge" / "tree").mkdir(parents=True)
    for key, (body, _summary) in files.items():
        (world / "knowledge" / "tree" / f"{key}.md").write_text(body, encoding="utf-8")
    return world


def test_reports_claims_terminal_citations_addenda_and_summary_drift(tmp_path):
    files = {"history-store-gc-cadence": (BODY, "GC cadence: 31 stale stores, OPEN since 2026-09-01")}
    world = make_world(tmp_path, files)
    gap = Gap({"g-115-2792": "completed"})
    res = tfs.scan(["history-store-gc-cadence"], run=Runner(files), world_dir=world, gap=gap)
    (node,) = res["nodes"]
    kinds = {k for c in node["standing_claims"] for k in c["kinds"]}
    assert {"nothing-does", "open", "unfiled", "as-of"} <= kinds
    assert [c["goals"] for c in node["terminal_citations"]] == [["g-115-2792"]]
    assert node["addenda"] == {"dated_sections": True, "newest": "2026-11-02"}
    assert set(node["summary_drift"]["absent_in_body"]) == {"31", "OPEN", "2026-09-01"}
    assert res["read_errors"] == {} and res["goal_index_errors"] == []


def test_open_goal_is_not_a_terminal_citation(tmp_path):
    files = {"n": (BODY, "")}
    world = make_world(tmp_path, files)
    res = tfs.scan(["n"], run=Runner(files), world_dir=world, gap=Gap({"g-115-2792": "pending"}))
    assert res["nodes"][0]["terminal_citations"] == []


def test_no_gap_lines_means_no_goal_index_read(tmp_path):
    files = {"clean": ("# Clean\nAll wired; g-1-2 shipped it.\n", "Clean node")}
    world = make_world(tmp_path, files)
    gap = Gap({})
    res = tfs.scan(["clean"], run=Runner(files), world_dir=world, gap=gap)
    assert gap.index_calls == 0 and res["nodes"][0]["standing_claims"] == []
    assert res["nodes"][0]["addenda"] == {"dated_sections": False, "newest": None}


def test_subsystem_adds_catalog_nodes_once(tmp_path):
    files = {"a": ("# A\n", ""), "b": ("# B\n", "")}
    world = make_world(tmp_path, files)
    r = Runner(files, find=[{"key": "a"}, {"key": "b"}])
    res = tfs.scan(["a"], ["promotion"], run=r, world_dir=world, gap=Gap({}))
    assert [n["key"] for n in res["nodes"]] == ["a", "b"]
    assert ("tree-find-node.sh", ("--text", "promotion", "--top", "3")) in r.calls


def test_unreadable_nodes_and_index_errors_are_reported(tmp_path):
    files = {"n": (BODY, "")}
    world = make_world(tmp_path, files)
    gap = Gap({"g-115-2792": "completed"})
    gap.build_goal_status_index = lambda: ({}, {"world-archive": "HTTPError: 500"}, {})
    res = tfs.scan(["n", "missing"], ["x"], run=Runner(files, fail={"find"}), world_dir=world, gap=gap)
    assert set(res["read_errors"]) == {"missing", "subsystem:x"}
    assert res["goal_index_errors"] == ["world-archive: HTTPError: 500"]


def test_main_needs_a_node_or_subsystem(capsys):
    assert tfs.main([]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
