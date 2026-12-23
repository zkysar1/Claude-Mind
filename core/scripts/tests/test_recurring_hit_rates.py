"""recurring-hit-rates: /agent-completion-report step 13's lifetime hit rates, by script.

Pins the arithmetic (hits/runs to 3 places, null when runs is 0), the 0 / 0 /
null defaults for absent fields, an unreadable goal as runs=0 with a flag (the
report omits it, never errors), superseded copies ignored when reading, one
entry per distinct id, and that the report calls the script. No daemon.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("rhr", SCRIPTS / "recurring-hit-rates.py")
rhr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rhr)


def test_rate_and_defaults():
    assert rhr.hit_rate({"substantive_hits": 2, "substantive_runs": 3, "last_substantive_at": "2026-12-01"}) == \
        {"hits": 2, "runs": 3, "last": "2026-12-01", "rate": 0.667}
    assert rhr.hit_rate({}) == {"hits": 0, "runs": 0, "last": None, "rate": None}
    assert rhr.hit_rate({"substantive_hits": "x", "substantive_runs": None})["runs"] == 0
    assert rhr.hit_rate(None) == {"hits": 0, "runs": 0, "last": None, "rate": None, "unreadable": True}


def test_read_goal_skips_superseded(monkeypatch):
    rows = [{"id": "g-1-1", "status": "superseded", "substantive_runs": 9},
            {"id": "g-1-1", "status": "completed", "substantive_runs": 4, "substantive_hits": 1}]
    monkeypatch.setattr(rhr.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(rows), stderr=""))
    assert rhr.read_goal("g-1-1")["substantive_runs"] == 4
    monkeypatch.setattr(rhr.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="x"))
    assert rhr.read_goal("g-1-1") is None


def test_cli(tmp_path, capsys):
    f = tmp_path / "rows.json"
    f.write_text(json.dumps({"g-1-1": {"substantive_hits": 1, "substantive_runs": 4}, "g-2-1": None}))
    assert rhr.main(["g-1-1", "g-2-1", "g-1-1", "--rows-file", str(f)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert list(out) == ["g-1-1", "g-2-1"]
    assert out["g-1-1"]["rate"] == 0.25 and out["g-2-1"]["unreadable"] is True


def test_report_calls_the_script():
    skill = (REPO / ".claude/skills/agent-completion-report/SKILL.md").read_text(encoding="utf-8")
    step = skill[skill.index("13. Recurring-goal lifetime"):skill.index("14. Grant uses")]
    assert "Bash: bash core/scripts/recurring-hit-rates.sh" in step
    assert "aspirations-read.sh" not in step
