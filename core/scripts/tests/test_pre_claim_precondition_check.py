"""Tests for pre-claim-precondition-check.py (aspirations-execute pre-claim re-check).

Every test injects a fake `run`, so no predicate is evaluated and no goal is written.
"""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "pre-claim-precondition-check.py"
_spec = importlib.util.spec_from_file_location("pre_claim_precondition_check", SCRIPT)
pcc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pcc)

NOW = datetime(2026, 12, 19, 12, 0, 0)


class Fake:
    def __init__(self, eval_rc, results=(), fail=()):
        self.eval_rc = eval_rc
        self.results = list(results)
        self.fail = set(fail)
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script == "predicate-eval.sh":
            assert args == ("--goal", "g-7-01", "--types", "structured")
            return self.eval_rc, json.dumps({"goal_id": "g-7-01", "results": self.results}), ""
        key = args[3] if script == "aspirations-update-goal.sh" else script
        return (1, "", "refused") if key in self.fail else (0, "{}", "")


def test_pass_writes_nothing():
    run = Fake(0, [{"passed": True, "type": "file_check"}])
    assert pcc.check("g-7-01", "agent", run, NOW) == {"verdict": "pass"}
    assert len(run.calls) == 1


def test_not_found_proceeds():
    run = Fake(2)
    assert pcc.check("g-7-01", "world", run, NOW) == {"verdict": "not_found"}
    assert len(run.calls) == 1


def test_failure_defers_with_ids_then_releases_with_the_source():
    run = Fake(1, [{"passed": False, "predicate_id": "pc-dep", "type": "pr_merged"},
                   {"passed": True, "type": "file_check"},
                   {"passed": False, "type": "after_time"}])
    r = pcc.check("g-7-01", "agent", run, NOW)
    assert r == {"verdict": "deferred", "failed_ids": ["pc-dep", "after_time"]}
    assert run.calls[1:] == [
        ("aspirations-update-goal.sh", "--source", "agent", "g-7-01", "defer_reason",
         "precondition_unmet:pc-dep,after_time"),
        ("aspirations-update-goal.sh", "--source", "agent", "g-7-01", "defer_reason_set_at",
         "2026-12-19T12:00:00"),
        ("aspirations-release.sh", "g-7-01", "--source", "agent"),
    ]


def test_release_still_runs_when_a_defer_write_fails():
    run = Fake(1, [{"passed": False, "type": "host_is"}], fail={"defer_reason"})
    r = pcc.check("g-7-01", "world", run, NOW)
    assert r["verdict"] == "error" and r["failed_ids"] == ["host_is"]
    assert "defer_reason exit 1" in r["errors"][0]
    assert run.calls[-1] == ("aspirations-release.sh", "g-7-01", "--source", "world")


def test_failed_release_is_reported():
    run = Fake(1, [{"passed": False, "type": "host_is"}], fail={"aspirations-release.sh"})
    r = pcc.check("g-7-01", "world", run, NOW)
    assert r["verdict"] == "error" and "aspirations-release.sh exit 1" in r["errors"][0]


def test_unexpected_eval_exit_is_an_error_without_writes():
    run = Fake(127)
    r = pcc.check("g-7-01", "world", run, NOW)
    assert r["verdict"] == "error" and len(run.calls) == 1


def test_unparsed_results_still_defer():
    run = Fake(1)
    run.results = None
    r = pcc.check("g-7-01", "world", run, NOW)
    assert r == {"verdict": "deferred", "failed_ids": ["unparsed"]}


def test_main_prints_json(capsys):
    assert pcc.main(["--goal", "g-7-01", "--source", "world"], run=Fake(0)) == 0
    assert json.loads(capsys.readouterr().out) == {"verdict": "pass"}
