"""Tests for depth-calibration.py --goal (reflect-on-outcome Step 0.75 builds its own input).

The runner is injected: a fake aspirations-query.sh and execution-diary.sh over
in-memory rows, so no daemon, store or diary is touched; the ledger is a temp file.
"""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
MODE = SCRIPTS.parents[1] / "core" / "config" / "reflect-modes" / "outcome-execution.md"

_spec = importlib.util.spec_from_file_location("depth_calibration_goal", SCRIPTS / "depth-calibration.py")
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)


def _goal(source="agent", gid="g-1-1", **fields):
    return {"id": gid, "goal_id": gid, "source": source, "status": "completed",
            "category": "infra", **fields}


def _mark(kind, ts, gid="g-1-1", phase="phase-4-execute"):
    return {"entry_type": kind, "phase": phase, "goal_id": gid, "timestamp": ts}


class Runner:
    def __init__(self, rows, diary=(), query_rc=0, query_out=None, diary_rc=0, diary_out=None,
                 diary_raises=False):
        self.rows, self.diary, self.calls = rows, list(diary), []
        self.query_rc, self.query_out = query_rc, query_out
        self.diary_rc, self.diary_out, self.diary_raises = diary_rc, diary_out, diary_raises

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "aspirations-query.sh":
            assert args[:2] == ("--goal-field", "id") and args[3:] == ("--full",)
            out = self.query_out if self.query_out is not None else json.dumps(
                [r for r in self.rows if r.get("goal_id") == args[2]])
            return subprocess.CompletedProcess([], self.query_rc, out, "query broke\n")
        assert script == "execution-diary.sh"
        assert args[0] == "read" and args[1] == "--goal" and args[3:] == ("--json",)
        if self.diary_raises:
            raise OSError("no diary")
        out = self.diary_out if self.diary_out is not None else json.dumps(
            [e for e in self.diary if e.get("goal_id") == args[2]])
        return subprocess.CompletedProcess([], self.diary_rc, out, "")


def _main(tmp_path, capsys, runner, *argv):
    ledger = tmp_path / "meta" / "depth-calibration.jsonl"
    rc = dc.main(["--goal", "g-1-1", *argv, "--ledger", str(ledger)], run=runner)
    out = capsys.readouterr().out.strip()
    rows = [json.loads(x) for x in ledger.read_text().splitlines()] if ledger.exists() else []
    return rc, out, rows


def test_reads_the_estimate_and_category_from_the_goal_and_times_phase_4(tmp_path, capsys):
    run = Runner([_goal(estimated_depth="standard", estimated_seconds="360")],
                 [_mark("phase_start", "2026-12-20T10:00:00"),
                  {"entry_type": "decision", "goal_id": "g-1-1", "timestamp": "2026-12-20T10:05:00"},
                  _mark("phase_end", "2026-12-20T10:40:00")])
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep")
    assert rc == 0
    assert json.loads(out) == {"verdict": "under_estimated_depth", "estimated": "standard",
                               "actual": "deep", "logged": True, "notes": []}
    assert len(rows) == 1 and rows[0]["date"]
    rows[0].pop("date")
    assert rows[0] == {"goal_id": "g-1-1", "category": "infra", "estimated": "standard",
                       "actual": "deep", "estimated_seconds": 360, "actual_seconds": 2400,
                       "error_direction": "under_estimated_depth"}


def test_the_newest_start_pairs_with_the_end_after_it(tmp_path, capsys):
    run = Runner([_goal(estimated_depth="deep", estimated_seconds=2100)],
                 [_mark("phase_start", "2026-12-20T08:00:00"), _mark("phase_end", "2026-12-20T09:00:00"),
                  _mark("phase_start", "2026-12-20T10:00:00", phase="phase-5-verify"),
                  _mark("phase_start", "2026-12-20T11:00:00"), _mark("phase_end", "2026-12-20T11:01:30")])
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "routine_spark")
    assert rc == 0 and json.loads(out)["verdict"] == "over_estimated_depth"
    assert rows[0]["actual_seconds"] == 90 and rows[0]["actual"] == "routine"


@pytest.mark.parametrize("diary,why", [
    ([_mark("phase_start", "2026-12-20T08:00:00"), _mark("phase_end", "2026-12-20T09:00:00"),
      _mark("phase_start", "2026-12-20T10:00:00")], "has no end"),
    ([_mark("phase_end", "2026-12-20T09:00:00")], "no phase-4-execute start"),
    ([], "no phase-4-execute start"),
    ([_mark("phase_start", "2026-12-20T10:00:00"), _mark("phase_end", "2026-12-20T10:00:00")],
     "no positive duration"),
    ([_mark("phase_start", "not a time"), _mark("phase_end", "2026-12-20T10:00:00")],
     "no positive duration"),
    ([_mark("phase_start", "2026-12-20T10:00:00"), _mark("phase_end", "2026-12-20T10:00:00.400")],
     "no positive duration"),
])
def test_no_closed_pair_gives_null_and_a_note_never_a_time(tmp_path, capsys, diary, why):
    run = Runner([_goal(estimated_depth="routine", estimated_seconds=75)], diary)
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep")
    res = json.loads(out)
    assert rc == 0 and res["logged"] is True
    assert len(res["notes"]) == 1 and why in res["notes"][0] and "actual_seconds null" in res["notes"][0]
    assert rows[0]["actual_seconds"] is None


