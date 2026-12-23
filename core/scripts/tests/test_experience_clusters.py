"""experience-clusters.py: consolidation Step 2.9's distillation groups."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
_spec = importlib.util.spec_from_file_location("experience_clusters", HERE.parent / "experience-clusters.py")
ec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ec)


def _rec(i, nodes, day=1):
    return {"id": "exp-%s" % i, "type": "goal_execution", "created": "2026-12-%02dT00:00:00" % day,
            "content_path": "agents/a/experience/exp-%s.md" % i, "summary": "s%s" % i,
            "tree_nodes_related": nodes, "reasoning_chain": ["long"]}


def _runner(out, rc=0, err=""):
    calls = []

    def run(cmd):
        calls.append(cmd)
        return rc, out, err
    run.calls = calls
    return run


def test_groups_three_or_more_largest_first_and_slims():
    recs = [_rec(1, ["a"], 1), _rec(2, ["a", "b"], 3), _rec(3, ["a"], 2),
            _rec(4, ["b"]), _rec(5, ["b"]), _rec(6, ["b"]), _rec(7, ["c"])]
    r = ec.collect(run=_runner(json.dumps(recs)))
    assert r["status"] == "ok" and r["scanned"] == 7
    assert [(c["node"], c["count"]) for c in r["clusters"]] == [("b", 4), ("a", 3)]
    a = r["clusters"][1]["records"]
    assert [x["id"] for x in a] == ["exp-2", "exp-3", "exp-1"]
    assert set(a[0]) == {"id", "created", "content_path", "summary"}
    assert a[0]["content_path"] == "agents/a/experience/exp-2.md"
    assert r["below"] == ["c"] and r["deferred"] == []


def test_reads_recent_goal_execution_json():
    run = _runner("[]")
    ec.collect(recent=12, run=run)
    cmd = " ".join(run.calls[0])
    assert "experience-read.sh" in cmd and "--type goal_execution" in cmd
    assert "--recent 12" in cmd and "--summary" not in cmd


def test_budget_defers_extra_clusters_with_key_tiebreak():
    recs = []
    for n, node in enumerate(["e", "d", "c", "b", "a", "f"]):
        recs += [_rec("%d%d" % (n, k), [node]) for k in range(3)]
    r = ec.group(recs, max_nodes=5)
    assert [c["node"] for c in r["clusters"]] == ["a", "b", "c", "d", "e"]
    assert r["deferred"] == ["f"]
    assert len(ec.group(recs, max_nodes=0)["clusters"]) == 6


def test_duplicates_untagged_and_bad_entries():
    recs = [_rec(1, ["a", "a", " "]), _rec(2, None), _rec(3, "a"), _rec(4, [7, "a"]),
            _rec(5, ["a"])]
    r = ec.group(recs)
    assert r["clusters"][0] == {"node": "a", "count": 3, "records": r["clusters"][0]["records"]}
    assert r["untagged"] == 2
    assert r["bad_nodes"] == 3


def test_unreadable_exits_2(capsys):
    for out, rc in (("boom", 1), ("not json", 0), ('{"a": 1}', 0)):
        assert ec.main(["--json"], run=_runner(out, rc=rc)) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "unreadable"


def test_text_report():
    recs = [_rec(i, ["a"]) for i in range(3)]
    assert ec.main([], run=_runner(json.dumps(recs))) == 0


def test_skill_and_mirror_call_the_script():
    for p in (".claude/skills/aspirations-consolidate/SKILL.md",
              "core/config/consolidation-housekeeping.md"):
        text = (REPO / p).read_text(encoding="utf-8")
        assert "Bash: experience-clusters.sh" in text
        assert "content_file" not in text
