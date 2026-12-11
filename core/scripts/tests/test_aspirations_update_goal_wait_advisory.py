"""test_aspirations_update_goal_wait_advisory.py --  leg 2, the DIRECT
progress_note write path on aspirations-update-goal.sh.

WHAT THIS PINS: a DIRECT writer (no goal-field-append.py in front) that sends a
progress_note NAMING a goal it waits on ('waits on', 'blocked on/by', 'held
until', 'waiting on/for') but whose blocked_by never recorded that edge, gets ONE
ADVISORY line on stderr naming each unrecorded wait plus the exact command that
would encode it. The advisory is best-effort and never blocks: a note with no
wait phrase, a wait already recorded in blocked_by, and a non-progress_note
field all print nothing, and the write stands in every case.

WHY A SEPARATE FILE FROM test_goal_field_append.py: that file proves the advisory
through goal-field-append.py's OWN Python (the delegated path). This file drives
aspirations-update-goal.sh ITSELF against the in-process DaemonFixture (the same
RT_DIR pattern test_update_goal_takeover_guard.py uses), because the wrapper's
_wait_advisory is the layer every OTHER direct writer goes through -- and it must
stay QUIET when goal-field-append.py has already printed (GFA_ADVISORY_HANDLED),
so one delegated write never shows two ADVISORY lines.

Run: python3 -m pytest core/scripts/tests/test_aspirations_update_goal_wait_advisory.py -q
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from _bash_helpers import BASH  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

UPDATE_WRAPPER = CORE_SCRIPTS / "aspirations-update-goal.sh"

MY_SID = "11111111-1111-1111-1111-111111111111"


def _goal(goal_id, *, progress_note="", blocked_by=None):
    g = {
        "id": goal_id,
        "title": f"Test goal {goal_id}",
        "description": "fixture goal for the wait advisory",
        "status": "pending",
        "priority": "MEDIUM",
        "participants": ["alpha"],
        "category": "framework-architecture",
        "created": "2026-12-06T00:00:00",
        "progress_note": progress_note,
    }
    if blocked_by:
        g["blocked_by"] = list(blocked_by)
    return g


def _world(root: Path, goals) -> Path:
    world = root / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {
        "id": "asp-999",
        "title": "wait advisory fixture",
        "motivation": "g-353-13660 leg 2 regression",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-12-06T00:00:00",
        "goals": goals,
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _run(df, world, goal_id, field, value, *, source="world", env_extra=None):
    """Drive aspirations-update-goal.sh itself -- the daemon-only production door.

    RT_DIR points the wrapper's rt_call at the fixture daemon. STORAGE_BACKEND=local
    is mandatory, not hygiene (guard-955): under own-cloud the S3 key ignores the
    tmp world override and a fixture write lands on the PRODUCTION key.
    """
    env = _env(df, world, env_extra)
    cmd = [BASH, str(UPDATE_WRAPPER), "--source", source, goal_id, field, value]
    return subprocess.run(cmd, capture_output=True, text=True, env=env,
                          cwd=str(PROJECT_ROOT), timeout=120)


def _env(df, world, env_extra=None):
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_WORLD"] = str(world)
    env["MIND_AGENT"] = "alpha"
    env["MIND_SID"] = MY_SID
    env["RT_DIR"] = str(df.runtime_dir)
    if env_extra:
        env.update(env_extra)
    return env


def _run_printed(df, world, command):
    """Run a command an advisory printed, exactly as printed, from the repo root."""
    return subprocess.run([BASH, "-c", command], capture_output=True, text=True,
                          env=_env(df, world), cwd=str(PROJECT_ROOT), timeout=120)


def test_a_direct_wait_note_prints_the_advisory(tmp_path):
    """THE REGRESSION. A direct progress_note write naming waits its blocked_by
    lacks prints ONE ADVISORY line naming each wait and the encoding command."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=[])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "progress_note",
                       "hand-off: waits on g-999-02 and blocked on g-999-03")
            assert res.returncode == 0, (
                f"the write must stand; rc={res.returncode} stderr={res.stderr!r}")
            err = res.stderr or ""
            assert "ADVISORY [g-353-13660]" in err, (
                f"direct wait note printed no advisory: {err!r}")
            assert "g-999-02" in err and "g-999-03" in err, (
                f"advisory must name both unrecorded waits: {err!r}")
            assert "aspirations-update-goal.sh" in err, (
                f"advisory must name the encoding command: {err!r}")
            # the write itself landed
            assert "g-999-02" in _field(world, "g-999-01", "progress_note")


