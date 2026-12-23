"""reflection-obligation: /aspirations-learning-gate Phase 9.8's verdict, by script.

Pins the cadence arithmetic (0 and non-multiples skip without a board read), the
team-aware deferral (another agent's post defers; this agent's own posts and the
board automations do not), that an unreadable board fires rather than suppresses,
the default cadence when the meta cannot be read, JSONL and list board shapes, and
that the learning gate calls the script. No daemon: the IO helpers are replaced.
"""

import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("ro", SCRIPTS / "reflection-obligation.py")
ro = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ro)


def _jsonl(*authors):
    return "\n".join(json.dumps({"id": f"m{i}", "author": a}) for i, a in enumerate(authors))


def test_cadence_skip():
    assert ro.verdict(0, 15, _jsonl("bravo"), "alpha")["verdict"] == "skip"
    assert ro.verdict(14, 15, _jsonl("bravo"), "alpha")["verdict"] == "skip"
    assert ro.verdict(30, 15, _jsonl(), "alpha")["verdict"] == "fire"


def test_deferral_counts_other_agents_only():
    out = ro.verdict(15, 15, _jsonl("alpha", "bravo", "owncloud-sync", "charlie", "bravo"), "alpha")
    assert out["verdict"] == "defer" and out["authors"] == ["bravo", "charlie"]
    assert ro.verdict(15, 15, _jsonl("alpha", "owncloud-sync", ""), "alpha")["verdict"] == "fire"
    lst = json.dumps([{"author": "delta"}])
    assert ro.verdict(15, 15, lst, "alpha")["authors"] == ["delta"]


def test_unreadable_board_fires():
    out = ro.verdict(15, 15, None, "alpha")
    assert out["verdict"] == "fire" and out["board_unreadable"] is True


def test_cli_default_cadence_and_no_read_on_skip(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(ro, "read_cadence", lambda: (15, "default"))
    reads = []
    monkeypatch.setattr(ro, "read_board", lambda: reads.append(1) or _jsonl("bravo"))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert ro.main(["--productive", "7"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "skip" and reads == []
    assert ro.main(["--productive", "15"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "defer" and out["cadence_source"] == "default" and reads == [1]
    f = tmp_path / "board.jsonl"
    f.write_text(_jsonl("alpha"))
    ro.main(["--productive", "15", "--board-file", str(f)])
    assert json.loads(capsys.readouterr().out)["verdict"] == "fire"


def test_read_cadence_falls_back(monkeypatch):
    class P:
        def __init__(self, rc, out):
            self.returncode, self.stdout = rc, out
    monkeypatch.setattr(ro, "_run", lambda *a: P(0, "12\n"))
    assert ro.read_cadence() == (12, "meta")
    for p in (P(1, ""), P(0, "null"), P(0, "0"), P(0, "not json")):
        monkeypatch.setattr(ro, "_run", lambda *a, p=p: p)
        assert ro.read_cadence() == (15, "default")


def test_learning_gate_calls_the_script():
    skill = (REPO / ".claude/skills/aspirations-learning-gate/SKILL.md").read_text(encoding="utf-8")
    phase = skill[skill.index("## Phase 9.8"):skill.index("## Pre-Fetched Research Application")]
    assert "Bash: reflection-obligation.sh --productive {productive_goals_this_session}" in phase
    assert "board-read.sh" not in phase
    assert "meta/reflection-strategy.yaml" in phase and "coordination board" in phase
    assert 'Log: "OBLIGATION: full-cycle reflection after' in phase
