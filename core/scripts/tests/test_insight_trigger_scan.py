"""insight-trigger-scan: /aspirations-select's insight-trigger scan, by script.

Pins the tag parsing (severity, defaulting to informs; affects; action type),
the addressing filter (a requires_action_by that names this agent is all a
finding needs; none, or another agent, is skipped), the 72 h window,
the reply check against this agent's own replies on the same read, the stale
guard (all affected goals terminal -> stale; an unknown status keeps the trigger
actionable), goal-status resolution from aspirations-query rows (superseded
copies ignored, a census tombstone's terminal_status used), the stale ack's
fixed text, an unreadable board as an error, and that select calls the script.
No daemon: the IO helper is replaced or rows come from files.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("its", SCRIPTS / "insight-trigger-scan.py")
its = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(its)


def _f(mid, tags, author="bravo", typ="finding", reply_to=None, text="t"):
    return {"id": mid, "author": author, "type": typ, "tags": tags, "reply_to": reply_to, "text": text}


def _same(tag, self_name):
    return tag == self_name


def test_filtering_and_parsing():
    posts = [
        _f("m1", ["insight_trigger", "severity:invalidates", "affects:g-1-1", "requires_action_by:alpha",
                  "action_type:investigate"]),
        _f("m2", ["insight_trigger", "severity:constrains", "affects:g-1-2", "requires_action_by:charlie"]),
        _f("m3", ["insight_trigger", "severity:enables", "affects:g-1-3"]),
        _f("m4", ["insight_trigger", "affects:g-1-4", "requires_action_by:alpha"]),
        _f("m5", ["insight_trigger", "severity:informs", "requires_action_by:alpha"]),
        _f("r5", ["ack"], author="alpha", typ="status", reply_to="m5"),
        _f("m6", ["a-topic"]),
    ]
    out = its.scan(posts, "alpha", lambda g: "pending", targets=_same)
    ids = [a["id"] for a in out["actionable"]]
    assert ids == ["m1", "m4"]
    assert out["actionable"][0]["severity"] == "invalidates"
    assert out["actionable"][0]["action_type"] == "investigate"
    assert out["actionable"][1]["severity"] == "informs"
    assert out["skipped_other_agent"] == 2 and out["skipped_replied"] == 1


def test_a_finding_that_names_this_agent_needs_no_second_tag():
    """A monitor posted its alarm with requires_action_by and action_type only, and a
    peer named two agents in one finding. The scan skipped the first and served only
    the last name of the second, so each reached nobody it was meant for."""
    alarm = _f("m1", ["requires_action_by:alpha", "action_type:investigate"])
    pair = _f("m2", ["requires_action_by:alpha", "requires_action_by:bravo"], author="omni")
    for me, want in (("alpha", ["m1", "m2"]), ("bravo", ["m2"]), ("charlie", [])):
        out = its.scan([alarm, pair], me, lambda g: "pending", targets=_same)
        assert [a["id"] for a in out["actionable"]] == want, me


def test_the_window_is_the_one_of_the_coordination_scan(monkeypatch, capsys):
    """Reading 24 h, an agent that was stopped for longer than a day never saw what
    had been addressed to it."""
    asked = []
    monkeypatch.setattr(its, "_run", lambda s, *a, stdin=None: asked.append((s, a))
                        or SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert its.main([]) == 0
    capsys.readouterr()
    [(script, args)] = asked
    assert script == "board-read.sh"
    assert args[args.index("--since") + 1] == "72h"


def test_stale_guard():
    posts = [_f("m1", ["insight_trigger", "affects:g-1-1", "affects:g-1-2", "requires_action_by:alpha"]),
             _f("m2", ["insight_trigger", "affects:g-2-1", "affects:g-2-2", "requires_action_by:alpha"]),
             _f("m3", ["insight_trigger", "affects:g-3-1", "requires_action_by:alpha"])]
    status = {"g-1-1": "completed", "g-1-2": "expired", "g-2-1": "skipped", "g-2-2": "pending",
              "g-3-1": "unknown"}
    out = its.scan(posts, "alpha", status.get, targets=_same)
    assert out["stale"] == [{"id": "m1", "affected": ["g-1-1", "g-1-2"]}]
    m2, m3 = out["actionable"]
    assert m2["affected_live"] == ["g-2-2"] and m2["affected_terminal"] == ["g-2-1"]
    assert m3["affected_unknown"] == ["g-3-1"] and m3["affected_live"] == []


def test_goal_status_resolution(monkeypatch):
    def fake(rows, rc=0):
        return lambda *a, **k: SimpleNamespace(returncode=rc, stdout=json.dumps(rows), stderr="")
    monkeypatch.setattr(its, "_run", fake([{"id": "g", "status": "superseded"}, {"id": "g", "status": "pending"}]))
    assert its.goal_status("g") == "pending"
    monkeypatch.setattr(its, "_run", fake([{"disposition": "evicted", "terminal_status": "completed"}]))
    assert its.goal_status("g") == "completed"
    monkeypatch.setattr(its, "_run", fake([]))
    assert its.goal_status("g") == "unknown"
    monkeypatch.setattr(its, "_run", fake({"error": "x"}, rc=1))
    assert its.goal_status("g") == "unknown"


def test_cli_ack_and_unreadable(monkeypatch, tmp_path, capsys):
    board = tmp_path / "b.jsonl"
    board.write_text(json.dumps(_f("m1", ["insight_trigger", "affects:g-1-1", "requires_action_by:alpha"])))
    status = tmp_path / "s.json"
    status.write_text(json.dumps({"g-1-1": "completed"}))
    posted = []
    monkeypatch.setattr(its, "_run", lambda s, *a, stdin=None: posted.append((s, a, stdin))
                        or SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(its, "_targets", _same)
    monkeypatch.setattr(its.scan, "__defaults__", (_same,))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert its.main(["--board-file", str(board), "--status-file", str(status), "--ack-stale"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["acked"] == ["m1"]
    script, args, stdin = posted[0]
    # board-post.sh refuses a post without a channel, so until 2026-12-26 no stale finding was ever acked
    assert script == "board-post.sh" and args == ("--channel", "findings", "--reply-to", "m1")
    assert stdin.startswith("Stale insight trigger — affected goal(s) g-1-1 already terminal")
    monkeypatch.setattr(its, "_run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="down"))
    assert its.main([]) == 2
    assert "down" in json.loads(capsys.readouterr().out)["error"]


def test_select_calls_the_script():
    skill = (REPO / ".claude/skills/aspirations-select/SKILL.md").read_text(encoding="utf-8")
    assert "Bash: insight-trigger-scan.sh --ack-stale" in skill
    assert "board-read.sh --channel findings --type finding" not in skill


def test_real_addressing_accepts_bare_name():
    assert its._targets("alpha", "alpha") is True
    assert its._targets("charlie", "alpha") is False
