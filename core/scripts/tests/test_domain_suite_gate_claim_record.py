"""test_domain_suite_gate_claim_record.py -- the gate reads a goal's LIVE record, found by its id, not the
copy under the aspiration its id prefix names (g-115-8424).

A recurring goal is re-homed when its aspiration is archived. What stays under the id's prefix is a
`superseded` pointer, a stale twin, or nothing. The pointer's `started` is the goal's first life, it carries no
`claimed_at`, and it says `recurring` false or holds an old `lastAchievedAt`. Read through it, the changed-since
window opens weeks before the claim; read through nothing, the gate falls back to 6 h. Neither opens at the
claim: 9 of the 13 suite runs on one box (2026-11-07 to 11-20, all 13 cut off at the bound with no verdict)
closed a goal re-homed before the run. Every other reader of a goal by id already takes the
first copy that is not superseded (the daemon's `_find_goal`, aspirations.py `find_goal_in_aspirations`,
closure-evidence-gate `load_goal`); the gate was the one that took the prefix.

The record is the only thing the fake readers change: the tree, the edit log and the closing session are the
same in both runs of the end-to-end pair, so the control shows the suite WOULD have run on the pointer.

  1. the live copy wins over the pointer, in either row order;
  2. two copies that are both live: the first in store order, which the daemon's id-addressed writes also hit;
  3. a query that cannot answer (it errored, printed rows after a non-zero exit, timed out, or was not a list) or
     finds no live copy falls back to the prefix aspiration's read (the old way); both readers are time-bounded;
  4. the query is scoped to the closing queue, and an id that is not a goal id calls neither reader;
  5. end to end: a re-homed recurring goal closes with no suite (its window opens at this occurrence's claim),
     where the same tree under the pointer runs it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_domain_suite_gate_own_writes import (  # noqa: E402
    SID,
    _evaluate,
    _gate,
    _ledger,
    _row,
    _tree,
)

GOAL = "g-999-01"
NOW = datetime.now().replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _ago(**delta) -> datetime:
    return NOW - timedelta(**delta)


def _rec(asp: str, status: str = "pending", source: str = "world", **fields) -> dict:
    return {"id": GOAL, "goal_id": GOAL, "asp_id": asp, "status": status, "source": source, **fields}


def _fake_readers(monkeypatch, g, *, query=None, read=None) -> list:
    """Stand in for the two daemon-routed readers. `query` and `read` are (rc, stdout) or an exception to raise;
    None means that reader fails (rc 1, no output). Returns the calls, [(which, argv, timeout)], in order.
    Anything else the gate runs through subprocess.run goes to the real one."""
    calls: list = []
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        text = " ".join(str(c) for c in cmd)
        which = "query" if "aspirations-query.sh" in text else "read" if "aspirations-read.sh" in text else None
        if which is None:
            return real_run(cmd, *args, **kwargs)
        calls.append((which, [str(c) for c in cmd], kwargs.get("timeout")))
        answer = query if which == "query" else read
        if isinstance(answer, BaseException):
            raise answer
        rc, out = answer if answer is not None else (1, "")
        return subprocess.CompletedProcess(cmd, rc, stdout=out, stderr="")

    monkeypatch.setattr(g.subprocess, "run", fake_run)
    return calls


def _rows(*recs: dict) -> tuple[int, str]:
    return 0, json.dumps(list(recs))


def _aspiration(*goals: dict) -> tuple[int, str]:
    return 0, json.dumps({"id": "asp-999", "goals": list(goals)})


# ─── 1. the live copy wins ────────────────────────────────────────────────

@pytest.mark.parametrize("pointer_first", [True, False], ids=["pointer-first", "live-first"])
def test_the_live_copy_wins_over_the_pointer_in_either_row_order(monkeypatch, tmp_path, pointer_first):
    g = _gate(monkeypatch, tmp_path)
    pointer = _rec("asp-999", status="superseded", recurring=False, started="2026-10-02", rehomed_to="asp-115")
    live = _rec("asp-115", recurring=True, started="2026-10-02", claimed_at=_iso(_ago(minutes=30)),
                lastAchievedAt=_iso(_ago(hours=2)), rehomed_from="asp-999")
    calls = _fake_readers(monkeypatch, g, query=_rows(*([pointer, live] if pointer_first else [live, pointer])))
    assert g.claim_record(GOAL, "world") == live
    assert [c[0] for c in calls] == ["query"], "the query answered, so the prefix aspiration must not be read"
    assert calls[0][1][-4:] == ["--goal-field", "id", GOAL, "--full"]


# ─── 2. two live copies: the first in store order ─────────────────────────

def test_the_first_of_two_live_copies_wins_as_it_does_for_the_daemons_id_addressed_writes(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    first = _rec("asp-115", claimed_at=_iso(_ago(minutes=5)), lastAchievedAt=_iso(_ago(hours=1)))
    twin = _rec("asp-999", lastAchievedAt="2026-10-19T02:53:12")
    _fake_readers(monkeypatch, g, query=_rows(first, twin))
    assert g.claim_record(GOAL, "world") == first
    _fake_readers(monkeypatch, g, query=_rows(twin, first))
    assert g.claim_record(GOAL, "world") == twin, "the order is the store's: the gate takes the first live copy, it does not rank them"


# ─── 3. fallbacks: the old way where the new way has no answer ────────────

PREFIX_READ = _aspiration(_rec("asp-999", started="2026-10-02", recurring=True, marker="from-the-prefix-aspiration"))


@pytest.mark.parametrize("query", [
    (1, ""),
    (1, json.dumps([_rec("asp-115", marker="from-a-failed-query")])),
    (0, ""),
    (0, "not json"),
    (0, json.dumps({"goals": []})),
    subprocess.TimeoutExpired(cmd="aspirations-query.sh", timeout=60),
    OSError("no such file"),
    None,
], ids=["rc-1", "rc-1-with-rows", "empty-stdout", "not-json", "not-a-list", "timeout", "oserror", "fails"])
def test_a_query_that_cannot_answer_falls_back_to_the_prefix_aspirations_read(monkeypatch, tmp_path, query):
    g = _gate(monkeypatch, tmp_path)
    calls = _fake_readers(monkeypatch, g, query=query, read=PREFIX_READ)
    rec = g.claim_record(GOAL, "world")
    assert rec is not None and rec["marker"] == "from-the-prefix-aspiration"
    assert [c[0] for c in calls] == ["query", "read"]
    assert calls[1][1][-4:] == ["--source", "world", "--id", "asp-999"]


@pytest.mark.parametrize("answer", [
    _rows(),
    _rows(_rec("asp-999", status="superseded", rehomed_to="asp-115")),
    _rows({"id": "g-999-02", "source": "world", "status": "pending"}),
], ids=["no-rows", "only-a-pointer", "another-goals-row"])
def test_no_live_copy_in_the_query_falls_back_to_the_prefix_aspirations_read(monkeypatch, tmp_path, answer):
    g = _gate(monkeypatch, tmp_path)
    calls = _fake_readers(monkeypatch, g, query=answer, read=PREFIX_READ)
    assert g.claim_record(GOAL, "world")["marker"] == "from-the-prefix-aspiration"
    assert [c[0] for c in calls] == ["query", "read"]


def test_both_readers_unable_to_answer_is_none_so_the_caller_keeps_its_six_hour_fallback(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    _fake_readers(monkeypatch, g, query=None, read=(0, json.dumps({"goals": [{"id": "g-999-02"}]})))
    assert g.claim_record(GOAL, "world") is None


def test_both_readers_are_time_bounded_so_a_hung_reader_cannot_hold_the_close(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    calls = _fake_readers(monkeypatch, g, query=(1, ""), read=PREFIX_READ)
    assert g.claim_record(GOAL, "world") is not None
    assert [c[0] for c in calls] == ["query", "read"]
    assert all(isinstance(c[2], (int, float)) and 0 < c[2] <= 60 for c in calls), [c[2] for c in calls]


# ─── 4. scope: the closing queue; ids that are not goal ids ───────────────

def test_the_query_is_scoped_to_the_closing_queue_and_keeps_rows_that_name_none(monkeypatch, tmp_path):
    g = _gate(monkeypatch, tmp_path)
    world = _rec("asp-115", source="world", marker="world")
    agent = _rec("asp-001", source="agent", marker="agent")
    unnamed = {"id": GOAL, "status": "pending", "marker": "unnamed"}
    _fake_readers(monkeypatch, g, query=_rows(world, agent))
    assert g.claim_record(GOAL, "world")["marker"] == "world"
    assert g.claim_record(GOAL, "agent")["marker"] == "agent"
    _fake_readers(monkeypatch, g, query=_rows(unnamed))
    assert g.claim_record(GOAL, "agent")["marker"] == "unnamed", "an older daemon that names no queue must not read as no answer"


@pytest.mark.parametrize("not_a_goal", ["", "g-1", "asp-115", "x-115-9", "g"])
def test_an_id_that_is_not_a_goal_id_runs_neither_reader(monkeypatch, tmp_path, not_a_goal):
    g = _gate(monkeypatch, tmp_path)
    calls = _fake_readers(monkeypatch, g, query=_rows(_rec("asp-115")), read=PREFIX_READ)
    assert g.claim_record(not_a_goal, "world") is None
    assert calls == []


# ─── 5. end to end: a re-homed recurring goal and the suite ───────────────

def _rehomed_unit(monkeypatch, tmp_path, *, query):
    """A closing session whose edit-log row (3 h ago) is OLDER than the goal's current claim (30 min ago) and
    newer than the pointer's `started` (40 days ago), so the record read alone decides whether the suite runs."""
    monkeypatch.setenv("MIND_SID", SID)
    marker = tmp_path / "ran.marker"
    g = _gate(monkeypatch, tmp_path)
    root, world, scripts = _tree(tmp_path, marker)
    edited = _ago(hours=3).timestamp()
    for p in [scripts, *scripts.rglob("*")]:
        os.utime(p, (edited, edited))
    ledger = _ledger(tmp_path / "ledger.jsonl", [_row("pkg/config.py", SID, edited)])
    pointer = _rec("asp-999", status="superseded", recurring=False, started=_iso(_ago(days=40)),
                   executed_by_sid=SID, rehomed_to="asp-115")
    calls = _fake_readers(monkeypatch, g, query=query(pointer), read=_aspiration(pointer))
    return g, world, root, ledger, marker, calls


