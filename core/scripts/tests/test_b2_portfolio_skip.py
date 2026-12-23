"""b2-portfolio-skip: /aspirations-all-blocked B2's unchanged-portfolio skip, by script.

Pins the skip compare (int counter, list length, null mark, mismatch), the
unreadable slot never skipping, mark-empty's read-merge-write keeping every
other key, the --completed fallback to the count read now, the fail-open
mark (exit 0 with an error), and that the skill calls the script. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("bps", SCRIPTS / "b2-portfolio-skip.py")
bps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bps)


def test_check_compare():
    assert bps.check({"goals_completed_this_session": 4, "b2_empty_at_completed": 4})["skip"] is True
    assert bps.check({"goals_completed_this_session": 5, "b2_empty_at_completed": 4})["skip"] is False
    assert bps.check({"goals_completed_this_session": 4, "b2_empty_at_completed": None})["skip"] is False
    assert bps.check({"goals_completed_this_session": ["a", "b"], "b2_empty_at_completed": 2})["skip"] is True
    assert bps.check({"b2_empty_at_completed": 0}) == {"skip": True, "completed_now": 0, "empty_at": 0}
    assert bps.check({"goals_completed_this_session": "x", "b2_empty_at_completed": 0})["skip"] is False
    out = bps.check(None)
    assert out["skip"] is False and out["unreadable"] is True


def _fake(monkeypatch, state, set_rc=0):
    writes = []

    def run(script, *args, stdin=None):
        if script == "wm-read.sh":
            if state is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="no daemon")
            return SimpleNamespace(returncode=0, stdout=json.dumps(state), stderr="")
        writes.append((args[0], json.loads(stdin)))
        return SimpleNamespace(returncode=set_rc, stdout="", stderr="refused" if set_rc else "")
    monkeypatch.setattr(bps, "_run", run)
    return writes


def test_mark_empty_merges(monkeypatch, capsys):
    writes = _fake(monkeypatch, {"goals_completed_this_session": 7, "evolutions": 2, "signals": {"a": 1}})
    assert bps.main(["mark-empty", "--completed", "6"]) == 0
    assert json.loads(capsys.readouterr().out) == {"marked": 6}
    assert writes == [("loop_state", {"goals_completed_this_session": 7, "evolutions": 2,
                                      "signals": {"a": 1}, "b2_empty_at_completed": 6})]


def test_mark_empty_fallback_and_fail_open(monkeypatch, capsys):
    writes = _fake(monkeypatch, {"goals_completed_this_session": 3})
    assert bps.main(["mark-empty", "--completed", "null"]) == 0
    assert json.loads(capsys.readouterr().out) == {"marked": 3}
    assert writes[0][1]["b2_empty_at_completed"] == 3
    _fake(monkeypatch, {"goals_completed_this_session": 3}, set_rc=1)
    assert bps.main(["mark-empty"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["marked"] is None and "refused" in out["error"]
    writes = _fake(monkeypatch, None)
    assert bps.main(["mark-empty", "--completed", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["marked"] is None and writes == []


def test_skill_calls_script():
    text = (REPO / ".claude/skills/aspirations-all-blocked/SKILL.md").read_text(encoding="utf-8")
    assert "b2-portfolio-skip.sh check" in text and "b2-portfolio-skip.sh mark-empty" in text
    assert "merged.b2_empty_at_completed" not in text
