"""recurring-schedule: the due-time arithmetic /boot used to do by hand for its
Recurring Goals table and overdue alert. No test runs the live goal query."""

import importlib.util
import json
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "recurring_schedule", ROOT / "core/scripts/recurring-schedule.py")
rs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rs)

NOW = datetime(2026, 12, 18, 12, 0, 0)


def _g(gid, **kw):
    g = {"id": gid, "title": f"t {gid}", "recurring": True, "status": "pending", "source": "world"}
    g.update(kw)
    return g


def _states(out):
    return {r["id"]: r["state"] for r in out["rows"]}


def test_due_and_not_due_with_interval_fallbacks():
    out = rs.build([
        _g("a", interval_hours=6, lastAchievedAt="2026-12-18T05:00:00"),   # 7h of 6
        _g("b", remind_days=1, lastAchievedAt="2026-12-18T02:00:00"),      # 10h of 24
        _g("c", lastAchievedAt="2026-12-17T10:00:00"),                     # 26h of default 24
    ], NOW)
    assert _states(out) == {"a": "due", "b": "not-due", "c": "due"}
    rows = {r["id"]: r for r in out["rows"]}
    assert rows["b"]["interval_hours"] == 24.0 and rows["b"]["next_due"] == "2026-12-19T02:00:00"
    assert rows["a"]["age_hours"] == 7.0 and rows["a"]["overdue_ratio"] == round(7 / 6, 3)
    assert out["due"] == 2 and out["count"] == 3


def test_cleared_interval_reads_as_absent():
    out = rs.build([_g("a", interval_hours=None, remind_days=2,
                       lastAchievedAt="2026-12-17T12:00:00")], NOW)
    assert out["rows"][0]["interval_hours"] == 48.0 and out["rows"][0]["state"] == "not-due"


def test_never_run_signal_and_clock_ahead():
    out = rs.build([
        _g("n"), _g("bad", lastAchievedAt="yesterday"),
        _g("s", cadence_signal={"kind": "x"}, lastAchievedAt="2026-12-01T00:00:00"),
        _g("f", interval_hours=24, lastAchievedAt="2026-12-18T15:00:00"),   # 3h ahead
        _g("skew", interval_hours=24, lastAchievedAt="2026-12-18T12:30:00"),  # inside tolerance
    ], NOW)
    assert _states(out) == {"n": "never-run", "bad": "never-run", "s": "signal",
                            "f": "clock-ahead", "skew": "not-due"}
    assert out["due"] == 0


def test_only_open_recurring_goals_are_listed():
    out = rs.build([
        _g("p"), _g("i", status="in-progress"), _g("b", status="blocked"),
        _g("c", status="completed"), _g("x", status="skipped"), _g("r", recurring=False),
        "junk",
    ], NOW)
    assert sorted(_states(out)) == ["b", "i", "p"]


def test_order_most_overdue_first_then_states_then_next_due():
    out = rs.build([
        _g("nd2", interval_hours=24, lastAchievedAt="2026-12-18T10:00:00"),
        _g("nd1", interval_hours=24, lastAchievedAt="2026-12-18T01:00:00"),
        _g("d1", interval_hours=10, lastAchievedAt="2026-12-18T00:00:00"),  # 1.2
        _g("d2", interval_hours=4, lastAchievedAt="2026-12-18T00:00:00"),   # 3.0
        _g("sig", cadence_signal=True), _g("nev"),
    ], NOW)
    assert [r["id"] for r in out["rows"]] == ["d2", "d1", "nev", "sig", "nd1", "nd2"]


def test_aware_timestamp_is_read():
    out = rs.build([_g("a", interval_hours=1, lastAchievedAt="2026-12-18T10:00:00+00:00")], NOW)
    assert out["rows"][0]["state"] == "due"


def test_main_reports_query_failure(monkeypatch, capsys):
    def boom():
        raise RuntimeError("aspirations-query exit 3: no daemon")
    monkeypatch.setattr(rs, "fetch_recurring_goals", boom)
    assert rs.main() == 2
    assert "no daemon" in json.loads(capsys.readouterr().out)["error"]


def test_fetch_runs_the_recurring_query(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, json.dumps([_g("a")]), "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert rs.fetch_recurring_goals()[0]["id"] == "a"
    assert seen["cmd"][-4:] == ["--goal-field", "recurring", "true", "--full"]
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "{}", ""))
    try:
        rs.fetch_recurring_goals()
        raise AssertionError("a non-list answer must raise")
    except RuntimeError:
        pass


def test_boot_reads_the_schedule():
    body = (ROOT / ".claude/skills/boot/SKILL.md").read_text(encoding="utf-8")
    assert "recurring-schedule.sh" in body
    assert "hours_since comparison" not in body
    assert 'recurring.rows with state "due"' in body
