""": a medium stage killed at its cap names what each lane did.

The battery outlives the kill, so the BLIND row used to leave the whole stage
unknown and the NEXT ACTION sent the reader to re-run lanes that had run.
The split is read from the budget meter's rows of the same run.
"""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("io_medium_lanes", _SCRIPTS / "iteration-open.py")
io_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(io_mod)

LANES = io_mod._medium_lanes()
TIMEOUT = "precheck-medium-battery.sh: timeout after 180s"


def _rows(completed):
    """Meter rows in which the first `completed` lanes ran to the end."""
    rows = []
    for name, invocations in LANES[:completed]:
        rows.append({"sweep": name, "decision": "run"})
        rows.extend({"sweep": name, "decision": "executed"} for _ in range(invocations))
    return rows


def _state_dir(tmp_path, rows, start_ms=None, **extra):
    session = tmp_path / "session"
    session.mkdir(exist_ok=True)
    state = {"disabled": False, "sweeps": rows,
             "start_ms": int(time.time() * 1000) if start_ms is None else start_ms}
    state.update(extra)
    (session / "precheck-budget-state.json").write_text(json.dumps(state), encoding="utf-8")


def _runner(medium=(124, "", TIMEOUT)):
    def runner(argv, timeout):
        if argv[0] == "goal-selector.sh":
            return 0, "[]", 5, None
        if argv[0] == "precheck-medium-battery.sh":
            return medium[0], medium[1], 180100, medium[2]
        return 0, json.dumps({"findings": [], "blind": []}), 5, None
    return runner


@pytest.fixture
def run_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT_DIR", str(tmp_path))
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.delenv(io_mod._PRECHECK_SKILL_POLICY_ENV, raising=False)
    table = tmp_path / "SKILL.md"
    table.write_text((Path(io_mod.__file__).resolve().parents[2] / ".claude" / "skills"
                      / "aspirations-precheck" / "SKILL.md").read_text(encoding="utf-8"),
                     encoding="utf-8")

    def go(**kw):
        io_mod.run(runner=kw.pop("runner", _runner()), md_path=str(table), **kw)
        return capsys.readouterr().out
    return go


def test_the_medium_battery_registry_is_read_not_copied():
    names = [name for name, _ in LANES]
    assert len(names) == len(set(names)) and len(names) >= 9
    assert dict(LANES)["aspirations-recover-recurring"] == 2


@pytest.mark.parametrize("completed", [0, 5, 9])
def test_first_k_completed_lanes_are_the_only_ones_reported_completed(completed):
    split = io_mod.medium_lane_split({"sweeps": _rows(completed)}, LANES)
    done = [lane["lane"] for lane in split if lane["status"] == "lane-completed"]
    rest = [lane["lane"] for lane in split if lane["status"] != "lane-completed"]
    assert done == [name for name, _ in LANES[:completed]]
    assert len(rest) == len(LANES) - completed
    assert all(lane["status"] == "not admitted" for lane in split[completed:])


def test_admitted_dropped_and_half_run_lanes_are_told_apart():
    rows = [{"sweep": "precheck-eval", "decision": "run"},
            {"sweep": "blocker-recheck", "decision": "drop"},
            {"sweep": "aspirations-recover-recurring", "decision": "run"},
            {"sweep": "aspirations-recover-recurring", "decision": "executed"}]
    split = {lane["lane"]: lane["status"]
             for lane in io_mod.medium_lane_split({"sweeps": rows}, LANES)}
    assert split["precheck-eval"] == "admitted-but-not-completed"
    assert split["blocker-recheck"] == "not admitted (dropped by the meter)"
    assert split["aspirations-recover-recurring"] == "admitted-but-not-completed"
    assert split["monitor-stale-check"] == "not admitted"


def test_a_killed_medium_stage_prints_each_lane_and_names_only_the_unfinished(
        tmp_path, run_report):
    _state_dir(tmp_path, _rows(5))
    out = run_report()
    for name, _ in LANES[:5]:
        assert f"lane {name}: lane-completed" in out
    for name, _ in LANES[5:]:
        assert f"lane {name}: not admitted" in out
    action = out[out.index("NEXT ACTION REQUIRED"):]
    start = action.index("did not complete (") + len("did not complete (")
    named = action[start:action.index("), re-reading")].split(", ")
    assert named == [n for n, _ in LANES[5:]]


def test_every_lane_completed_says_run_none_again(tmp_path, run_report):
    _state_dir(tmp_path, _rows(len(LANES)))
    assert "every medium lane completed, so run none of them again" in run_report()


def test_a_meter_state_older_than_the_run_is_unknown_not_completed(tmp_path, run_report):
    _state_dir(tmp_path, _rows(len(LANES)), start_ms=int(time.time() * 1000) - 3_600_000)
    out = run_report()
    assert "lanes unknown: the meter state is older than this run" in out
    assert "lane-completed" not in out
    assert "read precheck-budget-state.json before running any medium lane" in out


def test_a_missing_meter_state_is_unknown(run_report):
    assert "lanes unknown: meter state unreadable (FileNotFoundError)" in run_report()


def test_a_worker_body_reads_no_meter_state(tmp_path, run_report, monkeypatch):
    _state_dir(tmp_path, _rows(len(LANES)))
    monkeypatch.setenv("BODY_ROLE", "worker")
    out = run_report()
    assert "lanes unknown: a worker Body writes no meter state" in out


def test_a_medium_stage_that_failed_otherwise_gets_no_lane_lines(tmp_path, run_report):
    _state_dir(tmp_path, _rows(5))
    out = run_report(runner=_runner((None, "", "precheck-medium-battery.sh: spawn failed")))
    assert "lane-completed" not in out and "killed medium battery" not in out
