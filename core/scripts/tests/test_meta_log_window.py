"""Tests for meta-log-window.py: the newest meta-log records, grouped for
aspirations-evolve Step 0.7.

Pins:
  1. ordering is by the record's day, not file position (the union merge can
     reorder lines), with file order breaking ties inside a day
  2. date-only and full ISO dates order together; undated records are
     counted, never placed
  3. changes group by strategy_file (fields, ids, rollbacks); signals group
     by event (goal ids, truncated insights); neither -> other
  4. bad lines are counted
  5. an absent store is status "absent" with exit 0; an unreadable one exits 2
  6. --last bounds the window; --last 0 keeps nothing; a negative value is refused
  7. the wrapper and the evolve step call it, and the step no longer cats the store

Loaded by file path because the module name carries hyphens.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

_SCRIPTS = Path(__file__).resolve().parents[1]
_SCRIPT = _SCRIPTS / "meta-log-window.py"
_spec = importlib.util.spec_from_file_location("meta_log_window", _SCRIPT)
mlw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mlw)

_EVOLVE = _SCRIPTS.parents[1] / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"


def _write(tmp_path, rows):
    p = tmp_path / "meta-log.jsonl"
    p.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
                 encoding="utf-8")
    return p


def _change(date, sf="goal-selection-strategy.yaml", field="weights.priority",
            mc="mc-001", reason="tuning"):
    return {"date": date, "meta_change_id": mc, "strategy_file": sf, "field": field,
            "old_value": 1, "new_value": 2, "reason": reason}


def _signal(date, event="meta_spark", goal="g-1-01", insight="procedure drifted"):
    return {"date": date, "event": event, "goal_id": goal, "insight": insight}


# --- 1. day order, not file order --------------------------------------------

def test_newest_by_day_even_when_the_file_is_out_of_order(tmp_path):
    p = _write(tmp_path, [
        _change("2026-12-10", mc="mc-new"),
        _change("2026-01-01", mc="mc-old"),
        _change("2026-06-01", mc="mc-mid"),
    ])
    rep = mlw.build(p, 2)
    ids = rep["changes_by_strategy_file"]["goal-selection-strategy.yaml"]["meta_change_ids"]
    assert ids == ["mc-mid", "mc-new"]
    assert (rep["window_start"], rep["window_end"]) == ("2026-06-01", "2026-12-10")


def test_file_order_breaks_ties_inside_a_day(tmp_path):
    p = _write(tmp_path, [
        _change("2026-12-10T09:00:00", mc="mc-a"),
        _change("2026-12-10", mc="mc-b"),
        _change("2026-12-10T08:00:00", mc="mc-c"),
    ])
    rep = mlw.build(p, 2)
    ids = rep["changes_by_strategy_file"]["goal-selection-strategy.yaml"]["meta_change_ids"]
    assert ids == ["mc-b", "mc-c"]


# --- 2. date shapes ----------------------------------------------------------

def test_undated_records_are_counted_not_placed(tmp_path):
    p = _write(tmp_path, [
        _change("2026-12-10"),
        {"event": "meta_spark", "insight": "no date"},
        _signal("not a date"),
    ])
    rep = mlw.build(p, 20)
    assert rep["undated"] == 2
    assert rep["in_window"] == 1
    assert rep["signals_by_event"] == {}


# --- 3. grouping -------------------------------------------------------------

def test_changes_and_signals_group_separately(tmp_path):
    long_insight = "x" * 500
    p = _write(tmp_path, [
        _change("2026-12-01", field="weights.priority", mc="mc-1"),
        _change("2026-12-02", field="weights.priority", mc="mc-2",
                reason="BACKPRESSURE ROLLBACK of mc-1"),
        _change("2026-12-03", sf="reflection-strategy.yaml", field="depth", mc="mc-3"),
        _signal("2026-12-04", goal="g-1-01"),
        _signal("2026-12-05", event="meta_signal", goal="g-1-02", insight=long_insight),
        {"date": "2026-12-06", "note": "neither"},
    ])
    rep = mlw.build(p, 20)
    gs = rep["changes_by_strategy_file"]["goal-selection-strategy.yaml"]
    assert gs["count"] == 2
    assert gs["fields"] == {"weights.priority": 2}
    assert gs["rollbacks"] == 1
    assert list(rep["changes_by_strategy_file"]) == [
        "goal-selection-strategy.yaml", "reflection-strategy.yaml"]
    assert rep["signals_by_event"]["meta_spark"]["goal_ids"] == ["g-1-01"]
    ins = rep["signals_by_event"]["meta_signal"]["insights"][0]
    assert ins["date"] == "2026-12-05" and len(ins["text"]) == mlw.INSIGHT_CHARS
    assert rep["other"] == 1


def test_signals_never_land_under_a_strategy_file(tmp_path):
    p = _write(tmp_path, [_signal("2026-12-04")])
    rep = mlw.build(p, 20)
    assert rep["changes_by_strategy_file"] == {}
    assert rep["signals_by_event"]["meta_spark"]["count"] == 1


# --- 4. bad lines ------------------------------------------------------------

def test_bad_lines_are_counted(tmp_path):
    p = _write(tmp_path, [_change("2026-12-01"), "{broken", "[1, 2]", ""])
    rep = mlw.build(p, 20)
    assert rep["bad_lines"] == 2
    assert rep["total_records"] == 1


# --- 5. absent and unreadable ------------------------------------------------

def test_absent_store_is_reported_not_an_error(tmp_path, capsys):
    rc = mlw.main(["--log", str(tmp_path / "none.jsonl"), "--json"])
    rep = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert rep["status"] == "absent" and rep["in_window"] == 0


def test_unreadable_store_exits_2(tmp_path, capsys):
    d = tmp_path / "meta-log.jsonl"
    d.mkdir()  # a directory where the file should be: read_text raises
    rc = mlw.main(["--log", str(d)])
    assert rc == 2
    assert "UNMEASURED" in capsys.readouterr().err


def test_unconfigured_meta_root_exits_2(monkeypatch, capsys):
    import types
    monkeypatch.setitem(sys.modules, "_paths", types.SimpleNamespace(META_DIR=None))
    assert mlw.main([]) == 2
    assert "no meta path configured" in capsys.readouterr().err


# --- 6. --last ---------------------------------------------------------------

def test_last_bounds_the_window_and_zero_keeps_nothing(tmp_path):
    p = _write(tmp_path, [_change("2026-12-%02d" % d, mc="mc-%d" % d) for d in range(1, 26)])
    assert mlw.build(p, 20)["in_window"] == 20
    assert mlw.build(p, 20)["window_start"] == "2026-12-06"
    assert mlw.build(p, 0)["in_window"] == 0


def test_negative_last_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        mlw.main(["--log", str(tmp_path / "x"), "--last", "-1"])


def test_text_render_names_both_groups(tmp_path, capsys):
    p = _write(tmp_path, [_change("2026-12-01"), _signal("2026-12-02")])
    assert mlw.main(["--log", str(p)]) == 0
    out = capsys.readouterr().out
    assert "CHANGE goal-selection-strategy.yaml: 1" in out
    assert "SIGNAL meta_spark: 1" in out


# --- 7. wrapper and skill ----------------------------------------------------

def test_wrapper_runs_the_script(tmp_path):
    p = _write(tmp_path, [_change("2026-12-01")])
    env = dict(os.environ, MIND_AGENT=os.environ.get("MIND_AGENT", "t"))
    r = subprocess.run([BASH, (_SCRIPTS / "meta-log-window.sh").as_posix(), "--log", str(p), "--json"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["in_window"] == 1


def test_evolve_step_calls_the_script_and_no_longer_cats_the_store():
    skill = _EVOLVE.read_text(encoding="utf-8")
    assert "meta-log-window.sh --json" in skill
    assert "changes_by_strategy_file" in skill and "signals_by_event" in skill
    assert "meta-cat.sh meta-log.jsonl" not in skill
