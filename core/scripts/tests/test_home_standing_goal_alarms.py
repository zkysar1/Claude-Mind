"""test_home_standing_goal_alarms.py: a home's alarms write a line about its standing subject goal and
file no goal; a fleet agent's alarms file exactly as before (g-374-17725). The late-flag alarm is about the
framework's own bookkeeping, so in a home it files no goal for any flag (g-374-17939). And the hours a home was
switched off, or its Mind rested, make no goal of it late (g-391-421, g-391-440).

Measured on two homes, 2026-12-23: the starvation check filed an HIGH Unblock and the streak-break
reflector an Investigate about the one goal the home exists for, and the second Start spent 10.9 and 17.3
minutes on them. Every case below runs twice where it matters: with a body beside the workspace (a home)
and without one (the fleet).
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import body_manners  # noqa: E402

BIRTH = ["bootstrap", "birth", "resident"]


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPT_DIR / filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rsc = _load("rsc_home_alarms", "recurring-starvation-check.py")
sbr = _load("sbr_home_alarms", "streak-break-reflector.py")
ssc = _load("ssc_home_alarms", "stale-sentinel-canary.py")
csc = _load("csc_home_alarms", "cadence-stale-canary.py")
_FILE_UNBLOCK = rsc._file_unblock          # _sweep puts a stand-in in its place


def _ago(hours):
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _goal(gid="g-101-02", **over):
    g = {"id": gid, "title": "Keep learning: answer the next question", "recurring": True,
         "status": "pending", "priority": "HIGH", "interval_hours": 0.2, "lastAchievedAt": _ago(0.7)}
    g.update(over)
    return g


def _body(monkeypatch, present, awake_hours=1000):
    """present: a body stands beside the workspace. awake_hours: how long ago this Mind's run began; None: unreadable."""
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: present)
    monkeypatch.setattr(body_manners, "_run_started", lambda agent_dir: (
        None if awake_hours is None else datetime.now() - timedelta(hours=awake_hours)))


# --- recurring-starvation-check -------------------------------------------------------------------------------


def _sweep(monkeypatch, tmp_path, capsys, asp, output="json", apply=True, known=()):
    """main() in the battery's own argument shape; returns (stdout, stderr, filed goal ids, late log lines).
    known: the keys of the alarms that stand in a queue already, open or closed."""
    filed = []
    log = tmp_path / "logs" / "late.jsonl"
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(rsc._paths, "AGENT_DIR", tmp_path / "alpha")
    monkeypatch.setattr(rsc, "_read_active", lambda source: [asp] if source == "world" else [])
    monkeypatch.setattr(rsc, "_load_break_actuals", lambda **kw: {})
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: tmp_path / "parked.json")
    monkeypatch.setattr(rsc, "_existing_origin_signals", lambda: set(known))
    monkeypatch.setattr(rsc, "_open_origin_signals", lambda: set())
    monkeypatch.setattr(rsc, "_file_unblock",
                        lambda row, errors=None: filed.append(row["goal_id"]) or "g-101-99")
    monkeypatch.setattr(rsc, "STANDING_LATE_LOG", log, raising=False)
    monkeypatch.setattr(sys, "argv", ["x", "--output", output, "--max-file", "1"] + (["--apply"] if apply else []))
    assert rsc.main() == 0
    cap = capsys.readouterr()
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return cap.out, cap.err, filed, [json.loads(x) for x in lines]


def test_starvation_in_a_home_files_nothing_and_names_goal_and_reason(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    doc = json.loads(out)
    assert filed == [] and doc["starved"] == [] and doc["filed"] == []
    assert [r["goal_id"] for r in doc["stats"]["standing_late"]] == ["g-101-02"]
    line = next(x for x in err.splitlines() if "LATE" in x)
    assert "g-101-02" in line and "0.7h" in line and "standing subject goal" in line
    assert [k["line"] for k in kept] == [line]


def test_in_a_home_the_time_since_a_park_counts_against_the_homes_own_limit(monkeypatch, tmp_path, capsys):
    """Parked on this box until 0.7 h ago: late at three intervals of 0.2 h, as without the park."""
    _body(monkeypatch, True)
    (tmp_path / "parked.json").write_text(json.dumps({"world:g-101-02": _ago(0.7)}), encoding="utf-8")
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal(lastAchievedAt=_ago(5))]}
    out, _err, _filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    late = json.loads(out)["stats"]["standing_late"]
    assert [(r["goal_id"], r["anchor_field"]) for r in late] == [("g-101-02", "parked_at")] and len(kept) == 1


@pytest.mark.parametrize("hours_since_park, filed_ids", [(5, []), (8, ["g-101-02"])])
def test_outside_a_home_the_time_since_a_park_has_the_same_limit_as_the_age(
        monkeypatch, tmp_path, capsys, hours_since_park, filed_ids):
    """Seven declared intervals of 1 h, not three: the goal waits for its turn after a park as well."""
    _body(monkeypatch, False)
    (tmp_path / "parked.json").write_text(
        json.dumps({"world:g-101-02": _ago(hours_since_park)}), encoding="utf-8")
    asp = {"id": "asp-101", "goals": [_goal(interval_hours=1, lastAchievedAt=_ago(50))]}
    assert _sweep(monkeypatch, tmp_path, capsys, asp)[2] == filed_ids


