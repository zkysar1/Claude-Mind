"""test_start_handoff.py -- the last step of an autonomous /start as one script ().

The defect this pins: the choice between graceful-stop, character-loop and boot was one 1,300-character shell line
in start/SKILL.md that the model copied into a Bash call. In two of nine recorded runs it copied only the last
branch, so a Mind whose profile names the game-character loop was sent to /boot and gave its body no goal. The choice
now lives in core/scripts/start-handoff.sh, which this file runs against a STUB scripts dir ($START_SCRIPTS_DIR):
each child wrapper appends its call to an order log and answers what the test told it to.

The two tests at the end run the real read-only wrappers. A fake project root keeps them off the live agents/ store.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
SCRIPT = SCRIPTS / "start-handoff.sh"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare 'bash' argv)

STOP = ("═══ /start COMPLETE — zed STOP PENDING ═══",
        "NEXT ACTION REQUIRED: invoke Skill(aspirations-graceful-stop) NOW, not Skill(boot) — a stop was raised "
        "during /start.")
GAME = ("═══ /start COMPLETE — zed RUNNING (game-character) ═══",
        "NEXT ACTION REQUIRED: invoke Skill(character-loop) NOW, not Skill(boot). Do NOT summarize.")
BOOT = ("═══ /start COMPLETE — zed RUNNING (autonomous) ═══",
        "NEXT ACTION REQUIRED: invoke Skill(boot) NOW — the non-optional terminal step of autonomous /start. Do NOT "
        "summarize what /start did and do NOT ask the user to confirm booting; invoking /start WAS the authorization.")

SIGNAL = "session-signal-exists.sh stop-requested"
PROFILE = "loop-profile-get.sh"
INIT = "init-mind.sh zed"
PERSONA = "session-persona-set.sh true"
KEPT = "body-manners.sh kept"
HOME = "body-manners.sh home-files"
FIRST = "body-manners.sh first"


def _stub(path: Path, body: str) -> None:
    path.write_text('#!/usr/bin/env bash\necho "$(basename "$0")${*:+ $*} agent=$MIND_AGENT" >> "$ORDER_FILE"\n' + body)
    path.chmod(0o755)


@pytest.fixture
def hand(tmp_path):
    """hand(args, stop=, profiles=, init_rc=, persona_rc=, v2=) -> (result, the calls it made in order)."""
    stubs, root, order = tmp_path / "stubs", tmp_path / "root", tmp_path / "order.log"
    stubs.mkdir()
    (root / "core" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "core" / "scripts" / SCRIPT.name)
    _stub(stubs / "session-signal-exists.sh", 'exit "$FAKE_STOP_RC"\n')
    # One word per read, in order; a read past the list prints nothing, as a broken wrapper would.
    _stub(stubs / "loop-profile-get.sh",
          'N=$(grep -c "^loop-profile-get.sh" "$ORDER_FILE"); echo "$FAKE_PROFILES" | cut -d, -f"$N" -s\n')
    _stub(stubs / "init-mind.sh", 'echo "=== Full initialization complete ==="; exit "$FAKE_INIT_RC"\n')
    _stub(stubs / "body-manners.sh", 'if [ "$1" = first ]; then printf "%s" "$FAKE_FIRST"; exit 1; fi\n'
                                     'if [ "$1" = home-files ]; then echo "- a planted home line"; exit 1; fi\n'
                                     'echo "WHAT YOU KEPT FROM BEFORE (newest first):"; echo "- a planted line"; exit 1\n')
    _stub(stubs / "session-persona-set.sh", 'echo "persona-active: $1"; exit "$FAKE_PERSONA_RC"\n')

    def go(args=("--agent", "zed"), stop=False, profiles=("game-character", "game-character"), init_rc=0,
           persona_rc=0, ambient=None, first="", v2=None):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "STORAGE_BACKEND": "local",
               "START_SCRIPTS_DIR": str(stubs), "ORDER_FILE": str(order), "FAKE_STOP_RC": "0" if stop else "1",
               "FAKE_PROFILES": ",".join(profiles) + ",", "FAKE_INIT_RC": str(init_rc),
               "FAKE_PERSONA_RC": str(persona_rc), "FAKE_FIRST": first}
        if ambient:
            env["MIND_AGENT"] = ambient
        if v2 is not None:
            env["V2_ENABLED"] = v2
        done = subprocess.run([BASH, str(root / "core" / "scripts" / SCRIPT.name), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env, cwd=str(tmp_path), timeout=60)
        rows = order.read_text().splitlines() if order.exists() else []
        assert all(r.endswith(" agent=zed") for r in rows), rows  # every child is told the agent /start named
        return done, [r[:-len(" agent=zed")] for r in rows]
    return go


def _marker(done) -> tuple:
    """The last two lines printed: the marker is always the end of the output, whatever the steps printed."""
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert sum("/start COMPLETE" in ln for ln in lines) == 1 and sum("NEXT ACTION" in ln for ln in lines) == 1
    return tuple(lines[-2:])


def test_a_pending_stop_goes_first_and_runs_nothing_else(hand):
    done, calls = hand(stop=True)
    assert _marker(done) == STOP
    assert calls == [SIGNAL]


def test_a_game_character_is_handed_to_its_loop_after_init_and_persona(hand):
    done, calls = hand()
    assert _marker(done) == GAME
    # init-mind.sh can seed profile.yaml on a first boot, so the profile is read again after it.
    assert calls == [SIGNAL, PROFILE, INIT, PROFILE, PERSONA]
    assert "=== Full initialization complete ===" in done.stdout


def test_a_fleet_mind_is_handed_to_boot_which_runs_init_and_persona_itself(hand):
    done, calls = hand(profiles=("fleet",))
    assert _marker(done) == BOOT
    assert calls == [SIGNAL, PROFILE, KEPT, HOME, FIRST]


def test_the_kept_lines_are_printed_at_every_start_of_the_one_loop_ahead_of_its_marker(hand):
    """, bar R12: /prime was skipped in most recorded sessions, so a planted kept line has to come from here. The stub
    exits 1: a print that fails costs no marker."""
    done, _ = hand(profiles=("fleet",))
    assert "- a planted line" in done.stdout and _marker(done) == BOOT


def test_the_small_loop_is_not_handed_the_kept_lines_twice(hand):
    done, calls = hand()
    assert "- a planted line" not in done.stdout and KEPT not in calls
    assert "- a planted home line" not in done.stdout and HOME not in calls


def test_a_first_aspire_that_is_due_is_asked_for_ahead_of_boot(hand):
    """/boot and /prime can outlast the two minutes a vessel gives for it. The stub exits 1 here too."""
    asked = "FIRST (this run): send ONE aspire\n  Send it like this: bash ../bin/body.sh aspire"
    done, _ = hand(profiles=("fleet",), first=asked)
    complete, action = _marker(done)
    ahead, then, boot = action.partition(" 2. Then ")
    assert ahead.startswith("NEXT ACTION REQUIRED: 1. Send the ONE aspire that FIRST asks for above") and then
    assert (complete, "NEXT ACTION REQUIRED: " + boot) == BOOT  # the rest of the marker is the one of every other start
    assert done.stdout.endswith(f"- a planted line\n- a planted home line\n{asked}\n{complete}\n{action}\n")


@pytest.mark.parametrize("kw,ran", [
    ({"init_rc": 1}, [SIGNAL, PROFILE, INIT]),
    ({"profiles": ("game-character", "fleet")}, [SIGNAL, PROFILE, INIT, PROFILE]),
    ({"persona_rc": 1}, [SIGNAL, PROFILE, INIT, PROFILE, PERSONA]),
    ({"profiles": ()}, [SIGNAL, PROFILE]),
], ids=["init failed", "init rewrote the profile", "persona did not land", "profile unreadable"])
def test_a_game_character_whose_step_did_not_land_falls_back_to_boot(hand, kw, ran):
    done, calls = hand(**kw)
    assert _marker(done) == BOOT
    assert calls == ran + [KEPT, HOME, FIRST]


def test_the_named_agent_wins_over_the_ambient_one(hand):
    done, calls = hand(ambient="other")
    assert _marker(done) == GAME and calls  # the fixture checks that every child saw agent=zed


@pytest.mark.parametrize("args", [(), ("--agent",), ("--agent", ""), ("zed",), ("--agent", "zed", "--mode", "x")])
def test_bad_usage_prints_no_marker_and_runs_nothing(hand, args):
    done, calls = hand(args=args)
    assert done.returncode == 1 and "[start-handoff]" in done.stderr
    assert done.stdout == "" and calls == []


# --- the production resolution: no $START_SCRIPTS_DIR, the real read-only wrappers -------------------------------

@pytest.fixture
def real(tmp_path):
    """(the agent dir, go()) over the real wrappers, in a fake project root, started from another folder."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("start-handoff.sh", "session-signal-exists.sh", "loop-profile-get.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    # Only the paths library is replaced: the real one would resolve this box's world and meta dirs.
    (scripts / "_paths.sh").write_text('AGENT_DIR="$(cd "$(dirname "$0")/../.." && pwd)/agents/$MIND_AGENT"\n')
    agent = root / "agents" / "zed"
    (agent / "session").mkdir(parents=True)

    def go():
        env = {k: v for k, v in os.environ.items() if k not in ("START_SCRIPTS_DIR", "MIND_AGENT")}
        env["STORAGE_BACKEND"] = "local"
        return subprocess.run([BASH, str(scripts / SCRIPT.name), "--agent", "zed"], capture_output=True, text=True,
                              encoding="utf-8", env=env, cwd=str(tmp_path), timeout=60)
    return agent, go


def test_the_real_wrappers_read_the_selector_line(real):
    agent, go = real
    fleet = go()
    assert _marker(fleet) == BOOT and "init-mind.sh" not in fleet.stderr
    # This root holds no init-mind.sh, so the selector shows as the attempt to run it, and the hand-off falls back.
    (agent / "profile.yaml").write_text("loop_profile: game-character\n")
    character = go()
    assert _marker(character) == BOOT and "init-mind.sh" in character.stderr


def test_the_real_wrappers_see_a_pending_stop(real):
    agent, go = real
    (agent / "session" / "stop-requested").write_text("")
    assert _marker(go()) == STOP
