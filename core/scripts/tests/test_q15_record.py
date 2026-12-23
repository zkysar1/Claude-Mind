"""q15-record: aspirations-verify Q1.5's checklist tally and writes, by script.

Pins the item validation, the covered / uncovered split and n_pass/n_total,
the writes each step made (a verification_gap per covered failure, one
missing-criteria record only when something is uncovered, the two checkpoint
keys, the diary line), the checkpoint held when it anchors another goal, a
failed write reported but never changing the gate, rc 3 on a covered failure,
--no-write, and that the skill calls the script while still naming
missing-criteria-log.sh (verify-learning's gcv-logger-wired check). No daemon.
"""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("q15", SCRIPTS / "q15-record.py")
q15 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(q15)

ITEMS = [{"item": "file exists", "result": "pass"},
         {"item": "wired in skill", "result": "fail", "coverage": "covered"},
         {"item": "has a test", "result": "fail", "coverage": "uncovered"},
         {"item": "docs updated", "result": "na"}]


def test_parse_items_rejects_bad_shapes():
    assert len(q15.parse_items(ITEMS)) == 4
    for bad in ([], {"item": "x"}, [{"item": "", "result": "pass"}], [{"item": "x", "result": "maybe"}],
                [{"item": "x", "result": "fail"}]):
        with pytest.raises(ValueError):
            q15.parse_items(bad)


class FakeRun:
    def __init__(self, anchor="g-1-01", fail=()):
        self.calls, self.anchor, self.fail = [], anchor, fail

    def __call__(self, argv, stdin=None):
        i = next(n for n, a in enumerate(argv) if str(a).endswith(".sh"))
        script = Path(argv[i]).name
        self.calls.append((script, argv[i + 1:], json.loads(stdin) if stdin else None))
        if script == "loop-state-save.sh" and "read" in argv:
            return 0, json.dumps({"goal_id": self.anchor}), ""
        return (1, "", "boom") if script in self.fail else (0, "", "")


def test_record_writes(monkeypatch):
    run = FakeRun()
    out = q15.record("g-1-01", "world", "framework", "a.md", q15.parse_items(ITEMS), run=run)
    assert out["gate"] is True and (out["n_pass"], out["n_total"]) == (1, 4)
    assert out["covered_failures"] == ["wired in skill"] and out["uncovered_failures"] == ["has a test"]
    scripts = [c[0] for c in run.calls]
    assert scripts == ["loop-state-save.sh", "wm-append.sh", "missing-criteria-log.sh",
                       "loop-state-save.sh", "execution-diary.sh"]
    gap = run.calls[1][2]
    assert gap["type"] == "verification_gap" and "wired in skill" in gap["observation"]
    mc = run.calls[2][2]
    assert mc["items"] == ["has a test"] and mc["goal_id"] == "g-1-01" and mc["category"] == "framework"
    assert "phase_progress.q1_5_passed=true" in run.calls[3][1]
    assert "phase_progress.q1_5_checklist=1/4" in run.calls[3][1]
    assert run.calls[4][2]["content"] == "Q1.5 checklist: 1/4 pass, 1 uncovered gap(s) logged"
    assert out["write_failures"] == []


def test_carried_failure_is_reported_and_never_gates():
    run = FakeRun()
    out = q15.record("g-1-01", "world", None, None, q15.parse_items(
        [{"item": "outcome 3", "result": "fail", "coverage": "carried"}, {"item": "ok", "result": "pass"}]),
        run=run)
    assert out["gate"] is False and out["carried_failures"] == ["outcome 3"]
    assert out["covered_failures"] == [] and out["uncovered_failures"] == []
    assert "wm-append.sh" not in [c[0] for c in run.calls]


def test_clean_held_and_failed_writes():
    run = FakeRun(anchor="g-9-99", fail=("execution-diary.sh",))
    out = q15.record("g-1-01", "world", None, None,
                     q15.parse_items([{"item": "ok", "result": "pass"}]), run=run)
    assert out["gate"] is False
    assert [c[0] for c in run.calls] == ["loop-state-save.sh", "execution-diary.sh"]
    assert any("g-9-99" in h for h in out["not_written"]) and len(out["write_failures"]) == 1


def test_main_rc_and_no_write(tmp_path, capsys):
    f = tmp_path / "items.json"
    f.write_text(json.dumps(ITEMS))
    assert q15.main(["--goal", "g-1-01", "--source", "world", "--items-file", str(f), "--no-write"]) == 3
    assert json.loads(capsys.readouterr().out)["wrote"] == []
    f.write_text("[]")
    assert q15.main(["--goal", "g-1-01", "--source", "world", "--items-file", str(f)]) == 2


def test_skill_calls_script():
    text = (REPO / ".claude/skills/aspirations-verify/SKILL.md").read_text(encoding="utf-8")
    assert "q15-record.sh" in text and "missing-criteria-log.sh" in text
    assert "covered_failures`   =" not in text
