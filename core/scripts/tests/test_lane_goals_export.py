"""lane-goals-export: /generate-domain-goals' dedup corpus, by script.

Pins the line format (asp|goal-id|status|priority|title, a "|" or newline in a
title flattened), the open filter (TERMINAL_STATUSES left out), lane order and
de-duplicated lanes, an unreadable lane named and exiting 1 rather than read
as empty, --out, bad lane ids exiting 2, and the skill wiring. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("lge", SCRIPTS / "lane-goals-export.py")
lge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lge)

LANES = {
    "asp-1": {"id": "asp-1", "goals": [
        {"id": "g-1-01", "status": "pending", "priority": "HIGH", "title": "Add a | pipe\nand line"},
        {"id": "g-1-02", "status": "completed", "priority": "LOW", "title": "done"},
        {"id": "g-1-03", "status": "blocked", "priority": "MEDIUM", "title": "waits"},
        {"id": "g-1-04", "status": "superseded", "priority": "LOW", "title": "gone"}]},
    "asp-2": {"id": "asp-2", "goals": [
        {"id": "g-2-01", "status": "in-progress", "priority": "MEDIUM", "title": "doing"}]},
}


def _fake(monkeypatch, missing=()):
    calls = []

    def run(script, *args):
        calls.append(args)
        asp = args[1]
        if asp in missing:
            return SimpleNamespace(returncode=1, stdout="", stderr="not found")
        return SimpleNamespace(returncode=0, stdout=json.dumps(LANES[asp]), stderr="")
    monkeypatch.setattr(lge, "_run", run)
    return calls


def test_lines(monkeypatch, capsys):
    calls = _fake(monkeypatch)
    assert lge.main(["--lanes", "asp-1, asp-2,asp-1"]) == 0
    cap = capsys.readouterr()
    assert cap.out.splitlines() == ["asp-1|g-1-01|pending|HIGH|Add a pipe and line",
                                    "asp-1|g-1-03|blocked|MEDIUM|waits",
                                    "asp-2|g-2-01|in-progress|MEDIUM|doing"]
    assert "asp-1=2 asp-2=1; 3 open goal(s)" in cap.err
    assert [c[1] for c in calls] == ["asp-1", "asp-2"] and calls[0][2:] == ("--source", "world")


def test_unreadable_lane_and_out(monkeypatch, capsys, tmp_path):
    _fake(monkeypatch, missing=("asp-2",))
    out = tmp_path / "corpus.txt"
    assert lge.main(["--lanes", "asp-1,asp-2", "--out", str(out)]) == 1
    assert out.read_text().count("\n") == 2
    cap = capsys.readouterr()
    assert cap.out == "" and "UNREADABLE (not counted as empty): asp-2" in cap.err
    assert lge.main(["--lanes", "g-1-01"]) == 2


def test_skill_calls_script():
    text = (REPO / ".claude/skills/generate-domain-goals/SKILL.md").read_text(encoding="utf-8")
    assert "lane-goals-export.sh --lanes" in text and "asp|goal-id|status|priority|title" in text