def test_the_late_line_is_kept_once_per_episode(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    _sweep(monkeypatch, tmp_path, capsys, asp)
    assert len(_sweep(monkeypatch, tmp_path, capsys, asp)[3]) == 1
    asp["goals"][0]["lastAchievedAt"] = _ago(0.9)
    assert len(_sweep(monkeypatch, tmp_path, capsys, asp)[3]) == 2


@pytest.mark.parametrize("torn", ['{"key": "g-101-0', '{"key": "x"}\n[1, 2]\n"text"\n'])
def test_a_torn_or_foreign_line_does_not_stop_the_keeping(monkeypatch, tmp_path, capsys, torn):
    _body(monkeypatch, True)
    log = tmp_path / "logs" / "late.jsonl"
    log.parent.mkdir()
    log.write_text(torn, encoding="utf-8")
    monkeypatch.setattr(rsc, "STANDING_LATE_LOG", log, raising=False)
    for _ in range(2):
        rsc._report_standing_late({"goal_id": "g-101-02", "age_hours": 1, "ratio": 5, "interval_hours": 0.2,
                                   "anchor_field": "lastAchievedAt", "anchor": "2026-12-23T12:00:00"}, True)
    assert "WARN" not in capsys.readouterr().err
    added = log.read_text(encoding="utf-8").splitlines()[len(torn.splitlines()):]     # the torn line stays its own
    assert [json.loads(x)["key"] for x in added] == ["g-101-02@2026-12-23T12:00:00"]


def test_a_sweep_without_apply_says_late_and_keeps_no_line(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    _out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp, apply=False)
    assert "LATE" in err and filed == [] and kept == []


def test_starvation_on_a_fleet_agent_files_as_before(monkeypatch, tmp_path, capsys):
    """Same record, no body: nothing at the home's limit, starved and filed at the fleet's, and no late line anywhere."""
    _body(monkeypatch, False)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    assert (json.loads(out)["starved"], filed, kept) == ([], [], []) and "LATE" not in err
    asp["goals"][0]["lastAchievedAt"] = _ago(1.5)
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    doc = json.loads(out)
    assert filed == ["g-101-02"] and [r["goal_id"] for r in doc["starved"]] == ["g-101-02"]
    assert "LATE" not in err and kept == []


@pytest.mark.parametrize("asp", [
    {"id": "asp-001", "tags": ["maintenance"], "goals": [_goal("g-001-05", lastAchievedAt=_ago(1.5))]},
    {"id": "asp-002", "goals": [_goal("g-001-05", lastAchievedAt=_ago(1.5))]},
    {"id": "asp-003", "tags": ["birth"], "goals": [_goal("g-001-05", lastAchievedAt=_ago(1.5))]},
    # the daily brief of a home that follows a field: same tags, owed once a day
    {"id": "asp-100", "tags": BIRTH, "goals": [_goal("g-001-05", interval_hours=20, lastAchievedAt=_ago(150))]},
])
def test_any_other_starved_goal_in_a_home_is_still_filed(monkeypatch, tmp_path, capsys, asp):
    _body(monkeypatch, True)
    assert _sweep(monkeypatch, tmp_path, capsys, asp)[2] == ["g-001-05"]


# --- asleep: a home is switched off between its runs (reason 7, ) --------------------------------------


def _slept_through(gid="g-001-04", **over):
    """A four-hourly goal that last ran 104 h ago: it is filed past seven intervals, 28 h."""
    return {"id": "asp-001", "tags": ["maintenance"],
            "goals": [_goal(gid, **{"interval_hours": 4, "lastAchievedAt": _ago(104), **over})]}


@pytest.mark.parametrize("awake_hours, filed_ids", [(0.1, []), (27.9, []), (28.1, ["g-001-04"])])
def test_in_a_home_only_a_run_longer_than_the_limit_makes_a_goal_late(
        monkeypatch, tmp_path, capsys, awake_hours, filed_ids):
    _body(monkeypatch, True, awake_hours)
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, _slept_through())
    doc = json.loads(out)
    assert filed == [r["goal_id"] for r in doc["starved"]] == filed_ids
    assert doc["stats"]["asleep"] == (0 if filed_ids else 1), "what is left out is counted"
    assert kept == [] and "LATE" not in err


def _long_run(monkeypatch, hours):
    """A home whose present run began at one fixed moment; returns that moment as a row names it."""
    began = datetime.now().replace(microsecond=0) - timedelta(hours=hours)
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    monkeypatch.setattr(body_manners, "_run_started", lambda agent_dir: began)
    return began.isoformat()


def _key(row):
    return rsc._origin_signal(row["goal_id"], row["source"], anchor=row["anchor"], cadence=rsc._cadence_token(row))


