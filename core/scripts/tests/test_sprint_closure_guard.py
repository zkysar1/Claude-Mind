"""sprint-closure-guard: /sprint-planning Phase 4 step 2's closure guards as one read.

check() takes the query function, and main() runs with _query monkeypatched,
so no test reads the live store.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "sprint-closure-guard.py"
CMD_SH = SCRIPTS / "sprint-closure-guard.sh"
SKILL = REPO / ".claude" / "skills" / "sprint-planning" / "SKILL.md"

spec = importlib.util.spec_from_file_location("sprint_closure_guard", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def store(ids=None, deps=None, fail=None):
    ids = ids or {}
    deps = deps or {}

    def q(field, value):
        if fail == (field, value):
            raise m.Unreadable("rc=1")
        return (ids if field == "id" else deps).get(value, [])
    return q


G = {"id": "g-1-1", "status": "pending"}


def test_pending_goal_with_no_dependents_is_allowed():
    r = m.check("g-1-1", "skip", store({"g-1-1": [G]}))
    assert r["verdict"] == "ALLOW" and r["reasons"] == [] and r["status"] == "pending"


def test_in_progress_terminal_and_absent_are_refused():
    r = m.check("g-1-1", "skip", store({"g-1-1": [dict(G, status="in-progress", claimed_by="alpha")]}))
    assert r["verdict"] == "REFUSE" and r["reasons"] == ["in-progress (claimed by alpha)"]
    r = m.check("g-1-1", "expire", store({"g-1-1": [dict(G, status="completed")]}))
    assert r["reasons"] == ["already terminal (completed)"]
    r = m.check("g-1-1", "skip", store({"g-1-1": [dict(G, status="superseded")]}))
    assert r["reasons"][0].startswith("absent from the live set")


def test_two_live_rows_are_refused_and_a_stub_is_dropped():
    r = m.check("g-1-1", "skip", store({"g-1-1": [G, dict(G)]}))
    assert r["verdict"] == "REFUSE" and "2 live rows" in r["reasons"][0]
    r = m.check("g-1-1", "skip", store({"g-1-1": [dict(G, status="superseded"), G]}))
    assert r["verdict"] == "ALLOW"


def test_live_dependent_refuses_and_a_terminal_dependent_does_not():
    deps = {"g-1-1": [{"id": "g-2-4", "status": "blocked"}, {"id": "g-3-1", "status": "completed"}]}
    r = m.check("g-1-1", "skip", store({"g-1-1": [G]}, deps))
    assert r["verdict"] == "REFUSE"
    assert r["reasons"] == ["named in the blocked_by of live goal g-2-4 (blocked) (guard-1690)"]
    # control: only terminal dependents
    deps = {"g-1-1": [{"id": "g-3-1", "status": "completed"}, {"id": "g-3-2", "status": "superseded"}]}
    assert m.check("g-1-1", "skip", store({"g-1-1": [G]}, deps))["verdict"] == "ALLOW"


def test_recurring_goal_must_be_retired_and_retire_needs_recurring():
    rec = dict(G, recurring=True)
    r = m.check("g-1-1", "skip", store({"g-1-1": [rec]}))
    assert r["verdict"] == "REFUSE" and r["reasons"][0].startswith("recurring: retire it")
    assert m.check("g-1-1", "retire", store({"g-1-1": [rec]}))["verdict"] == "ALLOW"
    r = m.check("g-1-1", "retire", store({"g-1-1": [G]}))
    assert r["reasons"] == ["not recurring: skip or expire it instead of retire"]


def test_unreadable_wins_over_refuse():
    ok = m.check("g-1-1", "skip", store({"g-1-1": [G]}))
    refused = m.check("g-2-1", "skip", store({"g-2-1": [dict(G, id="g-2-1", status="in-progress")]}))
    unread = m.check("g-3-1", "skip", store({"g-3-1": [G]}, fail=("blocked_by", "g-3-1")))
    assert unread["verdict"] == "UNREADABLE"
    assert m.exit_code([ok]) == 0
    assert m.exit_code([ok, refused]) == 1
    assert m.exit_code([ok, refused, unread]) == 3


def test_main_output_and_usage(monkeypatch, capsys):
    monkeypatch.setattr(m, "_query", store({"g-1-1": [G]}, {"g-1-1": [{"id": "g-2-4", "status": "pending"}]}))
    assert m.main(["--action", "skip", "--goal", "g-1-1"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("REFUSE     g-1-1 [pending]: named in the blocked_by of live goal g-2-4")
    assert m.main(["--action", "skip", "--goal", "asp-1"]) == 2
    assert m.main(["--action", "skip", "--goal", "g-1-1", "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["results"][0]["verdict"] == "REFUSE" and data["exit"] == 1


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--action" in proc.stdout


def test_skill_phase4_calls_the_guard():
    text = SKILL.read_text(encoding="utf-8")
    p4 = text[text.index("## Phase 4"):text.index("## Phase 5")]
    assert "bash core/scripts/sprint-closure-guard.sh --action" in p4
