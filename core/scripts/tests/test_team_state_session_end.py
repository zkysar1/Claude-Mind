"""team-state-session-end: the mechanical half of /aspirations-consolidate Step 8.87.

Every test injects the command runner over an in-memory row, so none reads or
writes the real team-state or runs goal-selector.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "team-state-session-end.py"
CMD_SH = SCRIPTS / "team-state-session-end.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md"

spec = importlib.util.spec_from_file_location("team_state_session_end", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

NOW = "2026-12-19T12:00:00"
BLOCKED = {"bottlenecks": [
    {"goal_id": "g-%d-1" % i, "title": "t%d" % i, "cause": "c", "downstream_count": 9 - i,
     "downstream_ids": [], "aspiration_id": "asp-%d" % i} for i in range(4)]}


class Team:
    def __init__(self, row, drop=(), fail=(), blocked=BLOCKED):
        self.row, self.drop, self.fail, self.blocked = dict(row), drop, fail, blocked
        self.writes, self.reads = [], 0

    def __call__(self, script, *args, stdin=None):
        if script in self.fail:
            return 1, "", "down"
        if script == "team-state-read.sh":
            self.reads += 1
            return 0, json.dumps(self.row), ""
        if script == "team-state-update.sh":
            field, value = args[1], json.loads(stdin)
            self.writes.append((field, value))
            if field.startswith("agent_status."):
                self.row[field.rsplit(".", 1)[1]] = value
                for k in self.drop:
                    self.row.pop(k, None)
            return 0, "Updated", ""
        if script == "goal-selector.sh":
            return 0, json.dumps(self.blocked), ""
        return 0, "", ""


def test_writes_three_leaves_checks_the_row_and_refreshes_top_3():
    t = Team({"beliefs": [1], "last_fresh_eyes_run": {}, "in_flight": None})
    rc, r = m.session_end("alpha", 4, run=t, now=NOW)
    assert rc == 0 and r["lost"] == [] and r["watched"] == {"beliefs": True, "last_fresh_eyes_run": True}
    assert t.writes[:3] == [("agent_status.alpha.last_active", NOW),
                            ("agent_status.alpha.current_focus", "session ended"),
                            ("agent_status.alpha.session_goals_completed", 4)]
    field, cb = t.writes[3]
    assert field == "critical_blockers" and len(cb) == 3 and r["critical_blockers"] == 3
    assert cb[0] == {"goal_id": "g-0-1", "title": "t0", "cause": "c", "downstream_count": 9,
                     "updated_by": "alpha", "updated_at": NOW}
    assert r["blocked"] == BLOCKED and t.reads == 2


def test_a_lost_key_exits_1_and_names_it():
    t = Team({"beliefs": [1], "last_fresh_eyes_run": {}}, drop=("beliefs",))
    rc, r = m.session_end("alpha", 1, run=t, now=NOW)
    assert rc == 1 and r["lost"] == ["beliefs"] and r["watched"]["beliefs"] is False


def test_no_bottlenecks_writes_no_critical_blockers():
    t = Team({}, blocked={"bottlenecks": []})
    rc, r = m.session_end("alpha", 0, run=t, now=NOW)
    assert rc == 0 and [w[0] for w in t.writes if w[0] == "critical_blockers"] == []


def test_failed_write_exits_1():
    t = Team({}, fail=("team-state-update.sh",))
    rc, r = m.session_end("alpha", 0, run=t, now=NOW)
    assert rc == 1 and len(r["failed_writes"]) == 4  # three leaves + critical_blockers


def test_unreadable_row_exits_3_before_any_write():
    t = Team({}, fail=("team-state-read.sh",))
    rc, r = m.session_end("alpha", 0, run=t, now=NOW)
    assert rc == 3 and t.writes == []


def test_selector_failure_is_reported_not_fatal():
    t = Team({}, fail=("goal-selector.sh",))
    rc, r = m.session_end("alpha", 0, run=t, now=NOW)
    assert rc == 0 and "blocked_error" in r


def test_main_needs_an_agent(monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert m.main(["--goals", "1"], run=Team({})) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--goals" in proc.stdout


def test_skill_8_87_calls_the_command():
    text = SKILL.read_text(encoding="utf-8")
    s = text[text.index("8.87. Team State Session Summary"):text.index("8.9. Release Held Claims")]
    assert "bash core/scripts/team-state-session-end.sh --goals" in s
    assert "history-diff.sh" in s and "critical_blockers" in s and "blocked_data" in s
    assert "FOR EACH (leaf, value)" not in s
