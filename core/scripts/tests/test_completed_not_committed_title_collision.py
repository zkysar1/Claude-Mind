"""A second flagged goal whose Investigate title matches an open one still gets filed.

The goal-title standard keeps goal ids out of titles, so `compose_title` cuts each
Investigate subject before its first reference. Two flagged goals whose titles differ
only in the id, or that both fall back to the bare title, then get one Investigate
title, and the goal-duplication gate's exact-title strategy refused the second
filing. That goal went unflagged until the first Investigate closed (Ayoai-Research-
Analyst PR 553, finding 1 on Ayoai-Mind PR 35).

The sweep already dedups each flagged goal on its own origin_signal before it files
(`_existing_investigate`), so a refusal that matched only by title, on goals keyed to
another origin_signal, is not a duplicate. `_file_investigate` now retries that one
case once with an audited override, as the automated-filer rule asks. Every other
refusal stays a refusal.

The first two tests run the REAL gate (`gates.goal_duplication.evaluate`) against a
temporary world, through a stand-in for the daemon's add-goal endpoint that answers
400 `goal_duplication_blocked` exactly as the endpoint does.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _rt  # noqa: E402  (the real RtError, which the stand-ins raise)
from _goal_duplication_overrides import ledger_paths  # noqa: E402
from gates.goal_duplication import evaluate  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "cnc_title_collision", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)

GOAL_SHA = "7896aa5470fd203e07798ac373b45448063ee75d"
ADD_GOAL = "POST /v1/aspirations/add-goal"


# ── doubles ─────────────────────────────────────────────────────────────────

class _GatedRT:
    """Stands in for the daemon's add-goal endpoint: runs the real duplication
    gate against `world`, answers 400 goal_duplication_blocked when it blocks,
    and otherwise appends the goal to the world queue as pending."""

    def __init__(self, world):
        self.world = world
        self.calls = []  # (title, overrides)
        self.goals = []
        self._write()

    def _write(self):
        (self.world / "aspirations.jsonl").write_text(json.dumps(
            {"id": "asp-115", "status": "active", "goals": self.goals}) + "\n")

    def aspirations_add_goal(self, asp_id, body, source=None, overrides=None):
        self.calls.append((body["title"], dict(overrides or {})))
        result = evaluate(body, override_duplication=(overrides or {}).get(
            "Duplication"), agent_name="", world_dir=self.world,
            project_root=PROJECT_ROOT)
        if result.get("would_block"):
            raise _rt.RtError(f"daemon HTTP 400 for {ADD_GOAL}", status=400,
                              body=json.dumps({
                                  "error": "goal_duplication_blocked",
                                  "gate": "goal-duplication-gate",
                                  "gate_output": result}))
        gid = "g-115-%d" % (9000 + len(self.goals))
        self.goals.append(dict(body, id=gid, status="pending"))
        self._write()
        return {"id": gid}


class _ScriptedRT:
    """Raises each queued exception in turn, then returns a goal id."""

    def __init__(self, *excs):
        self.excs = list(excs)
        self.calls = []

    def aspirations_add_goal(self, asp_id, body, source=None, overrides=None):
        self.calls.append(dict(overrides or {}))
        if self.excs:
            raise self.excs.pop(0)
        return {"id": "g-115-9999"}


def _refused(*checks):
    """A daemon 400 whose gate output carries the given failing checks."""
    return _rt.RtError(f"daemon HTTP 400 for {ADD_GOAL}", status=400,
                       body=json.dumps({
                           "error": "goal_duplication_blocked",
                           "gate": "goal-duplication-gate",
                           "gate_output": {"would_block": True, "checks": [
                               {"name": "recent_completions", "passed": True,
                                "reason": "", "matches": []}, *checks]}}))


def _check(*matches, name="pending_queue"):
    return {"name": name, "passed": False, "reason": "dup",
            "matches": list(matches)}


def _match(strategy="title_exact", origin_signal="investigate:stranded-unmerged-g-363-1"):
    return {"goal_id": "g-115-9000", "title": "t", "origin_signal": origin_signal,
            "match_strategy": strategy}


def _entry(gid, title, source="world"):
    """A stranded_open_pr entry built by the PRODUCTION path."""
    goal = {"id": gid, "_source": source, "_aspiration_id": "asp-363",
            "status": "completed", "completed_at": "2026-11-01T06:00:00",
            "title": title, "verification": {"outcomes": [f"commit {GOAL_SHA}"]}}
    pr = {"state": "OPEN", "number": 539, "url": "https://example.invalid/pull/539",
          "title": "work", "created_at": "2026-10-30T06:00:00",
          "merge_commit_sha": None, "draft": False, "body": "",
          "head_sha": "6b0d7b6e04d239c843e0f4576f2909cd2f1efa3e"}
    entry = cnc.classify_stranded(
        goal, datetime.datetime(2026, 11, 2, 12, 0, 0),
        sha_status={GOAL_SHA: True}, default_status={GOAL_SHA: False},
        pr_status={GOAL_SHA: pr})
    assert entry is not None and entry["reason"] == "stranded_open_pr"
    return entry


@pytest.fixture
def gated_rt(tmp_path, monkeypatch):
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp_path / "agents"))
    rt = _GatedRT(world)
    monkeypatch.setattr(cnc, "_rt", rt)
    return rt


# ── the finding, end to end through the real gate ──────────────────────────

@pytest.mark.parametrize("titles", [
    # the subjects differ only in the goal id, which compose_title cuts
    ("Residual: finish the board-sweep follow-up g-363-1",
     "Residual: finish the board-sweep follow-up g-363-2"),
    # both subjects are too short once cut, so both fall back to the bare title
    ("g-363-1", "PR #12"),
], ids=["cut-before-id", "bare-fallback"])
def test_second_flagged_goal_with_same_title_is_filed(gated_rt, titles):
    first, second = _entry("g-363-1", titles[0]), _entry("g-363-2", titles[1])

    first_id = cnc._file_investigate(first)
    failure = {}
    second_id = cnc._file_investigate(second, failure)

    assert first_id and second_id and first_id != second_id, failure
    assert failure == {}
    # the two Investigates share one title: that is the collision under test
    assert gated_rt.goals[0]["title"] == gated_rt.goals[1]["title"]
    # one plain add each, plus one audited retry for the second
    assert [o for _, o in gated_rt.calls] == [
        {}, {}, {"Duplication": gated_rt.calls[2][1]["Duplication"]}]
    assert "title-only match" in gated_rt.calls[2][1]["Duplication"]
    # the override names the goal it clears, so the gate scopes it to that goal
    assert gated_rt.goals[0]["id"] in gated_rt.calls[2][1]["Duplication"]
    # the gate logged the override, so the retry is audited
    # (the writer appends to a day segment under telemetry/; read it with the
    # ledger's own reader rule, which also covers the frozen legacy file)
    rows = [p for p in ledger_paths(gated_rt.world) if p.read_text().strip()]
    assert rows


class _RacingRT(_GatedRT):
    """Like _GatedRT, but the moment a filing is refused, another sweep files the
    same Investigate (same title, same origin_signal) before the retry lands."""

    def aspirations_add_goal(self, asp_id, body, source=None, overrides=None):
        try:
            return super().aspirations_add_goal(asp_id, body, source, overrides)
        except _rt.RtError:
            if not overrides:
                gid = "g-115-%d" % (9000 + len(self.goals))
                self.goals.append(dict(body, id=gid, status="pending"))
                self._write()
            raise


def test_twin_filed_between_refusal_and_retry_is_refused(tmp_path, monkeypatch):
    """The retry's override clears only the goal the refusal named. A twin
    Investigate for the SAME flagged goal, filed by a concurrent run between the
    refusal and the retry, is a new match the override does not name, so the gate
    still blocks and the flagged goal keeps one Investigate (Ayoai-Research-Analyst
    PR 567)."""
    world = tmp_path / "world"
    world.mkdir()
    monkeypatch.setenv("MIND_AGENTS_ROOT", str(tmp_path / "agents"))
    rt = _RacingRT(world)
    monkeypatch.setattr(cnc, "_rt", rt)
    assert cnc._file_investigate(
        _entry("g-363-1", "Residual: finish the board-sweep follow-up g-363-1"))

    failure = {}
    second = _entry("g-363-2", "Residual: finish the board-sweep follow-up g-363-2")
    assert cnc._file_investigate(second, failure) is None
    assert failure["class"] == "refused"
    # the first Investigate plus the twin; the retry filed nothing more
    signals = [g["origin_signal"] for g in rt.goals]
    assert signals.count("investigate:stranded-unmerged-g-363-2") == 1, signals
    assert len(rt.goals) == 2
    # one retry, and its override named only the goal the refusal matched
    assert len(rt.calls) == 3
    assert rt.goals[0]["id"] in rt.calls[2][1]["Duplication"]
    assert rt.goals[1]["id"] not in rt.calls[2][1]["Duplication"]


def test_same_flagged_goal_is_still_refused(gated_rt):
    """A re-filing for the SAME flagged goal matches on origin_signal too, so it is
    a real duplicate and must not be pushed through."""
    entry = _entry("g-363-1", "Residual: finish the board-sweep follow-up g-363-1")
    assert cnc._file_investigate(entry)
    failure = {}
    assert cnc._file_investigate(entry, failure) is None
    assert failure["class"] == "refused"
    assert len(gated_rt.calls) == 2  # no retry
    assert len(gated_rt.goals) == 1


# ── which refusals are retried ─────────────────────────────────────────────

ENTRY_SIGNAL = "investigate:stranded-unmerged-g-363-2"


def _file_with(rt, monkeypatch):
    monkeypatch.setattr(cnc, "_rt", rt)
    failure = {}
    out = cnc._file_investigate(
        _entry("g-363-2", "Residual: finish the board-sweep follow-up g-363-2"),
        failure)
    return out, failure


def test_title_only_refusal_retries_once_with_override(monkeypatch):
    rt = _ScriptedRT(_refused(_check(_match())))
    out, failure = _file_with(rt, monkeypatch)
    assert out == "g-115-9999" and failure == {}
    assert len(rt.calls) == 2 and "Duplication" in rt.calls[1]


@pytest.mark.parametrize("exc", [
    # matched on this flagged goal's own origin_signal: a real duplicate
    _refused(_check(_match(origin_signal=ENTRY_SIGNAL))),
    # matched by a strategy other than the exact title
    _refused(_check(_match(strategy="origin_signal"))),
    _refused(_check(_match(strategy="structural_overlap"))),
    # one check matched by title only, another failed for another reason
    _refused(_check(_match()), _check(_match(strategy="structural_overlap"),
                                      name="recent_completions")),
    # a failing check that names no match at all
    _refused(_check()),
    # a title match that carries no goal id, so the override could not name it
    _refused(_check(dict(_match(), goal_id=None))),
    # a title match on a goal with no origin_signal (say, filed by hand), which
    # is not known to be another flagged goal's Investigate
    _refused(_check(dict(_match(), origin_signal=None))),
    _refused(_check(dict(_match(), origin_signal=""))),
    # not the duplication gate
    _rt.RtError(f"daemon HTTP 400 for {ADD_GOAL}", status=400,
                body=json.dumps({"error": "agent_queue_routing_blocked"})),
    # no HTTP answer
    _rt.RtError(f"daemon transport failure for {ADD_GOAL}: TimeoutError"),
], ids=["same-origin-signal", "origin-strategy", "structural", "mixed-checks",
        "no-matches", "no-goal-id", "no-origin-signal", "empty-origin-signal",
        "other-gate", "timeout"])
def test_other_refusals_are_not_retried(monkeypatch, exc):
    rt = _ScriptedRT(exc)
    out, failure = _file_with(rt, monkeypatch)
    assert out is None and failure.get("class")
    assert len(rt.calls) == 1


def test_match_on_own_legacy_signal_is_not_retried(monkeypatch):
    """An agent-source flagged goal files under the owner-qualified key, but an
    open Investigate filed before that key existed carries the legacy one. That
    match is this goal's own Investigate, not a title collision, so it stays a
    refusal (Ayoai-Research-Analyst PR 567)."""
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rt = _ScriptedRT(_refused(_check(_match(origin_signal=ENTRY_SIGNAL))))
    monkeypatch.setattr(cnc, "_rt", rt)
    failure = {}
    out = cnc._file_investigate(
        _entry("g-363-2", "Residual: finish the board-sweep follow-up g-363-2",
               source="agent"), failure)
    assert failure["origin_signal"] == "investigate:stranded-unmerged-alpha-g-363-2"
    assert out is None and failure["class"] == "refused"
    assert len(rt.calls) == 1


def test_refused_retry_is_reported_not_retried_again(monkeypatch):
    """If the audited retry is itself refused, the sweep records that refusal and
    stops: one retry, never a loop."""
    rt = _ScriptedRT(_refused(_check(_match())),
                     _refused(_check(_match(strategy="structural_overlap"))))
    out, failure = _file_with(rt, monkeypatch)
    assert out is None and failure["class"] == "refused"
    assert len(rt.calls) == 2
