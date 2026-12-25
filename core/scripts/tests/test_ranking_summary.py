#!/usr/bin/env python3
"""Pins for the ranking summary a Body reads ahead of a list its harness may cut ().

THE DEFECT: a Body's harness keeps the first 2,000 characters of an output past its inline limit
and saves the rest to a file. A selector listing of 13 candidates runs about 33,000 characters, so
the 2,000 held 553 characters of warning lines and candidate 1, and a resident ranked from a list
it never saw (g-374-822 units 11 and 16; the limit and the preview are the ones g-353-13571 quotes).

THE CONTRACT PINNED HERE:
  1. The stage whose stdout the Body reads (goal-selector.sh alone, or the pace walk in the
     reducer's pipe) prints "[<stage>] N candidates; ranked list follows on stdout" and one
     "<rank> <goal_id> <score> <source>" line per candidate on STDERR, ahead of the list.
  2. It names at most 30 candidates in at most 1,000 characters, and says how many it left out.
  3. The rank is the place in the order printed, never a re-sort: index 0 is the scorer's pick
     and can score below index 1 (guard-5135).
  4. stdout is byte-identical to what it was. The golden file is the 13-row output of the
     selector's print as it was BEFORE this change.
  5. Behind 553 characters of warnings, the first 2,000 characters of the merged stream hold all
     13 ids in rank order, for the selector alone, the walk alone and the reducer's pipe.
  6. Advisory only: a non-list gets none, a failure costs one stderr line and never the pick, and
     pace_forecast still imports on the standard library alone.

Hermetic: the selector's scorer never runs. The pipe test drives the selector's print seam.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(SCRIPT_DIR))

import _ranking_summary as rs  # noqa: E402
import pace_forecast as pf  # noqa: E402
from test_goal_selector_top_brief import _emit  # noqa: E402  (gs._emit_select with both streams read)
from test_pace_forecast import DISARMED, _full, _run_walk  # noqa: E402

GOLDEN = SCRIPT_DIR / "fixtures" / "ranking-summary-13-candidates.json"
PACE_FORECAST = str(CORE_SCRIPTS / "pace_forecast.py")

# The 553 characters of "[storage-backend]" warning lines measured ahead of candidate 1 ().
WARNING_LINES = ("[storage-backend] " + "w" * 60 + "\n") * 7
INLINE_LIMIT = 30_000
PREVIEW_CHARS = 2_000


def _golden():
    text = GOLDEN.read_bytes().decode("utf-8")
    return text, json.loads(text)


def _short(n):
    return [{"goal_id": f"g-{900 + i}-01", "score": 10.0 - i / 100, "source": "world"}
            for i in range(n)]


_TIERS = tempfile.TemporaryDirectory(prefix="ranking-summary-")  # the selector will not import without a world and a seeded meta
(Path(_TIERS.name) / "goal-selection-strategy.yaml").write_text("weights: {}\n", encoding="utf-8")


def _env():
    """Without MIND_SID the walk writes no census, and with MIND_AGENT set it prints no banner."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_")}
    env.update(MIND_AGENT="alpha", STORAGE_BACKEND="local", PYTHONDONTWRITEBYTECODE="1",
               MIND_WORLD=_TIERS.name, MIND_META=_TIERS.name)
    return env


# --- 1. the formatter ---------------------------------------------------------------------------


def test_the_summary_lists_the_candidates_in_the_order_printed_and_never_re_sorts():
    _, rows = _golden()
    assert rows[0]["score"] < rows[1]["score"], "the fixture lost its hoisted index 0 (guard-5135)"
    lines = rs.format_ranking_summary("goal-selector", rows).splitlines()
    assert lines[0] == "[goal-selector] 13 candidates; ranked list follows on stdout"
    assert lines[1:] == [f"{i} {r['goal_id']} {r['score']:.2f} {r['source']}"
                         for i, r in enumerate(rows, 1)]
    assert lines[1] == "1 g-100-000 15.64 world", "the pick is rank 1 though it scores lowest"
    assert lines[6] == "6 g-105-005 17.51 cross-agent:bravo"


def test_an_empty_ranking_and_a_single_candidate():
    assert rs.format_ranking_summary("goal-selector", []) == (
        "[goal-selector] 0 candidates; ranked list follows on stdout\n")
    one = [{"goal_id": "g-1-01", "score": 3, "source": "agent"}]
    assert rs.format_ranking_summary("pace-walk", one) == (
        "[pace-walk] 1 candidates; ranked list follows on stdout\n1 g-1-01 3.00 agent\n")


