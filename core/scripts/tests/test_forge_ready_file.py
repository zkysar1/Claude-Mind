"""Tests for forge-ready-file.py (spark Phase 6.5 / evolve Step 9 forge-goal filing).

Every test injects a fake `run` holding a goal store in a list, so nothing live is touched.
"""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "forge-ready-file.py"
_spec = importlib.util.spec_from_file_location("forge_ready_file", SCRIPT)
frf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(frf)

BASE = ["--gap-id", "gap-007", "--procedure-name", "csv-diff", "--source", "world",
        "--asp-id", "asp-020", "--details", "Gap gap-007 detected in Phase 6.5 from g-20-03",
        "--trigger-reason", "immediate-learning-forge"]


class Store:
    def __init__(self, goals=(), gate_rc=0, query_rc=0, swallow=0, add_rc=0, add_status="pending"):
        self.goals, self.add_status = list(goals), add_status
        self.gate_rc, self.query_rc, self.swallow, self.add_rc = gate_rc, query_rc, swallow, add_rc
        self.calls, self.logged, self.added = [], [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append(script)
        if script == "forge-gate-check.sh":
            assert args == ("gap-007",)
            return self.gate_rc, "gap-007 BLOCK times_encountered" if self.gate_rc else "PASS", ""
        if script == "aspirations-query.sh":
            if self.query_rc:
                return self.query_rc, "", "daemon down"
            if args[0] == "--goal-field":
                rows = [g for g in self.goals if g.get("origin_signal") == args[2]]
            else:
                rows = [g for g in self.goals if args[1] in g.get("title", "")]
            return 0, json.dumps(rows), ""
        if script == "aspirations-add-goal.sh":
            assert args == ("--source", "world", "asp-020")
            if self.add_rc:
                return self.add_rc, "", "refused"
            g = json.loads(stdin)
            self.added.append(g)
            gid = "g-20-%02d" % (10 + len(self.added))
            if self.swallow:
                self.swallow -= 1
            else:
                self.goals.append(dict(g, goal_id=gid, status=self.add_status))
            return 0, json.dumps({"id": gid}), ""
        if script == "evolution-log-append.sh":
            self.logged.append(json.loads(stdin))
            return 0, "", ""
        raise AssertionError(script)


def run_main(capsys, store, extra=()):
    assert frf.main(BASE + list(extra), run=store) == 0
    return json.loads(capsys.readouterr().out)


def test_files_the_canonical_goal_and_logs_it(capsys):
    s = Store()
    r = run_main(capsys, s)
    assert r == {"filed": True, "goal_id": "g-20-11", "skipped_reason": None}
    (g,) = s.added
    assert g == {"title": "Forge skill: csv-diff", "skill": "/forge-skill", "args": "skill gap-007",
                 "priority": "MEDIUM", "origin_signal": "idea:forge-ready-gap-007",
                 "verification": {"outcomes": [
                     "Gap gap-007 disposition recorded on the gap: forged, satisfied-by-extension or dismissed"]}}
    (row,) = s.logged
    assert row["event"] == "forge-ready" and row["trigger_reason"] == "immediate-learning-forge"
    assert row["details"].startswith("Gap gap-007 detected")
    datetime.strptime(row["date"], "%Y-%m-%d")  # the store refuses a full timestamp (guard-636)


def test_gate_block_and_unknown_skip_before_any_probe(capsys):
    s = Store(gate_rc=1)
    assert run_main(capsys, s)["skipped_reason"] == "gate_block"
    assert s.calls == ["forge-gate-check.sh"]
    assert run_main(capsys, Store(gate_rc=2))["skipped_reason"] == "gate_unknown"


def test_gate_checked_skips_the_per_gap_gate(capsys):
    s = Store(gate_rc=1)
    assert run_main(capsys, s, ["--gate-checked"])["filed"] is True
    assert "forge-gate-check.sh" not in s.calls


def test_open_duplicate_by_signal_or_legacy_title_skips(capsys):
    s = Store([{"goal_id": "g-1-01", "status": "pending", "origin_signal": "idea:forge-ready-gap-007"}])
    assert run_main(capsys, s) == {"filed": False, "goal_id": None, "skipped_reason": "duplicate",
                                   "detail": "g-1-01"}
    s = Store([{"goal_id": "g-1-02", "status": "in-progress", "title": "Forge skill: csv-diff",
                "origin_signal": "idea:forge-ready-gap-007-20260101"}])
    assert run_main(capsys, s)["skipped_reason"] == "duplicate" and s.added == []


def test_a_parked_or_blocked_duplicate_skips(capsys):
    for status in ("candidate", "blocked"):
        s = Store([{"goal_id": "g-1-03", "status": status, "origin_signal": "idea:forge-ready-gap-007"}])
        assert run_main(capsys, s)["skipped_reason"] == "duplicate" and s.added == []


def test_a_goal_intake_parks_as_candidate_reads_back_once(capsys):
    s = Store(add_status="candidate")
    r = run_main(capsys, s)
    assert r["filed"] is True and r["goal_id"] == "g-20-11" and len(s.added) == 1


def test_a_closed_old_goal_does_not_block(capsys):
    s = Store([{"goal_id": "g-1-01", "status": "skipped", "origin_signal": "idea:forge-ready-gap-007"}])
    assert run_main(capsys, s)["filed"] is True


def test_probe_error_fails_closed(capsys):
    s = Store(query_rc=1)
    assert run_main(capsys, s)["skipped_reason"] == "probe_error" and s.added == []


def test_swallowed_write_is_retried_once(capsys):
    s = Store(swallow=1)
    r = run_main(capsys, s)
    assert r["filed"] is True and len(s.added) == 2 and r["goal_id"] == "g-20-12"


def test_two_swallowed_writes_fail_loudly(capsys):
    s = Store(swallow=2)
    r = run_main(capsys, s)
    assert r["skipped_reason"] == "readback_failed" and s.logged == []


def test_refused_add_is_reported(capsys):
    assert run_main(capsys, Store(add_rc=2))["skipped_reason"] == "add_failed"
