"""Tests for first-action-pointer.sh (): the hand-off's first goal survives a compaction because it lives on disk.

A compaction is modelled as a NEW process that holds nothing from boot but the file: boot's process saves, select's process takes.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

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