@pytest.mark.parametrize("kw", [dict(diary_rc=1, diary_out=""), dict(diary_out="not json"),
                                dict(diary_out='{"a": 1}'), dict(diary_raises=True)])
def test_an_unreadable_diary_is_a_null_with_a_note(tmp_path, capsys, kw):
    run = Runner([_goal(estimated_depth="routine", estimated_seconds=75)], **kw)
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "standard")
    res = json.loads(out)
    assert rc == 0 and "execution diary" in res["notes"][0]
    assert rows[0]["actual_seconds"] is None


def test_no_estimate_is_skipped_says_so_and_logs_nothing(tmp_path, capsys):
    run = Runner([_goal()], [_mark("phase_start", "2026-12-20T10:00:00"),
                             _mark("phase_end", "2026-12-20T10:10:00")])
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep")
    res = json.loads(out)
    assert rc == 0 and res["verdict"] == "skipped" and res["logged"] is False
    assert res["notes"] == ["no estimated_depth on the goal record: nothing to calibrate"]
    assert rows == []


def test_a_bad_stored_seconds_is_null_not_a_guess(tmp_path, capsys):
    run = Runner([_goal(estimated_depth="routine", estimated_seconds="soon")],
                 [_mark("phase_start", "2026-12-20T10:00:00"), _mark("phase_end", "2026-12-20T10:10:00")])
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep")
    assert rc == 0 and "estimated_seconds 'soon' is not a number" in json.loads(out)["notes"][0]
    assert rows[0]["estimated_seconds"] is None and rows[0]["actual_seconds"] == 600


@pytest.mark.parametrize("kw,why", [
    (dict(rows=[], query_rc=1), "query exit 1"),
    (dict(rows=[]), "0 live world or agent rows"),
    (dict(rows=[], query_out="nope"), "not JSON"),
    (dict(rows=[_goal("world", estimated_depth="deep"), _goal("agent", estimated_depth="deep")]),
     "2 live world or agent rows"),
    (dict(rows=[_goal(status="superseded", estimated_depth="deep")]), "0 live"),
])
def test_an_unreadable_goal_exits_3_and_logs_nothing(tmp_path, capsys, kw, why):
    run = Runner(**kw)
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep")
    assert rc == 3 and out.startswith("depth-calibration: goal g-1-1 unreadable (") and why in out
    assert rows == [] and "verdict" not in out
    assert [s for s, _ in run.calls] == ["aspirations-query.sh"]


def test_source_picks_the_queue_when_the_id_is_live_in_both(tmp_path, capsys):
    run = Runner([_goal("world", estimated_depth="deep", category="w"),
                  _goal("agent", estimated_depth="routine", category="a")],
                 [_mark("phase_start", "2026-12-20T10:00:00"), _mark("phase_end", "2026-12-20T10:01:00")])
    rc, out, rows = _main(tmp_path, capsys, run, "--outcome-class", "deep", "--source", "agent")
    assert rc == 0 and json.loads(out)["estimated"] == "routine" and rows[0]["category"] == "a"


@pytest.mark.parametrize("argv", [["--goal", "g-1-1"], ["--source", "agent"], ["--outcome-class", "deep"],
                                  ["--goal", "g-1-1", "--outcome-class", "huge"]])
def test_bad_arguments_exit_2_with_no_read(tmp_path, capsys, argv):
    run = Runner([])
    try:
        rc = dc.main(argv + ["--ledger", str(tmp_path / "l.jsonl")], run=run)
    except SystemExit as exc:   # argparse refuses an unknown class
        rc = exc.code
    assert rc == 2 and run.calls == [] and not (tmp_path / "l.jsonl").exists()


def test_wrapper_refuses_goal_without_outcome_class(tmp_path):
    p = subprocess.run([BASH, (SCRIPTS / "depth-calibration.sh").as_posix(), "--goal", "g-1-1",
                        "--ledger", str(tmp_path / "l.jsonl")],
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 2 and "--outcome-class" in p.stderr


def test_step_0_75_makes_the_call():
    text = MODE.read_text(encoding="utf-8")
    step = text[text.index("## Step 0.75:"):text.index("## Step 1:")]
    assert "depth-calibration.sh --goal {goal.id} --outcome-class {outcome_class}" in step
    assert "depth-calibration.jsonl" in step
    assert "INPUT_JSON" not in step and "execution-diary.jsonl" not in step


def test_step_0_75_falls_back_to_stdin_on_exit_3():
    # A goal run for another agent is unreadable here (exit 3); the fields in hand still calibrate it.
    text = MODE.read_text(encoding="utf-8")
    step = text[text.index("## Step 0.75:"):text.index("## Step 1:")]
    line = next(x for x in step.splitlines() if "Exit 3" in x)
    assert "printf '%s'" in line and line.rstrip().endswith("| bash core/scripts/depth-calibration.sh → cal")
    # Agent queues share ids: --goal then reads this agent's own goal of that number, exit 0.
    assert "another agent's goal (no --goal: your queue may hold that id)" in line
    for field in ("goal_id", "category", "estimated_depth", "estimated_seconds", "outcome_class",
                  "actual_seconds"):
        assert field in line