def test_a_run_past_the_limit_is_an_episode_of_its_own(monkeypatch, tmp_path, capsys):
    """An alarm is filed once for each key, and the key names the goal's last firing, which does not move while the
    goal does not run. So the alarm that an earlier run filed, proved false and closed, would silence a later run in
    which the goal really is passed over. There the key names the run's own start instead."""
    asp = _slept_through()
    _body(monkeypatch, False)
    fleet = json.loads(_sweep(monkeypatch, tmp_path, capsys, asp)[0])["starved"][0]
    assert (fleet["anchor_field"], fleet["anchor"]) == ("lastAchievedAt", asp["goals"][0]["lastAchievedAt"])
    began = _long_run(monkeypatch, 30)
    out, _err, filed, _kept = _sweep(monkeypatch, tmp_path, capsys, asp, known=[_key(fleet)])
    row = json.loads(out)["starved"][0]
    assert filed == ["g-001-04"], "the closed alarm of an earlier run silenced this one"
    assert (row["anchor_field"], row["anchor"], row["age_hours"]) == ("run_started", began, 30.0)
    assert row["selector_excess_ratio"] == 25.0, "the selector goes by the whole age: (104 - 4) / 4"
    assert _sweep(monkeypatch, tmp_path, capsys, asp, known=[_key(row)])[2] == [], "one alarm for one run"


def test_a_goal_that_ran_in_this_run_is_timed_from_that_firing(monkeypatch, tmp_path, capsys):
    _long_run(monkeypatch, 60)
    row = json.loads(_sweep(monkeypatch, tmp_path, capsys, _slept_through(lastAchievedAt=_ago(29)))[0])["starved"][0]
    assert (row["anchor_field"], row["age_hours"]) == ("lastAchievedAt", 29.0)


@pytest.mark.parametrize("home, first_line", [
    (True, "has not run in the 30.0h that this home's Mind has been awake since {began} (when its present run began)."),
    (False, "last ran 104.0h ago, measured from its lastAchievedAt stamp."),
])
def test_the_alarm_says_what_was_measured(monkeypatch, tmp_path, capsys, home, first_line):
    """In a home the hours are the run's, so the text may not say that the goal ran when the run began."""
    first_line = first_line.format(began=_long_run(monkeypatch, 30) if home else _body(monkeypatch, False))
    row = json.loads(_sweep(monkeypatch, tmp_path, capsys, _slept_through())[0])["starved"][0]
    said = {}
    monkeypatch.setattr(rsc._rt, "aspirations_add_goal",
                        lambda asp_id, payload, source: said.update(payload) or {"id": "g-001-99"})
    assert _FILE_UNBLOCK(row) == "g-001-99"
    assert said["description"].splitlines()[0].endswith(first_line), said["description"][:200]
    assert said["origin_signal"] == _key(row)


def test_a_home_just_woken_files_nothing_about_its_daily_brief(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True, 0.1)
    asp = {"id": "asp-100", "tags": BIRTH, "goals": [_goal("g-100-01", interval_hours=20, lastAchievedAt=_ago(150))]}
    assert _sweep(monkeypatch, tmp_path, capsys, asp)[2] == []


def test_a_home_just_woken_still_says_that_its_standing_goal_is_late(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True, 0.1)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal(lastAchievedAt=_ago(104))]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    assert filed == [] and "LATE" in err and len(kept) == 1 and json.loads(out)["stats"]["asleep"] == 0


def test_a_fleet_agent_that_just_started_files_as_before(monkeypatch, tmp_path, capsys):
    """An agent's box that was down is a finding of its own, so its hours keep counting."""
    _body(monkeypatch, False, 0.1)
    out, _err, filed, _kept = _sweep(monkeypatch, tmp_path, capsys, _slept_through())
    assert filed == ["g-001-04"] and json.loads(out)["stats"]["asleep"] == 0


def test_a_home_whose_start_cannot_be_read_files_as_before(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True, None)
    assert _sweep(monkeypatch, tmp_path, capsys, _slept_through())[2] == ["g-001-04"]


def test_both_summary_lines_say_how_many_slept(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True, 30)       # longer than the 28 h of the one, shorter than the 56 h of the other
    day = _slept_through("g-001-07", interval_hours=8)
    assert " 1 asleep, " in _sweep(monkeypatch, tmp_path, capsys, day, output="human")[0]
    both = dict(day, goals=day["goals"] + _slept_through()["goals"])
    assert " asleep=1 " in _sweep(monkeypatch, tmp_path, capsys, both, output="human")[0]


def test_explain_names_the_sleep(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True, 0.1)
    monkeypatch.setattr(rsc._paths, "AGENT_DIR", tmp_path / "alpha")
    monkeypatch.setattr(rsc, "_read_active", lambda source: [_slept_through()] if source == "world" else [])
    trace = {}
    rsc.scan(rsc.DEFAULT_MULTIPLIER, breaks={}, trace=trace)
    got = trace["world:g-001-04"]
    assert got == {"disposition": "asleep", "age_hours": 104.0, "awake_hours": 0.1, "limit_hours": 28.0}
    assert "switched off" in rsc._EXPLAIN_MEANING["asleep"]


