"""test_pending_question_goal.py — the shared question-goal module ( u3b).

_pending_question_goal.py is the ONE place that knows how a pending question is carried
by a goal. The reader, the closer and human-blocked-defer-join.py import it, so the
suites for those scripts reach it only through them. This file pins its own contract,
including the corners they touch indirectly (status normalisation, which closing line
wins, what is NOT a closing line).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
# PQ_GOAL_UNDER_TEST points the suite at a scratch copy; mutation controls run that way.
_TARGET = os.environ.get("PQ_GOAL_UNDER_TEST") or str(CORE_SCRIPTS / "_pending_question_goal.py")
_spec = importlib.util.spec_from_file_location("pending_question_goal_under_test", _TARGET)
pqg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pqg)

sys.path.insert(0, str(CORE_SCRIPTS))
import _rt  # noqa: E402  the real client; only its call is replaced below


@pytest.mark.parametrize("status,expected", [
    ("completed", "resolved"),
    ("Completed", "resolved"),
    ("  completed ", "resolved"),
    ("skipped", "retired"), ("expired", "retired"), ("superseded", "retired"),
    ("decomposed", "retired"), ("archived", "retired"), ("ARCHIVED", "retired"),
    ("pending", "pending"), ("in-progress", "pending"), ("blocked", "pending"),
    ("candidate", "pending"),
    ("", "pending"), (None, "pending"), ("a-state-nobody-defined", "pending"),
])
def test_goal_status_translates_into_the_question_vocabulary(status, expected):
    # An unknown or absent status stays PENDING so it stays visible (never read as settled).
    assert pqg.question_status(status) == expected


@pytest.mark.parametrize("origin,expected", [
    ("pending_question:pq-x", "pq-x"),
    ("pending_question:pq-g-115-3205-ci-repo-secret-swap", "pq-g-115-3205-ci-repo-secret-swap"),
    ("pending_question:", ""),
    ("g-115-100", ""),
    ("not-pending_question:pq-x", ""),
    (None, ""),
])
def test_question_id_needs_the_origin_prefix(origin, expected):
    assert pqg.question_id({"origin_signal": origin}) == expected
    assert pqg.question_id({}) == ""


@pytest.mark.parametrize("who,why,line", [
    ("omni", "keep the old name", "CLOSED by omni at 2026-10-24T16:40:00: keep the old name"),
    ("user (owner)", "yes: keep it", "CLOSED by user (owner) at 2026-10-24T16:40:00: yes: keep it"),
    ("omni", "", "CLOSED by omni at 2026-10-24T16:40:00"),
    ("omni", "   ", "CLOSED by omni at 2026-10-24T16:40:00"),
    ("omni", None, "CLOSED by omni at 2026-10-24T16:40:00"),
    ("omni", "line one\n  line   two\n", "CLOSED by omni at 2026-10-24T16:40:00: line one line two"),
    ("owner via\nbravo   relay", "ok", "CLOSED by owner via bravo relay at 2026-10-24T16:40:00: ok"),
    ("", "ok", "CLOSED by unspecified at 2026-10-24T16:40:00: ok"),
    ("  ", "", "CLOSED by unspecified at 2026-10-24T16:40:00"),
    (None, "ok", "CLOSED by unspecified at 2026-10-24T16:40:00: ok"),
])
def test_close_line_is_one_line_and_has_a_colon_clause_only_with_a_reason(who, why, line):
    assert pqg.close_line(who, "2026-10-24T16:40:00", why) == line
    assert "\n" not in line


@pytest.mark.parametrize("who,why", [
    ("omni", "keep the old name"),
    ("user (owner)", "yes: keep it"),
    ("omni", ""),
    # Answerers are free text; 1 in 6 settled legacy entries has a space in one.
    ("bravo (fleet-manager triage g-353-01)", "default stood"),
    ("owner via bravo cc-13 relay (2026-10-08)", ""),
    ("owner at HQ: urgent", "yes"),
    ("echo (reclaim lane Q, iteration 57)", "meet at noon: bring it"),
])
def test_what_close_line_writes_parse_close_line_reads(who, why):
    note = pqg.close_line(who, "2026-10-24T16:40:00", why)
    assert pqg.parse_close_line(note) == (who, why)


def test_the_last_closing_line_wins():
    note = "\n".join([pqg.close_line("first-who", "2026-10-24T10:00:00", "first"),
                      "an unrelated remark",
                      pqg.close_line("last-who", "2026-10-24T11:00:00", "last")])
    assert pqg.parse_close_line(note) == ("last-who", "last")


@pytest.mark.parametrize("note", [
    None, "", "no closing line here",
    "see CLOSED by omni at 2026-10-24T16:40:00: quoted mid-line",
    "CLOSE by omni at 2026-10-24T16:40:00",
])
def test_only_a_line_that_starts_with_the_closing_text_is_a_closing_line(note):
    assert pqg.parse_close_line(note) is None


def test_eviction_window_is_the_configured_goal_eviction_age():
    # A question carried by a goal leaves every store this long after it closes. The
    # window is a copy of aspirations_eviction.age_days, so a change to the config that
    # leaves it behind fails here instead of making the defer join misread absence.
    import yaml

    cfg = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
    assert pqg.EVICTION_WINDOW_HOURS == cfg["aspirations_eviction"]["age_days"] * 24


# ── The goal-store lookup ( u3c): one query for every consumer that looks a
# question up by its id. The client is the real _rt with its call replaced.

def _qgoal(qid, status, **kw):
    g = {"goal_id": "g-100-1", "origin_signal": pqg.ORIGIN_PREFIX + qid, "status": status}
    g.update(kw)
    return g


def _fake_query(monkeypatch, raw=None, exc=None):
    """Replace rt_call; `raw` is returned as the response body, `exc` is raised instead."""
    seen = []

    def fake(method, path, query=None, **kw):
        seen.append((method, path, query))
        if exc is not None:
            raise exc
        return raw

    monkeypatch.setattr(_rt, "rt_call", fake)
    return seen


def test_importing_the_module_does_not_load_the_daemon_client():
    # The reader and the closer import this module on every call. They never look a
    # question up by id, so they must not pay for (or depend on) the daemon client.
    code = ("import importlib.util, sys\n"
            "sys.path.insert(0, sys.argv[2])\n"
            "spec = importlib.util.spec_from_file_location('pqg_probe', sys.argv[1])\n"
            "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
            "print('_rt' in sys.modules)\n")
    out = subprocess.run([sys.executable, "-c", code, _TARGET, str(CORE_SCRIPTS)],
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_fetch_asks_for_the_marker_with_full_rows(monkeypatch):
    seen = _fake_query(monkeypatch, "[]")
    assert pqg.fetch_question_goals() == ([], None)
    assert seen == [("GET", "/v1/aspirations/query",
                     {"description_contains": pqg.DESCRIPTION_MARKER, "full": "true"})]


def test_fetch_keeps_only_whole_rows_that_carry_a_question(monkeypatch):
    # A goal that merely QUOTES the marker has some other origin and is not a question.
    kept = _qgoal("pq-a", "completed", title="Question: x")
    _fake_query(monkeypatch, json.dumps([
        {"goal_id": "g-9", "origin_signal": "g-115-1", "status": "completed"},
        "junk", None, 5, kept]))
    assert pqg.fetch_question_goals() == ([kept], None)


@pytest.mark.parametrize("raw,error", [
    ("not json", "question-goal read returned non-JSON"),
    ("", "question-goal read returned non-JSON"),
    (None, "question-goal read returned non-JSON"),
    ('{"a": 1}', "question-goal read returned a non-list"),
    ("null", "question-goal read returned a non-list"),
    ("42", "question-goal read returned a non-list"),
])
def test_fetch_reports_a_malformed_read_instead_of_an_empty_list(monkeypatch, raw, error):
    # An empty list with no error reads as "no question carries that id". A read that
    # could not be understood must not say that.
    _fake_query(monkeypatch, raw)
    assert pqg.fetch_question_goals() == ([], error)


@pytest.mark.parametrize("exc,error", [
    (_rt.RtError("daemon down", body="connection refused"),
     "question-goal read failed: connection refused"),
    (_rt.RtError("daemon down"), "question-goal read failed: daemon down"),
])
def test_fetch_reports_a_failed_call(monkeypatch, exc, error):
    _fake_query(monkeypatch, exc=exc)
    assert pqg.fetch_question_goals() == ([], error)


def test_fetch_does_not_swallow_a_failure_that_is_not_a_daemon_error(monkeypatch):
    # A bug in the client is a bug, not an unreadable store: it must stay loud.
    _fake_query(monkeypatch, exc=ZeroDivisionError("a defect, not an outage"))
    with pytest.raises(ZeroDivisionError):
        pqg.fetch_question_goals()


@pytest.mark.parametrize("status,expected", [
    ("completed", "resolved"),
    ("skipped", "retired"), ("expired", "retired"), ("superseded", "retired"),
    ("decomposed", "retired"), ("archived", "retired"),
    ("pending", "pending"), ("in-progress", "pending"), ("blocked", "pending"),
    ("candidate", "pending"), ("", "pending"), (None, "pending"), ("a-state-nobody-defined", "pending"),
])
def test_status_map_translates_every_goal_status(status, expected):
    assert pqg.status_map([_qgoal("pq-a", status)]) == {"pq-a": expected}


def test_status_map_the_open_carrier_decides_whatever_the_order():
    rows = [_qgoal("pq-a", "completed", goal_id="g-1"), _qgoal("pq-a", "pending", goal_id="g-2"),
            _qgoal("pq-b", "skipped", goal_id="g-3"), _qgoal("pq-b", "completed", goal_id="g-4"),
            _qgoal("pq-c", "skipped", goal_id="g-5"), _qgoal("pq-c", "skipped", goal_id="g-6")]
    want = {"pq-a": "pending", "pq-b": "resolved", "pq-c": "retired"}
    assert pqg.status_map(rows) == want
    assert pqg.status_map(list(reversed(rows))) == want


def test_status_map_skips_a_row_that_carries_no_question():
    assert pqg.status_map([]) == {}
    assert pqg.status_map([{"goal_id": "g-9", "origin_signal": "g-115-1", "status": "completed"},
                           {"goal_id": "g-8", "status": "completed"}]) == {}


# ── is_question_goal: a question, not a goal that merely cites one ──────────────

def test_a_goal_is_a_question_only_with_both_the_origin_and_the_writers_description():
    desc = "Owner question (legacy id pq-a), " + pqg.DESCRIPTION_MARKER + ".\n\nQUESTION: x"
    assert pqg.is_question_goal({"origin_signal": "pending_question:pq-a", "description": desc}) is True
    # the follow-up the all-blocked scan files for a stale question: same origin, ordinary text
    assert pqg.is_question_goal({"origin_signal": "pending_question:pq-a",
                                 "description": "Follow up on pq-a"}) is False
    # a goal that merely quotes the marker has some other origin
    assert pqg.is_question_goal({"origin_signal": "g-115-1", "description": desc}) is False
    assert pqg.is_question_goal({"description": desc}) is False
    assert pqg.is_question_goal({"origin_signal": "pending_question:pq-a"}) is False
    assert pqg.is_question_goal({"origin_signal": None, "description": None}) is False
