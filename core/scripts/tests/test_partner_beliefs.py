"""partner-beliefs: /fresh-eyes-review Phase 2.6b's belief signals, by script.

Pins the filter (only partners' beliefs about this agent; this agent's own list
skipped), the staleness and weight arithmetic (x1.0 within 14 days, x0.5 after,
x0.5 when last_observed is unparseable), the answered test (our post, after
last_observed, tagged with the holder or replying to the holder's post), an
unread board as "unread" rather than "not answered", belief text kept whole,
team-state errors, and that the skill calls the script. No daemon.
"""

import datetime as dt
import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("pb", SCRIPTS / "partner-beliefs.py")
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)

TODAY = dt.date(2026, 12, 19)
LONG = "alpha has moved off the product lane " + "x" * 300 + " rather than deprioritised by any one agent"
STATUS = {
    "alpha": {"beliefs": [{"about": "bravo", "belief": "own list", "confidence": 0.9,
                           "last_observed": "2026-12-18T00:00:00"}]},
    "bravo": {"beliefs": [{"about": "alpha", "belief": LONG, "confidence": 0.8,
                           "last_observed": "2026-12-10T08:00:00"}]},
    "charlie": {"beliefs": [{"about": "alpha", "belief": "c", "confidence": 0.6,
                             "last_observed": "2026-11-01"},
                            {"about": "delta", "belief": "not us", "confidence": 1.0,
                             "last_observed": "2026-12-18"}]},
    "delta": {"beliefs": None},
    "echo": {"beliefs": [{"about": "alpha", "belief": "e", "confidence": 0.5, "last_observed": "soon"}]},
}


def test_filter_and_weights():
    out = pb.signals(STATUS, "alpha", [], TODAY)
    assert [s["holder"] for s in out] == ["bravo", "charlie", "echo"]
    b, c, e = out
    assert b["staleness_days"] == 9 and b["weight"] == 0.8 and b["claim"] == LONG
    assert c["staleness_days"] == 48 and c["weight"] == 0.3
    assert e["staleness_days"] is None and e["weight"] == 0.25
    assert all(s["answered_by"] is None for s in out)


def test_answered_rules():
    posts = [
        {"id": "p0", "author": "bravo", "timestamp": "2026-12-11T00:00:00"},
        {"id": "a-early", "author": "alpha", "timestamp": "2026-12-09T00:00:00", "tags": ["bravo"]},
        {"id": "a-other", "author": "alpha", "timestamp": "2026-12-12T00:00:00", "tags": ["charlie-x"]},
        {"id": "a-reply", "author": "alpha", "timestamp": "2026-12-13T00:00:00", "reply_to": "p0"},
        {"id": "a-tag", "author": "alpha", "timestamp": "2026-12-14T00:00:00", "tags": "x,bravo"},
        {"id": "x-tag", "author": "delta", "timestamp": "2026-12-14T00:00:00", "tags": ["bravo"]},
    ]
    out = {s["holder"]: s for s in pb.signals(STATUS, "alpha", posts, TODAY)}
    assert out["bravo"]["answered_by"] == "a-reply"
    assert out["charlie"]["answered_by"] is None
    assert pb.signals(STATUS, "alpha", None, TODAY)[0]["answered_by"] is None


def test_cli(tmp_path, capsys, monkeypatch):
    team = tmp_path / "t.json"
    team.write_text(json.dumps({"agent_status": STATUS}))
    board = tmp_path / "b.jsonl"
    board.write_text(json.dumps({"id": "a1", "author": "alpha", "timestamp": "2026-12-15T00:00:00",
                                 "tags": ["bravo"]}) + "\n")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert pb.main(["--team-file", str(team), "--board-file", str(board), "--today", "2026-12-19"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["answered_check"] == "read" and out["signals"][0]["answered_by"] == "a1"
    monkeypatch.setattr(pb, "read_board", lambda since: (None, 0))
    assert pb.main(["--team-file", str(team), "--today", "2026-12-19"]) == 0
    assert json.loads(capsys.readouterr().out)["answered_check"] == "unread"
    team.write_text("[]")
    assert pb.main(["--team-file", str(team)]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


def test_skill_calls_the_script():
    skill = (REPO / ".claude/skills/fresh-eyes-review/SKILL.md").read_text(encoding="utf-8")
    # The read runs inside fresh-eyes-briefing-reads.sh, which calls partner-beliefs.sh.
    assert "partner-beliefs.sh" in skill and "fresh-eyes-briefing-reads.sh" in skill
    assert "staleness_days = (today - date(b.last_observed)).days" not in skill
    assert "READ EACH BELIEF TO FULL LENGTH" in skill
