""": `complete` with force=true refuses a LIVE aspiration unless --confirm-active.

Live = a non-terminal goal that is in-progress or claimed, or last_selected within 2 hours.
The refusal names the goal ids; the audited override header X-Mind-Confirm-Active lets it through.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from _daemon_fixture import DaemonFixture  # noqa: E402
sys.path.insert(0, str(TESTS.parent))
import _rt  # noqa: E402

ASP = "asp-901"


def _goal(gid: str, status: str, **extra) -> dict:
    g = {"id": gid, "title": f"Goal {gid}", "description": "force-active probe", "status": status,
         "priority": "MEDIUM", "recurring": False,
         "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
         "origin_signal": "user_directive", "participants": ["agent"]}
    g.update(extra)
    return g


def _world(tmp: Path, goals: list[dict], **asp_extra) -> Path:
    world = tmp / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {"id": ASP, "title": "Asp", "motivation": "Test", "scope": "sprint", "priority": "MEDIUM",
           "status": "active", "created": "2026-07-22T00:00:00", "goals": goals}
    asp.update(asp_extra)
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _live_ids(world: Path) -> list[str]:
    rows = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(r)["id"] for r in rows if r.strip()]


def _complete(headers=None):
    return _rt.rt_call("POST", "/v1/aspirations/complete",
                       query=f"asp_id={ASP}&source=world&force=true", headers=headers)


def _refusal_text(exc) -> str:
    return "%s %s" % (exc, getattr(exc, "body", "") or "")


def test_force_refused_when_a_goal_is_claimed_and_names_the_goal():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), [_goal("g-901-01", "in-progress", claimed_by="alpha"),
                                    _goal("g-901-02", "pending")])
        with DaemonFixture(world):
            try:
                _complete()
                raise AssertionError("force on a live aspiration must be refused")
            except _rt.RtError as exc:
                text = _refusal_text(exc)
        assert "force_on_active_aspiration" in text and "g-901-01" in text
        assert ASP in _live_ids(world), "a refused complete leaves the aspiration live"


def test_force_refused_when_selected_within_two_hours():
    with tempfile.TemporaryDirectory() as tmpd:
        recent = (datetime.now() - timedelta(minutes=6)).isoformat(timespec="seconds")
        world = _world(Path(tmpd), [_goal("g-901-01", "pending")], last_selected=recent)
        with DaemonFixture(world):
            try:
                _complete()
                raise AssertionError("a just-selected aspiration must be refused")
            except _rt.RtError as exc:
                assert "force_on_active_aspiration" in _refusal_text(exc)
        assert ASP in _live_ids(world)


def test_confirm_active_header_lets_the_force_complete_through():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), [_goal("g-901-01", "in-progress", claimed_by="alpha")])
        with DaemonFixture(world):
            _complete(headers={"X-Mind-Confirm-Active": "operator retired it on purpose"})
        assert ASP not in _live_ids(world)


def test_idle_aspiration_with_old_selection_completes_under_force_unchanged():
    with tempfile.TemporaryDirectory() as tmpd:
        old = (datetime.now() - timedelta(hours=30)).isoformat(timespec="seconds")
        world = _world(Path(tmpd), [_goal("g-901-01", "pending")], last_selected=old)
        with DaemonFixture(world):
            _complete()
        assert ASP not in _live_ids(world)
