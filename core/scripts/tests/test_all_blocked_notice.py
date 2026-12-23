"""all-blocked-notice: the mechanical half of /aspirations-all-blocked Step B7.1.

Every test injects `run`, so none reads or writes working memory.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "all-blocked-notice.py"
CMD_SH = SCRIPTS / "all-blocked-notice.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-all-blocked" / "SKILL.md"

spec = importlib.util.spec_from_file_location("all_blocked_notice", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

NOW = datetime(2026, 12, 19, 12, 0, 0)


class WM:
    def __init__(self, slots=None, fail=None):
        self.slots, self.fail, self.calls = slots or {}, fail, []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        if args and args[0] == self.fail:
            return 1, "", "daemon down"
        if script == "wm-read.sh":
            v = self.slots.get(args[0])
            return 0, ("null\n" if v is None else json.dumps(v)), ""
        return 0, "", ""


BLOCKERS = [
    {"blocker_id": "infra-a", "reason": "store unreachable", "detected_at": "2026-12-19T09:00:00",
     "affected_goals": ["g-1", "g-2"], "unblocking_goal": "g-9", "resolution": None},
    {"id": "blk-b", "failure_reason": "credential missing", "created_at": "2026-12-18T12:00:00",
     "affected_goals": ["g-3", "g-4", "g-5"], "unblocking_goal": "g-8"},
    {"blocker_id": "done", "reason": "fixed", "resolution": "cleared"},
]


def test_due_with_no_prior_notice_builds_the_summary_from_both_writers_keys():
    rc, r = m.check(run=WM({"known_blockers": BLOCKERS}), now=NOW, cfg=(True, 2))
    assert rc == 0 and r["due"] and r["count"] == 2 and r["why"] == "no all-blocked notice yet"
    assert r["summary"] == ("• store unreachable (blocked 3h, 2 goals)\n  Unblock: g-9\n"
                            "• credential missing (blocked 24h, 3 goals)\n  Unblock: g-8")
    assert r["widest"]["id"] == "blk-b"


def test_inside_the_window_is_not_due():
    log = [{"blocker_id": "_all_blocked", "sent_at": "2026-12-19T11:00:00"},
           {"blocker_id": "infra-a", "sent_at": "2026-12-19T06:00:00"}]
    rc, r = m.check(run=WM({"proactive_escalation_log": log, "known_blockers": BLOCKERS}),
                    now=NOW, cfg=(True, 2))
    assert rc == 0 and not r["due"] and "inside the 2h window" in r["why"]


def test_after_the_window_is_due_again():
    log = [{"blocker_id": "_all_blocked", "sent_at": "2026-12-19T08:00:00"}]
    rc, r = m.check(run=WM({"proactive_escalation_log": log}), now=NOW, cfg=(True, 2))
    assert r["due"] and "window passed" in r["why"]
    assert r["summary"] == m.EMPTY_SUMMARY and r["widest"] is None


def test_notify_off_reads_nothing():
    w = WM()
    rc, r = m.check(run=w, now=NOW, cfg=(False, 2))
    assert not r["due"] and w.calls == []


def test_unreadable_log_is_not_due_and_exits_1():
    rc, r = m.check(run=WM(fail="proactive_escalation_log"), now=NOW, cfg=(True, 2))
    assert rc == 1 and not r["due"] and "unreadable" in r["why"]


def test_unknown_age_is_said_not_guessed():
    rows, text = m.summarize([{"reason": "x", "affected_goals": []}], NOW)
    assert rows[0]["age_hours"] is None and "for an unknown time" in text


def test_record_appends_the_synthetic_entry():
    w = WM()
    rc, r = m.record(run=w, now=NOW)
    assert rc == 0 and r["recorded"]
    script, args, stdin = w.calls[0]
    assert (script, args) == ("wm-append.sh", ("proactive_escalation_log",))
    assert json.loads(stdin) == {"blocker_id": "_all_blocked", "sent_at": "2026-12-19T12:00:00"}


def test_record_failure_exits_1():
    rc, r = m.record(run=WM(fail="proactive_escalation_log"), now=NOW)
    assert rc == 1 and not r["recorded"]


def test_config_reads_the_escalation_section():
    notify, window = m.config()
    assert notify is True and window == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "record" in proc.stdout


def test_skill_b71_uses_the_command():
    text = SKILL.read_text(encoding="utf-8")
    b71 = text[text.index("## Step B7.1"):text.index("## Step B7.2")]
    assert "bash core/scripts/all-blocked-notice.sh" in b71
    assert "all-blocked-notice.sh record" in b71
    assert "Notify the user" in b71
    assert "hours_since(" not in b71
