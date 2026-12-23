"""Tests for strategic-scan-cadence-check.py --all-triggers (item 362).

Orchestrator Phase 1.5 used to decide `scan_due` by hand for goal_cadence and
recurring_settling, two numbers with no source the model could read. The
--all-triggers mode counts them from the execution diary. Four halves:
  * count_closes()  — what counts as a close and as a recurring one;
  * decide_all()    — the three triggers and their report order;
  * all_triggers()  — the I/O path, with the daemon read and the agent dir
                      injected, including exit 2 (never "not due") on an
                      unreadable diary or stamp;
  * marker pins     — the diary shapes count_closes keys on are still what
                      iteration-close.sh and recurring-close.sh write.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "strategic-scan-cadence-check.py"

NOW = dt.datetime(2026, 12, 20, 12, 0, 0)
NOW_EPOCH = NOW.timestamp()
STAMP = "2026-12-20T10:00:00"  # 2h before NOW: the time trigger is not due


def _import():
    spec = importlib.util.spec_from_file_location("strategic_scan_cadence_check_all", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["strategic_scan_cadence_check_all"] = mod
    spec.loader.exec_module(mod)
    return mod


def _epoch(iso: str) -> float:
    return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S").timestamp()


def _m(kind, phase, gid, ts, content=None):
    row = {"entry_type": kind, "phase": phase, "goal_id": gid, "timestamp": ts,
           "content": content or f"{kind} {phase}"}
    return row


def _close(gid, ts, recurring=False):
    """The rows one close writes, in the order the scripts write them."""
    rows = []
    if recurring:
        rows.append(_m("phase_end", "phase-4-execute", gid, ts,
                       "emitted by recurring-close (shortcut path)"))
    rows += [
        _m("phase_start", "phase-5-verify", gid, ts),
        _m("phase_end", "phase-5-verify", gid, ts),
        _m("phase_start", "phase-12-learning-gate", gid, ts),
        _m("phase_end", "phase-12-learning-gate", gid, ts),
    ]
    return rows


# ------------------------------------------------------------- count_closes ----

def test_closes_before_the_stamp_are_ignored():
    m = _import()
    rows = _close("g-1-01", "2026-12-20T09:00:00") + _close("g-1-02", "2026-12-20T10:30:00")
    closes, rec = m.count_closes(rows, _epoch(STAMP))
    assert closes == ["g-1-02"] and rec == 0


def test_recurring_closes_are_counted_from_the_recurring_close_row():
    m = _import()
    rows = (_close("g-1-01", "2026-12-20T10:10:00", recurring=True)
            + _close("g-1-02", "2026-12-20T10:20:00")
            + _close("g-1-01", "2026-12-20T11:10:00", recurring=True))
    closes, rec = m.count_closes(rows, _epoch(STAMP))
    assert closes == ["g-1-01", "g-1-02", "g-1-01"]
    assert rec == 2


def test_learning_gate_retry_without_a_new_verify_is_not_a_second_close():
    m = _import()
    rows = _close("g-1-01", "2026-12-20T10:10:00") + [
        _m("phase_start", "phase-12-learning-gate", "g-1-01", "2026-12-20T10:12:00"),
        _m("phase_end", "phase-12-learning-gate", "g-1-01", "2026-12-20T10:12:00"),
    ]
    closes, _ = m.count_closes(rows, _epoch(STAMP))
    assert closes == ["g-1-01"]


def test_rows_without_a_goal_and_other_phases_are_ignored():
    m = _import()
    rows = [
        {"entry_type": "phase_end", "phase": "phase-12-learning-gate",
         "timestamp": "2026-12-20T10:30:00"},
        _m("phase_end", "phase-12-productivity", "g-1-01", "2026-12-20T10:30:00"),
        _m("finding", None, "g-1-01", "2026-12-20T10:30:00"),
        "not a dict",
    ]
    assert m.count_closes(rows, _epoch(STAMP)) == ([], 0)


def test_unset_stamp_counts_the_whole_diary():
    m = _import()
    rows = _close("g-1-01", "2026-12-19T01:00:00") + _close("g-1-02", "2026-12-20T10:30:00")
    closes, _ = m.count_closes(rows, None)
    assert closes == ["g-1-01", "g-1-02"]


# --------------------------------------------------------------- decide_all ----

def _decide(m, goals, rec, last=STAMP):
    return m.decide_all(last, _epoch(last) if last else None, NOW_EPOCH,
                        goals, rec, 4.0, 5.0, 0.80)


def test_goal_cadence_fires_at_five_closes():
    m = _import()
    assert _decide(m, 4, 0)["fired"] == []
    r = _decide(m, 5, 0)
    assert r["scan_due"] and r["trigger"] == "goal_cadence"
    assert r["goals_since"] == 5 and r["age_hours"] == 2.0


def test_recurring_settling_needs_the_minimum_sample():
    m = _import()
    assert _decide(m, 1, 1)["trigger"] == "none"      # 1 of 1 is not a ratio
    assert _decide(m, 2, 2)["trigger"] == "none"
    r = _decide(m, 3, 3)
    assert r["trigger"] == "recurring_settling" and r["recurring_ratio"] == 1.0
    assert _decide(m, 4, 3)["trigger"] == "none"      # 0.75 < 0.80


def test_time_trigger_is_reported_first_and_all_fired_are_listed():
    m = _import()
    r = _decide(m, 5, 5, last="2026-12-20T07:00:00")  # 5h old
    assert r["trigger"] == "time_cadence"
    assert r["fired"] == ["time_cadence", "goal_cadence", "recurring_settling"]


def test_unset_stamp_fires_time_cadence():
    m = _import()
    r = _decide(m, 0, 0, last=None)
    assert r["trigger"] == "time_cadence" and r["age_hours"] is None


# ------------------------------------------------------------- all_triggers ----

@pytest.fixture
def env(tmp_path, monkeypatch):
    m = _import()
    cfg = tmp_path / "aspirations.yaml"
    cfg.write_text("strategic_scan:\n  hours_cadence: 4\n  goal_cadence: 5\n"
                   "  recurring_ratio_trigger: 0.80\n", encoding="utf-8")
    monkeypatch.setattr(m, "CONFIG_PATH", cfg)
    agent = tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    monkeypatch.setattr(m._paths, "AGENT_DIR", agent)
    state = {"stamp": json.dumps(STAMP)}

    def fake_wm_read(slot=None, as_json=True):
        assert slot == "last_strategic_scan"
        if isinstance(state["stamp"], Exception):
            raise state["stamp"]
        return state["stamp"]

    monkeypatch.setattr(m._rt, "wm_read", fake_wm_read)

    def write_diary(rows):
        (agent / "session" / "execution-diary.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    return m, state, write_diary


def _run(m, capsys):
    code = m.all_triggers(True, now_epoch=NOW_EPOCH)
    out = capsys.readouterr()
    return code, json.loads(out.out), out.err


def test_due_on_goal_cadence_reports_trigger_and_counts(env, capsys):
    m, _, write = env
    rows = []
    for i in range(5):
        rows += _close(f"g-1-0{i}", f"2026-12-20T10:{10 + i}:00", recurring=(i == 0))
    write(rows)
    code, r, _ = _run(m, capsys)
    assert code == 0
    assert r["trigger"] == "goal_cadence" and r["goals_since"] == 5
    assert r["recurring_since"] == 1 and r["recurring_ratio"] == 0.2


def test_not_due_exits_one_with_trigger_none(env, capsys):
    m, _, write = env
    write(_close("g-1-01", "2026-12-20T10:30:00"))
    code, r, _ = _run(m, capsys)
    assert code == 1 and r["scan_due"] is False and r["trigger"] == "none"


def test_empty_diary_is_not_due(env, capsys):
    m, _, write = env
    write([])
    code, r, _ = _run(m, capsys)
    assert code == 1 and r["goals_since"] == 0 and r["trigger"] == "none"


def test_missing_diary_exits_two_not_noop(env, capsys):
    m, _, _ = env
    code, r, err = _run(m, capsys)
    assert code == 2 and r["scan_due"] is None
    assert "execution diary" in r["error"] and "not a noop" in err


def test_unreadable_stamp_exits_two(env, capsys):
    m, state, write = env
    write([])
    state["stamp"] = m._rt.RtError("daemon not reachable")
    code, r, _ = _run(m, capsys)
    assert code == 2 and "last_strategic_scan" in r["error"]


def test_unparseable_stamp_exits_two(env, capsys):
    m, state, write = env
    write([])
    state["stamp"] = json.dumps("not-a-timestamp")
    code, r, _ = _run(m, capsys)
    assert code == 2 and "unparseable" in r["error"]


def test_unset_stamp_is_due_on_time(env, capsys):
    m, state, write = env
    write([])
    state["stamp"] = "null"
    code, r, _ = _run(m, capsys)
    assert code == 0 and r["trigger"] == "time_cadence"


def test_text_mode_names_trigger_and_counts(env, capsys):
    m, _, write = env
    rows = []
    for i in range(3):
        rows += _close(f"g-1-0{i}", f"2026-12-20T10:{10 + i}:00", recurring=True)
    write(rows)
    code = m.all_triggers(False, now_epoch=NOW_EPOCH)
    out = capsys.readouterr().out
    assert code == 0
    assert "trigger=recurring_settling" in out and "goals_since=3" in out
    assert "recurring_since=3" in out


def test_default_mode_is_untouched_by_the_flag_dispatch(env, monkeypatch):
    m, _, _ = env
    seen = []
    monkeypatch.setattr(m, "all_triggers", lambda as_json: seen.append(as_json) or 7)
    monkeypatch.setattr(sys, "argv", ["x", "--all-triggers", "--json"])
    assert m.main() == 7 and seen == [True]


# -------------------------------------------------------------- marker pins ----

def test_iteration_close_writes_the_phase_names_counted():
    m = _import()
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    assert f'learning-gate)       PHASE_NAME="{m.CLOSE_PHASE}"' in src
    assert f'verify)              PHASE_NAME="{m.VERIFY_PHASE}"' in src
    assert '[[ -n "$GOAL_ID" ]] && args+=(--goal "$GOAL_ID")' in src


def test_recurring_close_runs_the_same_learning_gate_and_writes_the_note():
    """A recurring close is counted because recurring-close.sh runs
    iteration-close.sh's learning-gate phase (same marker) and writes the
    phase-4-execute row whose note marks it recurring."""
    m = _import()
    src = (SCRIPTS / "recurring-close.sh").read_text(encoding="utf-8")
    assert 'run_phase learning-gate    --phase learning-gate' in src
    assert 'bash "$SCRIPT_DIR/iteration-close.sh" "$@"' in src
    end = src.index('execution-diary.sh" phase-end phase-4-execute')
    assert f'--note "{m.RECURRING_NOTE}' in src[end:end + 200]
