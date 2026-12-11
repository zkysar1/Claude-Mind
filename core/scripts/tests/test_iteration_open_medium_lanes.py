""": a medium stage killed at its cap names what each lane did.

The battery outlives the kill, so the BLIND row used to leave the whole stage
unknown and the NEXT ACTION sent the reader to re-run lanes that had run.
The split is read from the budget meter's rows of the same run.

g-378-16816: that leg also names the command that prints the meter's OWN medium-tier rows, so one
live kill can be read side by side. The tests EXECUTE the command the leg names (guard-6823: a
command string moved out of reach of tests is not pinned by its text), and one of them runs it on
rows the REAL meter wrote, because the printer reads keys (tier, decision, elapsed_ms) that a
hand-built fixture would let it keep reading after the meter renamed them (guard-1220).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parents[1]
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


# --- : the leg names the command that prints the meter's own medium-tier rows ---------

# Rows in the grammar aspirations-precheck-budget-meter.sh writes: a `check` row carries tier,
# reason and elapsed_ms; an `executed` row carries tier and reason and NO elapsed_ms. The decision
# words run, executed and drop all appear, and only the medium-tier rows may print.
REAL_ROWS = [
    {"sweep": "tree-debt-gate", "tier": "always-run", "decision": "run",
     "reason": "always-run-tier", "elapsed_ms": 40},
    {"sweep": "blocker-recheck", "tier": "medium", "decision": "run",
     "reason": "within-budget", "elapsed_ms": 487},
    {"sweep": "blocker-recheck", "tier": "medium", "decision": "executed",
     "reason": "lane-completed"},
    {"sweep": "locus-sweep", "tier": "deferrable", "decision": "run",
     "reason": "within-budget", "elapsed_ms": 1693},
    {"sweep": "defer-recheck", "tier": "medium", "decision": "drop",
     "reason": "zone-drop:tight", "elapsed_ms": 3120},
    {"sweep": "precheck-eval", "tier": "medium", "decision": "run",
     "reason": "within-budget", "elapsed_ms": 3845},
]
ROWS_ARGV = [sys.executable, (_SCRIPTS / "iteration-open.py").as_posix(), "--medium-rows"]


def _action(out):
    return out[out.index("NEXT ACTION REQUIRED"):]


def _rows_command(text):
    """The one backticked command the leg names for reading the meter's medium-tier rows."""
    named = re.findall(r"`([^`]*--medium-rows[^`]*)`", text)
    assert len(named) == 1, f"the leg must name exactly one rows command, found {named!r}"
    return named[0]


def _run_argv(argv, agent_dir):
    env = dict(os.environ, MIND_AGENT_DIR=str(agent_dir))
    env.pop("BODY_ROLE", None)
    return subprocess.run(argv, cwd=str(_REPO), env=env, capture_output=True, text=True,
                          timeout=120)


def _run_named(command, agent_dir):
    """Run the command a leg names, from the repo root, as its reader would. `py -3` is the
    reader's launcher; this interpreter stands in for it."""
    argv = shlex.split(command)
    if argv[:2] == ["py", "-3"]:
        argv = [sys.executable] + argv[2:]
    return _run_argv(argv, agent_dir)


def _real_meter(agent_dir, *args):
    env = dict(os.environ, MIND_AGENT_DIR=str(agent_dir))
    env.pop("BODY_ROLE", None)
    done = subprocess.run(
        [BASH, (_SCRIPTS / "aspirations-precheck-budget-meter.sh").as_posix(), *args],
        capture_output=True, text=True, timeout=120, env=env, cwd=str(_REPO))
    return done.returncode, done.stdout.strip()


@pytest.mark.parametrize("completed", [5, len(LANES)])
def test_both_readable_variants_name_one_rows_command_after_their_lane_advice(
        tmp_path, run_report, completed):
    _state_dir(tmp_path, _rows(completed))
    action = _action(run_report())
    command = _rows_command(action)
    advice = ("run none of them again" if completed == len(LANES)
              else "re-reading precheck-budget-state.json first")
    assert advice in action and action.index(advice) < action.index(command)


