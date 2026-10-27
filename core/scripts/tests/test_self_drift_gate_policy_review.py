"""test_self_drift_gate_policy_review.py — the policy-review probe in self-drift-gate.py.

g-115-13149 u3c. The gate holds back its work-class correction while the user is mid-review
of the targets: a pending fresh-eyes-review / fresh-eyes-program question suppresses it
(g-244-17, rb-452). The probe read only the bound agent's pending-questions.yaml, so a review
question filed through pending-questions-add.sh, which is a GOAL, would stop suppressing it.
These tests pin the goal leg (whose questions, which states, fail-open), the yaml leg it sits
beside, and how main() composes them.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
# SELF_DRIFT_GATE_UNDER_TEST points the suite at a scratch copy; mutation controls run that way.
_TARGET = os.environ.get("SELF_DRIFT_GATE_UNDER_TEST") or str(CORE_SCRIPTS / "self-drift-gate.py")
_spec = importlib.util.spec_from_file_location("self_drift_gate_under_test", _TARGET)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

DRIFT = {"work_class": "research", "observed_fraction": 0.9, "target_fraction": 0.3}


def _goal(qid, category="fresh-eyes-review", status="pending", agent="echo", **kw):
    g = {"goal_id": "g-100-1", "origin_signal": "pending_question:" + qid, "status": status,
         "category": category, "filed_by_agent": agent, "created_at": "2026-10-24T10:00:00",
         "title": "Question: should the targets change?"}
    g.update(kw)
    return g


def _store(monkeypatch, rows=(), err=None):
    monkeypatch.setattr(gate.pqg, "fetch_question_goals", lambda: (list(rows), err))


# ── the goal probe ────────────────────────────────────────────────────────────

def test_a_pending_review_question_filed_as_a_goal_is_found(monkeypatch):
    _store(monkeypatch, [_goal("pq-r1")])
    assert gate._goal_policy_review("echo") == {
        "review_id": "pq-r1", "review_type": "fresh-eyes-review", "created": "2026-10-24T10:00:00"}


def test_a_program_review_counts_too(monkeypatch):
    _store(monkeypatch, [_goal("pq-r2", category="fresh-eyes-program")])
    assert gate._goal_policy_review("echo")["review_type"] == "fresh-eyes-program"


def test_only_this_agents_review_suppresses(monkeypatch):
    _store(monkeypatch, [_goal("pq-r3", agent="bravo")])
    assert gate._goal_policy_review("echo") is None


@pytest.mark.parametrize("status", ["completed", "skipped", "expired", "superseded"])
def test_an_answered_or_withdrawn_review_does_not_suppress(monkeypatch, status):
    _store(monkeypatch, [_goal("pq-r4", status=status)])
    assert gate._goal_policy_review("echo") is None


def test_another_kind_of_question_does_not_suppress(monkeypatch):
    _store(monkeypatch, [_goal("pq-r5", category="coordination")])
    assert gate._goal_policy_review("echo") is None


def test_no_question_goals_means_no_review(monkeypatch):
    _store(monkeypatch, [])
    assert gate._goal_policy_review("echo") is None


def test_a_failed_read_is_fail_open(monkeypatch):
    # rb-395: a broken probe must not block normal drift escalation. Rows are ignored when the
    # read reports an error, whatever they hold.
    _store(monkeypatch, [_goal("pq-r6")], err="question-goal read failed: boom")
    assert gate._goal_policy_review("echo") is None


# ── the yaml probe it sits beside ─────────────────────────────────────────────

def test_the_yaml_probe_still_finds_its_review(tmp_path):
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "pending-questions.yaml").write_text(
        "- id: pq-y\n  status: pending\n  type: fresh-eyes-review\n  created: '2026-10-01'\n",
        encoding="utf-8")
    assert gate._pending_policy_review(tmp_path) == {
        "review_id": "pq-y", "review_type": "fresh-eyes-review", "created": "2026-10-01"}


def test_the_yaml_probe_ignores_other_types_and_states(tmp_path):
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "pending-questions.yaml").write_text(
        "- id: pq-a\n  status: resolved\n  type: fresh-eyes-review\n"
        "- id: pq-b\n  status: pending\n  type: coordination\n", encoding="utf-8")
    assert gate._pending_policy_review(tmp_path) is None


# ── how main() composes them ──────────────────────────────────────────────────

@pytest.fixture
def run_main(monkeypatch, tmp_path, capsys):
    """main() with the world stubbed out; returns (summary dict, list of unblock goals filed)."""
    filed = []
    agent_dir = tmp_path / "agent"
    (agent_dir / "session").mkdir(parents=True)

    def go(drifted=(DRIFT,), yaml_text=None):
        if yaml_text is not None:
            (agent_dir / "session" / "pending-questions.yaml").write_text(yaml_text, encoding="utf-8")
        cfg = {"target_aspiration_id": "asp-1", "min_iterations_before_fire": 1, "window_size": 10,
               "critical_ratio": 0.5, "cooldown_hours": 1}
        monkeypatch.setattr(gate, "_agent_name", lambda: "echo")
        monkeypatch.setattr(gate, "_agent_dir", lambda name: agent_dir)
        monkeypatch.setattr(gate, "_load_config", lambda: ({"research": 0.3}, cfg, None))
        monkeypatch.setattr(gate, "_read_session_completions", lambda d: [{"work_class": "x"}] * 5)
        monkeypatch.setattr(gate, "_compute_drift", lambda *a: [dict(d) for d in drifted])
        monkeypatch.setattr(gate, "_read_last_fire", lambda d, wc: None)
        monkeypatch.setattr(gate, "_cooldown_elapsed", lambda *a: True)
        monkeypatch.setattr(gate, "_log_fire", lambda *a: None)
        monkeypatch.setattr(gate, "_post_board", lambda *a: None)
        monkeypatch.setattr(gate, "_file_unblock_goal",
                            lambda *a: filed.append(a[2]["work_class"]) or {"filed": True})
        assert gate.main(["--output", "json"]) == 0
        return json.loads(capsys.readouterr().out), filed

    return go


def test_a_goal_filed_review_suppresses_the_correction(monkeypatch, run_main):
    _store(monkeypatch, [_goal("pq-r7")])
    summary, filed = run_main()
    assert filed == [] and summary["fired_count"] == 0
    assert summary["suppressed"] == [{
        "work_class": "research", "reason": "policy_under_user_review", "review_id": "pq-r7",
        "review_type": "fresh-eyes-review", "suppressed_by_pending_review": True}]


def test_without_a_review_the_correction_fires(monkeypatch, run_main):
    _store(monkeypatch, [_goal("pq-r8", agent="bravo"), _goal("pq-r9", category="coordination")])
    summary, filed = run_main()
    assert filed == ["research"] and summary["fired_count"] == 1 and summary["suppressed_count"] == 0


def test_the_goal_store_is_not_asked_when_nothing_drifted(monkeypatch, run_main):
    # The gate runs on every iteration close; a daemon call per iteration for a probe whose
    # answer nobody reads would be pure cost.
    def boom():
        raise AssertionError("the goal store was asked although nothing drifted")

    monkeypatch.setattr(gate.pqg, "fetch_question_goals", boom)
    summary, filed = run_main(drifted=())
    assert summary["drifted_count"] == 0 and filed == []


def test_a_yaml_filed_review_still_suppresses_without_asking_the_goal_store(monkeypatch, run_main):
    def boom():
        raise AssertionError("the yaml probe already answered; the goal store must not be asked")

    monkeypatch.setattr(gate.pqg, "fetch_question_goals", boom)
    summary, filed = run_main(
        yaml_text="- id: pq-y2\n  status: pending\n  type: fresh-eyes-program\n")
    assert filed == [] and summary["suppressed"][0]["review_id"] == "pq-y2"
