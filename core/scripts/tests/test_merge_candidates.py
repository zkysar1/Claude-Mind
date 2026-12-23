"""merge-candidates.py: aspirations-evolve's merge-check groups."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("merge_candidates", HERE.parent / "merge-candidates.py")
mc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mc)

SEED = Path(HERE.parents[1]) / "config" / "world-aspirations-initial.jsonl"


def _asp(i, category=None, scope="sprint", goals=1, goal_cat=None, recurring=False, tags=None):
    return {"id": "asp-%03d" % i, "title": "t%d" % i, "status": "active", "scope": scope,
            "category": category, "tags": tags or [],
            "goals": [{"id": "g-%03d-%02d" % (i, n), "title": "g%d" % n, "status": "pending",
                       "category": goal_cat, "recurring": recurring} for n in range(goals)]}


def _runner(world, agent, rc=0):
    calls = []

    def run(cmd):
        calls.append(cmd)
        src = cmd[cmd.index("--source") + 1]
        return rc, json.dumps(world if src == "world" else agent), "boom" if rc else ""
    run.calls = calls
    return run


def test_groups_sprint_aspirations_by_category_across_sources():
    world = [_asp(1, "ops"), _asp(2, "ops", scope=None, goals=4), _asp(3, "docs")]
    agent = [_asp(4, "ops"), _asp(5, "docs"), _asp(6, "solo")]
    run = _runner(world, agent)
    r = mc.collect(run=run)
    assert r["status"] == "ok" and r["scanned"] == {"world": 3, "agent": 3}
    assert [(c["category"], [m["id"] for m in c["members"]]) for c in r["candidates"]] == [
        ("ops", ["asp-001", "asp-002", "asp-004"]), ("docs", ["asp-003", "asp-005"])]
    m = r["candidates"][0]["members"][2]
    assert m["source"] == "agent" and m["goal_count"] == 1 and m["goals"][0]["id"] == "g-004-00"
    assert all("--active" in c for c in run.calls)


def test_skips_project_scope_and_large_scopeless():
    r = mc.collect(run=_runner([_asp(1, "x", scope="project"), _asp(2, "x", scope=None, goals=5),
                                _asp(3, "x")], []))
    assert r["candidates"] == [] and r["not_sprint"] == 2


def test_no_category_never_groups_but_shared_goal_category_does():
    world = [_asp(1), _asp(2), _asp(3, goal_cat="infra"), _asp(4, goal_cat="infra", goals=2)]
    r = mc.collect(run=_runner(world, []))
    assert [m["id"] for m in r["uncategorised"]] == ["asp-001", "asp-002"]
    assert [m["category_from"] for m in r["candidates"][0]["members"]] == ["goals", "goals"]


def test_recurring_and_bootstrap_are_held():
    world = [_asp(1, "ops", recurring=True), _asp(2, "ops", tags=["bootstrap"]), _asp(3, "ops")]
    r = mc.collect(run=_runner(world, []))
    assert [(h["id"], h["reason"]) for h in r["held"]] == [
        ("asp-001", "recurring goal"), ("asp-002", "bootstrap")]
    assert r["candidates"] == []


def test_seeded_world_aspirations_are_never_merge_candidates():
    seed = [json.loads(l) for l in SEED.read_text().splitlines() if l.strip()]
    r = mc.collect(run=_runner(seed, []))
    assert r["candidates"] == []
    assert len(r["held"]) + len(r["uncategorised"]) + r["not_sprint"] == len(seed)


def test_unreadable_read_exits_2(capsys):
    assert mc.main(["--json"], run=_runner([], [], rc=1)) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "unreadable" and "--source world" in out["error"]


def test_non_list_reply_is_unreadable():
    def run(cmd):
        return 0, json.dumps({"x": 1}), ""
    assert mc.collect(run=run)["status"] == "unreadable"
