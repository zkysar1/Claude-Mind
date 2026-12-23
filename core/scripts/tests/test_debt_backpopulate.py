"""Tests for debt-backpopulate.py (state-update Step 8 fallback). Injected runner only."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("dbp", HERE.parent / "debt-backpopulate.py")
dbp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dbp)


class Store:
    def __init__(self, debt=(), goal=None, fail=()):
        self.debt = list(debt)
        self.goal = goal if goal is not None else {"id": "g-1-01", "source": "world"}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script in self.fail:
            return 1, "", "down"
        if script == "wm-read.sh":
            return 0, json.dumps(self.debt), ""
        if script == "aspirations-query.sh":
            return 0, json.dumps([self.goal]), ""
        return 0, "", ""


def test_no_matching_debt_reads_no_goal():
    s = Store(debt=[{"node_key": "other"}])
    r = dbp.backpopulate("g-1-01", "infra/retry", run=s)
    assert r["matched"] is False and [c[0] for c in s.calls] == ["wm-read.sh"]


def test_match_writes_the_merged_list():
    s = Store(debt=[{"node_key": "infra/retry"}],
              goal={"id": "g-1-01", "source": "agent", "closes_knowledge_debt": ["a/b"]})
    r = dbp.backpopulate("g-1-01", "infra/retry", run=s)
    assert r["written"] and r["closes_knowledge_debt"] == ["a/b", "infra/retry"]
    assert s.calls[-1] == ("aspirations-update-goal.sh", "--source", "agent", "g-1-01",
                           "closes_knowledge_debt", '["a/b", "infra/retry"]')


def test_already_listed_writes_nothing():
    s = Store(debt=[{"node_key": "infra/retry"}],
              goal={"id": "g-1-01", "closes_knowledge_debt": ["infra/retry"]})
    r = dbp.backpopulate("g-1-01", "infra/retry", run=s)
    assert r["already_listed"] and not r["written"]
    assert "aspirations-update-goal.sh" not in [c[0] for c in s.calls]


def test_null_field_starts_a_new_list():
    s = Store(debt=[{"node_key": "n"}], goal={"id": "g-1-01", "closes_knowledge_debt": None})
    assert dbp.backpopulate("g-1-01", "n", run=s)["closes_knowledge_debt"] == ["n"]


def test_read_failures_are_reported_not_raised():
    r = dbp.backpopulate("g-1-01", "n", run=Store(fail={"wm-read.sh"}))
    assert r["errors"] and not r["matched"]
    r = dbp.backpopulate("g-1-01", "n", run=Store(debt=[{"node_key": "n"}], fail={"aspirations-query.sh"}))
    assert r["matched"] and r["errors"] and not r["written"]


def test_missing_goal_or_wrong_source_is_an_error():
    s = Store(debt=[{"node_key": "n"}], goal={"id": "g-1-01", "source": "world"})
    r = dbp.backpopulate("g-1-01", "n", source="agent", run=s)
    assert r["errors"] == ["goal g-1-01 not found"]


def test_main_prints_one_json_line(capsys):
    assert dbp.main(["--goal", "g-1-01", "--node", "n"], run=Store(debt=[{"node_key": "n"}])) == 0
    assert json.loads(capsys.readouterr().out)["written"] is True