def test_when_the_run_began_is_read_from_the_agents_own_state_file(monkeypatch, tmp_path):
    state = tmp_path / "session" / "agent-state"
    state.parent.mkdir()
    state.write_text("RUNNING\n", encoding="utf-8")
    os.utime(state, (time.time() - 7200,) * 2)
    monkeypatch.setattr(rsc._paths, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: False)
    assert rsc._awake_hours(_ago(50)) is None, "a fleet agent"
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: True)
    assert rsc._awake_hours(_ago(50)) == pytest.approx(2.0, abs=0.02)
    assert rsc._awake_hours(_ago(1.5)) == pytest.approx(1.5, abs=0.02), "later than the run began"
    state.unlink()
    assert rsc._awake_hours(_ago(50)) is None, "no state file"
    monkeypatch.setattr(rsc._paths, "AGENT_DIR", None)
    assert rsc._awake_hours(_ago(50)) is None, "no agent bound"


# --- a rest inside a run: a spent hour, or a model that does not answer () -----------------------------


NOON = datetime(2026, 12, 28, 12, 0, 0)


def _awake(monkeypatch, tmp_path, lines, since=-120, run=-300, until=0):
    """body_manners.awake_hours in minutes. Every number is minutes from noon; lines None: no diary."""
    at = lambda minutes: NOON + timedelta(minutes=minutes)  # noqa: E731
    monkeypatch.setattr(body_manners, "_run_started", lambda agent_dir: None if run is None else at(run))
    (tmp_path / "session").mkdir()
    if lines is not None:
        (tmp_path / "session" / "execution-diary.jsonl").write_text(
            "".join(json.dumps({"timestamp": at(m).isoformat()}) + "\n" for m in lines), encoding="utf-8")
    got = body_manners.awake_hours(tmp_path, at(since) if since is not None else None, at(until))
    return got if got is None else round(got * 60, 2)


ROUND = list(range(-300, 1, 10))        # a line every ten minutes from the start of the run on


@pytest.mark.parametrize("what, awake, lines, more", [
    ("a line every ten minutes", 120, ROUND, {}),
    ("a rest of 57 min in the middle", 63, [m for m in ROUND if not -90 < m < -30] + [-33], {}),
    ("two rests", 40, [-130, -120, -110, -70, -60, -50, -10], {}),
    ("a rest that began before since", 70, [-200, -70, -60, -50, -40, -30, -20, -10], {}),
    ("a rest that is not over yet", 65, [m for m in ROUND if m <= -60] + [-55], {}),
    ("the longest wait there is, twice", 120, [-130, -120] + [-120 + 1000 / 60 * n for n in range(1, 8)], {}),
    ("a wait of a second more is a rest", 120 - 1001 / 60, [-125, -120, -120 + 1001 / 60] + ROUND[20:], {}),
    ("what is older than the first line is not known", 120, [m for m in ROUND if m >= -40], {}),
    ("no line in this run", 120, [-900, -600, -301], {}),
    ("no diary", 120, None, {}),
    ("the run began after since", 45, ROUND, {"run": -45}),
    ("no since: from the start of the run", 300, ROUND, {"since": None}),
    ("a window in the past", 60, ROUND, {"until": -60}),
    ("a rest after the window is not in it", 60, [m for m in ROUND if m <= -60], {"until": -60}),
    ("a window that ended before the run", 0, ROUND, {"until": -310, "since": -400}),
    ("the start of the run cannot be read", None, ROUND, {"run": None}),
])
def test_the_hours_awake_leave_out_every_rest_and_nothing_else(monkeypatch, tmp_path, what, awake, lines, more):
    got = _awake(monkeypatch, tmp_path, lines, **more)
    assert got == (awake if awake is None else pytest.approx(awake, abs=0.02)), what


def test_a_torn_diary_line_does_not_stop_the_count(monkeypatch, tmp_path):
    assert _awake(monkeypatch, tmp_path, ROUND) == 120
    with open(tmp_path / "session" / "execution-diary.jsonl", "ab") as fh:
        fh.write(b'{"timestamp": "no time"}\n{"date": "2026-12-01"}\n["x"]\n{"timestamp": "2026-12-2\xe2')
    assert body_manners.awake_hours(tmp_path, NOON - timedelta(hours=2), NOON) == pytest.approx(2.0)


def _rested(monkeypatch, tmp_path, rest_until, run_h=3.0, last_h=1.25):
    """A home three hours into its run whose ten-minute goal last ran 75 minutes ago; its limit is 70 minutes. rest_until: how
    many hours ago the Mind woke from the rest that began a minute after that; None: it never rested."""
    _body(monkeypatch, True, run_h)
    (tmp_path / "alpha" / "session").mkdir(parents=True)
    hours = [h / 10 for h in range(int(run_h * 10), -1, -1)]
    if rest_until is not None:
        hours = [h for h in hours if h > last_h or h <= rest_until] + [last_h - 1 / 60, rest_until]
    _write_diary(tmp_path / "alpha", hours)
    return {"id": "asp-200", "goals": [_goal("g-200-01", interval_hours=1 / 6, lastAchievedAt=_ago(last_h))]}


