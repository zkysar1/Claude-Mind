"""Unit tests for job-monitor-step.py — one tick of a background-job monitor goal.

`_run` is replaced with a FakeStore. The load-bearing properties: the three
job-id carriers are read in order and `metadata` never is; every check status
lands on its own route, with "unknown" read as failed and "unmeasured" and a
foreign not_found never retiring; and retire writes the note first, retries
each field once and files the Investigate goal in the old shape.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


def _load():
    spec = importlib.util.spec_from_file_location("job_monitor_step", str(SCRIPT_DIR / "job-monitor-step.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return _load()


OP = "recurring_cadence:processor-monitor-"
TP = "Monitor: processor run "


class FakeStore:
    def __init__(self, goal=None, check=None, fail=(), flaky=()):
        self.goal, self.check = goal, check
        self.fail, self.flaky = set(fail), dict.fromkeys(flaky, 1)
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv, stdin))
        if name in self.fail:
            return 1, "", "boom"
        if name == "aspirations-read.sh":
            goals = [self.goal] if self.goal else []
            return 0, json.dumps({"id": argv[-1], "goals": goals}), ""
        if name == "background-jobs.sh" and argv[0] == "check":
            return 0, json.dumps(self.check), ""
        if name == "aspirations-update-goal.sh":
            field = argv[3]
            if self.flaky.get(field):
                self.flaky[field] -= 1
                return 0, "", "REFUSED: busy"
            return 0, "{}", ""
        return 0, "{}", ""


def goal(**kw):
    return dict({"id": "g-7-3", "title": "Monitor: processor run proc-111", "status": "pending"}, **kw)


def test_carriers_in_order(mod):
    g = goal(diagnostic_context={"monitor_job_id": "proc-1"}, origin_signal=OP + "proc-2")
    assert mod.job_id_of(g, OP, TP) == ("proc-1", "diagnostic_context.monitor_job_id")
    g = goal(origin_signal=OP + "proc-2")
    assert mod.job_id_of(g, OP, TP) == ("proc-2", "origin_signal")
    assert mod.job_id_of(goal(), OP, TP) == ("proc-111", "title")
    assert mod.job_id_of(goal(title="x", metadata={"monitor_job_id": "proc-9"}), OP, TP) == (None, None)
    assert mod.job_id_of(goal(), None, None) == (None, None)


def test_no_job_id_retires(mod, monkeypatch):
    store = FakeStore(goal(title="Monitor: something"))
    monkeypatch.setattr(mod, "_run", store)
    res = mod.route("g-7-3", "world", OP, TP)
    assert res["route"] == "no_job_id" and res["retire"] is True
    assert not any(c[0] == "background-jobs.sh" for c in store.calls)
    assert ("aspirations-read.sh", ("--source", "world", "--id", "asp-7"), None) in store.calls


@pytest.mark.parametrize("status,route,retire", [
    ("running", "running", False),
    ("completed", "completed", True),
    ("unmeasured", "unmeasured", False),
    ("failed", "failed", True),
    ("unknown", "failed", True),
])
def test_status_routes(mod, monkeypatch, status, route, retire):
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), {"status": status, "elapsed_hours": 2.5}))
    res = mod.route("g-7-3", "world", OP, TP)
    assert (res["route"], res["retire"], res["elapsed_hours"]) == (route, retire, 2.5)


def test_failed_kind(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), {"status": "failed", "output_check_failures": ["x: 0 bytes"]}))
    res = mod.route("g-7-3", "world", OP, TP)
    assert res["fail_kind"] == "output-gate" and res["fail_detail"] == ["x: 0 bytes"]
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), {"status": "failed"}))
    assert mod.route("g-7-3", "world", OP, TP)["fail_kind"] == "runtime"


def test_not_found_owner_here_vs_elsewhere(mod, monkeypatch):
    monkeypatch.setattr(mod, "here", lambda: "alpha@BOX-1")
    g = goal(diagnostic_context={"monitor_job_id": "proc-5", "registry_owner": "Alpha@box-1"})
    monkeypatch.setattr(mod, "_run", FakeStore(g, {"status": "not_found"}))
    res = mod.route("g-7-3", "world", OP, TP)
    assert res["route"] == "not_found_here" and res["retire"] is True
    assert res["note_marker"] == "monitor-not-found-proc-5" and "alpha@BOX-1" in res["note"]
    g = goal(diagnostic_context={"monitor_job_id": "proc-5", "registry_owner": "bravo@box-2"})
    monkeypatch.setattr(mod, "_run", FakeStore(g, {"status": "not_found"}))
    assert mod.route("g-7-3", "world", OP, TP)["route"] == "not_found_elsewhere"
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), {"status": "not_found"}))
    res = mod.route("g-7-3", "world", OP, TP)
    assert res["route"] == "not_found_elsewhere" and res["retire"] is False and res["registry_owner"] is None


def test_read_failures(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), fail={"aspirations-read.sh"}))
    assert mod.route("g-7-3", "world", OP, TP)["failures"]
    monkeypatch.setattr(mod, "_run", FakeStore(None, {"status": "running"}))
    assert "not in asp-7" in mod.route("g-7-3", "world", OP, TP)["failures"][0]
    monkeypatch.setattr(mod, "_run", FakeStore(goal(), {"oops": 1}))
    res = mod.route("g-7-3", "world", OP, TP)
    assert res["failures"] and "route" not in res


def test_retire_order_and_fields(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    res = mod.retire("g-7-3", "agent", "proc-5", deregister=True, note_marker="m", note="why")
    assert res["failures"] == []
    names = [(c[0], c[1][:1] if c[0] == "background-jobs.sh" else c[1][3:5]) for c in store.calls]
    assert names[0][0] == "goal-field-append.sh"
    assert names[1] == ("background-jobs.sh", ("deregister",))
    assert [n[1] for n in names[2:]] == [("recurring", "false"), ("interval_hours", "null"), ("lastAchievedAt", "null")]
    assert store.calls[2][1][:2] == ("--source", "agent")


def test_retire_retries_once_then_reports(mod, monkeypatch):
    store = FakeStore(flaky=("interval_hours",))
    monkeypatch.setattr(mod, "_run", store)
    assert mod.retire("g-7-3")["failures"] == []
    store = FakeStore(flaky=("interval_hours",))
    store.flaky["interval_hours"] = 2
    monkeypatch.setattr(mod, "_run", store)
    res = mod.retire("g-7-3")
    assert len(res["failures"]) == 1 and res["failures"][0].startswith("interval_hours null")


def test_retire_investigate_shape(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    mod.retire("g-7-3", job_id="proc-5", investigate="asp-7", fail_kind="output-gate",
               fail_detail="x: 0 bytes", elapsed="3.1", label="processor")
    add = [c for c in store.calls if c[0] == "aspirations-add-goal.sh"][0]
    payload = json.loads(add[2])
    assert add[1] == ("--source", "world", "asp-7")
    assert payload["title"] == "Investigate: processor run proc-5 failed (output-gate)"
    assert payload["origin_signal"] == "investigate:processor-proc-5-output-gate"
    assert payload["priority"] == "HIGH" and "x: 0 bytes" in payload["description"]


def test_cli_usage(mod):
    for argv in (["route", "bogus"], ["retire", "g-1-1", "--deregister"],
                 ["retire", "g-1-1", "--note", "x"], ["retire", "g-1-1", "--investigate", "asp-1"]):
        with pytest.raises(SystemExit) as e:
            mod.main(argv)
        assert e.value.code == 2


def test_wrapper_and_skill_wiring():
    sh = SCRIPT_DIR / "job-monitor-step.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/job-monitor-step.py" "$@"' in sh.read_text()
    skill = (PROJECT_ROOT / ".claude" / "skills" / "run-processor" / "SKILL.md").read_text(encoding="utf-8")
    assert "job-monitor-step.sh route" in skill and "job-monitor-step.sh retire" in skill
