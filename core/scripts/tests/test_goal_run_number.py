"""test_goal_run_number.py — pins for goal-run-number.py ().

The helper prints the integer a per-run record is keyed on, so a recurring goal
records one row per RUN instead of one row ever (a ledger keyed on the goal id
alone is first-writer-wins). Two seams export it to a world's hook as
MIND_GOAL_RUN: retrieve.sh at the draw and iteration-close.sh at the close. If
the two disagreed, a draw and its report would be keyed to different runs and
never join, so the whole rule lives in ONE pure function and these tests pin it.

Pins, each against a control:
  1. run_number — one-off goal is run 1 at both seams; a recurring goal draws
     for achievedCount + 1, closes COMPLETED at achievedCount (complete-by has
     already bumped it) and closes BLOCKED at achievedCount + 1 (no bump).
  2. unknown stays unknown — a recurring goal whose achievedCount is missing,
     negative, a bool or a string yields None, never a guessed 1. (A bool is an
     int in Python, so `True` would otherwise read as run 2.)
  3. read_goal — matches on `id` or `goal_id`, and every read failure RAISES (the
     CLI turns that into a stderr WARN and an empty stdout). Goal ids are per queue,
     so --source picks the row of its own queue and an id both queues hold is
     refused without it.
  4. main — fail-open: a failed read prints NOTHING on stdout and exits 0; the
     number prints alone on stdout.
  5. --print-title (item 370) — `<number>TAB<title>` from the same record read,
     the title on one line; an unknown number still prints the title, a failed
     read still prints nothing, and without the flag the output is unchanged.

Pure stdlib + pytest; no daemon, no store, no network.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
MODULE = SCRIPTS / "goal-run-number.py"


def _load():
    spec = importlib.util.spec_from_file_location("goal_run_number", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def grn():
    return _load()


# ─── 1. the rule ──────────────────────────────────────────────

def test_one_off_goal_is_run_one_at_every_seam(grn):
    goal = {"id": "g-1-1", "status": "pending"}
    assert grn.run_number(goal, "draw") == 1
    assert grn.run_number(goal, "close", "completed") == 1
    assert grn.run_number(goal, "close", "blocked") == 1
    # Control: the one-off answer does not depend on a stray achievedCount.
    assert grn.run_number({**goal, "achievedCount": 7}, "draw") == 1


@pytest.mark.parametrize("at,status,expected", [
    ("draw", "", 5),              # 4 runs done, drawing for the 5th
    ("close", "completed", 4),    # the record already shows the bump: 4 is the run just done
    ("close", "blocked", 5),      # a blocked close does not bump: still the 5th
])
def test_recurring_goal_numbers_the_run_in_progress(grn, at, status, expected):
    goal = {"id": "g-1-2", "recurring": True, "achievedCount": 4}
    assert grn.run_number(goal, at, status) == expected


def test_the_draw_and_the_completed_close_name_the_same_run(grn):
    """The whole point: draw (before the bump) and close (after it) must agree."""
    before = {"id": "g-1-2", "recurring": True, "achievedCount": 35}
    after = {**before, "achievedCount": 36}     # what complete-by writes at the close
    assert grn.run_number(before, "draw") == 36
    assert grn.run_number(after, "close", "completed") == 36
    # Control: a blocked close (no bump) also lands on the draw's number.
    assert grn.run_number(before, "close", "blocked") == 36


def test_a_completed_recurring_close_with_count_zero_is_run_one(grn):
    assert grn.run_number({"recurring": True, "achievedCount": 0}, "close", "completed") == 1


# ─── 2. unknown stays unknown ─────────────────────────────────

@pytest.mark.parametrize("bad", [None, -1, True, False, "4", 4.0, [], {}])
def test_recurring_goal_with_a_bad_count_yields_none(grn, bad):
    goal = {"id": "g-1-3", "recurring": True, "achievedCount": bad}
    assert grn.run_number(goal, "draw") is None
    assert grn.run_number(goal, "close", "completed") is None


def test_recurring_goal_without_a_count_yields_none(grn):
    assert grn.run_number({"id": "g-1-3", "recurring": True}, "draw") is None


@pytest.mark.parametrize("at", ["", "open", "CLOSE", None])
def test_an_unknown_seam_yields_none(grn, at):
    assert grn.run_number({"id": "g-1-1"}, at) is None


def test_a_non_dict_record_yields_none(grn):
    assert grn.run_number(None, "draw") is None
    assert grn.run_number("g-1-1", "draw") is None


# ─── 3. read_goal ─────────────────────────────────────────────

def _fake_run(monkeypatch, grn, *, rc=0, out="", err=""):
    def fake(argv, **kw):
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr=err)
    monkeypatch.setattr(grn.subprocess, "run", fake)


def test_read_goal_matches_on_id_or_goal_id(monkeypatch, grn):
    rows = [{"id": "g-9-9", "x": 1}, {"goal_id": "g-1-1", "x": 2}, {"id": "g-1-1", "x": 3}]
    _fake_run(monkeypatch, grn, out=json.dumps(rows))
    assert grn.read_goal("g-1-1")["x"] == 2          # first match wins
    assert grn.read_goal("g-9-9")["x"] == 1


@pytest.mark.parametrize("kw,needle", [
    ({"rc": 3, "err": "daemon down"}, "rc=3"),
    ({"out": "not json"}, "not JSON"),
    ({"out": "[]"}, "not in the store"),
    ({"out": json.dumps([{"id": "g-other"}])}, "not in the store"),
    ({"out": json.dumps({"id": "g-1-1"})}, "not in the store"),   # a dict, not a list
])
def test_read_goal_failures_raise(monkeypatch, grn, kw, needle):
    _fake_run(monkeypatch, grn, **kw)
    with pytest.raises(RuntimeError) as e:
        grn.read_goal("g-1-1")
    assert needle in str(e.value)


BOTH_QUEUES = [{"id": "g-1-1", "source": "world", "title": "the world goal"},
               {"id": "g-1-1", "source": "agent", "title": "the agent goal", "recurring": True,
                "achievedCount": 6}]


def test_an_id_both_queues_hold_is_refused_without_a_source(monkeypatch, capsys, grn):
    _fake_run(monkeypatch, grn, out=json.dumps(BOTH_QUEUES))
    assert grn.main(["--goal", "g-1-1", "--at", "draw", "--print-title"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and "pass --source" in cap.err     # never the other goal's title
    assert grn.main(["--goal", "g-1-1", "--at", "close", "--source", ""]) == 0
    assert "pass --source" in capsys.readouterr().err       # a close with no source says so too


@pytest.mark.parametrize("source,expected", [("world", "1\tthe world goal\n"),
                                             ("agent", "7\tthe agent goal\n")])
def test_the_source_picks_the_row_of_its_own_queue(monkeypatch, capsys, grn, source, expected):
    _fake_run(monkeypatch, grn, out=json.dumps(BOTH_QUEUES))
    assert grn.main(["--goal", "g-1-1", "--at", "draw", "--print-title", "--source", source]) == 0
    assert capsys.readouterr().out == expected


def test_a_source_whose_queue_does_not_hold_the_goal_raises(monkeypatch, grn):
    _fake_run(monkeypatch, grn, out=json.dumps(BOTH_QUEUES[:1]))
    with pytest.raises(RuntimeError, match="not in the agent queue"):
        grn.read_goal("g-1-1", "agent")
    assert grn.read_goal("g-1-1")["title"] == "the world goal"      # control: one row, no source


# ─── 4. main is fail-open ─────────────────────────────────────

def test_main_prints_only_the_number(monkeypatch, capsys, grn):
    monkeypatch.setattr(grn, "read_goal",
                        lambda g, _source="": {"id": g, "recurring": True, "achievedCount": 4})
    assert grn.main(["--goal", "g-1-2", "--at", "draw"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "5\n" and cap.err == ""


def test_main_failed_read_prints_nothing_and_exits_zero(monkeypatch, capsys, grn):
    def boom(_g, _source=""):
        raise RuntimeError("daemon down")
    monkeypatch.setattr(grn, "read_goal", boom)
    assert grn.main(["--goal", "g-1-2", "--at", "close", "--status", "completed"]) == 0
    cap = capsys.readouterr()
    assert cap.out == ""                      # a caller exports nothing
    assert "goal-run-number" in cap.err and "daemon down" in cap.err


def test_main_unknown_number_prints_nothing_and_exits_zero(monkeypatch, capsys, grn):
    monkeypatch.setattr(grn, "read_goal", lambda g, _source="": {"id": g, "recurring": True})
    assert grn.main(["--goal", "g-1-2", "--at", "draw"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and "no run number" in cap.err


# ─── 5. --print-title (item 370) ──────────────────────────────

def test_print_title_prints_number_tab_title(monkeypatch, capsys, grn):
    monkeypatch.setattr(grn, "read_goal", lambda g, _source="": {
        "id": g, "recurring": True, "achievedCount": 4, "title": "Fix: the draw seam"})
    assert grn.main(["--goal", "g-1-2", "--at", "draw", "--print-title"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "5\tFix: the draw seam\n" and cap.err == ""


def test_without_print_title_the_output_is_the_number_alone(monkeypatch, capsys, grn):
    """Control: the close seam and every other caller see no change."""
    monkeypatch.setattr(grn, "read_goal",
                        lambda g, _source="": {"id": g, "title": "Fix: the draw seam"})
    assert grn.main(["--goal", "g-1-2", "--at", "close", "--status", "completed"]) == 0
    assert capsys.readouterr().out == "1\n"


def test_print_title_with_an_unknown_number_still_prints_the_title(monkeypatch, capsys, grn):
    monkeypatch.setattr(grn, "read_goal",
                        lambda g, _source="": {"id": g, "recurring": True, "title": "Audit: x"})
    assert grn.main(["--goal", "g-1-2", "--at", "draw", "--print-title"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "\tAudit: x\n" and "no run number" in cap.err


def test_print_title_failed_read_prints_nothing(monkeypatch, capsys, grn):
    def boom(_g, _source=""):
        raise RuntimeError("daemon down")
    monkeypatch.setattr(grn, "read_goal", boom)
    assert grn.main(["--goal", "g-1-2", "--at", "draw", "--print-title"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and "daemon down" in cap.err


@pytest.mark.parametrize("title,expected", [
    ("a\tb\nc\r\nd", "a b c d"),       # a TAB would split the line, a newline end it
    ("  spaced   out  ", "spaced out"),
    ("bell\x07here\x7f", "bell here"),
    (None, ""), (42, ""), ("", ""),
])
def test_one_line_title(grn, title, expected):
    assert grn.one_line_title({"title": title}) == expected


def test_one_line_title_of_a_record_without_a_title(grn):
    assert grn.one_line_title({"id": "g-1-1"}) == ""
    assert grn.one_line_title(None) == ""


def test_wrapper_is_executable_and_names_the_script():
    wrapper = SCRIPTS / "goal-run-number.sh"
    text = wrapper.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    assert 'goal-run-number.py" "$@"' in text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
