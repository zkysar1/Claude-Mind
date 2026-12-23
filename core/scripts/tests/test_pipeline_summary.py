"""pipeline-summary.py: boot Step 4's stage, active and 48-hour tables."""
import datetime as dt
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("pipeline_summary", HERE.parent / "pipeline-summary.py")
ps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ps)

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)
SKILL = HERE.parents[2] / ".claude" / "skills" / "boot" / "SKILL.md"


def _rec(i, stage, formed="2026-12-01", resolves=None):
    return {"id": "h-%d" % i, "title": "t%d" % i, "stage": stage, "position": "YES",
            "confidence": 0.7, "type": "calibration", "formed_date": formed,
            "resolves_by": resolves}


def _runner(by_stage, fail=None):
    calls = []

    def run(cmd):
        calls.append(cmd)
        s = cmd[cmd.index("--stage") + 1]
        if s == fail:
            return 1, "", "daemon down"
        return 0, json.dumps(by_stage.get(s, [])), ""
    run.calls = calls
    return run


def test_stage_table_follows_the_real_stages():
    r = ps.collect(NOW, run=_runner({}))
    assert [s["stage"] for s in r["stages"]] == [
        "discovered", "active", "measurement-pending", "resolved", "archived"]
    assert "evaluating" not in json.dumps(r).lower()


def test_counts_and_oldest_per_stage():
    data = {"discovered": [_rec(1, "discovered", "2026-11-03"), _rec(2, "discovered", "2026-10-09T08:00:00")],
            "resolved": [_rec(3, "resolved", "not a date")]}
    r = ps.collect(NOW, run=_runner(data))
    rows = {s["stage"]: s for s in r["stages"]}
    assert rows["discovered"]["count"] == 2 and rows["discovered"]["oldest"] == "2026-10-09T08:00:00"
    assert rows["resolved"]["count"] == 1 and rows["resolved"]["oldest"] is None
    assert rows["active"]["count"] == 0 and rows["active"]["oldest"] is None


def test_live_rows_sorted_by_deadline_with_overdue_and_none():
    data = {"active": [_rec(1, "active", resolves="2026-12-25"), _rec(2, "active"),
                       _rec(3, "active", resolves="2026-12-17T12:00:00")],
            "measurement-pending": [_rec(4, "measurement-pending", resolves="2026-12-19T06:00:00")]}
    r = ps.collect(NOW, run=_runner(data))
    assert [x["id"] for x in r["live"]] == ["h-3", "h-4", "h-1", "h-2"]
    hours = {x["id"]: x["hours_left"] for x in r["live"]}
    assert hours["h-3"] == -24.0 and hours["h-4"] == 18.0 and hours["h-2"] is None
    assert [x["id"] for x in r["due_48h"]] == ["h-3", "h-4"]


def test_bare_date_counts_as_end_of_day():
    data = {"active": [_rec(1, "active", resolves="2026-12-18")]}
    r = ps.collect(NOW, run=_runner(data))
    assert r["live"][0]["hours_left"] == 12.0 and r["due_48h"][0]["id"] == "h-1"


def test_reads_every_stage_and_unreadable_exits_2(capsys):
    run = _runner({})
    ps.collect(NOW, run=run)
    assert [c[c.index("--stage") + 1] for c in run.calls] == list(ps.STAGES)
    rc = ps.main(["--json", "--now", "2026-12-18T12:00:00"], run=_runner({}, fail="active"))
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["status"] == "unreadable" and "--stage active" in out["error"]


def test_text_render_lists_overdue_first():
    data = {"active": [_rec(1, "active", resolves="2026-12-17T12:00:00")]}
    text = ps.render(ps.collect(NOW, run=_runner(data)))
    assert "| measurement-pending | 0 | - |" in text
    assert "overdue 24.0h" in text and "Resolving Within 48 Hours" in text


def test_boot_skill_calls_the_script_and_drops_retired_stage():
    s = SKILL.read_text()
    step4 = s[s.index("## Step 4: Pipeline Summary"):s.index("## Step 5:")]
    assert "pipeline-summary.sh" in step4 and "Evaluating" not in step4
