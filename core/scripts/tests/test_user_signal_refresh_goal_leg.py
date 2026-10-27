"""test_user_signal_refresh_goal_leg.py — user-signal-refresh.py reads questions filed as goals.

g-115-13149 u3c. The script writes the snapshot that goal-selector's silence boost reads: the
goals a pending question names (in its context and question text) are boosted once the
question has sat unanswered for 48 hours. It read only the bound agent's
pending-questions.yaml, so as questions moved to goals (pending-questions-add.sh) the boost
would have gone quiet with nothing to say so. The goal leg turns a question goal into the
same entry shape and feeds the same rule; a failed goal read leaves the yaml entries standing
and is named in the diagnostics.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
# USER_SIGNAL_REFRESH_UNDER_TEST points the suite at a scratch copy; mutation controls run that way.
_TARGET = os.environ.get("USER_SIGNAL_REFRESH_UNDER_TEST") or str(CORE_SCRIPTS / "user-signal-refresh.py")
_spec = importlib.util.spec_from_file_location("user_signal_refresh_under_test", _TARGET)
usr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(usr)

NOW = dt.datetime(2026, 10, 24, 12, 0, 0)
OLD = "2026-10-20T10:00:00"     # well past the 48 h silence line
FRESH = "2026-10-24T11:00:00"   # an hour old


def _goal(qid, question="should we change it?", context="", default="the default stands",
          status="pending", created=OLD, **kw):
    parts = ["Owner question (legacy id %s), filed through pending-questions-add.sh." % qid,
             "QUESTION: " + question, usr.pqg.DEFAULT_LABEL + default]
    if context:
        parts.append("CONTEXT: " + context)
    g = {"goal_id": "g-100-1", "origin_signal": usr.pqg.ORIGIN_PREFIX + qid, "status": status,
         "created_at": created, "title": "Question: " + question, "description": "\n\n".join(parts)}
    g.update(kw)
    return g


def _entries(*goals):
    return [usr.pqg.entry_from_goal(g) for g in goals]


# ── a question goal feeds the same silence rule ───────────────────────────────

def test_a_silent_goal_question_boosts_the_goals_it_names():
    silent, diag = usr.compute_silent(_entries(_goal("pq-a", context="gates g-008-35 and g-008-36")), now=NOW)
    assert silent == ["g-008-35", "g-008-36"] and diag["aged"] == 1


def test_a_fresh_goal_question_has_not_gone_silent():
    silent, _ = usr.compute_silent(_entries(_goal("pq-a", context="gates g-008-35", created=FRESH)), now=NOW)
    assert silent == []


@pytest.mark.parametrize("status", ["completed", "skipped", "expired"])
def test_an_answered_or_withdrawn_goal_question_boosts_nothing(status):
    silent, _ = usr.compute_silent(_entries(_goal("pq-a", context="gates g-008-35", status=status)), now=NOW)
    assert silent == []


def test_only_the_context_and_the_question_name_the_gated_goals():
    # The default action carries retrospective references; boosting them would raise goals the
    # question does not gate (the rule this script documents).
    g = _goal("pq-a", question="is g-008-35 still wanted?", context="blocks g-008-36",
              default="we already did g-111-11 instead")
    silent, _ = usr.compute_silent(_entries(g), now=NOW)
    assert sorted(silent) == ["g-008-35", "g-008-36"]


# ── main(): the snapshot the selector reads ───────────────────────────────────

@pytest.fixture
def snapshot(monkeypatch, tmp_path, capsys):
    import _paths

    def go(rows=(), err=None, yaml_text=None):
        agent = tmp_path / "agent"
        (agent / "session").mkdir(parents=True, exist_ok=True)
        if yaml_text is not None:
            (agent / "session" / "pending-questions.yaml").write_text(yaml_text, encoding="utf-8")
        monkeypatch.setattr(_paths, "AGENT_DIR", agent)
        monkeypatch.setattr(usr, "_now", lambda: NOW)
        monkeypatch.setattr(usr.pqg, "fetch_question_goals", lambda: (list(rows), err))
        monkeypatch.setattr(sys, "argv", ["user-signal-refresh.py", "--dry-run"])
        assert usr.main() == 0
        return json.loads(capsys.readouterr().out)

    return go


YAML_Q = ("- id: pq-y\n  status: pending\n  date: '2026-10-18'\n"
          "  context: gates g-001-01\n  question: and g-001-02?\n")


def test_main_boosts_the_goals_a_goal_question_names(snapshot):
    snap = snapshot(rows=[_goal("pq-a", context="gates g-008-35")])
    assert snap["sources"]["pending_questions"]["silent_48h_goal_ids"] == ["g-008-35"]
    assert snap["diagnostics"]["goal_leg"] == "ok"


def test_main_joins_the_yaml_and_the_goals_without_repeating_an_id(snapshot):
    snap = snapshot(rows=[_goal("pq-a", context="gates g-001-02 and g-008-35")], yaml_text=YAML_Q)
    assert snap["sources"]["pending_questions"]["silent_48h_goal_ids"] == ["g-001-01", "g-001-02", "g-008-35"]


def test_main_works_when_the_agent_has_no_yaml_at_all(snapshot):
    snap = snapshot(rows=[_goal("pq-a", context="gates g-008-35")])
    assert snap["diagnostics"]["considered"] == 1


def test_a_failed_goal_read_leaves_the_yaml_standing_and_says_so(snapshot):
    # fetch_question_goals returns no rows with its error, so that is the shape faked here
    snap = snapshot(rows=[], err="question-goal read failed: boom", yaml_text=YAML_Q)
    assert snap["sources"]["pending_questions"]["silent_48h_goal_ids"] == ["g-001-01", "g-001-02"]
    assert snap["diagnostics"]["goal_leg"] == "question-goal read failed: boom"


def test_the_snapshot_shape_the_selector_reads_is_unchanged(snapshot):
    snap = snapshot(rows=[_goal("pq-a", context="gates g-008-35")])
    assert set(snap) == {"refreshed_at", "produced_by", "sources", "diagnostics"}
    assert snap["sources"] == {"pending_questions": {"silent_48h_goal_ids": ["g-008-35"], "silence_hours": 48}}


def test_the_scripts_own_selftest_still_passes():
    assert usr.selftest() == 0
