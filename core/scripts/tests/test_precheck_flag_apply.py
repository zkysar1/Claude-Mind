"""Tests for precheck-flag-apply.py (precheck Phase 0.5.0). Injected runner only."""
import importlib.util
import json
from pathlib import Path

import pytest

import _paths

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pfa", HERE.parent / "precheck-flag-apply.py")
pfa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pfa)

SG = {"title": "Drain agents/<agent>/temp/: 14 items", "priority": "HIGH",
      "participants": ["agent"], "description": "d", "intended_agent": "alpha"}
CYC = {"aspiration_id": "asp-042", "title": "Retry work", "source": "world",
       "reason": "repeated_failure", "recent_goal_titles": ["a", "b"], "category": "infra"}
REPORT = {"flags": ["temp-pressure:temp_drain_needed", "cycles:cycles_detected",
                    "accuracy:accuracy_low", "user-goals:reclassifiable_user_goals"],
          "results": {"temp-pressure": {"suggested_goal": SG},
                      "cycles": {"cycles": [CYC]},
                      "accuracy": {"accuracy_pct": 31.0, "summary": "accuracy: critical",
                                   "worst_strategies": ["contrarian"]},
                      "user-goals": {"candidates": [{"goal_id": "g-1"}]}}}


@pytest.fixture(autouse=True)
def agent_queue(tmp_path, monkeypatch):
    """The agent's own queue as init-agent.sh seeds it, never the box's live one."""
    queue = tmp_path / "agent-queue"
    queue.mkdir()
    (queue / "aspirations.jsonl").write_text(
        '{"id": "asp-001", "title": "Maintain Agent Health", "status": "active", "goals": []}\n',
        encoding="utf-8")
    monkeypatch.setattr(_paths, "AGENT_DIR", queue)
    return queue / "aspirations.jsonl"


RETIRED_SEED = (
    '{"id": "asp-001", "title": "Maintain Agent Health", "status": "retired", "goals": []}\n'
    '{"id": "asp-006", "title": "Agent health upkeep", "status": "active", "goals": []}\n')


class Store:
    def __init__(self, existing=(), fail=(), runall=REPORT, runall_rc=0):
        self.existing, self.fail = set(existing), set(fail)
        self.runall, self.runall_rc = runall, runall_rc
        self.calls, self.added = [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script in self.fail:
            return 1, "", "down"
        if script == "precheck-eval.sh":
            return self.runall_rc, json.dumps(self.runall), ""
        if script == "aspirations-query.sh":
            return 0, json.dumps([{"id": "g-x"}] if args[-1] in self.existing else []), ""
        if script == "aspirations-add-goal.sh":
            self.added.append((args, json.loads(stdin)))
            return 0, json.dumps({"id": "g-1-%02d" % len(self.added)}), ""
        return 0, "", ""


def test_files_the_three_goal_kinds_into_agent_asp_001():
    s = Store()
    r = pfa.apply(REPORT, s)
    assert [f["what"] for f in r["filed"]] == ["temp_drain", "cycle asp-042", "accuracy"]
    assert all(a == ("asp-001", "--source", "agent") for a, _ in s.added)


def test_an_agent_that_retired_the_seeded_aspiration_gets_its_live_home(agent_queue):
    agent_queue.write_text(RETIRED_SEED, encoding="utf-8")
    s = Store()
    assert len(pfa.apply(REPORT, s)["filed"]) == 3
    assert {a for a, _ in s.added} == {("asp-006", "--source", "agent")}


def test_suggested_goal_goes_verbatim_with_intended_agent():
    s = Store()
    pfa.apply(REPORT, s)
    assert s.added[0][1] == SG


def test_cycle_and_accuracy_goal_shape():
    s = Store()
    pfa.apply(REPORT, s)
    cyc, acc = s.added[1][1], s.added[2][1]
    assert cyc["origin_signal"] == "detector:precheck-cycles:asp-042:repeated_failure"
    assert cyc["title"].startswith("Investigate: asp-042") and "keep failing" in cyc["description"]
    assert acc["origin_signal"] == "detector:precheck-accuracy" and "contrarian" in acc["description"]


def test_open_goal_with_the_same_signal_is_not_filed_again():
    s = Store(existing={"detector:precheck-accuracy", "detector:precheck-cycles:asp-042:repeated_failure"})
    r = pfa.apply(REPORT, s)
    assert r["exists"] == ["cycle asp-042", "accuracy"] and [f["what"] for f in r["filed"]] == ["temp_drain"]


def test_the_probe_asks_for_every_open_tier():
    """These goals park at birth, and the accuracy title holds a percentage, so the
    door's title match does not catch the next one: the probe has to ask for candidates."""
    s = Store()
    pfa.apply(REPORT, s)
    asked = [c[2].split(",") for c in s.calls if c[0] == "aspirations-query.sh"]
    assert asked == [["candidate", "pending", "in-progress", "blocked"]] * 2


def test_unreadable_dedup_probe_fails_closed():
    s = Store(fail={"aspirations-query.sh"})
    r = pfa.apply(REPORT, s)
    assert [f["what"] for f in r["filed"]] == ["temp_drain"] and len(r["errors"]) == 2


def test_reclassifiable_user_goals_is_left_to_the_model():
    s = Store()
    pfa.apply(REPORT, s)
    assert not any(c[0] == "aspirations-update-goal.sh" for c in s.calls)


def test_no_flags_no_writes():
    s = Store()
    assert pfa.apply({"flags": [], "results": {}}, s) == {"filed": [], "exists": [], "errors": []}
    assert s.calls == []


def test_run_mode_passes_run_all_through_with_one_added_key(capsys):
    s = Store()
    assert pfa.main(["--run"], run=s) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["flags"] == REPORT["flags"] and len(out["flag_apply"]["filed"]) == 3
    assert [c[0] for c in s.calls].count("precheck-eval.sh") == 1


def test_run_mode_keeps_run_all_exit_code_and_bad_stdin_is_2(capsys):
    assert pfa.main(["--run"], run=Store(runall_rc=1)) == 1
    capsys.readouterr()
    assert pfa.main([], run=Store(), stdin="nope") == 2
