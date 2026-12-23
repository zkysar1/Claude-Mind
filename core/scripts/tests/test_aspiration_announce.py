"""Tests for aspiration-announce.py (create-aspiration Steps 7, 8.5, 8.6). Injected runner."""
import importlib.util
import json
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("aa", HERE.parent / "aspiration-announce.py")
aa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aa)

TODAY = date(2026, 12, 19)
ASPS = {"asp-310": {"id": "asp-310", "title": "Harden retries", "motivation": "flaky deploys",
                    "priority": "HIGH", "goals": [{"title": "Find flake", "status": "pending"}]}}
ACTIVE = [{"id": "asp-002", "title": "Old", "priority": "LOW", "goals": [{"status": "completed"}, {"status": "pending"}]},
          {"id": "asp-310", "title": "Harden retries", "priority": "HIGH", "goals": [{"status": "pending"}]},
          {"id": "asp-101", "title": "Mid", "priority": "MEDIUM", "goals": []},
          {"id": "asp-050", "title": "Top", "priority": "HIGH", "goals": []}]


class Store:
    def __init__(self, fail=()):
        self.fail, self.calls, self.logged = set(fail), [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script,) + args)
        if script in self.fail:
            return 1, "", "down"
        if script == "aspirations-read.sh":
            if "--active-compact" in args:
                return 0, json.dumps(ACTIVE), ""
            return 0, json.dumps(ASPS.get(args[-1])), ""
        if script == "evolution-log-append.sh":
            self.logged.append(json.loads(stdin))
        return 0, "", ""


def test_from_user_logs_user_directive_and_skips_priority_review():
    s = Store()
    r = aa.announce("from-user", "", [("asp-310", None)], run=s, today=TODAY)
    assert s.logged == [{"date": "2026-12-19", "event": "aspiration_created", "details": "asp-310: Harden retries",
                         "trigger_reason": "from-user", "origin_signal": "user_directive"}]
    assert r["priority_review"] is None and len(r["notifications"]) == 1
    assert not any(c[0] == "pending-questions-add.sh" for c in s.calls)


def test_notification_summary():
    r = aa.announce("from-user", "", [("asp-310", None)], run=Store(), today=TODAY)
    n = r["notifications"][0]
    assert n["subject"] == "New Aspiration Created: Harden retries"
    assert n["message"] == "asp-310: Harden retries\nMotivation: flaky deploys\nGoals (1):\n  - Find flake"


def test_from_self_logs_evidence_and_files_ranked_priority_review():
    s = Store()
    r = aa.announce("from-self", "phase-a", [("asp-310", "board_post:f-218")], run=s, today=TODAY)
    assert s.logged[0]["origin_signal"] == "board_post:f-218" and s.logged[0]["trigger_reason"] == "from-self: phase-a"
    pq = [c for c in s.calls if c[0] == "pending-questions-add.sh"][0]
    assert pq[1:9] == ("--id", "pq-priority-review-2026-12-19", "--type", "priority-review",
                       "--context", "priority-review", "--aspiration", "asp-310")
    q = pq[pq.index("--question") + 1]
    assert "1. [HIGH] asp-050: Top (0/0 goals)\n2. [HIGH] asp-310: Harden retries (0/1 goals)\n3. [MEDIUM] asp-101" in q
    assert "4. [LOW] asp-002: Old (1/2 goals)" in q and "NEW this batch: asp-310 (Harden retries)" in q
    assert r["priority_review"] == {"filed": True, "id": "pq-priority-review-2026-12-19"}
    assert r["notifications"][-1]["subject"] == "Priority Review: 4 Active Aspirations (1 new)"
    assert r["notifications"][-1]["category"] == "decision-needed"


def test_unreadable_aspiration_is_reported_and_not_logged():
    s = Store()
    r = aa.announce("from-user", "", [("asp-999", None)], run=s, today=TODAY)
    assert r["errors"] == ["asp-999: not found"] and s.logged == []


def test_log_failure_is_reported_but_notification_still_built():
    r = aa.announce("from-user", "", [("asp-310", None)], run=Store(fail={"evolution-log-append.sh"}), today=TODAY)
    assert r["logged"] == [] and len(r["errors"]) == 1 and len(r["notifications"]) == 1


def test_main_requires_evidence_in_from_self(capsys):
    assert aa.main(["--mode", "from-self", "--asp", "asp-310"], run=Store()) == 2
    capsys.readouterr()
    assert aa.main(["--mode", "from-user", "--asp", "asp-310"], run=Store()) == 0
    assert json.loads(capsys.readouterr().out)["logged"] == ["asp-310"]
