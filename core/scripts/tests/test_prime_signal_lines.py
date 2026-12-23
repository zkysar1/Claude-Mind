"""prime-signal-lines: /prime's Boredom line and pending-encodings block, by script.

Pins the Boredom line (omitted on a clean state; top 3 per-goal streaks by value;
the ratio over counted_goals_this_session, the list, never the int counter; the
warning at 4; the ceiling read from config), the pending-encodings lines (other
agents only, first tag as node, minutes ago), the reads with --mark-read, an
unreadable source omitting only its part, and the skill wiring. No daemon.
"""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("psl", SCRIPTS / "prime-signal-lines.py")
psl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(psl)


def test_boredom_line():
    assert psl.boredom_line(None) is None
    assert psl.boredom_line({"signals": {"routine_streak_global": 0}, "routine_streaks": {"g-1": 0}}) is None
    ls = {"signals": {"routine_streak_global": 2, "routine_count_total": 3},
          "routine_streaks": {"g-a": 1, "g-b": 4, "g-c": 2, "g-d": 3, "g-e": 0},
          "counted_goals_this_session": ["x", "y", "z", "w"], "goals_completed_this_session": 9}
    assert psl.boredom_line(ls) == ("Boredom: routine_streak_global=2 (auto-deep at 5) | "
                                    "per-goal: g-b=4, g-d=3, g-c=2 | session: 3/4 routine")
    warn = psl.boredom_line({"signals": {"routine_streak_global": 4, "routine_count_total": 1}}, 5)
    assert warn == ("Boredom: ⚠ routine_streak_global=4 (auto-deep at 5) | per-goal: none | "
                    "session: 1 routine — pattern-matching risk")
    assert psl.ceiling() == 5


def test_pending_encodings():
    now = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
    posts = [{"author": "me", "tags": ["n1"], "timestamp": "2026-12-19T07:50:00"},
             {"author": "beta", "tags": ["sys/node-a", "x"], "timestamp": "2026-12-19T07:48:30"},
             {"author": "gamma", "tags": [], "timestamp": "bad"}]
    got = psl.pending_encodings(posts, "me", now)
    assert [(e["author"], e["node_key"], e["minutes_ago"]) for e in got] == [
        ("beta", "sys/node-a", 11), ("gamma", "?", None)]
    assert psl.encodings_block(got) == ["Pending encodings (cross-agent, 30m):",
                                        "  beta → sys/node-a (11m ago)", "  gamma → ? (?m ago)"]
    assert psl.encodings_block([]) == []


def test_main_reads_and_degrades(monkeypatch, capsys):
    calls = []

    def run(script, *args):
        calls.append((script, args))
        if script == "wm-read.sh":
            return SimpleNamespace(returncode=1, stdout="", stderr="no daemon")
        post = {"author": "beta", "tags": ["n"], "timestamp": datetime.now(timezone.utc).isoformat()}
        return SimpleNamespace(returncode=0, stdout=json.dumps(post) + "\n", stderr="")
    monkeypatch.setattr(psl, "_run", run)
    assert psl.main(["--agent", "me"]) == 0
    cap = capsys.readouterr()
    assert cap.out.splitlines()[0] == "Pending encodings (cross-agent, 30m):"
    assert "loop_state unreadable" in cap.err
    assert ("board-read.sh", ("--channel", "coordination", "--type", "encoding", "--since", "30m",
                              "--json", "--mark-read")) in calls


def test_skill_calls_script():
    text = (REPO / ".claude/skills/prime/SKILL.md").read_text(encoding="utf-8")
    assert "5.5a. Bash: bash core/scripts/prime-signal-lines.sh" in text
    assert "top3 = top 3 per_goal entries" not in text
    assert "loop_state.goals_completed_this_session" not in text  # verify-learning's  check
