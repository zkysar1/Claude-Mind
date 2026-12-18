"""test_complete_by_landing.py — , on the complete-by door.

The close-landing rule (``gates/uncommitted_work.py``) refuses a ONE-SHOT close
whose own commit has not reached its branch. ``update_goal`` asks it before a
terminal close; ``complete_by`` did not, so a one-shot goal closed through
``aspirations-complete-by.sh`` (felt-sense check-ins, the character loop) skipped
the rule entirely. This pins that complete-by now asks it for a one-shot close.

What is enforced here is the LANDING half only: the goal's own stranded commits.
A dirty framework tree and other goals' commits are NOT enforced on this door,
which keeps the recurring path's design invariant (a refusal must never wedge a
sweep) and keeps one-shot callers that close many goals from wedging on a file
they never touched. The recurring path stays ungated; that is pinned in
``test_complete_by_gate_and_atomicity.py``.

Hermetic: in-process ``DaemonFixture``; the gate is replaced by a stub so the
test does not depend on any real repository state.

Run: py -3 -m pytest core/scripts/tests/test_complete_by_landing.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _daemon_fixture import DaemonFixture  # noqa: E402

CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent
for _p in (str(CORE_SCRIPTS), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _rt  # noqa: E402

# Package-qualified so the monkeypatch reaches the module the daemon calls
# (see test_complete_by_gate_and_atomicity.py for why).
from mind_api.src.endpoints import aspirations_write as AW  # noqa: E402

GOAL_ID = "g-902-01"
STRANDED = {"repo": "/tmp/product", "branch": "main",
            "commits": [{"sha": "abc1234def5678", "subject": f"{GOAL_ID}: the fix"}]}


def _seed_world(tmp: Path, status: str = "in-progress") -> Path:
    world = tmp / "world"
    world.mkdir(exist_ok=True)
    goal = {
        "id": GOAL_ID, "title": "One-shot landing probe",
        "description": "complete_by landing probe", "status": status,
        "priority": "MEDIUM", "claimed_by": "alpha",
        "claimed_at": "2026-12-15T00:00:00", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    asp = {"id": "asp-902", "title": "Test asp", "motivation": "Test",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-12-15T00:00:00", "goals": [goal]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _read_goal(world: Path) -> dict:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == GOAL_ID:
                    return g
    raise KeyError(GOAL_ID)


def _stub(result: dict, seen: list):
    def _eval(*a, **k):
        seen.append(k)
        return result
    return _eval


def test_a_one_shot_close_whose_own_commit_is_stranded_is_refused(monkeypatch):
    seen: list = []
    monkeypatch.setattr(AW, "_uncommitted_work_eval", _stub(
        {"own_stranded_repos": [STRANDED], "stranded_repos": [STRANDED]}, seen))
    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd))
        with DaemonFixture(world):
            with pytest.raises(_rt.RtError) as exc:
                _rt.aspirations_complete_by(GOAL_ID, source="world", agent_name="alpha")
        g = _read_goal(world)
    assert seen and seen[0]["goal_id"] == GOAL_ID, "the landing rule was never asked"
    assert exc.value.status == 400
    assert GOAL_ID in (exc.value.body or "")
    assert g["status"] == "in-progress", "a refused close must not complete the goal"
    assert "completed_by" not in g


def test_a_one_shot_close_with_nothing_stranded_completes(monkeypatch):
    """The control: the same door closes a goal the rule has no objection to,
    including one where only OTHER work is uncommitted (not enforced here)."""
    seen: list = []
    monkeypatch.setattr(AW, "_uncommitted_work_eval", _stub(
        {"own_stranded_repos": [], "dirty_framework_files": ["core/x.py"],
         "stranded_repos": [STRANDED]}, seen))
    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd))
        with DaemonFixture(world):
            _rt.aspirations_complete_by(GOAL_ID, source="world", agent_name="alpha")
        g = _read_goal(world)
    assert seen, "the landing rule was never asked"
    assert g["status"] == "completed"
    assert g["completed_by"] == "alpha"


def test_the_override_header_reaches_the_rule(monkeypatch):
    seen: list = []
    monkeypatch.setattr(AW, "_uncommitted_work_eval", _stub({}, seen))
    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd))
        with DaemonFixture(world):
            _rt.rt_call("POST", "/v1/aspirations/complete-by",
                        query={"goal_id": GOAL_ID, "source": "world",
                               "agent_name": "alpha"},
                        headers={"X-Mind-Override-Uncommitted": "never-lands: probe only"})
        g = _read_goal(world)
    assert seen and seen[0]["override"] == "never-lands: probe only"
    assert g["status"] == "completed"


def test_an_already_completed_goal_is_not_asked_again(monkeypatch):
    seen: list = []
    monkeypatch.setattr(AW, "_uncommitted_work_eval", _stub(
        {"own_stranded_repos": [STRANDED]}, seen))
    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd), status="completed")
        with DaemonFixture(world):
            try:
                _rt.aspirations_complete_by(GOAL_ID, source="world", agent_name="alpha")
            except _rt.RtError:
                pass  # whatever the handler says about a re-close, it is not this rule
    assert seen == [], "a goal that is already completed has no close left to gate"