@pytest.mark.parametrize("n, trailer", [
    (29, None), (30, None),
    (31, "... 1 more candidates, listed on stdout only"),
    (45, "... 15 more candidates, listed on stdout only")])
def test_the_summary_names_at_most_thirty_candidates_and_counts_the_rest(n, trailer):
    rows = _short(n)
    text = rs.format_ranking_summary("goal-selector", rows)
    lines = text.splitlines()
    shown = min(n, rs.MAX_ROWS)
    assert rs.MAX_ROWS == 30 and len(text) <= rs.MAX_CHARS
    assert lines[0] == f"[goal-selector] {n} candidates; ranked list follows on stdout"
    assert [ln.split()[1] for ln in lines[1:1 + shown]] == [r["goal_id"] for r in rows[:shown]]
    assert lines[1 + shown:] == ([trailer] if trailer else [])


def test_long_fields_hit_the_character_cap_and_the_trailer_counts_what_was_left_out():
    rows = [{"goal_id": "g-" + "9" * 60 + f"-{i}", "score": 12.5,
             "source": "cross-agent:" + "b" * 60} for i in range(30)]
    text = rs.format_ranking_summary("goal-selector", rows)
    lines = text.splitlines()
    shown = len(lines) - 2  # the header and the trailer
    assert rs.MAX_CHARS == 1_000 and len(text) <= rs.MAX_CHARS
    assert 0 < shown < 30, "the character cap, not the row cap, ended the list"
    assert lines[-1] == f"... {30 - shown} more candidates, listed on stdout only"
    assert [ln.split()[0] for ln in lines[1:-1]] == [str(k) for k in range(1, shown + 1)]
    assert lines[1].split()[1] == ("g-" + "9" * 60 + "-0")[:37] + "...", "a field is cut at 40"


def test_odd_rows_are_summarised_never_raised_and_a_newline_cannot_forge_a_line():
    rows = [{"goal_id": "g-1-01\nINJECTED 9 forged", "score": True, "source": None},
            {"score": "17.5"},
            "not a row",
            {"goal_id": "g-1-04", "score": 3, "source": "agent"}]
    lines = rs.format_ranking_summary("goal-selector", rows).splitlines()
    assert lines == ["[goal-selector] 4 candidates; ranked list follows on stdout",
                     "1 g-1-01 INJECTED 9 forged - -",
                     "2 - - -",
                     "3 - - -",
                     "4 g-1-04 3.00 agent"]


# --- 2. emitting it -----------------------------------------------------------------------------


def test_emit_writes_the_summary_to_stderr_and_nothing_to_stdout(capsys):
    _, rows = _golden()
    assert rs.emit_ranking_summary("goal-selector", rows) is True
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err == rs.format_ranking_summary("goal-selector", rows)


def test_a_report_that_is_not_a_list_gets_no_summary(capsys):
    assert rs.emit_ranking_summary("goal-selector", {"all_blocked": True}) is False
    cap = capsys.readouterr()
    assert (cap.out, cap.err) == ("", "")


def test_a_failure_costs_one_stderr_line_and_never_raises(capsys):
    class Unreadable(list):
        def __getitem__(self, key):
            raise RuntimeError("rows unreadable")

    assert rs.emit_ranking_summary("pace-walk", Unreadable([{"goal_id": "g-1-01"}])) is False
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err == "[pace-walk] WARNING: no ranking summary (RuntimeError: rows unreadable)\n"


def test_a_process_with_no_stderr_gets_nothing_and_stdout_stays_clean(monkeypatch, capsys):
    """print(file=None) writes to STDOUT, which would put a summary into the ranking itself."""
    monkeypatch.setattr(sys, "stderr", None)
    assert rs.emit_ranking_summary("goal-selector", _short(2)) is False
    assert capsys.readouterr().out == ""


def test_a_stream_that_cannot_be_written_is_survived():
    class Closed:
        def write(self, _text):
            raise OSError("closed")

        def flush(self):
            pass

    assert rs.emit_ranking_summary("goal-selector", _short(2), stream=Closed()) is False


# --- 3. the selector's print --------------------------------------------------------------------


def test_the_selectors_stdout_is_the_golden_bytes_and_its_stderr_is_the_summary():
    text, rows = _golden()
    assert len(text) > INLINE_LIMIT, "the fixture no longer passes the harness's inline limit"
    out, err = _emit(rows, None)
    assert out == text
    assert err == rs.format_ranking_summary("goal-selector", rows)


