"""Tests for aspiration-cap-plan.py. Injected runner, no live store."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("acp", HERE.parent / "aspiration-cap-plan.py")
acp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acp)


def asp(n, priority="MEDIUM", goals=(), last_selected=None, created_at=None, aid=None):
    return {"id": aid or "asp-%03d" % n, "priority": priority, "goals": list(goals),
            "last_selected": last_selected, "created_at": created_at}


class Store:
    def __init__(self, active=(), refuse=()):
        self.active = list(active)
        self.refuse = set(refuse)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script == "aspirations-read.sh":
            return 0, json.dumps(self.active), ""
        if args and args[-1] in self.refuse:
            return 1, "", "refused"
        return 0, "{}", ""


def test_within_cap_plans_nothing():
    over, cands, _ = acp.plan([asp(1), asp(2)], incoming=1, max_active=3)
    assert over == 0


def test_order_is_lowest_priority_then_oldest():
    active = [asp(5, "HIGH"), asp(3, "LOW"), asp(1, "LOW"), asp(2, "MEDIUM")]
    over, cands, _ = acp.plan(active, incoming=0, max_active=2)
    assert over == 2
    assert [c["asp_id"] for c in cands] == ["asp-001", "asp-003", "asp-002", "asp-005"]


def test_recurring_and_cross_world_are_never_candidates():
    active = [asp(1, "LOW", goals=[{"recurring": True}]), asp(2, "LOW", aid="asp-xw-007"), asp(3)]
    _, cands, excluded = acp.plan(active, incoming=1, max_active=2)
    assert [c["asp_id"] for c in cands] == ["asp-003"]
    assert {e["asp_id"] for e in excluded} == {"asp-001", "asp-xw-007"}


def test_retire_only_when_never_started_by_last_selected():
    active = [asp(1), asp(2, last_selected="2026-12-01T00:00:00"),
              asp(3, goals=[{"status": "completed"}]),
              # last_worked is ignored: no writer ever stamps it ()
              dict(asp(4), last_worked="2026-12-01")]
    _, cands, _ = acp.plan(active, incoming=0, max_active=0)
    acts = {c["asp_id"]: c["action"] for c in cands}
    assert acts == {"asp-001": "retire", "asp-002": "complete", "asp-003": "complete", "asp-004": "retire"}


def test_plan_only_writes_nothing():
    s = Store()
    r = acp.enforce("world", 1, 2, [asp(1, "LOW"), asp(2)], run=s)
    assert r["over_by"] == 1 and [p["asp_id"] for p in r["plan"]] == ["asp-001"]
    assert s.calls == [] and r["still_over"] is True


def test_apply_runs_actions_then_one_archive_sweep():
    s = Store()
    r = acp.enforce("agent", 0, 1, [asp(1, "LOW"), asp(2, last_selected="x"), asp(3, "HIGH")], run=s, apply=True)
    assert s.calls == [("aspirations-retire.sh", "--source", "agent", "asp-001"),
                       ("aspirations-complete.sh", "--source", "agent", "asp-002"),
                       ("aspirations-archive.sh", "--source", "agent")]
    assert r["still_over"] is False


def test_a_refused_action_moves_to_the_next_candidate():
    s = Store(refuse={"asp-001"})
    r = acp.enforce("world", 0, 2, [asp(1, "LOW"), asp(2, "LOW"), asp(3, "HIGH")], run=s, apply=True)
    assert [f["asp_id"] for f in r["failed"]] == ["asp-001"]
    assert [a["asp_id"] for a in r["applied"]] == ["asp-002"] and r["still_over"] is False


def test_still_over_when_candidates_run_out():
    s = Store(refuse={"asp-001"})
    r = acp.enforce("world", 0, 0, [asp(1), asp(2, goals=[{"recurring": True}])], run=s, apply=True)
    assert r["still_over"] is True and r["applied"] == []
    assert ("aspirations-archive.sh", "--source", "world") not in s.calls


def test_main_refuses_to_guess(tmp_path, capsys):
    bad = tmp_path / "a.yaml"
    bad.write_text("max_active: lots\n")
    assert acp.main([], run=Store(), max_active_path=bad) == 2
    good = tmp_path / "b.yaml"
    good.write_text("max_active: 1\n")
    capsys.readouterr()

    def broken(script, *a, stdin=None):
        return 3, "", "daemon down"
    assert acp.main([], run=broken, max_active_path=good) == 2
    capsys.readouterr()
    assert acp.main(["--incoming", "1"], run=Store([asp(1)]), max_active_path=good) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["over_by"] == 1 and out["plan"][0]["action"] == "retire"
