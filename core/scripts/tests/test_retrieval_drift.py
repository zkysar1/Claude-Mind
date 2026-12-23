"""retrieval-drift: the drift comparison aspirations-execute Phase 4.05 and
respond Step 5.5 used to make by hand. No test here runs retrieve.sh or touches a
live diary: retrieve, the diary read and the diary append are an injected runner."""

import importlib.util
import json
import os
import stat
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "retrieval_drift", ROOT / "core/scripts/retrieval-drift.py")
rd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rd)

START = datetime(2026, 12, 20, 14, 5, 0)
NOW = START + timedelta(minutes=40)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _result(rb=(), guards=(), nodes=()):
    return {"meta": {}, "reasoning_bank": list(rb), "meta_lessons": [],
            "guardrails": list(guards), "tree_nodes": list(nodes)}


class Runner:
    """Answers retrieve.sh and execution-diary.sh; records every call."""

    def __init__(self, result=None, retrieve_rc=0, diary=None, diary_rc=0, append_rc=0):
        self.result, self.retrieve_rc = result, retrieve_rc
        self.diary, self.diary_rc, self.append_rc = diary or [], diary_rc, append_rc
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if script == "retrieve.sh":
            out = json.dumps(self.result) if self.retrieve_rc == 0 else ""
            return subprocess.CompletedProcess([script], self.retrieve_rc, out, "daemon down")
        if script == "execution-diary.sh" and args[0] == "read":
            return subprocess.CompletedProcess([script], self.diary_rc, json.dumps(self.diary), "")
        if script == "execution-diary.sh" and args[0] == "append":
            return subprocess.CompletedProcess([script], self.append_rc, "ok", "")
        raise AssertionError("unexpected call %s %s" % (script, args))

    def scripts(self):
        return [c[0] + " " + c[1][0] for c in self.calls]


def _check(runner, **kw):
    kw.setdefault("since", _iso(START))
    return rd.drift_check("deploy retries", runner=runner, now=NOW, **kw)


def test_rb_a_minute_after_the_start_counts_a_minute_before_does_not():
    r = Runner(_result(rb=[
        {"id": "rb-2", "title": "after", "created": _iso(START + timedelta(minutes=1))},
        {"id": "rb-1", "title": "before", "created": _iso(START - timedelta(minutes=1))},
    ]))
    out = _check(r)
    assert [x["id"] for x in out["new_rb"]] == ["rb-2"]
    assert out["new_rb"][0]["text"] == "after"
    assert out["drift"] is True and out["stamps_seen"]["reasoning_bank"] == "2/2"


def test_guardrail_and_meta_lesson_lanes():
    res = _result(guards=[{"id": "guard-9", "rule": "do X", "created": _iso(NOW)}])
    res["meta_lessons"] = [{"id": "rb-7", "title": "meta", "created": _iso(NOW)}]
    out = _check(Runner(res))
    assert [x["id"] for x in out["new_guardrails"]] == ["guard-9"]
    assert out["new_guardrails"][0]["text"] == "do X"
    assert [x["id"] for x in out["new_rb"]] == ["rb-7"]


def test_node_dates_today_same_day_tomorrow_counts_yesterday_does_not():
    out = _check(Runner(_result(nodes=[
        {"key": "n-today", "summary": "s", "last_updated": "2026-12-20"},
        {"key": "n-tomorrow", "summary": "s", "last_updated": "2026-12-21"},
        {"key": "n-yesterday", "summary": "s", "last_updated": "2026-12-19"},
    ])))
    assert [x["id"] for x in out["nodes_updated"]] == ["n-tomorrow"]
    assert [(x["id"], x["lane"]) for x in out["same_day"]] == [("n-today", "tree_nodes")]
    assert out["drift"] is True


def test_same_day_alone_is_not_drift():
    out = _check(Runner(_result(nodes=[{"key": "n", "last_updated": "2026-12-20"}])))
    assert out["drift"] is False and len(out["same_day"]) == 1


def test_blind_tree_lane_makes_drift_null_not_false():
    # The 2026-12-19 class: entries with no last_updated key at all.
    out = _check(Runner(_result(
        rb=[{"id": "rb-1", "created": _iso(START - timedelta(days=3))}],
        nodes=[{"key": "a", "summary": "s"}, {"key": "b", "summary": "s"}])))
    assert out["blind_lanes"] == ["tree_nodes"]
    assert out["stamps_seen"]["tree_nodes"] == "0/2"
    assert out["drift"] is None
    # A lane with no rows is empty, not blind.
    out = _check(Runner(_result(rb=[{"id": "rb-1", "created": _iso(START - timedelta(days=3))}])))
    assert out["blind_lanes"] == [] and out["drift"] is False


def test_start_stamps_epoch_iso_offset_and_date_only():
    assert rd.parse_stamp(str(int(START.timestamp()))) == START
    assert rd.parse_stamp("2026-12-20T14:05:00") == START
    off = datetime(2026, 12, 20, 14, 5, 0).astimezone()
    assert rd.parse_stamp(off.isoformat()) == START
    assert rd.parse_stamp("2026-12-20") == date(2026, 12, 20)
    assert rd.parse_stamp("not a time") is None and rd.parse_stamp(None) is None
    # A date-only start compares by day: an rb stamped later that day is same_day.
    out = _check(Runner(_result(rb=[{"id": "rb-1", "created": _iso(NOW)}])),
                 since="2026-12-20")
    assert out["new_rb"] == [] and out["same_day"][0]["id"] == "rb-1"
    assert out["elapsed_sec"] is None


