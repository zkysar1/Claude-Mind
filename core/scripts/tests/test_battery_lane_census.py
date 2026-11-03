"""Tests for battery-lane-census.py ().

The census judges the deferrable battery's start rules from its own drop log. These pin what
makes a verdict mean something: which lanes count as quick, which rows are the rotation's to
answer for, what a deadline kill beside a drop is, and that a `consecutive` count is recomputed
the way the battery counts it (a count can be present and wrong).
"""

import importlib.util
import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent


def _load(stem, filename):
    spec = importlib.util.spec_from_file_location(stem, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


census = _load("battery_lane_census", "battery-lane-census.py")
battery = _load("precheck_deferrable_battery_for_census", "precheck-deferrable-battery.py")

# A ten-lane registry: 90% of it is nine lanes, so a row accounting for fewer is partial.
EST = {"reclaim-defer-audit": 3, "reclaim-user-participant-audit": 3, "human-blocked-defer-join": 3,
       "quick-a": 3, "quick-b": 2, "quick-c": 1, "mid": 12, "slow-a": 55, "slow-b": 70, "quick-d": 3}
RECLAIM = census.RECLAIM_LANES
_ts = itertools.count(1)


def _drop(name, n=1):
    reason = "over budget (100s) — not started: est_s 3s exceeds the 2s left"
    if n > 1:
        reason += "; dropped %d runs in a row" % n
    return {"name": name, "phase": "0.5k", "reason": reason, "consecutive": n}


def _row(drops=(), kills=(), meter=(), other_blind=(), lane_ms=True, mode="apply", executed=None):
    """One end row. `drops` is names or (name, consecutive); every lane not named ran clean."""
    drops = [(d, 1) if isinstance(d, str) else d for d in drops]
    gone = {n for n, _ in drops} | set(kills) | set(meter) | set(other_blind)
    ran = [n for n in EST if n not in gone] if executed is None else list(executed)
    n = next(_ts)
    row = {"ts": n, "event": census.END_EVENT, "checked_at": "2026-11-01T00:%02d:00" % n, "mode": mode,
           "executed": ran, "dropped": [_drop(a, c) for a, c in drops] + [
               {"name": m, "phase": "0.5k", "reason": "budget meter returned drop"} for m in meter],
           "blind": [{"name": k, "phase": "0.5k", "reason": "%s.py: timeout after 9s" % k} for k in kills] + [
               {"name": o, "phase": "0.5k", "reason": "%s.py: unparseable JSON" % o} for o in other_blind],
           "held": []}
    if lane_ms:
        row["lane_ms"] = {x: 1000 for x in ran}
        row["lane_ms"].update({k: 9000 for k in kills})
    return row


def _facts(**kw):
    f = census.row_facts(_row(**kw), EST)
    f["class"] = census.classify(f, len(EST))
    return f


def _log(rows):
    return "\n".join(json.dumps(r) for r in rows) + "\n"


# --- the registry the census reads --------------------------------------------------------

def test_the_lane_table_and_window_come_from_the_battery_module():
    est, window = census.load_battery_contract()
    assert est == {l["name"]: l["est_s"] for l in battery.LANES}
    assert window == battery._ROTATION_ROWS
    assert sum(1 for v in est.values() if v <= census.QUICK_MAX_EST_S) > 0


def test_the_named_reclaim_lanes_exist_in_the_registry():
    est, _ = census.load_battery_contract()
    assert [n for n in census.RECLAIM_LANES if n not in est] == []


# --- one row ------------------------------------------------------------------------------

def test_a_quick_lane_is_one_whose_est_s_is_at_most_three():
    f = census.row_facts(_row(drops=["quick-a", "mid", "slow-a"]), EST)
    assert f["quick"] == ["quick-a"] and f["over_budget"] == 3
    edge = census.row_facts({"dropped": [_drop("four"), _drop("three")]}, {"four": 4, "three": 3})
    assert edge["quick"] == ["three"]


def test_a_meter_drop_is_not_an_over_budget_drop():
    f = census.row_facts(_row(meter=["quick-a"], drops=["quick-b"]), EST)
    assert (f["over_budget"], f["meter_dropped"], f["quick"]) == (1, 1, ["quick-b"])


def test_only_a_deadline_kill_counts_as_killed():
    f = census.row_facts(_row(kills=["slow-a"], other_blind=["mid"]), EST)
    assert f["killed"] == ["slow-a"]


def test_a_drop_of_a_lane_the_registry_lacks_is_listed_and_never_quick():
    f = census.row_facts({"dropped": [_drop("retired-lane")]}, EST)
    assert f["unknown_lanes"] == ["retired-lane"] and f["quick"] == []


@pytest.mark.parametrize("consecutive, suffix, defective", [
    (1, "", False),
    (3, "; dropped 3 runs in a row", False),
    (3, "", True),
    (3, "; dropped 2 runs in a row", True),
    (None, "", True),
    (0, "", True),
    (True, "", True),
    ("3", "; dropped 3 runs in a row", True),
])
def test_a_consecutive_count_must_be_a_real_count_the_reason_repeats(consecutive, suffix, defective):
    d = {"name": "quick-a", "phase": "p", "reason": "over budget (100s) — not started" + suffix}
    if consecutive is not None:
        d["consecutive"] = consecutive
    assert bool(census.row_facts({"dropped": [d]}, EST)["consecutive_defects"]) is defective


def test_a_row_is_partial_meter_bound_or_budget_bound():
    size = len(EST)
    assert census.classify(census.row_facts(_row(drops=["quick-a"]), EST), size) == "budget-bound"
    assert census.classify(census.row_facts(_row(executed=list(EST)[:9]), EST), size) == "budget-bound"
    assert census.classify(census.row_facts(_row(executed=list(EST)[:8]), EST), size) == "partial"
    five = ["mid", "slow-a", "slow-b", "quick-a", "quick-b"]
    assert census.classify(census.row_facts(_row(meter=five), EST), size) == "meter-bound"
    assert census.classify(census.row_facts(_row(meter=five[:4]), EST), size) == "budget-bound"


# --- a window of rows ---------------------------------------------------------------------

def _window(*specials):
    rows = [_facts() for _ in range(6 - len(specials))] + [_facts(**kw) for kw in specials]
    return census.judge_window(rows, 6)


def test_outcome_1_allows_one_row_with_a_quick_drop_and_not_two():
    assert _window({"drops": ["quick-a"]})["outcome1"] is True
    assert _window({"drops": ["quick-a"]}, {"drops": ["quick-b"]})["outcome1"] is False


def test_outcome_1_needs_each_reclaim_lane_in_five_of_six_rows():
    one = {"meter": ["reclaim-defer-audit"]}
    assert _window(one)["outcome1"] is True
    assert _window(one, one)["outcome1"] is False
    w = _window(one, one)
    assert w["reclaim_ran"]["reclaim-defer-audit"] == 4
    assert w["reclaim_ran"]["human-blocked-defer-join"] == 6


def test_outcome_2_fails_on_a_kill_beside_a_drop_and_not_on_either_alone():
    assert _window({"kills": ["slow-a"], "drops": ["quick-a"]})["outcome2"] is False
    assert _window({"kills": ["slow-a"]})["outcome2"] is True
    assert _window({"drops": ["quick-a"]})["outcome2"] is True


def test_outcome_2_fails_on_a_malformed_consecutive_count():
    bad = _row(drops=["quick-a"])
    bad["dropped"][0].pop("consecutive")
    rows = [census.row_facts(bad, EST)] + [_facts() for _ in range(5)]
    w = census.judge_window(rows, 6)
    assert w["outcome2"] is False and w["consecutive_defect_rows"] == 1


def test_a_window_with_fewer_rows_than_asked_is_undecided():
    w = census.judge_window([_facts() for _ in range(5)], 6)
    assert w["decided"] is False
    assert "UNDECIDED" in census._verdict(w)


# --- the consecutive recompute ------------------------------------------------------------

def test_a_streak_counts_runs_in_a_row_and_a_run_that_ran_the_lane_ends_it():
    ends = [_row(drops=[("quick-a", 1)]), _row(drops=[("quick-a", 2)]), _row(drops=[("quick-a", 3)]),
            _row(),  # quick-a ran
            _row(drops=[("quick-a", 1)])]
    assert census.recompute_consecutive(ends, 24) == (4, [])


def test_a_lane_that_went_blind_also_ends_its_streak():
    ends = [_row(drops=[("quick-a", 1)]), _row(kills=["quick-a"]), _row(drops=[("quick-a", 1)])]
    assert census.recompute_consecutive(ends, 24) == (2, [])


def test_a_run_that_says_nothing_about_the_lane_is_stepped_over_whatever_its_mode():
    only = _row(mode="dry", executed=["mid"])
    ends = [_row(drops=[("quick-a", 1)]), only, _row(drops=[("quick-a", 2)])]
    assert census.recompute_consecutive(ends, 24) == (2, [])
    dry_drop = [_row(mode="dry", drops=[("quick-a", 1)]), _row(drops=[("quick-a", 2)])]
    # both rows carry lane_ms so both are checked, and the dry row's drop is what makes the next count 2
    assert census.recompute_consecutive(dry_drop, 24) == (2, [])


def test_a_present_but_wrong_count_is_reported_with_both_values():
    ends = [_row(drops=[("quick-a", 1)]), _row(drops=[("quick-a", 5)])]
    checked, bad = census.recompute_consecutive(ends, 24)
    assert checked == 2 and len(bad) == 1
    assert (bad[0]["lane"], bad[0]["recorded"], bad[0]["recomputed"]) == ("quick-a", 5, 2)


def test_the_streak_is_counted_over_the_window_and_no_further_back():
    ends = [_row(drops=[("quick-a", c)]) for c in (1, 2, 3, 4)]
    checked, bad = census.recompute_consecutive(ends, 2)
    assert checked == 4 and [(b["recorded"], b["recomputed"]) for b in bad] == [(4, 3)]


def test_rows_from_the_older_code_are_not_recomputed():
    ends = [_row(drops=[("quick-a", 9)], lane_ms=False), _row(drops=[("quick-a", 2)])]
    checked, bad = census.recompute_consecutive(ends, 24)
    assert checked == 1 and bad == []


# --- populations and lanes ----------------------------------------------------------------

def test_populations_merge_by_adding_and_the_means_come_from_the_sums():
    a = census.population([_facts(drops=["quick-a", "quick-b"]), _facts()])
    b = census.population([_facts(drops=["quick-a"], kills=["slow-a"])])
    m = census.merge_populations([a, b])
    assert m == {"runs": 3, "quick_drop_runs": 2, "quick_dropped": 3, "executed": 26,
                 "kill_runs": 1, "kill_with_drop_runs": 1}
    line = census._pop_line(m)
    assert "mean quick lanes dropped per dropping run 1.5" in line and "mean lanes executed 8.7" in line
    assert "0 runs" in census._pop_line(census.population([]))


def test_lane_outcomes_keep_finished_killed_and_dropped_apart():
    r1 = _row(executed=["mid"])
    r1["lane_ms"] = {"mid": 4000}
    r2 = _row(kills=["slow-a"], other_blind=["slow-b"], drops=["quick-a"], executed=["mid"])
    r2["lane_ms"] = {"mid": 6000, "slow-a": 9000, "slow-b": 7000}
    r3 = _row(lane_ms=False, executed=["mid"])
    out = census.lane_outcomes([r1, r2, r3])
    assert out["mid"]["done"] == [4000, 6000]
    assert out["slow-a"]["killed"] == [9000] and out["slow-b"]["killed"] == []
    assert out["quick-a"]["dropped"] == 1
    stats = census.lane_stats(out, EST)
    assert [s["lane"] for s in stats][:2] == ["slow-a", "quick-a"]
    mid = [s for s in stats if s["lane"] == "mid"][0]
    assert (mid["done_n"], mid["done_med_ms"], mid["done_p90_ms"], mid["est_s"]) == (2, 5000, 6000, 12)
    pooled = census.merge_outcomes([out, out])
    assert pooled["mid"]["done"] == [4000, 6000, 4000, 6000] and pooled["quick-a"]["dropped"] == 2


# --- one agent's log, end to end ----------------------------------------------------------

def _meter_row():
    return _row(meter=list(RECLAIM) + ["mid", "slow-b"])


def test_meter_bound_rows_are_judged_apart_from_the_rotation():
    rows = [_row(lane_ms=False, drops=["quick-a"]) for _ in range(3)]
    rows += [_meter_row(), _meter_row()] + [_row() for _ in range(6)]
    c = census.census_agent("x", _log(rows), EST, 24)
    assert c["lane_ms_rows_by_class"] == {"meter-bound": 2, "budget-bound": 6}
    assert (c["before"]["runs"], c["before"]["quick_drop_runs"]) == (3, 3)
    assert c["after"]["runs"] == 6
    assert c["first"]["outcome1"] is True and c["first"]["outcome2"] is True
    assert c["literal_first"]["outcome1"] is False
    assert c["literal_first"]["reclaim_ran"]["reclaim-defer-audit"] == 4


def test_a_dry_run_is_outside_every_window_but_inside_the_streak():
    rows = [_row() for _ in range(6)]
    rows.insert(2, _row(mode="dry", drops=["quick-a"]))
    c = census.census_agent("x", _log(rows), EST, 24)
    assert c["apply_rows"] == 6 and c["first"]["quick_rows"] == 0
    assert c["consecutive_checked"] == 1 and c["consecutive_mismatches"] == []


def test_a_kill_beside_a_drop_fails_the_window_and_names_the_row():
    rows = [_row() for _ in range(4)] + [_row(drops=[("quick-a", 1)]),
                                         _row(kills=["slow-a"], drops=[("quick-a", 2)])]
    c = census.census_agent("x", _log(rows), EST, 24)
    assert c["first"]["quick_rows"] == 2 and c["first"]["outcome1"] is False
    assert c["first"]["kill_with_drop_rows"] == 1 and c["first"]["outcome2"] is False
    assert c["consecutive_mismatches"] == []


def test_a_half_written_last_line_is_skipped_not_fatal():
    text = _log([_row() for _ in range(6)]) + '{"event": "deferrable-battery-end", "mo'
    c = census.census_agent("x", text, EST, 24)
    assert c["unparsable"] == 1 and c["apply_rows"] == 6


# --- the command line ---------------------------------------------------------------------

def _write_logs(tmp_path):
    paths = []
    for name in ("one", "two"):
        p = tmp_path / ("%s.jsonl" % name)
        p.write_text(_log([_row() for _ in range(7)]), encoding="utf-8")
        paths.append(p)
    return paths


def test_main_prints_each_log_then_the_pooled_summary(tmp_path, capsys):
    one, two = _write_logs(tmp_path)
    assert census.main(["--file", str(one), "--file", str(two), "--lanes", "3"]) == 0
    out = capsys.readouterr().out
    assert "== one" in out and "== two" in out and "== ALL 2 LOGS" in out
    assert "consecutive counts recomputed from the log: 0 checked, 0 differ" in out
    assert "lane (most killed first)" in out


def test_main_json_is_valid_and_carries_no_private_keys(tmp_path, capsys):
    one, _ = _write_logs(tmp_path)
    assert census.main(["--file", str(one), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["census"][0]["agent"] == "one" and "_outcomes" not in doc["census"][0]
    assert doc["rotation_rows"] == battery._ROTATION_ROWS and isinstance(doc["lanes_pooled"], list)


def test_main_refuses_no_source_and_a_window_of_one(tmp_path):
    with pytest.raises(SystemExit) as e:
        census.main([])
    assert e.value.code == 2
    one, _ = _write_logs(tmp_path)
    with pytest.raises(SystemExit) as e:
        census.main(["--file", str(one), "--rows", "1"])
    assert e.value.code == 2


def test_main_reports_a_log_it_could_not_read_and_exits_3(tmp_path, capsys):
    assert census.main(["--file", str(tmp_path / "nope.jsonl")]) == 3
    assert "not read" in capsys.readouterr().err


# --- the storage-backend reader -----------------------------------------------------------

def test_an_agent_log_is_read_through_the_backend_reader(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=b'{"a": 1}\n', stderr=b"")

    monkeypatch.setattr(census.subprocess, "run", fake_run)
    assert census.read_agent_log("alpha") == '{"a": 1}\n'
    assert seen["argv"][1].endswith("backend-cat.sh") and seen["argv"][2] == "cat"
    assert seen["argv"][3].endswith("alpha/session/precheck-drops.jsonl")


def test_a_failed_backend_read_is_an_error_never_an_empty_log(monkeypatch):
    monkeypatch.setattr(census.subprocess, "run",
                        lambda argv, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b"no such key"))
    with pytest.raises(OSError, match="no such key"):
        census.read_agent_log("alpha")