def test_the_brief_view_prints_no_summary():
    _, rows = _golden()
    _out, err = _emit(rows, 10)
    assert "showing 10 of 13" in err and "ranked list follows" not in err


# --- 4. the walk --------------------------------------------------------------------------------


def test_the_walk_summarises_on_stderr_and_passes_stdout_through_byte_for_byte():
    _, rows = _golden()
    raw = GOLDEN.read_bytes()
    run = subprocess.run([sys.executable, PACE_FORECAST, "walk"], input=raw, env=_env(),
                         capture_output=True, timeout=120)
    assert run.returncode == 0, run.stderr[-400:]
    assert run.stdout == raw
    assert rs.format_ranking_summary("pace-walk", rows) in run.stderr.decode("utf-8")


def test_a_yielding_walk_summarises_the_rows_it_keeps_ahead_of_its_forecast(
        tmp_path, monkeypatch, capsys):
    rows = [_full(0), _full(1, priority="MEDIUM"), _full(2), _full(3, skill="/reflect")]
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, json.dumps(rows, indent=2) + "\n")
    assert rc == 0 and [r["goal_id"] for r in json.loads(out)] == ["g-950-01", "g-950-03"]
    summary = ("[pace-walk] 2 candidates; ranked list follows on stdout\n"
               "1 g-950-01 - world\n2 g-950-03 - world\n")
    assert summary in err
    assert err.index(summary) < err.index("HIGH-goal pace forecast"), "the order goes first"


def test_a_ranking_left_wholly_to_faster_sessions_gets_no_summary_because_it_is_a_report(
        tmp_path, monkeypatch, capsys):
    rows = [_full(0), _full(1)]
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, json.dumps(rows, indent=2) + "\n")
    assert rc == 0 and json.loads(out)["all_blocked"] is True
    assert "ranked list follows" not in err
    rows.append(_full(2, priority="MEDIUM"))  # control: a row it may not judge keeps a list
    rc, out, err, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys,
                                 json.dumps(rows, indent=2) + "\n")
    assert [r["goal_id"] for r in json.loads(out)] == ["g-950-02"]
    assert "[pace-walk] 1 candidates; ranked list follows on stdout\n1 g-950-02 - world\n" in err


def test_a_selector_report_that_is_not_a_list_passes_through_with_no_summary(
        tmp_path, monkeypatch, capsys):
    raw = json.dumps({"all_blocked": True, "blocked_count": 2, "by_reason": {}}) + "\n"
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw)
    assert (rc, out) == (0, raw) and "ranked list follows" not in err


def test_a_failed_forecast_still_shows_the_order_of_every_row_before_its_warning(
        tmp_path, monkeypatch, capsys):
    rows = [_full(0), _full(1, priority="MEDIUM")]
    raw = json.dumps(rows, indent=2) + "\n"
    rc, out, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw)
    assert rc == 0 and out != raw, "control: this ranking yields its top"

    def boom(row):
        raise RuntimeError("eligibility unreadable")

    monkeypatch.setattr(pf, "_worker_word", boom)
    rc, out, err, doc, *_ = _run_walk(tmp_path / "again", monkeypatch, capsys, raw)
    assert (rc, out, doc) == (0, raw, None)
    summary = rs.format_ranking_summary("pace-walk", rows)
    warning = "[pace-walk] WARNING: the HIGH-goal pace forecast failed (RuntimeError"
    assert err.index(summary) < err.index(warning)


def test_a_helper_that_will_not_import_costs_one_warning_and_not_the_ranking(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "_ranking_summary", None)
    raw = json.dumps([_full(0, priority="MEDIUM"), _full(1)], indent=2) + "\n"
    rc, out, err, *_ = _run_walk(tmp_path, monkeypatch, capsys, raw, basis=DISARMED)
    assert (rc, out) == (0, raw)
    assert "[pace-walk] WARNING: no ranking summary (" in err and "ranked list follows" not in err


