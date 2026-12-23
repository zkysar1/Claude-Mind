"""Unit tests for open-questions-dashboard.py — /open-questions Phases 2 to 4.

`_run` is replaced with a FakeStore. The load-bearing properties: user goals
keep only open statuses, a goal that carries a pending question is listed once,
each goal lands in exactly one bucket by gates/user_leg_scope.is_decision_like,
the decisions section is never cut, the actions section shows the 15
highest-priority rows, the five blocked sections draw from goal-selector's rows,
and a failed read is reported while the dashboard still draws.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("open_questions_dashboard", str(SCRIPT_DIR / "open-questions-dashboard.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


LONG_TITLE = "Decide: which of the two storage layouts the fleet keeps after the migration window closes"
QUESTIONS = [
    {"id": "pq-2", "agent": "bravo", "created": "2026-12-17", "question": "Q" * 150,
     "default_action": "wait", "carrier_goal": "g-001-09"},
    {"id": "pq-1", "agent": "alpha", "date": "2026-12-16", "question": "Ship it?", "default_action": "ship"},
]
LIVE = [
    {"goal_id": "g-001-01", "asp_id": "asp-001", "title": LONG_TITLE, "status": "pending",
     "participants": ["agent", "user"], "priority": "HIGH"},
    {"goal_id": "g-001-02", "asp_id": "asp-001", "title": "Open the console", "status": "pending",
     "participants": ["agent", "user"], "user_leg_scope": "third-party-console-login", "priority": "LOW"},
    {"goal_id": "g-001-03", "asp_id": "asp-001", "title": "Sign the form", "status": "blocked",
     "participants": ["user"], "priority": "MEDIUM"},
    {"goal_id": "g-002-01", "asp_id": "asp-002", "title": "Review the sweep", "status": "pending",
     "participants": ["agent", "user"], "priority": "MEDIUM"},
    {"goal_id": "g-002-02", "asp_id": "asp-002", "title": "Approve the deploy", "status": "pending",
     "participants": ["agent", "user"], "user_leg_scope": "deployment-approval", "priority": "MEDIUM"},
    {"goal_id": "g-001-09", "asp_id": "asp-001", "title": "Question: ship?", "status": "pending",
     "participants": ["agent", "user"], "priority": "MEDIUM"},
    {"goal_id": "g-001-04", "asp_id": "asp-001", "title": "Done already", "status": "completed",
     "participants": ["user"], "priority": "HIGH"},
]
ARCHIVE = [{"id": "asp-090", "goals": [
    {"id": "g-090-01", "title": "Rotate the key", "status": "pending", "participants": ["agent", "user"],
     "user_leg_scope": "credential-grant", "priority": "HIGH"},
    {"id": "g-090-02", "title": "Old", "status": "expired", "participants": ["user"]},
    {"id": "g-090-03", "title": "Agent only", "status": "pending", "participants": ["agent"]},
]}]
BLOCKED = {
    "blocked_goals": [
        {"goal_id": "g-005-01", "aspiration_id": "asp-005", "title": "Needs the bucket", "block_reason": "infrastructure",
         "block_detail": "s3 blocked: denied"},
        {"goal_id": "g-005-02", "aspiration_id": "asp-005", "title": "Head", "block_reason": "dependency",
         "block_detail": "Waiting on: g-005-09", "unmet_deps": ["g-005-09"], "chain_position": "head"},
        {"goal_id": "g-005-03", "aspiration_id": "asp-005", "title": "Tail", "block_reason": "dependency",
         "block_detail": "Waiting on: g-005-02", "unmet_deps": ["g-005-02"], "chain_position": "downstream"},
        {"goal_id": "g-005-04", "aspiration_id": "asp-005", "title": "Later " + "x" * 80, "block_reason": "deferred",
         "block_detail": "Deferred until 2027-01-01: window", "deferred_until": "2027-01-01"},
        {"goal_id": "g-005-05", "aspiration_id": "asp-005", "title": "Elsewhere", "block_reason": "routed_to_agent",
         "block_detail": "routed to bravo"},
        {"goal_id": "g-005-06", "aspiration_id": "asp-005", "title": "Elsewhere 2", "block_reason": "routed_to_agent",
         "block_detail": "routed to bravo"},
    ],
    "by_reason": {"infrastructure": {"count": 1}, "dependency": {"count": 2, "head_count": 1, "downstream_count": 1},
                  "deferred": {"count": 1}, "hypothesis_gate": {"count": 0}, "explicit_status": {"count": 0},
                  "routed_to_agent": {"count": 2}},
    "summary": {"total_blocked": 6, "total_active_goals": 40},
}


class FakeStore:
    def __init__(self, fail=(), live=None, blocked=None):
        self.fail = set(fail)
        self.live = LIVE if live is None else live
        self.blocked = BLOCKED if blocked is None else blocked
        self.calls = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        if name in self.fail:
            return 1, "", "boom"
        if name == "owncloud-pull.sh":
            return 0, "", ""
        if name == "pending-questions-read.sh":
            return 0, json.dumps(QUESTIONS), ""
        if name == "aspirations-query.sh":
            return 0, json.dumps(self.live), ""
        if name == "aspirations-read.sh":
            return 0, json.dumps(ARCHIVE), ""
        if name == "goal-selector.sh":
            return 0, json.dumps(self.blocked), "[goal-selector] summary"
        return 2, "", "unexpected"


def _ids(rows):
    return [g["goal_id"] for g in rows]


def test_buckets(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    res = mod.build()
    assert _ids(res["decisions"]) == ["g-001-01", "g-002-02", "g-090-01"]
    assert _ids(res["actions"]) == ["g-001-02", "g-001-03"]
    assert _ids(res["reviewer"]) == ["g-002-01"]
    assert res["decisions"][2]["aspiration_id"] == "asp-090"
    assert res["failures"] == [] and res["refresh"] == "ok"


def test_reads_and_their_arguments(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    mod.build()
    assert store.calls == [
        ("owncloud-pull.sh", ("--all-agents", "--only", "pending-questions.yaml")),
        ("pending-questions-read.sh", ("--all-agents", "--status", "pending")),
        ("aspirations-query.sh", ("--goal-field", "participants", "user", "--full")),
        ("aspirations-read.sh", ("--archive",)),
        ("goal-selector.sh", ("blocked",)),
    ]
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    assert mod.build(refresh=False)["refresh"] == "skipped"
    assert store.calls[0][0] == "pending-questions-read.sh"


def test_render_questions_and_goals(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    text = mod.build()["text"]
    lines = text.splitlines()
    assert lines[0].startswith("═══ OPEN ITEMS")
    assert "## Pending Questions (2 across 2 agents)" in text
    assert text.index("### alpha (1)") < text.index("### bravo (1)")
    assert "| pq-2 | 2026-12-17 | " + "Q" * 97 + "... | wait |" in text
    assert "| pq-1 | 2026-12-16 | Ship it? | ship |" in text
    assert "## User Goals (6)" in text and "### Decisions Needed (3)" in text
    assert LONG_TITLE in text and "unscoped (title-match)" in text
    assert "### Reviewer / Improvement Work (1 goals — collapsed by spec)" in text
    assert "IDs: asp-002: g-002-01" in text and "(1 of these declare no user_leg_scope" in text
    assert lines[-2] == "Summary: 2 pending questions across 2 agents, 6 user goals (3 decisions needed), 6 blocked goals"


def test_actions_cut_at_fifteen_by_priority(mod, monkeypatch):
    live = [{"goal_id": f"g-003-{i:02d}", "asp_id": "asp-003", "title": f"Act {i}", "status": "pending",
             "participants": ["user"], "priority": "HIGH" if i >= 18 else "LOW"} for i in range(20)]
    monkeypatch.setattr(mod, "_run", FakeStore(live=live))
    res = mod.build()
    assert len(res["actions"]) == 20
    text = res["text"]
    assert text.index("g-003-18") < text.index("g-003-00")
    assert "... plus 5 more action goals (IDs: g-003-13, g-003-14, g-003-15, g-003-16, g-003-17)" in text


def test_render_blocked(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    text = mod.build()["text"]
    assert "## Blocked Goals (6 of 40 active goals)" in text
    assert "| g-005-01 | asp-005 | Needs the bucket | s3 blocked: denied |" in text
    assert "### Dependency Chain (1 heads, 1 downstream)" in text
    assert "| g-005-02 | asp-005 | Head | g-005-09 |" in text and "| g-005-03 |" not in text
    assert "... plus 1 downstream goals in dependency chains" in text
    assert "| g-005-04 | asp-005 | Later " + "x" * 41 + "... | 2027-01-01 |" in text
    assert "Hypothesis Gate" not in text and "Explicitly Blocked" not in text
    assert "Other reasons (counted, not listed): routed_to_agent 2" in text


def test_empty_dashboard(mod, monkeypatch):
    store = FakeStore(live=[], blocked={"blocked_goals": [], "by_reason": {}, "summary": {"total_blocked": 0}})
    orig = store.__call__

    def call(name, *argv, stdin=None):
        if name in ("pending-questions-read.sh", "aspirations-read.sh"):
            return 0, "[]", ""
        return orig(name, *argv, stdin=stdin)
    monkeypatch.setattr(mod, "_run", call)
    text = mod.build()["text"]
    assert "Nothing requires your attention." in text
    assert "Summary: 0 pending questions across 0 agents, 0 user goals (0 decisions needed), 0 blocked goals" in text


def test_failed_reads_are_reported_and_draw_anyway(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"owncloud-pull.sh", "goal-selector.sh"}))
    res = mod.build()
    assert res["refresh"].startswith("failed rc=1")
    assert [f["read"] for f in res["failures"]] == ["blocked"]
    assert "### Decisions Needed (3)" in res["text"] and "Blocked Goals" not in res["text"]


def test_cli(mod, monkeypatch, capsys):
    monkeypatch.setattr(mod, "_run", FakeStore())
    assert mod.main(["build", "--no-refresh"]) == 0
    assert json.loads(capsys.readouterr().out)["refresh"] == "skipped"
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"aspirations-query.sh"}))
    assert mod.main(["build"]) == 1
    with pytest.raises(SystemExit) as e:
        mod.main([])
    assert e.value.code == 2


def test_wrapper_and_skill_wiring():
    sh = SCRIPT_DIR / "open-questions-dashboard.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/open-questions-dashboard.py" "$@"' in sh.read_text()
    skill = (PROJECT_ROOT / ".claude" / "skills" / "open-questions" / "SKILL.md").read_text(encoding="utf-8")
    assert "open-questions-dashboard.sh build" in skill
    assert "companion_scripts: [core/scripts/open-questions-dashboard.sh]" in skill
