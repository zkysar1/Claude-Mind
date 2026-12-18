"""goal-description-report: the measurement a description standard will rest on.

Appended notes are built with goal-field-append.py's own compose(), the writer
that puts them in descriptions, so the counter and the writer cannot drift
apart unseen. build_report() gets a fake queue reader; read_queue() is tested
against the daemon client's two answer shapes and its error.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_goal_description_report.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _bash_helpers import BASH  # noqa: E402  (never a bare "bash": guard-580@ayoai-mind)

WRAPPER = SCRIPTS_DIR / "goal-description-report.sh"


def _load():
    spec = importlib.util.spec_from_file_location(
        "goal_description_report", SCRIPTS_DIR / "goal-description-report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


R = _load()

TASK = ("Make the export retry a failed upload twice before it reports an error, "
        "because one dropped connection now fails the whole nightly run. Done when "
        "the retry test passes.")


def _with_notes(text, n):
    for i in range(n):
        text = R._gfa.compose(text, f"Re-checked: still failing (attempt {i}).",
                              f"recheck-{i}")
    return text


def _goal(gid, desc, *, status="pending", recurring=False,
          created="2026-12-01T00:00:00", origin=None, progress=None):
    goal = {"id": gid, "title": f"Goal {gid}", "status": status,
            "description": desc, "created_at": created}
    if recurring:
        goal["recurring"] = True
    if origin:
        goal["origin_signal"] = origin
    if progress is not None:
        goal["progress_note"] = progress
    return goal


def _reader(queues):
    def read(source):
        if source not in queues:
            return None, 0, "daemon not reachable"
        return queues[source], 1234, None
    return read


# --- one description ----------------------------------------------------------

@pytest.mark.parametrize("desc,expected", [
    ("", ["empty"]),
    ("  \n ", ["empty"]),
    ("Fix the export.", ["short"]),
    (TASK, []),
])
def test_basic_signals(desc, expected):
    assert R.signals_of(R.measure(desc)) == expected


def test_appended_notes_are_counted_from_the_writers_own_lines():
    m = R.measure(_with_notes(TASK, 3))
    assert m["appended_notes"] == 3
    assert R.signals_of(m) == ["appended-notes"]


def test_a_sentinel_quoted_inside_a_sentence_is_not_a_note():
    desc = TASK + " Notes end with an [appended:marker] line."
    assert R.measure(desc)["appended_notes"] == 0


def test_dated_lines_need_three_lines_that_start_with_a_date():
    two = TASK + "\n- 2026-12-01: tried the retry\n- 2026-12-02: tried again"
    assert "dated-lines" not in R.signals_of(R.measure(two))
    m = R.measure(two + "\n**2026-12-03** still failing")
    assert m["dated_lines"] == 3
    assert "dated-lines" in R.signals_of(m)


def test_a_date_inside_a_sentence_does_not_start_a_log_line():
    desc = (TASK + "\nThe run on 2026-12-01 failed.\nSo did the run on 2026-12-02."
            "\nIt failed again on 2026-12-03.")
    assert R.measure(desc)["dated_lines"] == 0


def test_a_rotated_field_is_judged_on_the_statement_after_the_notice():
    notice = (f"{R.ROTATE_NOTICE_HEAD} 2026-12-01T10:00:00: the 4 oldest non-pinned "
              "block(s) (40000 bytes) were moved to notes-archive.md to keep this "
              "field readable.")
    m = R.measure(notice + "\n\n" + TASK)
    assert m["rotated"] is True
    assert m["opening"].startswith("Make the export")
    assert R.signals_of(m) == ["rotated"]


def test_references_where_the_task_should_be():
    refs = ("g-115-123, g-115-124, PR #45, core/scripts/foo.py, core/scripts/bar.py, "
            "2026-12-01, deadbeef12: export retry. ")
    m = R.measure(refs + TASK)
    assert m["ref_share"] >= R.REF_SHARE
    assert "opens-with-refs" in R.signals_of(m)


def test_one_path_in_a_sentence_is_not_a_reference_opening():
    m = R.measure("Make core/scripts/export.py retry a failed upload twice before it "
                  "reports an error, because one dropped connection fails the run.")
    assert 0 < m["ref_share"] < R.REF_SHARE
    assert "opens-with-refs" not in R.signals_of(m)


# --- the report ---------------------------------------------------------------

def test_scope_leaves_out_closed_recurring_and_non_text_descriptions():
    asps = [{"id": "asp-001", "goals": [
        _goal("g-001-01", TASK),
        _goal("g-001-02", TASK, status="completed"),
        _goal("g-001-03", "", recurring=True),
        _goal("g-001-04", ["not", "text"]),
        _goal("g-001-05", "Fix it."),
    ]}]
    rep = R.build_report(["world"], reader=_reader({"world": asps}))
    assert rep["queues"]["world"] == {"read": True, "bytes": 1234,
                                      "aspirations": 1, "goals": 5}
    assert rep["in_scope"] == 2
    assert rep["left_out"] == {"closed": 1, "recurring": 1, "not_text": 1}
    assert rep["signals"]["short"]["goals"] == 1

    wide = R.build_report(["world"], all_statuses=True, include_recurring=True,
                          reader=_reader({"world": asps}))
    assert wide["in_scope"] == 4
    assert wide["signals"]["empty"]["goals"] == 1


def test_length_spread_and_longest():
    goals = [_goal(f"g-002-{i:02d}", "x" * n)
             for i, n in enumerate((100, 200, 300, 2500, 5000))]
    rep = R.build_report(["world"], reader=_reader(
        {"world": [{"id": "asp-002", "goals": goals}]}))
    ln = rep["length"]
    assert (ln["median"], ln["max"]) == (300, 5000)
    assert ln["over"]["2000"] == {"goals": 2, "pct": 40.0}
    assert ln["over"]["4000"]["goals"] == 1
    assert ln["over"]["16000"]["goals"] == 0
    assert [s["length"] for s in rep["longest"]] == [5000, 2500, 300, 200, 100]


def test_signal_origins_progress_note_and_newest_samples():
    goals = [
        _goal("g-003-01", _with_notes(TASK, 1), created="2026-11-01T00:00:00",
              origin="blocker:export"),
        _goal("g-003-02", _with_notes(TASK, 2), created="2026-12-05T00:00:00",
              origin="blocker:upload", progress="Tried twice."),
        _goal("g-003-03", _with_notes(TASK, 1), created="2026-12-01T00:00:00"),
        _goal("g-003-04", TASK, created="2026-12-09T00:00:00"),
    ]
    rep = R.build_report(["world"], samples=2, reader=_reader(
        {"world": [{"id": "asp-003", "goals": goals}]}))
    sig = rep["signals"]["appended-notes"]
    assert sig["goals"] == 3
    assert sig["with_progress_note"] == 1
    assert sig["origins"] == {"blocker": 2, "(none)": 1}
    assert [s["goal_id"] for s in rep["samples"]["appended-notes"]] == [
        "g-003-02", "g-003-03"]
    assert rep["progress_note_set"] == 1
    assert "empty" not in rep["samples"]


# --- reading the queues -------------------------------------------------------

def test_read_queue_asks_for_active_aspirations_and_takes_both_answer_shapes(monkeypatch):
    asps = [{"id": "asp-004", "goals": [_goal("g-004-01", TASK)]}]
    calls = []

    def read(**kw):
        calls.append(kw)
        return json.dumps(asps)
    monkeypatch.setattr(R._rt, "aspirations_read", read)
    got, nbytes, err = R.read_queue("world")
    assert (got, err) == (asps, None) and nbytes > 0
    assert calls == [{"source": "world", "active": True}]

    monkeypatch.setattr(R._rt, "aspirations_read",
                        lambda **kw: json.dumps({"aspirations": asps}))
    assert R.read_queue("world")[0] == asps


def test_read_queue_reports_an_unreachable_daemon_as_unread(monkeypatch):
    def boom(**kw):
        raise R._rt.RtError("daemon not reachable: no daemon.port")
    monkeypatch.setattr(R._rt, "aspirations_read", boom)
    assert R.read_queue("agent") == (None, 0, "daemon not reachable: no daemon.port")


def test_main_reports_what_it_read_and_exits_3_when_a_queue_is_unread(monkeypatch, capsys):
    asps = [{"id": "asp-005", "goals": [_goal("g-005-01", TASK),
                                        _goal("g-005-02", _with_notes(TASK, 1))]}]

    def read(source, active=False, **kw):
        if source == "agent":
            raise R._rt.RtError("X-Mind-Agent header required for source=agent",
                                status=400)
        return json.dumps(asps)
    monkeypatch.setattr(R._rt, "aspirations_read", read)

    assert R.main(["--json"]) == R.EXIT_UNREADABLE
    out, err = capsys.readouterr()
    rep = json.loads(out)
    assert rep["queues"]["world"]["read"] is True
    assert rep["queues"]["agent"] == {
        "read": False, "error": "X-Mind-Agent header required for source=agent"}
    assert rep["in_scope"] == 2
    assert "could not read: agent" in err

    assert R.main(["--source", "world"]) == 0
    out = capsys.readouterr().out
    assert "Goal descriptions: open goals of active aspirations" in out
    assert "g-005-02" in out


def test_wrapper_runs(tmp_path):
    # The script refuses to start without a world root, so give the child one.
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    env = dict(os.environ, STORAGE_BACKEND="local", MIND_WORLD=str(world),
               MIND_META=str(meta))
    proc = subprocess.run([BASH, str(WRAPPER), "--help"], capture_output=True,
                          text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "--include-recurring" in proc.stdout