def test_the_walk_loads_the_helper_on_use_and_not_at_import():
    """The pin that the walk starts on the standard library alone names _ranking_summary; this is
    its control: the module is not loaded at import and is loaded the first time it is used."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import pace_forecast as pf; "
            "before = '_ranking_summary' in sys.modules; pf._announce_ranking([]); "
            "print(before, '_ranking_summary' in sys.modules)")
    run = subprocess.run([sys.executable, "-c", code, str(CORE_SCRIPTS)], env=_env(),
                         capture_output=True, text=True, timeout=60)
    assert (run.returncode, run.stdout.split()) == (0, ["False", "True"]), run.stderr[-400:]


# --- 5. what the Body sees: the first 2,000 characters of the merged stream ---------------------

_SELECTOR_DRIVER = """
import importlib, json, sys
sys.path.insert(0, sys.argv[1])
sys.stderr.write(sys.argv[3])
sys.stderr.flush()
gs = importlib.import_module("goal-selector")
gs._emit_select(json.load(open(sys.argv[2], encoding="utf-8")), None)
"""


def _preview(merged):
    """The harness keeps the first 2,000 characters, cut back to the end of a line."""
    cut = merged[:PREVIEW_CHARS]
    return cut[:cut.rindex("\n") + 1]


def _assert_the_preview_ranks_every_candidate(merged, rows):
    assert len(merged) > INLINE_LIMIT, f"the merged stream is {len(merged)} characters"
    preview = _preview(merged)
    json_start = merged.index("[\n  {")
    at = -1
    for row in rows:
        found = preview.find(row["goal_id"], at + 1)
        assert found > at, f"{row['goal_id']} is not in the preview, in rank order"
        assert found < json_start, f"{row['goal_id']} was read from the list, not the summary"
        at = found
    return preview


def _selector_cmd():
    return [sys.executable, "-c", _SELECTOR_DRIVER, str(CORE_SCRIPTS), str(GOLDEN), WARNING_LINES]


def test_the_selector_alone_shows_all_thirteen_candidates_in_its_preview():
    _, rows = _golden()
    run = subprocess.run(_selector_cmd(), env=_env(), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, timeout=180)
    assert run.returncode == 0
    merged = run.stdout.decode("utf-8")
    assert merged.startswith(WARNING_LINES) and len(WARNING_LINES) == 553
    preview = _assert_the_preview_ranks_every_candidate(merged, rows)
    assert "[goal-selector] 13 candidates; ranked list follows on stdout" in preview


def test_the_walk_alone_shows_all_thirteen_candidates_in_its_preview():
    _, rows = _golden()
    driver = ("import runpy, sys; sys.stderr.write(sys.argv[2]); sys.stderr.flush(); "
              "sys.argv = [sys.argv[1], 'walk']; runpy.run_path(sys.argv[0], run_name='__main__')")
    run = subprocess.run([sys.executable, "-c", driver, PACE_FORECAST, WARNING_LINES],
                         input=GOLDEN.read_bytes(), env=_env(), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, timeout=120)
    assert run.returncode == 0, run.stdout[-400:]
    merged = run.stdout.decode("utf-8")
    preview = _assert_the_preview_ranks_every_candidate(merged, rows)
    assert "[pace-walk] 13 candidates; ranked list follows on stdout" in preview


def test_the_reducers_pipe_shows_both_summaries_and_the_last_one_is_the_walks():
    """goal-selector.sh | pace_forecast.py walk, both stderr streams and the walk's stdout on one
    pipe, as a harness merges them. Both summaries fit behind the warnings, and the one nearest
    the list is the walk's, the order of the list that follows."""
    _, rows = _golden()
    read_end, write_end = os.pipe()
    os.write(write_end, WARNING_LINES.encode("utf-8"))
    first = subprocess.Popen(_selector_cmd()[:-1] + [""], env=_env(), stdout=subprocess.PIPE,
                             stderr=write_end)
    second = subprocess.Popen([sys.executable, PACE_FORECAST, "walk"], env=_env(),
                              stdin=first.stdout, stdout=write_end, stderr=write_end)
    first.stdout.close()
    os.close(write_end)
    chunks = []
    while True:
        chunk = os.read(read_end, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    os.close(read_end)
    assert (first.wait(timeout=60), second.wait(timeout=60)) == (0, 0)
    merged = b"".join(chunks).decode("utf-8")
    assert merged.startswith(WARNING_LINES)
    preview = _assert_the_preview_ranks_every_candidate(merged, rows)
    head_selector = "[goal-selector] 13 candidates; ranked list follows on stdout"
    head_walk = "[pace-walk] 13 candidates; ranked list follows on stdout"
    assert preview.index(head_selector) < preview.index(head_walk) < merged.index("[\n  {")
    assert merged.endswith(GOLDEN.read_bytes().decode("utf-8")), "the list itself is unchanged"
