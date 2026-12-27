"""A goal claimed before a compaction is resumed, not ranked away ().

A compaction sends the loop back to iteration-open.sh in the middle of a goal. The restore banner said "resume THIS goal",
this script's NEXT ACTION said "select", and the selector offers no claimed goal: the goal in hand stayed claimed and
unfinished for the rest of the run. Pinned here: the held goal is named and the selector is not asked; every other state
of the goal selects as before. Files in a tmp agent and world tree, read by the real checkpoint and queue readers.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _paths  # noqa: E402
import body_manners  # noqa: E402

_spec = importlib.util.spec_from_file_location("iteration_open_held", SCRIPTS / "iteration-open.py")
io_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(io_mod)

SID, GOAL = "11111111-aaaa-bbbb-cccc-222222222222", "g-101-01"


@pytest.fixture()
def held(tmp_path, monkeypatch):
    """write(**changes to the goal record): a goal this session claimed, with its checkpoint."""
    agent, world = tmp_path / "agents" / "alpha", tmp_path / "world"
    (agent / "session").mkdir(parents=True)
    world.mkdir()
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.delenv("BODY_ROLE", raising=False)
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: agent / "session")
    monkeypatch.setattr(_paths, "body_state_path", lambda name, file: agent / "session" / file)
    monkeypatch.setattr(body_manners, "rests", lambda root=None: False)

    def write(source="world", anchor=None, **changes):
        goal = {"id": GOAL, "title": "First look", "status": "in-progress", "claimed_by": "alpha", "claimed_by_sid": SID, **changes}
        base = {"world": world, "agent": agent}[source]
        (base / "aspirations.jsonl").write_text(json.dumps({"id": "asp-101", "goals": [goal]}) + "\n", encoding="utf-8")
        (agent / "session" / "iteration-checkpoint.json").write_text(json.dumps(
            {"goal_id": GOAL, "aspiration_id": "asp-101", "source": source, "phase": "selected",
             "selected_at": "2026-12-25T20:59:26", **(anchor or {})}), encoding="utf-8")
        return agent / "session"
    return write


def _entry(capsys, monkeypatch):
    """(the scripts asked, the printed report) of one entry."""
    asked = []

    def runner(argv, timeout):
        asked.append(argv[0])
        return 0, "[]" if argv[0] == "goal-selector.sh" else json.dumps({"findings": [], "blind": []}), 5, None
    monkeypatch.setattr(io_mod, "_give_back", lambda runner: [])
    assert io_mod.run(runner=runner) == 0
    return asked, capsys.readouterr().out


@pytest.mark.parametrize("source, status", [("world", "in-progress"), ("agent", "in-progress"), ("world", "pending")])
def test_the_claimed_goal_is_resumed_and_the_selector_is_not_asked(held, capsys, monkeypatch, source, status):
    held(source=source, status=status)
    asked, out = _entry(capsys, monkeypatch)
    last = out.strip().splitlines()[-1]
    assert "goal-selector.sh" not in asked
    assert "SELECTION: NOT RUN: this session still holds %s (%s queue)" % (GOAL, source) in out
    assert last.startswith("[iteration-open] NEXT ACTION REQUIRED:") and "RESUME " + GOAL in last
    assert "Skill(aspirations-execute)" in last and "Phase 2: Skill(aspirations-select)" not in last
    assert "aspirations-release.sh --source %s %s" % (source, GOAL) in last


@pytest.mark.parametrize("change", [
    {"status": "completed"}, {"status": "skipped"}, {"status": "blocked"}, {"defer_reason": "waits for a reply"},
    {"claimed_by_sid": "another-session"}, {"claimed_by_sid": None}, {"anchor": {"cross_agent_owner": "bravo"}}],
    ids=["completed", "skipped", "blocked", "deferred", "held by another session", "released", "another agent's goal"])
def test_a_goal_that_is_not_this_sessions_open_work_is_not_resumed(held, capsys, monkeypatch, change):
    held(**change)
    asked, out = _entry(capsys, monkeypatch)
    assert "goal-selector.sh" in asked and "RESUME" not in out and "Phase 2: Skill(aspirations-select)" in out


def test_without_a_checkpoint_a_worker_or_a_readable_queue_the_entry_selects(held, capsys, monkeypatch):
    session = held()
    (session / "iteration-checkpoint.json").write_text("not json", encoding="utf-8")
    assert "goal-selector.sh" in _entry(capsys, monkeypatch)[0]
    (session / "iteration-checkpoint.json").unlink()
    assert "goal-selector.sh" in _entry(capsys, monkeypatch)[0]
    held()
    (_paths.WORLD_DIR / "aspirations.jsonl").unlink()
    assert "goal-selector.sh" in _entry(capsys, monkeypatch)[0]
    held()
    monkeypatch.setenv("BODY_ROLE", "worker")
    assert io_mod._held_goal() is None


def test_a_character_whose_aspire_waits_rests_as_before(held, monkeypatch):
    held()
    monkeypatch.setattr(body_manners, "rests", lambda root=None: True)
    monkeypatch.setattr(body_manners, "open_waits", lambda *a: [("world", GOAL, "send")])
    assert io_mod._held_goal() is None
    monkeypatch.setattr(body_manners, "open_waits", lambda *a: [])
    assert io_mod._held_goal() == {"goal_id": GOAL, "source": "world"}
