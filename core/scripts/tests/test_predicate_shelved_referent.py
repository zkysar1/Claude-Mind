"""goal_completed_after against a SHELVED recurring referent (, first unit).

THE DEFECT THIS PINS. recurring-precondition-sweep.py stamps lastAchievedAt when it SHELVES a
recurring goal for a failing precondition and writes last_shelved_at beside it (lastAchievedAt ==
last_shelved_at means shelved, not achieved). predicate.py read the timestamp alone, so every shelve
turned a goal_completed_after precondition on that goal green (g-335-1525 read passed=true on a cycle
that never ran). Four cases are pinned separately so a change that made everything fail, or
everything pass, cannot satisfy them all.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402


CUTOFF = "iso:2026-09-01T00:00:00"


@pytest.fixture
def world(tmp_path, monkeypatch):
    import aspirations as asp_mod

    def build(goal):
        live = tmp_path / "world" / "aspirations.jsonl"
        live.parent.mkdir(parents=True, exist_ok=True)
        live.write_text(json.dumps({"id": "asp-901", "goals": [goal]}) + "\n", encoding="utf-8")
        arch = tmp_path / "world" / "aspirations-archive.jsonl"
        arch.write_text("", encoding="utf-8")
        agents = tmp_path / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(asp_mod, "LIVE_PATH", live, raising=False)
        monkeypatch.setattr(asp_mod, "ARCHIVE_PATH", arch, raising=False)
        monkeypatch.setattr(predicate, "_agents_root", lambda: agents)
        monkeypatch.setenv("MIND_AGENT", "bound-agent")
    return build


def _eval(goal_id="g-901-01"):
    return predicate.evaluate({"id": "pc", "type": "goal_completed_after",
                               "goal_id": goal_id, "after_ref": CUTOFF})


def test_a_shelved_recurring_goal_is_not_a_completion(world):
    world({"id": "g-901-01", "recurring": True, "status": "pending",
           "lastAchievedAt": "2026-09-05T12:54:55", "last_shelved_at": "2026-09-05T12:54:55"})
    res = _eval()
    assert res.passed is False
    assert "shelved, not achieved" in res.reason


def test_a_genuine_close_after_an_older_shelve_still_passes(world):
    world({"id": "g-901-01", "recurring": True, "status": "pending",
           "lastAchievedAt": "2026-09-10T08:00:00", "last_shelved_at": "2026-09-05T12:54:55"})
    assert _eval().passed is True


def test_a_stale_completed_date_does_not_mask_a_shelve_on_a_recurring_goal(world):
    world({"id": "g-901-01", "recurring": True, "status": "pending", "completed_date": "2026-04-17",
           "lastAchievedAt": "2026-10-31T05:11:01", "last_shelved_at": "2026-10-31T05:11:01"})
    res = _eval()
    assert res.passed is False
    assert "shelved, not achieved" in res.reason


def test_a_non_recurring_completed_date_is_untouched(world):
    world({"id": "g-901-01", "status": "completed", "completed_date": "2026-09-10",
           "last_shelved_at": "2026-09-10"})
    assert _eval().passed is True
