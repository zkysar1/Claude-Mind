"""test_portfolio_review.py — aspirations-evolve Step 2.75 as a script.

portfolio-review.py replaces the prose portfolio review. Each test drives it
against a FakeStore monkeypatched over `_run`: it serves the two active reads
and records (and applies) the archive, demote and evolution-log writes, so
nothing touches a daemon or a store.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("portfolio_review", SCRIPTS / "portfolio-review.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

NOW = dt.datetime(2026, 12, 18, 12, 0, 0)


def g(gid, status="completed", recurring=False):
    d = {"id": gid, "status": status}
    if recurring:
        d["recurring"] = True
    return d


def asp(aid, goals, priority="MEDIUM", scope="project", last_selected=None, status="active"):
    return {"id": aid, "title": aid, "status": status, "priority": priority,
            "scope": scope, "last_selected": last_selected, "goals": goals}


class FakeStore:
    def __init__(self, world, agent=(), fail=()):
        self.q = {"world": [dict(a) for a in world], "agent": [dict(a) for a in agent]}
        self.calls = []
        self.fail = set(fail)
        self.logged = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name,) + argv)
        if name == "aspirations-read.sh":
            src = argv[argv.index("--source") + 1]
            assert "--active" in argv
            return 0, json.dumps([a for a in self.q[src] if a["status"] == "active"]), ""
        if name == "evolution-log-append.sh":
            self.logged.append(json.loads(stdin))
            return 0, stdin, ""
        src = argv[argv.index("--source") + 1]
        aid = argv[argv.index("--source") + 2]
        if aid in self.fail:
            return 1, "", "Error: aspiration_needle_unmet"
        rec = next(a for a in self.q[src] if a["id"] == aid)
        if name == "aspirations-complete.sh":
            rec["status"] = "completed"
        else:
            assert name == "aspirations-update.sh" and argv[-2:] == ("priority", "MEDIUM")
            rec["priority"] = "MEDIUM"
        return 0, "{}", ""

    def writes(self):
        return [c for c in self.calls if c[0] != "aspirations-read.sh"]


def _use(monkeypatch, store, warn=0.70, sessions=2):
    monkeypatch.setattr(pr, "_run", store)
    monkeypatch.setattr(pr, "_config", lambda: (warn, sessions))


def test_drained_needs_a_non_recurring_goal_and_none_open():
    assert pr.drained(asp("a", [g("1"), g("2", "skipped")]))
    assert not pr.drained(asp("a", [g("1"), g("2", "pending")]))
    assert not pr.drained(asp("a", [g("r", "pending", recurring=True)]))
    assert not pr.drained(asp("a", []))
    assert pr.drained(asp("a", [g("1", "superseded"), g("r", "pending", recurring=True)]))


def test_sweep_archives_drained_without_recurring(monkeypatch):
    s = FakeStore([asp("asp-1", [g("1")]), asp("asp-2", [g("1"), g("2", "pending")])])
    _use(monkeypatch, s)
    out = pr.sweep(apply=True)
    assert [a["id"] for a in out["archived"]] == ["asp-1"]
    assert s.writes() == [("aspirations-complete.sh", "--source", "world", "asp-1")]
    assert out["failures"] == []


def test_sweep_writes_agent_queue_with_agent_source(monkeypatch):
    s = FakeStore([], agent=[asp("asp-9", [g("1"), g("r", "pending", recurring=True)], priority="HIGH")])
    _use(monkeypatch, s)
    out = pr.sweep(apply=True)
    assert out["archived"] == []
    assert s.writes() == [("aspirations-update.sh", "--source", "agent", "asp-9", "priority", "MEDIUM")]
    assert out["flagged_recurring"][0]["recurring"] == 1


def test_sweep_lists_relocation_candidates_only_for_sprint_and_project(monkeypatch):
    rec = [g("1"), g("r1", "pending", recurring=True), g("r2", "pending", recurring=True)]
    s = FakeStore([asp("asp-p", rec, scope="project"), asp("asp-s", rec, scope="sprint"),
                   asp("asp-m", rec, scope="maintenance")])
    _use(monkeypatch, s)
    out = pr.sweep(apply=True)
    assert [c["id"] for c in out["relocation_candidates"]] == ["asp-p", "asp-s"]
    assert [x["id"] for x in out["relocation_candidates"][0]["recurring_goals"]] == ["r1", "r2"]
    assert s.writes() == []   # MEDIUM, so nothing to demote; relocation is the model's


def test_sweep_without_apply_writes_nothing(monkeypatch):
    s = FakeStore([asp("asp-1", [g("1")]), asp("asp-2", [g("1"), g("r", recurring=True)], priority="HIGH")])
    _use(monkeypatch, s)
    out = pr.sweep(apply=False)
    assert s.writes() == []
    assert out["counts"] == {"archived": 1, "demoted": 1}


def test_failed_archive_is_reported_and_the_rest_still_runs(monkeypatch):
    s = FakeStore([asp("asp-1", [g("1")]), asp("asp-2", [g("1")])], fail={"asp-1"})
    _use(monkeypatch, s)
    out = pr.sweep(apply=True)
    assert [a["id"] for a in out["archived"]] == ["asp-2"]
    assert out["failures"][0]["what"] == "archive asp-1"
    assert "needle_unmet" in out["failures"][0]["stderr"]


def _fresh(hours):
    return (NOW - dt.timedelta(hours=hours)).isoformat(timespec="seconds")


def test_finish_demotes_only_stale_high_with_a_set_last_selected(monkeypatch):
    world = [
        asp("asp-stale", [g("1", "pending")], priority="HIGH", last_selected=_fresh(72)),
        asp("asp-recent", [g("1", "pending")], priority="HIGH", last_selected=_fresh(3)),
        asp("asp-null", [g("1", "pending")], priority="HIGH", last_selected=None),
        asp("asp-busy", [g("1", "in-progress")], priority="HIGH", last_selected=_fresh(99)),
        asp("asp-med", [g("1", "pending")]),
    ]
    s = FakeStore(world)
    _use(monkeypatch, s)
    out = pr.finish(True, prior_archived=2, prior_demoted=1, relocated=3, now=NOW)
    assert out["priority"]["inflated"] is True        # 4/5 > 0.70
    assert [d["id"] for d in out["demoted_stale"]] == ["asp-stale"]
    assert out["skipped_null_last_selected"] == ["asp-null"]
    assert s.logged == [{"date": "2026-12-18", "event": "portfolio_review",
                         "details": "active:5 high:3 archived:2 demoted:2 relocated:3",
                         "trigger_reason": "evolve-portfolio-review"}]
    assert out["snapshot_logged"] is True


def test_finish_does_nothing_below_the_concentration_warning(monkeypatch):
    world = [asp("asp-h", [g("1", "pending")], priority="HIGH", last_selected=_fresh(500)),
             asp("asp-m", [g("1", "pending")])]
    s = FakeStore(world)
    _use(monkeypatch, s)
    out = pr.finish(True, 0, 0, 0, now=NOW)            # 1/2 = 0.5, not > 0.70
    assert out["demoted_stale"] == [] and out["priority"]["inflated"] is False
    assert [c[0] for c in s.writes()] == ["evolution-log-append.sh"]


def test_finish_warn_zero_disables_the_check(monkeypatch):
    s = FakeStore([asp("asp-h", [g("1", "pending")], priority="HIGH", last_selected=_fresh(500))])
    _use(monkeypatch, s, warn=0)
    out = pr.finish(True, 0, 0, 0, now=NOW)
    assert out["priority"]["inflated"] is False and out["demoted_stale"] == []


def test_finish_without_apply_plans_and_logs_nothing(monkeypatch):
    s = FakeStore([asp("asp-h", [g("1", "pending")], priority="HIGH", last_selected=_fresh(500))])
    _use(monkeypatch, s)
    out = pr.finish(False, 0, 0, 0, now=NOW)
    assert [d["id"] for d in out["demoted_stale"]] == ["asp-h"]
    assert s.writes() == [] and out["snapshot_logged"] is False
    assert out["snapshot"]["details"].startswith("active:1 high:0")


def test_timezone_aware_last_selected_is_compared_in_utc():
    aware = "2026-12-18T10:00:00+00:00"
    assert round(pr._hours_since(aware, NOW), 3) == 2.0
    assert pr._hours_since("not a time", NOW) is None


def test_main_exit_codes(monkeypatch, capsys):
    s = FakeStore([asp("asp-1", [g("1")])], fail={"asp-1"})
    _use(monkeypatch, s)
    assert pr.main(["--phase", "sweep", "--apply"]) == 1
    capsys.readouterr()
    s2 = FakeStore([asp("asp-1", [g("1")])])
    _use(monkeypatch, s2)
    assert pr.main(["--phase", "sweep", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["archived"][0]["id"] == "asp-1"


def test_read_failure_exits_1(monkeypatch, capsys):
    monkeypatch.setattr(pr, "_run", lambda *a, **k: (1, "", "daemon down"))
    assert pr.main(["--phase", "finish"]) == 1
    assert "daemon down" in json.loads(capsys.readouterr().out)["error"]


def test_sweep_refuses_finish_counts(monkeypatch):
    import pytest
    with pytest.raises(SystemExit) as e:
        pr.main(["--phase", "sweep", "--archived", "1"])
    assert e.value.code == 2
