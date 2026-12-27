"""Tests for felt-sense-window.py (felt-sense Lane 7's window count)."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "felt-sense-window.py"
WRAPPER = ROOT / "core" / "scripts" / "felt-sense-window.sh"
SKILL = ROOT / ".claude" / "skills" / "felt-sense-checkin" / "SKILL.md"

spec = importlib.util.spec_from_file_location("felt_sense_window", SCRIPT)
fsw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fsw)


def row(gid, asp, ts, recurring=False, work_class="framework"):
    return {"goal_id": gid, "aspiration_id": asp, "recurring": recurring,
            "work_class": work_class, "_item_ts": ts}


def ts(minute):
    return f"2026-12-18T10:{minute:02d}:00"


def reader_for(slots):
    def reader(name):
        value = slots.get(name)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, str) else json.dumps(value)
    return reader


def test_keeps_rows_after_the_stamp_and_tallies_by_aspiration():
    rows = [row("g1", "asp-1", ts(1)), row("g2", "asp-2", ts(5)),
            row("g3", "asp-1", ts(6)), row("g4", "asp-2", ts(7))]
    w = fsw.window(rows, {"timestamp": ts(2), "goals_count_at_last_fire": 10})
    assert w["closes"] == 3
    assert w["by_aspiration"][0] == {"key": "asp-2", "closes": 2, "share": 0.667}
    assert w["since"] == ts(2)
    assert w["cut_at_session_start"] is False


def test_tail_run_and_longest_run_differ_when_the_perceived_run_is_short():
    rows = ([row(f"a{i}", "asp-1", ts(i)) for i in range(1, 6)]
            + [row("b1", "asp-2", ts(10))]
            + [row(f"c{i}", "asp-3", ts(20 + i)) for i in range(3)])
    w = fsw.window(rows, None)
    assert w["tail_run"] == {"aspiration_id": "asp-3", "closes": 3}
    assert w["longest_run"] == {"aspiration_id": "asp-1", "closes": 5}


def test_recurring_closes_count_twice_and_distinct_goals_once():
    rows = [row("r", "asp-1", ts(1), recurring=True), row("r", "asp-1", ts(2), recurring=True),
            row("x", "asp-2", ts(3))]
    w = fsw.window(rows, None)
    assert w["closes"] == 3
    assert w["distinct_goals"] == 2
    assert w["recurring_closes"] == 2


def test_rows_are_ordered_by_timestamp_not_list_order():
    rows = [row("late", "asp-9", ts(30)), row("early", "asp-1", ts(1)), row("mid", "asp-1", ts(2))]
    w = fsw.window(rows, None)
    assert w["tail_run"] == {"aspiration_id": "asp-9", "closes": 1}
    assert w["longest_run"] == {"aspiration_id": "asp-1", "closes": 2}


def test_stamp_older_than_the_session_list_is_reported_as_cut():
    rows = [row("g1", "asp-1", ts(10))]
    w = fsw.window(rows, {"timestamp": "2026-12-17T00:00:00"})
    assert w["closes"] == 1
    assert w["cut_at_session_start"] is True
    assert w["oldest_row"] == ts(10)


def test_legacy_string_stamp_and_unreadable_stamp():
    rows = [row("g1", "asp-1", ts(1)), row("g2", "asp-1", ts(5))]
    assert fsw.window(rows, ts(3))["closes"] == 1
    bad = fsw.window(rows, {"timestamp": "yesterday"})
    assert bad["closes"] == 2
    assert bad["stamp_unreadable"] is True
    assert bad["since"] is None


def test_rows_without_timestamp_are_left_out_and_counted():
    rows = [row("g1", "asp-1", ts(1)), {"goal_id": "g2", "aspiration_id": "asp-1"}, "junk",
            row("g3", None, ts(4), work_class=None)]
    w = fsw.window(rows, None)
    assert w["closes"] == 2
    assert w["rows_without_timestamp"] == 2
    assert w["session_rows"] == 4
    assert {i["key"] for i in w["by_aspiration"]} == {"asp-1", "(none)"}
    assert {i["key"] for i in w["by_work_class"]} == {"framework", "(none)"}


def test_mixed_timestamp_forms_compare_as_utc():
    rows = [row("z", "asp-1", "2026-12-18T10:05:00Z"), row("o", "asp-2", "2026-12-18T12:01:00+02:00")]
    w = fsw.window(rows, {"timestamp": "2026-12-18T10:02:00"})
    assert w["closes"] == 1
    assert w["by_aspiration"][0]["key"] == "asp-1"


def test_empty_window():
    w = fsw.window([], None)
    assert w["closes"] == 0
    assert w["tail_run"] == {"aspiration_id": None, "closes": 0}
    assert "0 closes" in fsw.render_text(w)


def test_main_reads_both_slots_and_prints(capsys):
    slots = {"goals_completed_this_session": [row("g1", "asp-1", ts(5)), row("g2", "asp-1", ts(6))],
             "last_felt_sense_checkin": {"timestamp": ts(1), "goals_count_at_last_fire": 4}}
    assert fsw.main([], reader=reader_for(slots)) == 0
    out = capsys.readouterr().out
    assert "2 closes since " + ts(1) in out
    assert "run at the tail: 2 x asp-1" in out
    assert fsw.main(["--json"], reader=reader_for(slots)) == 0
    assert json.loads(capsys.readouterr().out)["closes"] == 2


def test_main_missing_slots_read_as_empty_window(capsys):
    assert fsw.main(["--json"], reader=reader_for({})) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["closes"] == 0 and payload["since"] is None


def test_main_unreadable_slot_exits_2(capsys):
    slots = {"goals_completed_this_session": fsw.ReadError("goals_completed_this_session: down"),
             "last_felt_sense_checkin": None}
    assert fsw.main([], reader=reader_for(slots)) == 2
    assert "could not read" in capsys.readouterr().err
    assert fsw.main([], reader=reader_for({"goals_completed_this_session": "{not json"})) == 2
    assert "not JSON" in capsys.readouterr().err
    assert fsw.main([], reader=reader_for({"goals_completed_this_session": {"a": 1}})) == 2
    assert "not a list" in capsys.readouterr().err


def test_wrapper_execs_the_script():
    assert os.access(WRAPPER, os.X_OK)
    body = WRAPPER.read_text(encoding="utf-8")
    assert 'felt-sense-window.py" "$@"' in body
    assert subprocess.run([BASH, "-n", WRAPPER.as_posix()], capture_output=True, timeout=30).returncode == 0


def test_skill_lane_7_calls_the_script_and_keeps_the_directive_lane_rider():
    lane = SKILL.read_text(encoding="utf-8").split("## Phase 7")[1].split("## Phase 8")[0]
    assert "felt-sense-window.sh" in lane
    assert "wm-read.sh goals_completed_this_session" not in lane
    for kept in ("counted_goals_this_session", "rb-12619", "rb-3517",
                 "directive-lane-share.py", "guard-1944", "guard-2692"):
        assert kept in lane, kept


def test_directive_lane_riders_load_on_demand():
    # LLM-reduction item 488: riders (a)-(c) and the 2026-07-28 alpha / "Sibling precedent"
    # paragraphs moved verbatim to core/config/felt-sense-directive-lane.md; Phase 7 keeps a
    # one-paragraph pointer that names all three riders, and the direction-of-error line.
    lane = SKILL.read_text(encoding="utf-8").split("## Phase 7")[1].split("## Phase 8")[0]
    flat = " ".join(lane.split())
    assert "Before reporting that number, Read `core/config/felt-sense-directive-lane.md`" in flat
    for kept in ("guard-1944", "guard-2692", "`lane_source`", "`--series`", "`ordering_ok` boolean",
                 "treat that direction as the tell, not as evidence of rigor."):
        assert kept in flat, kept
    ref_path = ROOT / "core" / "config" / "felt-sense-directive-lane.md"
    ref = ref_path.read_text(encoding="utf-8")
    first = ref.splitlines()[0]
    assert first.startswith("<!-- felt-sense directive-lane riders:") and first.endswith("-->")
    for moved in ("Two non-negotiable riders.", "LEGACY_LANE", "6.4pp swing", "**19.1% (38/199)**",
                  "`ordering_ok` is a NARROW predicate", "(my 48h: infra 41 vs 30)",
                  "Measured 2026-07-28 (alpha): a Lane 7 finding", "Sibling precedent:", "(g-335-315)."):
        assert moved in ref, f"felt-sense-directive-lane.md lost {moved!r}"
        assert moved not in lane, f"{moved!r} is back in Phase 7"