@pytest.mark.parametrize("rest_until, filed_ids", [(0.1, []), (None, ["g-200-01"])])
def test_a_home_that_woke_from_a_rest_files_nothing_about_it(monkeypatch, tmp_path, capsys, rest_until, filed_ids):
    """The same goal, the same age: filed only where the Mind was awake and passed it over."""
    asp = _rested(monkeypatch, tmp_path, rest_until)
    out, _err, filed, _kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    assert filed == filed_ids and json.loads(out)["stats"]["asleep"] == (0 if filed_ids else 1)


def test_a_goal_passed_over_for_longer_than_the_rest_is_filed_with_the_hours_awake(monkeypatch, tmp_path, capsys):
    """Last ran 2.5 h ago, one hour of it a rest: 1.5 h awake is past the 70 minutes. Its key stays the goal's own firing."""
    asp = _rested(monkeypatch, tmp_path, 2.5 - 1 / 60 - 1.0, last_h=2.5)
    row = json.loads(_sweep(monkeypatch, tmp_path, capsys, asp)[0])["starved"][0]
    last = asp["goals"][0]["lastAchievedAt"]
    assert (row["anchor_field"], row["anchor"], row["age_hours"], row["slept"]) == ("lastAchievedAt", last, 1.5, True)
    said = {}
    monkeypatch.setattr(rsc._rt, "aspirations_add_goal",
                        lambda asp_id, payload, source: said.update(payload) or {"id": "g-001-99"})
    assert _FILE_UNBLOCK(row) == "g-001-99"
    assert said["description"].splitlines()[0].endswith(
        f"has not run in the 1.5h that this home's Mind has been awake since {last} (the goal's lastAchievedAt stamp).")
    _body(monkeypatch, False)
    fleet = json.loads(_sweep(monkeypatch, tmp_path, capsys, asp)[0])["starved"][0]
    assert (fleet["age_hours"], fleet["slept"]) == (2.5, False), "a fleet agent's hours count as before"


def test_a_home_goal_on_time_writes_no_line(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal(lastAchievedAt=_ago(0.3))]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    assert (filed, kept) == ([], []) and "LATE" not in err


# --- item 1: the four test gaps () -------------------------------------------------------------------


def test_a_goal_at_exactly_the_one_hour_pace_counts_as_standing():
    """The boundary: MAX_PACE_HOURS = 1.0 is INCLUSIVE. Exactly one hour is the standing
    subject goal's pace, so its alarms stay off it (g-374-17761 item 1)."""
    import standing_subject
    assert standing_subject.MAX_PACE_HOURS == 1.0
    assert standing_subject.is_standing({"tags": BIRTH}, _goal(interval_hours=1.0)) is True
    assert standing_subject.is_standing({"tags": BIRTH}, _goal(interval_hours=1.01)) is False


def test_a_goal_under_only_one_birth_tag_is_not_standing():
    """Both tags are required: resident alone is not the birth aspiration's standing goal."""
    import standing_subject
    for tags in (["resident"], ["birth"], []):
        assert standing_subject.is_standing({"tags": tags}, _goal(interval_hours=0.2)) is False
    assert standing_subject.is_standing({"tags": ["resident", "birth"]}, _goal(interval_hours=0.2)) is True


def test_a_sweep_without_apply_says_the_line_but_keeps_nothing(monkeypatch, tmp_path, capsys):
    """--apply is what keeps the late line; a sweep without it still says the line on stderr."""
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    log = tmp_path / "logs" / "late.jsonl"
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(rsc, "_read_active", lambda source: [asp] if source == "world" else [])
    monkeypatch.setattr(rsc, "_load_break_actuals", lambda **kw: {})
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: tmp_path / "parked.json")
    monkeypatch.setattr(rsc, "_existing_origin_signals", lambda: set())
    monkeypatch.setattr(rsc, "_open_origin_signals", lambda: set())
    monkeypatch.setattr(rsc, "STANDING_LATE_LOG", log, raising=False)
    monkeypatch.setattr(sys, "argv", ["x", "--output", "json", "--max-file", "1"])  # no --apply
    assert rsc.main() == 0
    cap = capsys.readouterr()
    assert "LATE" in cap.err, "the line is said on every run"
    assert not log.exists(), "without --apply nothing is kept"


def test_a_torn_line_does_not_swallow_the_newline_before_the_next_record(monkeypatch, tmp_path, capsys):
    """A torn line's remainder ends WITHOUT a newline; the record kept after it must still
    start on its own line, or the two lines fuse into one unreadable record (g-374-17761 item 1)."""
    _body(monkeypatch, True)
    log = tmp_path / "logs" / "late.jsonl"
    log.parent.mkdir()
    torn = '{"key": "g-101-0'
    log.write_text(torn, encoding="utf-8")
    monkeypatch.setattr(rsc, "STANDING_LATE_LOG", log, raising=False)
    rsc._report_standing_late({"goal_id": "g-101-02", "age_hours": 1, "ratio": 5, "interval_hours": 0.2,
                               "anchor_field": "lastAchievedAt", "anchor": "2026-12-23T12:00:00"}, True)
    text = log.read_text(encoding="utf-8")
    added = text[len(torn):].splitlines()
    assert added[0] == "", "the newline that separates the torn remainder from the new record is missing"
    record = json.loads(added[1])
    assert record["key"] == "g-101-02@2026-12-23T12:00:00"


