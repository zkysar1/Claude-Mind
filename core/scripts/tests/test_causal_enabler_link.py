"""causal-enabler-link: aspirations-execute Phase 4.27's enabled_by edge, decided by
a script. The experience reads and the write are fakes; nothing touches a live store."""

import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "causal_enabler_link", ROOT / "core/scripts/causal-enabler-link.py")
cel = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cel)


def _r(rid, created, goal=None, **kw):
    d = {"id": rid, "created": created, "type": "goal_execution"}
    if goal:
        d["goal_id"] = goal
    d.update(kw)
    return d


OWN = [_r("exp-g-9-old", "2026-12-10T00:00:00", "g-9"), _r("exp-g-9-run", "2026-12-18T10:00:00", "g-9")]
SRC = [_r("exp-g-5-a", "2026-12-12T00:00:00", "g-5"), _r("exp-g-5-b", "2026-12-15T00:00:00", "g-5"),
       _r("exp-g-5-after", "2026-12-18T11:00:00", "g-5")]


def test_picks_newest_own_record_and_latest_preceding_enabler():
    out, new = cel.plan("g-9", "g-5", OWN, SRC, [])
    assert out["experience_id"] == "exp-g-9-run" and out["enabler_id"] == "exp-g-5-b"
    assert new == [{"experience_id": "exp-g-5-b", "relationship": "provided_foundation",
                    "temporal_distance": 0}]


def test_distance_counts_distinct_other_goals_strictly_between():
    execs = [
        _r("x1", "2026-12-16T00:00:00", "g-1"), _r("x2", "2026-12-17T00:00:00", "g-1"),
        _r("x3", "2026-12-16T12:00:00", "g-2"),
        _r("x4", "2026-12-16T00:00:00", "g-5"),          # the source goal: not counted
        _r("x5", "2026-12-17T00:00:00", "g-9"),          # this goal: not counted
        _r("x6", "2026-12-14T00:00:00", "g-3"),          # before the enabler
        _r("x7", "2026-12-18T10:00:00", "g-4"),          # at this execution, not before
        _r("x8", "2026-12-16T00:00:00"),                 # no goal_id: counted by its id
    ]
    out, new = cel.plan("g-9", "g-5", OWN, SRC, execs)
    assert out["temporal_distance"] == 3 and new[-1]["temporal_distance"] == 3


def test_skips_name_their_reason():
    out, new = cel.plan("g-9", "g-5", [], SRC, [])
    assert new is None and "no dated experience record" in out["reason"]
    out, new = cel.plan("g-9", "g-5", OWN, [_r("exp-g-5-after", "2026-12-19T00:00:00", "g-5")], [])
    assert new is None and "precedes" in out["reason"] and out["enabler_id"] is None
    out, new = cel.plan("g-9", "g-5", [_r("exp-g-9-run", "not a date", "g-9")], SRC, [])
    assert new is None


def test_idempotent_and_keeps_existing_entries():
    own = [_r("exp-g-9-run", "2026-12-18T10:00:00", "g-9",
              enabled_by=["junk", {"experience_id": "exp-g-1-z", "temporal_distance": 4}])]
    out, new = cel.plan("g-9", "g-5", own, SRC, [])
    assert new[:2] == ["junk", {"experience_id": "exp-g-1-z", "temporal_distance": 4}]
    assert new[2]["experience_id"] == "exp-g-5-b"
    own[0]["enabled_by"] = new
    out, again = cel.plan("g-9", "g-5", own, SRC, [])
    assert again is None and out["reason"] == "already linked"


def test_date_only_and_aware_stamps_compare():
    own = [_r("exp-g-9-run", "2026-12-18T10:00:00+00:00", "g-9")]
    src = [_r("exp-g-5-d", "2026-12-17", "g-5")]
    out, new = cel.plan("g-9", "g-5", own, src, [])
    assert out["enabler_id"] == "exp-g-5-d" and new is not None


def _fake_run(reads, writes):
    def run(script, *args):
        if script == "experience-read.sh":
            return subprocess.CompletedProcess([], 0, json.dumps(reads[args]), "")
        writes.append(args)
        return subprocess.CompletedProcess([], 0, "{}", "")
    return run


def test_main_writes_the_list_and_dry_run_does_not(monkeypatch, capsys):
    reads = {("--goal", "g-9"): OWN, ("--goal", "g-5"): SRC, ("--type", "goal_execution"): []}
    writes = []
    monkeypatch.setattr(cel, "_run", _fake_run(reads, writes))
    assert cel.main(["--goal", "g-9", "--source-goal", "g-5", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "dry run: would link" and not writes
    assert cel.main(["--goal", "g-9", "--source-goal", "g-5"]) == 0
    assert json.loads(capsys.readouterr().out)["linked"] is True
    rid, field, value = writes[0]
    assert (rid, field) == ("exp-g-9-run", "enabled_by")
    assert json.loads(value)[0]["experience_id"] == "exp-g-5-b"


def test_main_reports_read_and_write_failures(monkeypatch, capsys):
    monkeypatch.setattr(cel, "_run", lambda s, *a: subprocess.CompletedProcess([], 3, "", "down"))
    assert cel.main(["--goal", "g-9", "--source-goal", "g-5"]) == 1
    assert "exit 3" in json.loads(capsys.readouterr().out)["reason"]

    def run(script, *args):
        if script == "experience-read.sh":
            data = {("--goal", "g-9"): OWN, ("--goal", "g-5"): SRC}.get(args, [])
            return subprocess.CompletedProcess([], 0, json.dumps(data), "")
        return subprocess.CompletedProcess([], 1, "", "refused")
    monkeypatch.setattr(cel, "_run", run)
    assert cel.main(["--goal", "g-9", "--source-goal", "g-5"]) == 1
    assert "write failed" in json.loads(capsys.readouterr().out)["reason"]


def test_execute_skill_calls_the_script():
    body = (ROOT / ".claude/skills/aspirations-execute/SKILL.md").read_text(encoding="utf-8")
    assert "causal-enabler-link.sh --goal {goal.id} --source-goal {item_source_goal}" in body
    assert "exp-{goal.id}-* enabled_by" not in body
