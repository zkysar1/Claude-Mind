"""Tests for first-action-pointer.sh (): the hand-off's first goal survives a compaction because it lives on disk.

A compaction is modelled as a NEW process that holds nothing from boot but the file: boot's process saves, select's process takes.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent.parent / "first-action-pointer.sh"
_BASH = shutil.which("bash") or "/bin/bash"


def run(tmp_path, *args, hours=None):
    env = dict(os.environ, FIRST_ACTION_POINTER_FILE=str(tmp_path / "session" / "first-action"))
    if hours is not None:
        env["FIRST_ACTION_MAX_HOURS"] = str(hours)
    p = subprocess.run([_BASH, str(SCRIPT), *args], capture_output=True, text=True, env=env)
    return p.returncode, p.stdout.strip()


def test_pointer_saved_by_boot_is_taken_by_a_later_process_once(tmp_path):
    assert run(tmp_path, "save", "--goal", "g-100-01", "--reason", "daily brief") == (0, "")
    assert run(tmp_path, "take") == (0, "g-100-01")      # select, after the compaction: from disk
    assert run(tmp_path, "take") == (0, "")              # used once, then cleared: no later iteration repeats it


def test_peek_keeps_the_pointer(tmp_path):
    run(tmp_path, "save", "--goal", "g-100-01")
    assert run(tmp_path, "peek") == (0, "g-100-01")
    assert run(tmp_path, "peek") == (0, "g-100-01")


def test_nothing_saved_prints_nothing(tmp_path):
    assert run(tmp_path, "take") == (0, "")


def test_an_old_pointer_is_dropped_unread(tmp_path):
    run(tmp_path, "save", "--goal", "g-100-01")
    f = tmp_path / "session" / "first-action"
    lines = f.read_text().splitlines()
    lines[1] = str(int(time.time()) - 13 * 3600)
    f.write_text("\n".join(lines) + "\n")
    assert run(tmp_path, "take") == (0, "")
    assert not f.exists()


def test_a_handoff_without_a_first_goal_saves_nothing_and_drops_an_older_one(tmp_path):
    run(tmp_path, "save", "--goal", "g-100-01")
    rc, out = run(tmp_path, "save", "--goal", "null")
    assert rc == 0 and "no first goal" in out
    assert run(tmp_path, "take") == (0, "")


def test_bad_goal_id_and_unknown_command_exit_3(tmp_path):
    assert run(tmp_path, "save", "--goal", "nonsense")[0] == 3
    assert run(tmp_path, "bogus")[0] == 3


def test_without_the_override_the_pointer_lives_in_the_agents_state_dir(tmp_path):
    """Every test above sets FIRST_ACTION_POINTER_FILE, so none runs the path boot really uses: a helper that needs a
    session id, called with the agent name only, left the path as /first-action at the filesystem root."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("first-action-pointer.sh", "_paths.sh"):   # _paths.sh roots PROJECT_ROOT at its own location
        shutil.copy(SCRIPT.parent / name, scripts / name)
    env = dict(os.environ, MIND_AGENT="testagent")
    env.pop("FIRST_ACTION_POINTER_FILE", None)
    saved = subprocess.run([_BASH, str(scripts / "first-action-pointer.sh"), "save", "--goal", "g-100-01"],
                           capture_output=True, text=True, env=env)
    assert saved.returncode == 0, saved.stderr
    pointer = tmp_path / "agents" / "testagent" / "session" / "first-action"
    assert pointer.is_file(), saved.stderr
    assert pointer.read_text().splitlines()[0] == "g-100-01"


def test_handoff_first_action_survives_compaction_to_select(tmp_path):
    """End-to-end: handoff.yaml → boot save → compaction → select take → goal survives ( outcome 1).

    Drives the full path: a handoff.yaml with first_action.goal_id = g-100-01 (the daily brief),
    boot step 2 parses it and saves the pointer, a compaction happens (modelled as a new process
    with no context), select Phase 2 takes the pointer from disk, and the goal is g-100-01.

    The test would FAIL on the old code (before the pointer fix) because first_action lived only in
    context; a compaction would drop it and select would rank by score. With the fix, the pointer
    survives because it lives on disk.
    """
    # Step 1: create a handoff.yaml with first_action
    handoff = tmp_path / "handoff.yaml"
    handoff.write_text(yaml.dump({
        "session_number": 42,
        "first_action": {
            "goal_id": "g-100-01",
            "reason": "daily brief"
        },
        "decisions_locked": [],
        "session_summary": {
            "goals_completed": 3,
            "key_outcomes": "test"
        }
    }))

    # Step 2: boot parses handoff.yaml and saves the pointer (boot step 2)
    h = yaml.safe_load(handoff.read_text())
    fa = h.get("first_action")
    assert fa is not None, "handoff must have first_action"
    goal_id = fa.get("goal_id")
    assert goal_id == "g-100-01"

    pointer_file = tmp_path / "session" / "first-action"
    env = dict(os.environ, FIRST_ACTION_POINTER_FILE=str(pointer_file))

    # Boot saves the pointer
    saved = subprocess.run(
        [_BASH, str(SCRIPT), "save", "--goal", goal_id, "--reason", fa.get("reason", "")],
        capture_output=True, text=True, env=env
    )
    assert saved.returncode == 0, saved.stderr
    assert pointer_file.is_file(), "pointer file must exist after boot save"

    # Step 3: compaction happens (modelled as: boot's context is gone, only the file survives)
    # We simulate this by having a NEW process that holds nothing from boot but the file
    # (the test itself is that new process; the pointer file is the only state)

    # Step 4: select Phase 2 takes the pointer from disk
    taken = subprocess.run(
        [_BASH, str(SCRIPT), "take"],
        capture_output=True, text=True, env=env
    )
    assert taken.returncode == 0, taken.stderr
    claimed_goal = taken.stdout.strip()

    # Step 5: verify the goal is the brief, not a housekeeping goal
    assert claimed_goal == "g-100-01", f"select must claim g-100-01 (the brief), got {claimed_goal}"
    assert not pointer_file.exists(), "pointer must be cleared after take (used once)"

    # Verify that a second take returns nothing (no later iteration repeats the first goal)
    second_take = subprocess.run(
        [_BASH, str(SCRIPT), "take"],
        capture_output=True, text=True, env=env
    )
    assert second_take.returncode == 0, second_take.stderr
    assert second_take.stdout.strip() == "", "second take must return nothing (pointer cleared)"
