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


# ---------------------------------------------------------------------------
# M5g — the gate runs BEFORE the lock ()
# ---------------------------------------------------------------------------

def test_the_gate_runs_before_the_lock(monkeypatch):
    """M5g: the mutation moves the gate evaluation under the goal-store lock.
    The real code runs the gate BEFORE ``file_locks.locked(live_path)`` so a
    slow git scan does not hold the lock. This test pins the ordering: the
    gate is called while the lock is NOT held.

    The mutant moves the call inside the lock, so ``_lock_held`` would be True
    when the gate fires, and this test fails.
    """
    _lock_held: list[bool] = []
    orig_locked = AW.file_locks.locked

    def _spy_locked(path):
        ctx = orig_locked(path)
        real_enter = ctx.__enter__

        def _recording_enter(*a, **kw):
            _lock_held.append(True)
            return real_enter(*a, **kw)

        real_exit = ctx.__exit__

        def _recording_exit(*a, **kw):
            _lock_held.pop()
            return real_exit(*a, **kw)

        ctx.__enter__ = _recording_enter
        ctx.__exit__ = _recording_exit
        return ctx

    def _gate_spy(*a, **k):
        _lock_held.append(False if not _lock_held else _lock_held[-1])
        return {"own_stranded_repos": []}

    monkeypatch.setattr(AW.file_locks, "locked", _spy_locked)
    monkeypatch.setattr(AW, "_uncommitted_work_eval", _gate_spy)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd))
        with DaemonFixture(world):
            _rt.aspirations_complete_by(GOAL_ID, source="world", agent_name="alpha")
    # The gate must have been called while the lock was NOT held (False).
    assert _lock_held and _lock_held[-1] is False, (
        "the gate ran inside the lock — M5g mutant would pass here")


# ---------------------------------------------------------------------------
# M6c — wrapper header name consistency ()
# ---------------------------------------------------------------------------

def test_wrapper_header_name_matches_daemon_expectation():
    """M6c: the shell wrapper sends the override header as
    ``X-Mind-Override-Uncommitted``. The daemon reads the same name in
    ``complete_by``. A misspelling in the wrapper (e.g. ``Unc0mmitted``)
    would silently drop the override, and the gate would refuse even when
    the caller said who lands the commits.

    This test reads both files and asserts the header name is consistent.
    """
    wrapper = SCRIPT_DIR.parent / "aspirations-complete-by.sh"
    daemon = Path(AW.__file__)  # the module the daemon actually loaded
    expected = "X-Mind-Override-Uncommitted"
    wrapper_text = wrapper.read_text(encoding="utf-8")
    daemon_text = daemon.read_text(encoding="utf-8")
    # The wrapper must send the correct header name.
    assert f'"{expected}: ' in wrapper_text or f"'{expected}: " in wrapper_text, (
        f"wrapper does not send {expected}")
    # The daemon must read the correct header name.
    assert expected in daemon_text, (
        f"daemon does not read {expected}")


# ---------------------------------------------------------------------------
# Real-gate test — no _stub (outcome 2 of )
# ---------------------------------------------------------------------------

def test_complete_by_with_real_gate_refuses_stranded_commit(monkeypatch):
    """Outcome 2: at least one complete-by test runs the real gate without
    the _stub stand-in. This test monkeypatches ``get_stranded_repos`` (a
    lower-level function the real ``evaluate`` calls) to return a stranded
    repo, but does NOT replace ``_uncommitted_work_eval`` itself. The real
    gate code path runs end-to-end: ``complete_by`` → ``_uncommitted_work_eval``
    → ``evaluate`` → ``get_stranded_repos`` (mocked) → refusal.
    """
    from gates import uncommitted_work as gate_mod

    # Full shape get_stranded_repos returns per finding — evaluate reads every
    # one of these keys on each entry (KeyError on a missing one crashes the
    # close with a 500, which is not the refusal under test).
    stranded = [{"repo": str(PROJECT_ROOT), "branch": "main",
                 "default_ref": "main",
                 "stranded_commits": ["abc1234def5678"],
                 "stranded_attributed_commits": ["abc1234def5678"],
                 "dirty_tracked": [], "stale_stranded_commits": [],
                 "stale_dirty_tracked": [], "unattributed_unmerged": [],
                 "content_free_stranded_commits": [],
                 "landed_stranded_commits": [], "landed_via": {}}]

    def _fake_stranded(roots, *, goal_id="", world_dir=None, budget_s=None,
                       report=None, sids=None, edit_log=None, since_ts=None,
                       left_here=None):
        return stranded

    def _fake_get_undelivered(repo_path):
        return []

    monkeypatch.setattr(gate_mod, "get_stranded_repos", _fake_stranded)
    monkeypatch.setattr(gate_mod, "get_undelivered_framework_files",
                        _fake_get_undelivered)

    with tempfile.TemporaryDirectory() as tmpd:
        world = _seed_world(Path(tmpd))
        with DaemonFixture(world):
            with pytest.raises(_rt.RtError) as exc:
                _rt.aspirations_complete_by(GOAL_ID, source="world",
                                            agent_name="alpha")
        g = _read_goal(world)
    assert exc.value.status == 400
    assert GOAL_ID in (exc.value.body or "")
    assert g["status"] == "in-progress", "a refused close must not complete the goal"
