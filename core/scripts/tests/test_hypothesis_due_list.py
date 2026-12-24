"""hypothesis-due-list: /review-hypotheses Mode 1's due list, census and time filter.

Every test builds records in memory or a tmp pipeline file, so none reads the
live pipeline or writes anything.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "hypothesis-due-list.py"
CMD_SH = SCRIPTS / "hypothesis-due-list.sh"
RESOLVE = REPO / "core" / "config" / "review-hypotheses-modes" / "resolve.md"

spec = importlib.util.spec_from_file_location("hypothesis_due_list", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

TODAY = date(2026, 12, 19)
NOW = datetime(2026, 12, 19, 15, 0, 0)


def h(hid, stage="active", horizon="short", **kw):
    return {"id": hid, "stage": stage, "horizon": horizon, **kw}


def ids(rows):
    return [r["id"] for r in rows]


def test_threshold_today_is_due_and_a_later_day_is_skipped():
    recs = [h("today", resolves_no_earlier_than="2026-12-19"),
            h("today-late", resolves_no_earlier_than="2026-12-19T23:00:00"),
            h("tomorrow", resolves_no_earlier_than="2026-12-20")]
    r = m.due_list(recs, TODAY, NOW)
    assert ids(r["due"]) == ["today", "today-late"]
    assert ids(r["skipped_not_due"]) == ["tomorrow"]


def test_session_end_is_always_due_and_a_session_date_is_a_threshold():
    recs = [h("se", horizon="session", resolves_by="session_end"),
            h("sd", horizon="session", resolves_by="2026-12-21")]
    r = m.due_list(recs, TODAY, NOW)
    assert ids(r["due"]) == ["se"] and r["due"][0]["threshold"] == "session_end"
    assert ids(r["skipped_not_due"]) == ["sd"]


def test_legacy_end_date_plus_12h_and_no_date_info():
    recs = [h("end-ok", end_date="2026-12-18T10:00:00"),
            h("end-rolls", end_date="2026-12-19T13:00:00"),
            h("src-end", source_data={"end_date": "2026-12-25"}),
            h("none")]
    r = m.due_list(recs, TODAY, NOW)
    assert set(ids(r["due"])) == {"end-ok", "none"}
    assert set(ids(r["skipped_not_due"])) == {"end-rolls", "src-end"}


def test_micro_and_other_stages_are_dropped_and_measurement_pending_kept():
    recs = [h("mic", horizon="micro"), h("disc", stage="discovered"),
            h("mp", stage="measurement-pending"), h("res", stage="resolved")]
    r = m.due_list(recs, TODAY, NOW)
    assert r["dropped_micro"] == 1 and ids(r["due"]) == ["mp"]
    assert r["census"]["active_total"] == 1


def test_census_counts_and_shared_predicate():
    recs = [h("a", resolves_no_earlier_than="2026-12-01", resolves_by="2026-12-18"),
            h("b", resolves_no_earlier_than="2026-12-10", resolves_by="2026-12-19T00:00:00"),
            h("c", resolves_no_earlier_than="2026-12-30", resolves_by="2026-12-01T09:00:00"),
            h("d", resolves_by="2026-12-20T09:00:00")]
    r = m.due_list(recs, TODAY, NOW)
    # b's midnight resolves_by is its END of day: not past (the SHARED PREDICATE)
    assert r["census"] == {"active_total": 4, "arrived": 3, "past_resolves_by": 2}
    assert [x["past_resolves_by"] for x in r["due"]] == [True, False, False]
    # d resolves within 48 h
    assert [x["id"] for x in r["due"] if x["resolving_soon"]] == ["d"]


def test_resolves_by_date_is_the_one_parse_behind_the_shared_predicate():
    # hypothesis-resolve-move.py --expire refuses on None, so None must mean "no date".
    assert m.resolves_by_date({"resolves_by": "2026-12-19T00:00:00"}) == date(2026, 12, 19)
    assert m.resolves_by_date({"resolves_by": "2026-12-18"}) == date(2026, 12, 18)
    for rb in (None, "", "session_end", "2026-13-01"):
        assert m.resolves_by_date({"resolves_by": rb}) is None, rb
        assert m.past_resolves_by({"resolves_by": rb}, TODAY) is False
    assert m.resolves_by_date({}) is None
    assert [m.past_resolves_by({"resolves_by": rb}, TODAY) for rb in
            ("2026-12-18T23:59:59", "2026-12-19", "2026-12-19T00:00:00", "2026-12-19T23:00:00")] \
        == [True, False, False, False]


def test_due_list_is_sorted_soonest_first():
    recs = [h("z", resolves_no_earlier_than="2026-12-15"), h("legacy", end_date="2026-12-01"),
            h("y", resolves_no_earlier_than="2026-12-02")]
    assert ids(m.due_list(recs, TODAY, NOW)["due"]) == ["y", "z", "legacy"]


def test_hypothesis_flag_bypasses_the_filter_but_keeps_the_census():
    recs = [h("later", resolves_no_earlier_than="2027-01-10"), h("now")]
    r = m.due_list(recs, TODAY, NOW, hypothesis="later")
    assert ids(r["due"]) == ["later"] and r["skipped_not_due"] == []
    assert r["census"]["arrived"] == 1


def test_read_records_refuses_missing_or_empty_files(tmp_path):
    with pytest.raises(m.Unreadable):
        m.read_records(tmp_path / "missing.jsonl")
    empty = tmp_path / "p.jsonl"
    empty.write_text("\n\nnot json\n")
    with pytest.raises(m.Unreadable):
        m.read_records(empty)
    ok = tmp_path / "q.jsonl"
    ok.write_text(json.dumps(h("x")) + "\nbad\n" + json.dumps(h("y")) + "\n")
    assert ids(m.read_records(ok)) == ["x", "y"]


@pytest.mark.parametrize("counts,answers", [
    ({"discovered": 0, "active": 0, "measurement-pending": 0, "resolved": 0, "archived": 0}, True),
    ({"discovered": 0, "active": 0, "measurement-pending": 0, "resolved": 0, "archived": 7}, True),
    ({"discovered": 0, "active": 3, "measurement-pending": 0, "resolved": 0, "archived": 0}, False),
    ({"active": 0, "measurement-pending": 0}, False),   # counts that lack a stage prove nothing
    (None, False),                                      # no counts file
])
def test_a_blank_pipeline_is_an_answer_only_where_the_stored_counts_agree(tmp_path, counts, answers):
    blank = tmp_path / "pipeline.jsonl"
    blank.write_text("\n")
    if counts is not None:
        (tmp_path / "pipeline-meta.json").write_text(json.dumps({"stage_counts": counts}))
    if answers:
        assert m.read_records(blank) == []
        lines = m.render(m.due_list([], TODAY, NOW)).splitlines()
        assert lines[0] == "active total: 0" and lines[-1] == "skipped_not_due: 0"
        blank.write_text("not json\n")                  # a garbled line is a failed read all the same
    with pytest.raises(m.Unreadable):
        m.read_records(blank)


def test_render_prints_three_census_lines_then_due_and_skip_count():
    r = m.due_list([h("a", resolves_by="2026-12-01"), h("b", resolves_no_earlier_than="2027-01-01")],
                   TODAY, NOW)
    lines = m.render(r).splitlines()
    assert lines[:3] == ["active total: 2", "resolves_no_earlier_than arrived: 1", "past resolves_by: 1"]
    assert lines[3].startswith("due a [active, short]") and "PAST_RESOLVES_BY" in lines[3]
    assert lines[-1] == "skipped_not_due: 1"


def test_wrapper_help_runs_without_a_world():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--hypothesis" in proc.stdout
    assert m.main(["--today", "19-12-2026"]) == 2


def test_resolve_md_calls_the_script_and_keeps_the_rules():
    text = RESOLVE.read_text(encoding="utf-8")
    step1 = text[text.index("### Step 1: Load Hypotheses to Check"):text.index("### Step 1.5")]
    assert "bash core/scripts/hypothesis-due-list.sh" in step1
    assert "g-115-13478" in step1 and "CANDIDATE SET" in step1
    assert "pipeline-read.sh --stage active" not in step1
    item0 = text[text.index("0. Resolution time filter"):text.index("1. Check resolution date")]
    assert "session_end" in item0 and "end_date + 12 hours" in item0
    assert "current_time = current date and time (ET)" not in text
