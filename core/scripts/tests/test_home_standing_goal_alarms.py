"""test_home_standing_goal_alarms.py: a home's alarms write a line about its standing subject goal and
file no goal; a fleet agent's alarms file exactly as before (g-374-17725). The late-flag alarm is about the
framework's own bookkeeping, so in a home it files no goal for any flag (g-374-17939).

Measured on two homes, 2026-12-23: the starvation check filed an HIGH Unblock and the streak-break
reflector an Investigate about the one goal the home exists for, and the second Start spent 10.9 and 17.3
minutes on them. Every case below runs twice where it matters: with a body beside the workspace (a home)
and without one (the fleet).
"""
from __future__ import annotations

import importlib.util
import json
import sys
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


def _ago(hours):
    return (datetime.now() - timedelta(hours=hours)).replace(microsecond=0).isoformat()


def _goal(gid="g-101-02", **over):
    g = {"id": gid, "title": "Keep learning: answer the next question", "recurring": True,
         "status": "pending", "priority": "HIGH", "interval_hours": 0.2, "lastAchievedAt": _ago(0.7)}
    g.update(over)
    return g


def _body(monkeypatch, present):
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: present)


# --- recurring-starvation-check -------------------------------------------------------------------------------


def _sweep(monkeypatch, tmp_path, capsys, asp, output="json", apply=True):
    """main() in the battery's own argument shape; returns (stdout, stderr, filed goal ids, late log lines)."""
    filed = []
    log = tmp_path / "logs" / "late.jsonl"
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(rsc, "_read_active", lambda source: [asp] if source == "world" else [])
    monkeypatch.setattr(rsc, "_load_break_actuals", lambda **kw: {})
    monkeypatch.setattr(rsc, "_parked_store_path", lambda: tmp_path / "parked.json")
    monkeypatch.setattr(rsc, "_existing_origin_signals", lambda: set())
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
    """Same record, no body: starved, filed, and no late line anywhere."""
    _body(monkeypatch, False)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal()]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    doc = json.loads(out)
    assert filed == ["g-101-02"] and [r["goal_id"] for r in doc["starved"]] == ["g-101-02"]
    assert "LATE" not in err and kept == []


@pytest.mark.parametrize("asp", [
    {"id": "asp-001", "tags": ["maintenance"], "goals": [_goal("g-001-05")]},
    {"id": "asp-002", "goals": [_goal("g-001-05")]},
    {"id": "asp-003", "tags": ["birth"], "goals": [_goal("g-001-05")]},
    # the daily brief of a home that follows a field: same tags, owed once a day
    {"id": "asp-100", "tags": BIRTH, "goals": [_goal("g-001-05", interval_hours=20, lastAchievedAt=_ago(90))]},
])
def test_any_other_starved_goal_in_a_home_is_still_filed(monkeypatch, tmp_path, capsys, asp):
    _body(monkeypatch, True)
    assert _sweep(monkeypatch, tmp_path, capsys, asp)[2] == ["g-001-05"]


def test_a_home_goal_on_time_writes_no_line(monkeypatch, tmp_path, capsys):
    _body(monkeypatch, True)
    asp = {"id": "asp-101", "tags": BIRTH, "goals": [_goal(lastAchievedAt=_ago(0.3))]}
    out, err, filed, kept = _sweep(monkeypatch, tmp_path, capsys, asp)
    assert (filed, kept) == ([], []) and "LATE" not in err


# --- streak-break-reflector -----------------------------------------------------------------------------------


def _reflect(monkeypatch, tmp_path, capsys, asp, **signal):
    world, agent = tmp_path / "world", tmp_path / "alpha"
    world.mkdir()
    (agent / "session").mkdir(parents=True)
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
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