@pytest.mark.parametrize("unreadable", ["older", "missing", "worker"])
def test_the_variants_with_no_lane_split_name_no_rows_command(
        tmp_path, run_report, monkeypatch, unreadable):
    if unreadable == "older":
        _state_dir(tmp_path, _rows(len(LANES)), start_ms=int(time.time() * 1000) - 3_600_000)
    elif unreadable == "worker":
        _state_dir(tmp_path, _rows(len(LANES)))
        monkeypatch.setenv("BODY_ROLE", "worker")
    action = _action(run_report())
    assert "its lane state is unknown" in action, "the fixture did not reach the unknown variant"
    assert "--medium-rows" not in action


def test_the_named_command_prints_one_line_per_medium_row_of_a_real_grammar_state(
        tmp_path, run_report):
    start_ms = int(time.time() * 1000)
    _state_dir(tmp_path, REAL_ROWS, start_ms=start_ms)
    command = _rows_command(_action(run_report()))
    done = _run_named(command, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    medium = [r for r in REAL_ROWS if r["tier"] == "medium"]
    assert {r["decision"] for r in medium} == {"run", "executed", "drop"}
    header, *lines = done.stdout.splitlines()
    started = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(start_ms / 1000))
    assert started in header and f"{len(REAL_ROWS)} rows" in header
    assert f"{len(medium)} medium-tier" in header
    assert [line.split() for line in lines] == [
        [r["sweep"], r["decision"], f"{r['elapsed_ms']}ms" if "elapsed_ms" in r else "-"]
        for r in medium]
    assert "tree-debt-gate" not in done.stdout and "locus-sweep" not in done.stdout


def test_the_named_command_reads_the_rows_the_real_meter_wrote(tmp_path, run_report):
    """The seam (guard-1220): the printer filters on a row's `tier` and prints its `sweep`,
    `decision` and `elapsed_ms`, keys a hand-built fixture would let it keep reading after the
    meter renamed them. The rows here come from the real meter: a run and an executed row, an
    always-run row that must not print, and a tight-zone drop."""
    _state_dir(tmp_path, _rows(5))
    command = _rows_command(_action(run_report()))
    now_ms = int(time.time() * 1000)
    _state_dir(tmp_path, [], start_ms=now_ms, cap_ms=9000, zone="fresh",
               zone_drop_rules={"tight": ["medium"]})
    assert _real_meter(tmp_path, "check", "blocker-recheck") == (0, "run")
    assert _real_meter(tmp_path, "executed", "blocker-recheck")[0] == 0
    assert _real_meter(tmp_path, "check", "tree-debt-gate") == (0, "run")
    sensor = tmp_path / "session" / "context-budget.json"
    sensor.write_text(json.dumps({"zone": "tight"}), encoding="utf-8")
    os.utime(sensor, ((now_ms + 5000) / 1000,) * 2)  # newer than the run start: the live zone wins
    assert _real_meter(tmp_path, "check", "defer-recheck") == (0, "drop")
    state = json.loads((tmp_path / "session" / "precheck-budget-state.json").read_text(
        encoding="utf-8"))
    medium = [r for r in state["sweeps"] if r["tier"] == "medium"]
    assert [r["decision"] for r in medium] == ["run", "executed", "drop"], state["sweeps"]
    done = _run_named(command, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert [line.split()[:2] for line in done.stdout.splitlines()[1:]] == [
        [r["sweep"], r["decision"]] for r in medium]
    assert "tree-debt-gate" not in done.stdout


def test_a_readable_state_with_no_medium_rows_prints_the_header_alone_and_exits_zero(tmp_path):
    _state_dir(tmp_path, [REAL_ROWS[0], REAL_ROWS[3]])
    done = _run_argv(ROWS_ARGV, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(done.stdout.splitlines()) == 1 and "2 rows, 0 medium-tier" in done.stdout


@pytest.mark.parametrize("state_text, said", [
    (None, "FileNotFoundError"),
    ('{"disabled": true}', "the meter is disabled"),
    ("{not json", "JSONDecodeError"),
    ('{"disabled": false, "sweeps": []}', "KeyError"),
])
def test_a_rows_read_that_cannot_look_says_unknown_and_exits_one(tmp_path, state_text, said):
    if state_text is not None:
        (tmp_path / "session").mkdir()
        (tmp_path / "session" / "precheck-budget-state.json").write_text(
            state_text, encoding="utf-8")
    done = _run_argv(ROWS_ARGV, tmp_path)
    assert done.returncode == 1
    assert done.stdout.startswith("meter rows unknown:") and said in done.stdout