def test_a_no_wait_note_prints_nothing(tmp_path):
    """A progress_note with no wait phrase names no wait: the advisory stays quiet."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=[])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "progress_note",
                       "made progress on the leg; no dependency")
            assert res.returncode == 0, f"rc={res.returncode} {res.stderr!r}"
            assert "ADVISORY [g-353-13660]" not in (res.stderr or ""), (
                f"a no-wait note must print nothing: {res.stderr!r}")


def test_a_recorded_wait_prints_nothing(tmp_path):
    """A named wait already in blocked_by is not unrecorded: no line."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=["g-999-02"])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "progress_note",
                       "waits on g-999-02 to land")
            assert res.returncode == 0, f"rc={res.returncode} {res.stderr!r}"
            assert "ADVISORY [g-353-13660]" not in (res.stderr or ""), (
                f"a recorded wait must print nothing: {res.stderr!r}")


def test_a_non_progress_note_field_prints_nothing(tmp_path):
    """The advisory is scoped to progress_note; a description write naming a wait
    prints nothing (the field the selector reads for readiness is progress_note)."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=[])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "description",
                       "waits on g-999-02 to land")
            assert res.returncode == 0, f"rc={res.returncode} {res.stderr!r}"
            assert "ADVISORY [g-353-13660]" not in (res.stderr or ""), (
                f"a non-progress_note field must print nothing: {res.stderr!r}")


def test_the_delegated_path_dedups_one_advisory(tmp_path):
    """GFA_ADVISORY_HANDLED=1 (what goal-field-append.py sets) silences the wrapper
    so a delegated write never shows two ADVISORY lines. The write still stands."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=[])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "progress_note",
                       "hand-off: waits on g-999-02",
                       env_extra={"GFA_ADVISORY_HANDLED": "1"})
            assert res.returncode == 0, f"rc={res.returncode} {res.stderr!r}"
            assert "ADVISORY [g-353-13660]" not in (res.stderr or ""), (
                f"the delegated marker must silence the wrapper advisory: "
                f"{res.stderr!r}")


def test_following_the_advice_records_the_edge_and_quiets_the_advisory(tmp_path):
    """The advice WORKS. The printed command, run exactly as printed, leaves
    blocked_by holding the edge it had plus the new ones, and the same note then
    prints nothing: it is the one text that a replace-the-field wrapper, a JSON
    list and a shell-quoted argument all have to agree on."""
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=["g-999-09"]),
             _goal("g-999-02"), _goal("g-999-03"), _goal("g-999-09")]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            note = "hand-off: waits on g-999-02 and blocked on g-999-03"
            first = _run(df, world, "g-999-01", "progress_note", note)
            line = next((ln for ln in (first.stderr or "").splitlines()
                         if ln.startswith("ADVISORY [g-353-13660]")), "")
            assert line, f"no advisory line: {first.stderr!r}"
            command = line.split("To encode the edge: ", 1)[1]
            assert command.endswith("blocked_by '[\"g-999-09\",\"g-999-02\",\"g-999-03\"]'")
            done = _run_printed(df, world, command)
            assert done.returncode == 0, f"the advised command failed: {done.stderr!r}"
            assert _field(world, "g-999-01", "blocked_by") == [
                "g-999-09", "g-999-02", "g-999-03"]
            again = _run(df, world, "g-999-01", "progress_note", note)
            assert again.returncode == 0, again.stderr
            assert "ADVISORY [g-353-13660]" not in (again.stderr or ""), (
                f"the edge is recorded now, so the advisory must be quiet: {again.stderr!r}")


def test_a_note_full_of_shell_syntax_still_gets_its_advisory(tmp_path):
    """The note reaches the advisory on stdin, never as a shell word: quotes, a command
    substitution, a backtick pair and a line break change nothing about what it names."""
    bt = chr(96)
    note = ("waits on g-999-02 'single' \"double\" $(echo pwned) " + bt + "echo pwned2" + bt
            + " $HOME\nwaiting on g-999-03 to land")
    goals = [_goal("g-999-01", progress_note="earlier", blocked_by=[])]
    with tempfile.TemporaryDirectory() as tmpd:
        world = _world(Path(tmpd), goals)
        with DaemonFixture(world, agent="alpha") as df:
            res = _run(df, world, "g-999-01", "progress_note", note)
            assert res.returncode == 0, f"rc={res.returncode} {res.stderr!r}"
            err = res.stderr or ""
            assert "names wait(s) g-999-02 g-999-03 that" in err, err
            assert "pwned" not in err, "the note was expanded by a shell"


def _field(world: Path, goal_id: str, field: str):
    for line in (world / "aspirations.jsonl").read_text(
            encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for g in json.loads(line).get("goals", []):
            if g.get("id") == goal_id:
                return g.get(field, "")
    return ""
