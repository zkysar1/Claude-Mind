"""Tests for self-abstain.py (aspirations-select Phase 2.55). Injected runner, no live store."""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("sa", HERE.parent / "self-abstain.py")
sa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sa)

NOW = datetime(2026, 12, 19, 13, 0, 0)


class Store:
    def __init__(self, rows=(), fail=()):
        self.rows, self.fail = list(rows), set(fail)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "aspirations-query.sh":
            return 0, json.dumps(self.rows), ""
        if script in self.fail or (args and args[3:4] and args[3] in self.fail):
            return 1, "", "refused"
        return 0, "", ""

    def updates(self):
        return [(a[3], a[4]) for s, a, _ in self.calls if s == "aspirations-update-goal.sh"]


def goal(**kw):
    g = {"id": "g-9-01", "source": "world", "category": "infra"}
    g.update(kw)
    return g


def test_first_abstain_stamps_abstained_by_and_posts():
    s = Store()
    r = sa.abstain(goal(), "alpha", "needs GPU tooling", run=s, now=NOW)
    assert r["branch"] == "first_abstain" and r["posted"]
    assert s.updates() == [("abstained_by", "alpha"), ("abstained_at", "2026-12-19T13:00:00")]
    post = [c for c in s.calls if c[0] == "board-post.sh"][0]
    assert post[1] == ("--channel", "coordination", "--type", "status", "--tags", "abstain,g-9-01,infra")
    assert post[2] == "Abstaining: g-9-01 — capability mismatch: needs GPU tooling"


def test_second_agent_on_a_skill_gap_defers():
    s = Store()
    r = sa.abstain(goal(abstained_by="bravo"), "alpha", "gap", run=s, now=NOW)
    assert r["branch"] == "double_skill_defer"
    assert s.updates() == [("defer_reason", sa.DOUBLE_REASON), ("defer_reason_set_at", "2026-12-19T13:00:00")]


def test_locus_gap_never_defers_and_writes_nothing():
    for g, kind in [(goal(abstained_by="bravo"), "locus"),
                    (goal(abstained_by="bravo", requires_capability=["gpu-box"]), "skill"),
                    (goal(abstained_by="bravo", intended_agent="charlie"), "skill")]:
        s = Store()
        r = sa.abstain(g, "alpha", "gap", gap_kind=kind, run=s)
        assert r["branch"] == "locus_gated" and r["locus_gated"] and s.updates() == []
        assert r["posted"]


def test_intended_either_is_not_a_locus_gate():
    assert sa.is_locus_gated(goal(intended_agent="either"), "skill") is False


def test_own_earlier_abstention_restamps():
    s = Store()
    r = sa.abstain(goal(abstained_by="alpha"), "alpha", "gap", run=s, now=NOW)
    assert r["branch"] == "first_abstain"


def test_a_failed_field_write_skips_its_timestamp():
    s = Store(fail={"abstained_by"})
    r = sa.abstain(goal(), "alpha", "gap", run=s)
    assert r["writes"] == [] and len(r["errors"]) == 1
    assert [f for f, _ in s.updates()] == ["abstained_by"]


def test_agent_source_is_passed_through():
    s = Store()
    sa.abstain(goal(source="agent"), "alpha", "gap", run=s)
    assert all(a[:2] == ("--source", "agent") for sc, a, _ in s.calls if sc == "aspirations-update-goal.sh")


def test_main_refuses_without_agent_or_goal(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert sa.main(["--goal", "g-9-01", "--gap", "x"], run=Store([goal()])) == 2
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert sa.main(["--goal", "g-9-02", "--gap", "x"], run=Store([goal()])) == 2
    capsys.readouterr()
    assert sa.main(["--goal", "g-9-01", "--gap", "x"], run=Store([goal()])) == 0
    assert json.loads(capsys.readouterr().out)["branch"] == "first_abstain"