def test_a_rehomed_recurring_goal_closes_without_the_suite_when_the_live_record_is_read(monkeypatch, tmp_path, capsys):
    live = _rec("asp-115", recurring=True, started=_iso(_ago(days=40)), claimed_at=_iso(_ago(minutes=30)),
                lastAchievedAt=_iso(_ago(hours=2)), claimed_by_sid=SID, executed_by_sid=SID, rehomed_from="asp-999")
    g, world, root, ledger, marker, calls = _rehomed_unit(monkeypatch, tmp_path, query=lambda pointer: _rows(pointer, live))
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "noop", doc
    assert "this occurrence's claim" in doc["reason"], doc["reason"]
    assert not marker.exists(), "the suite ran for edits made hours before this occurrence's claim"
    assert [c[0] for c in calls] == ["query"]


def test_the_same_tree_under_the_pointer_runs_the_suite_which_is_what_the_live_read_prevents(monkeypatch, tmp_path, capsys):
    # The control: the query cannot answer, so the gate reads the pointer under the prefix, as it did before.
    g, world, root, ledger, marker, calls = _rehomed_unit(monkeypatch, tmp_path, query=lambda pointer: None)
    rc, doc, _err = _evaluate(g, world, root, ledger, capsys, since=None)
    assert rc == 0 and doc["decision"] == "pass", doc
    assert marker.exists(), "the control did not run the suite: the pair above proves nothing"
    assert [c[0] for c in calls] == ["query", "read"]
