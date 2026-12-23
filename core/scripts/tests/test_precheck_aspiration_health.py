"""Precheck Phase 0.5 takes its aspiration count from the consolidation-health snapshot.

The phase used to Read the whole aspirations compact to count active aspirations,
then run consolidation-health.sh --write with its output discarded -- although that
snapshot already carries the same active_count (both queues, status "active").
Pins: the script prints the snapshot before it writes, so the count is there even
when the slot write fails; a failed read prints nothing (the skill then falls back
to the compact); the skill reads active_count from the call, keeps the fallback,
recounts after creating aspirations, and still names the single --write writer.
"""
import importlib.util
import json
import pathlib
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parent.parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

_spec = importlib.util.spec_from_file_location("consolidation_health_ph", _SCRIPTS / "consolidation-health.py")
ch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ch)

ASPS = {"world": [{"id": "asp-1", "status": "active", "progress": {"total_goals": 4, "completed_goals": 1}}],
        "agent": [{"id": "asp-2", "status": "active", "progress": {"total_goals": 2, "completed_goals": 2}}]}


def _phase():
    s = (_REPO / ".claude/skills/aspirations-precheck/SKILL.md").read_text(encoding="utf-8")
    start = s.index("## Phase 0.5: Aspiration Health Check")
    return s[start:s.index("## Phase 0.5.0-pre2", start)]


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "t")
    monkeypatch.setattr(ch, "_load_active", lambda source: list(ASPS[source]))

    def go(write_rc):
        monkeypatch.setattr(ch, "_write_slot", lambda payload: write_rc)
        monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--write"])
        rc = ch.main()
        return rc, capsys.readouterr().out
    return go


def test_write_prints_active_count_from_both_queues(run):
    rc, out = run(0)
    assert rc == 0
    snap = json.loads(out)
    assert snap["active_count"] == 2 and "skill_stamp_at" in snap


def test_failed_slot_write_still_prints_the_count(run):
    rc, out = run(1)
    assert rc == 1
    assert json.loads(out)["active_count"] == 2


def test_failed_read_prints_nothing(monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "t")

    def down(**kw):
        raise ch._rt.RtError("daemon down")

    monkeypatch.setattr(ch._rt, "aspirations_read", down)
    monkeypatch.setattr(sys, "argv", ["consolidation-health.py", "--write"])
    with pytest.raises(SystemExit) as e:
        ch.main()
    assert e.value.code == 1
    assert capsys.readouterr().out == ""


def test_skill_reads_the_count_from_the_snapshot():
    phase = _phase()
    first = phase.index("Bash: bash core/scripts/consolidation-health.sh --write ||")
    assert "active_count = snapshot.active_count" in phase
    assert phase.index("active_count = snapshot.active_count") > first
    fallback = phase.index("IF nothing printed")
    assert phase.index("load-aspirations-compact.sh") > fallback
    assert ">/dev/null ||" not in phase[first:phase.index("\n", first)]
    assert phase.count("consolidation-health.sh --write") == 2
    assert phase.rindex("consolidation-health.sh --write") > phase.index("invoke /create-aspiration")