# --- streak-break-reflector -----------------------------------------------------------------------------------


def _write_diary(agent, hours):
    if hours:
        (agent / "session" / "execution-diary.jsonl").write_text(
            "".join(json.dumps({"timestamp": _ago(h)}) + "\n" for h in hours), encoding="utf-8")


def _reflect(monkeypatch, tmp_path, capsys, asp, diary_hours=(), **signal):
    """diary_hours: how many hours ago each line of the diary was written; none: no diary."""
    world, agent = tmp_path / "world", tmp_path / "alpha"
    world.mkdir()
    (agent / "session").mkdir(parents=True)
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    _write_diary(agent, diary_hours)
    log = agent / "session" / "streak-breaks.jsonl"
    entry = {"timestamp": _ago(0), "goal_id": asp["goals"][0]["id"], "aspiration_id": asp["id"],
             "source": "world", "expected_interval_hours": 0.2, "actual_elapsed_hours": 1.0, "processed": False}
    entry.update(signal)
    log.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    filed = []
    monkeypatch.setattr(sbr, "WORLD_DIR", world)
    monkeypatch.setattr(sbr, "AGENT_DIR", agent)
    monkeypatch.setattr(sbr, "_file_investigate",
                        lambda e, asp_id, source, dry: filed.append(e["goal_id"]) or (True, "ok"))
    monkeypatch.setattr(sbr, "_auto_resolve_recovered_canaries", lambda dry: (0, []))
    monkeypatch.setattr(sys, "argv", ["x", "--agent", "alpha"])
    assert sbr.main() == 0
    return capsys.readouterr().out, filed, json.loads(log.read_text(encoding="utf-8"))


def test_streak_break_in_a_home_files_nothing_and_names_goal_and_reason(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    out, filed, entry = _reflect(monkeypatch, tmp_path, capsys, {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]})
    assert filed == []
    line = next(x for x in out.splitlines() if "LATE" in x)
    assert "g-101-02" in line and "1.0h" in line and "standing subject goal" in line
    assert entry["processed"] is True and entry["standing_in_home"] is True


def test_streak_break_on_a_fleet_agent_files_as_before(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, False)
    out, filed, entry = _reflect(monkeypatch, tmp_path, capsys, {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]})
    assert filed == ["g-101-02"] and "filed_at" in entry and "standing_in_home" not in entry
    assert out.splitlines()[-1] == (
        "[streak-break-reflector] 1 filed, 0 dedup-skipped, 0 session-gap-suppressed, "
        "0 contention-suppressed, 0 basis-suppressed, 0 auto-resolved")


def test_a_fleet_agent_is_not_asked_about_its_world_queue(monkeypatch):
    """Whether this is a home is asked first; a fleet agent's world queue is not read for this check."""
    class Unread:
        def __truediv__(self, _name):
            pytest.fail("the world queue was looked for")

    _body(monkeypatch, False)
    monkeypatch.setattr(sbr, "WORLD_DIR", Unread())
    assert sbr._standing_in_home("g-101-02") is False


def test_other_streak_breaks_in_a_home_are_still_filed(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    assert _reflect(monkeypatch, tmp_path, capsys,
                    {"id": "asp-001", "tags": ["maintenance"], "goals": [_goal("g-001-05")]})[1] == ["g-001-05"]


def test_an_agent_queue_signal_with_the_same_id_is_still_filed(monkeypatch, tmp_path, capsys):
    """Agent-queue ids are per queue: this one is not the world goal it shares an id with."""
    _body(monkeypatch, True)
    assert _reflect(monkeypatch, tmp_path, capsys, {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]},
                    source="agent")[1] == ["g-101-02"]


TRIMMED = (0.4, 0.2, 0.0)       # a diary as a close leaves it: the last hours alone, and no gap in them


@pytest.mark.parametrize("home, awake_hours, filed_ids", [
    (True, 0.5, []), (True, 8, []), (True, 8.1, ["g-001-04"]), (True, None, ["g-001-04"]),
    (False, 0.5, ["g-001-04"]),      # an agent's box that was down is a finding of its own
])
def test_a_break_across_a_homes_sleep_is_filed_only_past_the_limit_of_the_run(
        monkeypatch, tmp_path, capsys, home, awake_hours, filed_ids):
    """A four-hourly goal is late past two intervals here, 8 h. It last ran 104.35 h ago, in an earlier run."""
    monkeypatch.setattr(sbr, "_load_streak_mult", lambda: 2.0)
    _body(monkeypatch, home, awake_hours)
    out, filed, entry = _reflect(monkeypatch, tmp_path, capsys, _slept_through(), TRIMMED,
                                 expected_interval_hours=4, actual_elapsed_hours=104.35)
    assert filed == filed_ids and entry["processed"] is True
    assert entry.get("session_gap_suppressed", False) is (not filed_ids)
    assert (" 0 session-gap-suppressed" if filed_ids else " 1 session-gap-suppressed") in out.splitlines()[-1]