def test_goal_reads_the_phase_start_marker():
    diary = [
        {"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-1",
         "timestamp": _iso(START - timedelta(hours=3))},
        {"entry_type": "phase_end", "phase": "phase-4-execute", "goal_id": "g-1-1",
         "timestamp": _iso(START - timedelta(hours=2))},
        {"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-1",
         "timestamp": _iso(START)},
        {"entry_type": "finding", "goal_id": "g-1-1", "content": "x", "timestamp": _iso(NOW)},
    ]
    r = Runner(_result(), diary=diary)
    out = rd.drift_check("q", goal="g-1-1", runner=r, now=NOW)
    assert out["since_source"] == "diary-marker" and out["since"] == "2026-12-20T14:05:00"
    assert out["elapsed_sec"] == 2400
    assert r.calls[0] == ("execution-diary.sh", ("read", "--goal", "g-1-1", "--json"), None)
    assert r.calls[1][1] == ("--category", "q", "--depth", "shallow", "--read-only")


def test_marker_closed_by_its_phase_end_is_an_earlier_run():
    diary = [
        {"entry_type": "phase_start", "phase": "phase-4-execute", "goal_id": "g-1-1",
         "timestamp": _iso(START)},
        {"entry_type": "phase_end", "phase": "phase-4-execute", "goal_id": "g-1-1",
         "timestamp": _iso(NOW)},
    ]
    r = Runner(_result(), diary=diary)
    out = rd.drift_check("q", goal="g-1-1", runner=r, now=NOW)
    assert out["start_found"] is False and "earlier run" in out["error"]
    assert r.scripts() == ["execution-diary.sh read"]  # nothing to compare with


def test_long_run_gate():
    r = Runner(_result())
    short = START + timedelta(seconds=1800)
    out = rd.drift_check("q", since=_iso(START), result_chars=4000, runner=r, now=short)
    assert out["long"] is False and out["elapsed_sec"] == 1800 and r.scripts() == []
    out = rd.drift_check("q", since=_iso(START), result_chars=4001, runner=r, now=short)
    assert out["long"] is True and out["checked"] is True
    out = rd.drift_check("q", since=_iso(START), result_chars=10, runner=Runner(_result()),
                         now=START + timedelta(seconds=1801))
    assert out["long"] is True
    # No marker: only the result length can make the run long.
    out = rd.drift_check("q", goal="g-1-1", result_chars=10, runner=Runner(_result()), now=NOW)
    assert out["long"] is False and out["start_found"] is False and out["error"]


def test_failed_retrieve_exits_zero_with_its_rc(capsys):
    r = Runner(retrieve_rc=7)
    rc = rd.main(["--query", "q", "--since", _iso(START)], runner=r, now=NOW)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["retrieve_rc"] == 7 and out["drift"] is None
    assert out["checked"] is False and "rc=7" in out["error"]


def test_diary_writes_one_breadcrumb_only_on_drift():
    res = _result(rb=[{"id": "rb-2", "created": _iso(NOW)}],
                  nodes=[{"key": "n", "last_updated": "2026-12-21"}])
    r = Runner(res)
    out = _check(r, goal="g-1-1", diary=True)
    appends = [c for c in r.calls if c[0] == "execution-diary.sh" and c[1][0] == "append"]
    assert len(appends) == 1 and out["diary"] == "written"
    entry = json.loads(appends[0][2])
    assert entry == {"entry_type": "observation", "goal_id": "g-1-1",
                     "content": "Mid-exec drift: 1 new RB/G entries detected, 1 tree nodes updated"}
    r = Runner(_result())
    out = _check(r, goal="g-1-1", diary=True)
    assert out["drift"] is False and out["diary"] is None
    assert not [c for c in r.calls if c[1][0] == "append"]


def test_usage_errors_exit_2(capsys):
    assert rd.main(["--query", "q"], runner=Runner()) == 2
    assert rd.main(["--query", "q", "--since", "yesterday"], runner=Runner()) == 2
    assert rd.main(["--query", "q", "--since", _iso(START), "--diary"], runner=Runner()) == 2
    assert capsys.readouterr().out == ""


def test_wrapper_follows_the_repo_pattern():
    sh = ROOT / "core/scripts/retrieval-drift.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/retrieval-drift.py" "$@"'):
        assert line in text
    if os.name != "nt":
        assert sh.stat().st_mode & stat.S_IXUSR


def test_both_drift_checks_call_the_script():
    long_exec = (ROOT / "core/config/execute-branches/long-execution.md").read_text(encoding="utf-8")
    execute = (ROOT / ".claude/skills/aspirations-execute/SKILL.md").read_text(encoding="utf-8")
    respond = (ROOT / ".claude/skills/respond/SKILL.md").read_text(encoding="utf-8")
    assert "retrieval-drift.sh --goal" in execute
    assert "--result-chars" in execute
    assert "retrieval-drift" in long_exec
    assert "retrieval-drift.sh --query" in respond and "--since" in respond