@pytest.mark.parametrize("home, diary_hours, filed_ids", [
    (True, (1.2, 1.04, 1.03, 0.08, 0.04), []),
    (True, (1.2, 1.04, 0.8, 0.6, 0.4, 0.2, 0.04), ["g-001-04"]),        # awake all the time, and passed over
    (True, (1.2, 1.04, 0.9, 0.75, 0.6, 0.45, 0.04), ["g-001-04"]),      # a rest of 25 min after 35 min awake
    (False, (1.2, 1.04, 1.03, 0.08, 0.04), ["g-001-04"]),
])
def test_a_break_across_a_rest_is_filed_only_past_the_limit_of_the_hours_awake(
        monkeypatch, tmp_path, capsys, home, diary_hours, filed_ids):
    """Seen in a home on 2026-12-28: "1.04h vs 0.166667h expected" about a check that a rest of 57 min had held up."""
    monkeypatch.setattr(sbr, "_load_streak_mult", lambda: 3.0)
    _body(monkeypatch, home, 3)
    asp = _slept_through(interval_hours=1 / 6)
    assert _reflect(monkeypatch, tmp_path, capsys, asp, diary_hours,
                    expected_interval_hours=1 / 6, actual_elapsed_hours=1.04)[1] == filed_ids


@pytest.mark.parametrize("diary_hours, filed_ids", [(TRIMMED, ["g-001-04"]), ((104, 0.1), [])])
def test_a_break_without_an_interval_is_judged_by_the_diary_alone(
        monkeypatch, tmp_path, capsys, diary_hours, filed_ids):
    _body(monkeypatch, True, 0.5)
    assert _reflect(monkeypatch, tmp_path, capsys, _slept_through(), diary_hours,
                    expected_interval_hours=None, actual_elapsed_hours=104.35)[1] == filed_ids


@pytest.mark.parametrize("home, awake_hours, diary_hours, closed_ids", [
    (True, 0.5, TRIMMED, ["g-001-90"]),
    (True, 0.05, TRIMMED, ["g-001-90"]),      # the goal ran again in an earlier run: nothing is left to look into
    (True, 8.05, TRIMMED, ["g-001-90"]), (True, 8.2, TRIMMED, []),  # passed over for over 8 h of this run: stays open
    (True, None, TRIMMED, []), (False, 0.5, TRIMMED, []),
    (False, 0.5, (49, 0.2), ["g-001-90"]),    # two days without a line in an agent's diary close it, as before
])
def test_an_open_alarm_about_a_homes_sleep_closes_once_the_goal_has_run_again(
        monkeypatch, tmp_path, home, awake_hours, diary_hours, closed_ids):
    """Filed 50 h ago about a four-hourly goal that ran again 0.1 h ago. Late is past two intervals here, 8 h."""
    monkeypatch.setattr(sbr, "_load_streak_mult", lambda: 2.0)
    _body(monkeypatch, home, awake_hours)
    world, agent = tmp_path / "world", tmp_path / "alpha"
    world.mkdir()
    (agent / "session").mkdir(parents=True)
    _write_diary(agent, diary_hours)
    asp = _slept_through(lastAchievedAt=_ago(0.1))
    asp["goals"].append({"id": "g-001-90", "status": "pending", "created_at": _ago(50),
                         "origin_signal": sbr.CANARY_PREFIX + "g-001-04"})
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    monkeypatch.setattr(sbr, "WORLD_DIR", world)
    monkeypatch.setattr(sbr, "AGENT_DIR", agent)
    closed = []
    monkeypatch.setattr(sbr._rt, "aspirations_complete_by",
                        lambda goal_id, source, key_finding: closed.append(goal_id))
    assert sbr._auto_resolve_recovered_canaries(False) == (len(closed_ids), closed_ids)
    assert closed == closed_ids


# --- stale-sentinel-canary ------------------------------------------------------------------------------------


def _late_flag(monkeypatch, tmp_path, capsys, dry_run=False):
    """One flag at its limit, in the call shape of the close (--quiet); (stdout, stderr, filed flags, saved counters)."""
    wm = tmp_path / "working-memory.yaml"
    wm.write_text(yaml.dump({"slots": {"force_metric_encoding_pending": {"set_at": _ago(1)},
                                           ssc.CANARY_SLOT: {"force_metric_encoding_pending": 3}}}), encoding="utf-8")
    monkeypatch.setenv("BODY_WM_PATH", str(wm))
    filed = []
    monkeypatch.setattr(ssc, "_recent_investigate_exists", lambda sentinel: False)
    monkeypatch.setattr(ssc, "_file_investigate", lambda sentinel, stuck, dry: filed.append(sentinel) or {"ok": True})
    ssc.main(["--quiet", "--threshold", "4"] + (["--dry-run"] if dry_run else []))
    cap = capsys.readouterr()
    return cap.out, cap.err, filed, yaml.safe_load(wm.read_text(encoding="utf-8"))["slots"][ssc.CANARY_SLOT]


def test_a_late_flag_in_a_home_files_nothing_and_writes_one_line(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    out, err, filed, counters = _late_flag(monkeypatch, tmp_path, capsys)
    assert filed == [] and out == ""
    lines = [x for x in err.splitlines() if "LATE" in x]
    assert len(lines) == 1 and "force_metric_encoding_pending" in lines[0] and "4 rounds" in lines[0]
    assert counters["force_metric_encoding_pending"] == 0, "the count starts again, so the line comes once per limit"


def test_a_late_flag_on_a_fleet_agent_files_as_before(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, False)
    out, err, filed, _counters = _late_flag(monkeypatch, tmp_path, capsys)
    assert filed == ["force_metric_encoding_pending"] and "LATE" not in err
    assert json.loads(out)["investigate_goals_filed"][0]["sentinel"] == "force_metric_encoding_pending"


def test_a_dry_run_in_a_home_still_shows_the_goal_it_would_file(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    assert _late_flag(monkeypatch, tmp_path, capsys, dry_run=True)[2] == ["force_metric_encoding_pending"]


# --- cadence-stale-canary ------------------------------------------------------------------------------------


def _cadence_fire(monkeypatch, tmp_path, capsys, dry_run=False):
    """One cadence at its limit, via run() with an injected firing runner; (stdout, stderr, filed cadences, saved counters)."""
    wm = tmp_path / "working-memory.yaml"
    wm.write_text(yaml.dump({"slots": {"loop_state": {"goals_completed": 100},
                                           csc.CANARY_SLOT: {"test-cadence": 2}}}), encoding="utf-8")
    monkeypatch.setenv("BODY_WM_PATH", str(wm))
    monkeypatch.setattr(csc, "cadences", lambda: [
        {"name": "test-cadence", "check_cmd": ["check-test-cadence.sh"],
         "fire_dispatch": "the test ritual", "dispatch_skill": "test-ritual"}])
    monkeypatch.setattr(csc, "_recent_investigate_exists", lambda name: False)
    filed = []
    monkeypatch.setattr(csc, "_file_investigate",
                        lambda name, stuck, cadence_dict, dry: filed.append(name) or {"ok": True})
    runner = lambda cmd: (True, None)  # FIRE
    report = csc.run(threshold=3, dry_run=dry_run, check_runner=runner, birth_grace_goals=0)
    saved = yaml.safe_load(wm.read_text(encoding="utf-8"))["slots"][csc.CANARY_SLOT]
    return report, filed, saved


def test_a_starved_cadence_in_a_home_files_nothing_and_writes_one_line(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    report, filed, counters = _cadence_fire(monkeypatch, tmp_path, capsys)
    assert filed == []
    suppressed = [r for r in report["investigate_goals_suppressed"] if r["reason"] == "in_home"]
    assert len(suppressed) == 1 and suppressed[0]["cadence"] == "test-cadence"
    assert report["cadences"]["test-cadence"]["filing_result"] == {"in_home": True}
    assert counters["test-cadence"] == 0, "the count starts again, so the line comes once per limit"


def test_a_starved_cadence_on_a_fleet_agent_files_as_before(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, False)
    report, filed, _counters = _cadence_fire(monkeypatch, tmp_path, capsys)
    assert filed == ["test-cadence"]
    assert report["investigate_goals_filed"][0]["cadence"] == "test-cadence"


def test_a_dry_run_in_a_home_still_shows_the_cadence_it_would_file(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    report, filed, _counters = _cadence_fire(monkeypatch, tmp_path, capsys, dry_run=True)
    assert report["dry_run"] is True
    assert report["cadences"]["test-cadence"]["fired"] is True


# --- the predicate itself, against a real directory -----------------------------------------------------------


def test_the_rule_counts_a_goal_at_exactly_the_hour_and_needs_both_birth_tags():
    import standing_subject
    both, at_the_hour = {"tags": BIRTH}, _goal(interval_hours=1.0)
    assert standing_subject.is_standing(both, at_the_hour) is True
    assert standing_subject.is_standing(both, _goal(interval_hours=1.01)) is False
    for one in (["birth"], ["resident"]):
        assert standing_subject.is_standing({"tags": one}, at_the_hour) is False, one


def test_in_home_reads_the_body_beside_the_workspace(tmp_path):
    import standing_subject
    ws = tmp_path / "workspace"
    ws.mkdir()
    asp, goal = {"tags": BIRTH}, _goal()
    assert standing_subject.in_home(asp, goal, ws) is False
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "body.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    assert standing_subject.in_home(asp, goal, ws) is True
    assert standing_subject.in_home(asp, dict(goal, recurring=False), ws) is False
    assert standing_subject.in_home({"tags": "birth resident"}, goal, ws) is False
    assert standing_subject.in_home(asp, dict(goal, interval_hours=20), ws) is False, "a daily goal is not it"
    assert standing_subject.in_home(asp, dict(goal, interval_hours="?"), ws) is False
