"""How a Mind starts on v2, comes back to it and leaves it: each place that names a loop, as it ships.

They all ask one reader, loop-profile-get.sh. Each is run here in the harness of its own tests: with the switch on, and with
every value that is not exactly "1", where nothing may differ from a Mind that never heard of v2.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _paths  # noqa: E402
import test_context_reads_session_routing as routing  # noqa: E402
import test_postcompact_restore_worker_banner as banner  # noqa: E402
import test_stop_hook_reducer_continue_rail as rail  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_character_loop import CANCEL, _next_sh, _run_stop_hook, cl  # noqa: E402
from test_postcompact_restore_worker_banner import repo  # noqa: E402,F401
from test_start_handoff import (BOOT, FIRST, GAME, HOME, INIT, KEPT, PERSONA, PROFILE, SIGNAL, STOP, _marker, hand,  # noqa: E402,F401
                                real)
from test_subagent_loop_skill_gate import _decision, _gate, _payload, _sub  # noqa: E402

OFF = [None, "", "0", "true", "11"]
SMALL = "loop_profile: game-character\n"
HANDED = ("═══ /start COMPLETE — zed RUNNING (v2) ═══",
          "NEXT ACTION REQUIRED: invoke Skill(v2-run) NOW, not Skill(boot). Do NOT summarize.")


@pytest.fixture
def switch(monkeypatch):
    def to(value):
        monkeypatch.delenv("V2_ENABLED", raising=False)
        if value is not None:
            monkeypatch.setenv("V2_ENABLED", value)
    to(None)
    return to


# ---- the reader ----------------------------------------------------------------------------------------

@pytest.fixture
def which(tmp_path):
    """which() -> the loop that the reader names for the home in tmp_path."""
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "agent-state").write_text("RUNNING\n", "utf-8")

    def ask():
        done = subprocess.run([BASH, (SCRIPTS / "loop-profile-get.sh").as_posix(), tmp_path.as_posix()], capture_output=True, text=True, timeout=120)
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout
    return ask


@pytest.mark.parametrize("profile, loop", [("", "fleet\n"), (SMALL, "game-character\n")])
def test_the_reader_says_v2_for_exactly_1_whatever_the_profile_says(which, tmp_path, switch, profile, loop):
    (tmp_path / "profile.yaml").write_text(profile, "utf-8")
    said = []
    for value in [*OFF, "1"]:
        switch(value)
        said.append(which())
    assert said == [loop] * len(OFF) + ["v2\n"]


def test_a_run_that_v2_gave_away_stays_with_todays_loop_until_the_next_start(which, tmp_path, switch):
    switch("1")
    mark, state = tmp_path / "session" / "v2-today", tmp_path / "session" / "agent-state"
    mark.touch()
    os.utime(state, (100, 100))
    os.utime(mark, (200, 200))
    assert which() == "fleet\n"
    os.utime(state, (300, 300))         # the next start writes it anew
    assert which() == "v2\n"


@pytest.mark.parametrize("profile", [SMALL, ""])
def test_the_record_takes_the_goals_that_v2_files_itself_wherever_v2_stands_before_the_small_loop(which, tmp_path, switch, monkeypatch, profile):
    monkeypatch.setattr(cl, "AGENT_DIR", tmp_path)
    (tmp_path / "profile.yaml").write_text(profile, "utf-8")
    small = bool(profile)
    said = []
    for value in [*OFF, "1"]:
        switch(value)
        said.append(cl._runs_this_loop())
    assert said == [small] * len(OFF) + [False]
    mark, state = tmp_path / "session" / "v2-today", tmp_path / "session" / "agent-state"
    mark.touch()
    os.utime(state, (100, 100))
    assert cl._runs_this_loop() is small        # v2 gave this run to today's loop


# ---- v2-run.sh -----------------------------------------------------------------------------------------

@pytest.fixture
def v2_run(tmp_path):
    """v2_run(state, program) -> (its one line, is the mark there): v2-run.sh beside a stand-in for the round, both noisy."""
    shutil.copy(SCRIPTS / "v2-run.sh", tmp_path)
    (tmp_path / "home" / "session").mkdir(parents=True)
    (tmp_path / "_paths.sh").write_text(f'AGENT_DIR="{tmp_path.as_posix()}/home"\necho noise >&2\n', "utf-8")
    (tmp_path / "_platform.sh").write_text("", "utf-8")

    def go(state, program):
        (tmp_path / "session-state-get.sh").write_text(f"echo {state}\n", "utf-8")
        (tmp_path / "_v2_run.py").write_text("import sys\nprint('noise', file=sys.stderr)\n" + program, "utf-8")
        done = subprocess.run([BASH, (tmp_path / "v2-run.sh").as_posix(), "--for", "20000", "3"], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"], "V2_ENABLED": "1"}, timeout=120)
        assert (done.returncode, done.stderr, done.stdout.count("\n")) == (0, "", 1)
        return json.loads(done.stdout), (tmp_path / "home" / "session" / "v2-today").exists()
    return go


@pytest.mark.parametrize("state", ["IDLE", "UNINITIALIZED"])
def test_a_stopped_mind_that_a_held_wake_up_calls_is_told_so_and_runs_nothing(v2_run, tmp_path, state):
    assert v2_run(state, f"open({str(tmp_path / 'ran')!r}, 'w')\nprint('{{\"next\": \"again\"}}')\n") == ({"next": "idle"}, False)
    assert not (tmp_path / "ran").exists()


def test_the_rounds_line_goes_out_as_it_is(v2_run):
    line, given_away = v2_run("RUNNING", "import json\nprint(json.dumps({'next': 'again', 'told': sys.argv[1:]}))\n")
    assert (line, given_away) == ({"next": "again", "told": ["--for", "20000", "3"]}, False)


@pytest.mark.parametrize("program", ["print('{\"next\": \"today\", \"why\": \"x\"}')\n", "raise SystemExit(3)\n"], ids=["it says so", "it died"])
def test_today_leaves_the_mark_that_the_reader_reads(v2_run, program):
    line, given_away = v2_run("RUNNING", program)
    assert line["next"] == "today" and given_away


# ---- /start --------------------------------------------------------------------------------------------

def test_a_start_is_handed_to_v2_once_init_and_persona_have_landed(hand):
    done, calls = hand(profiles=("v2",), v2="1")
    assert _marker(done) == HANDED and calls == [SIGNAL, PROFILE, INIT, PERSONA, KEPT, HOME]
    assert done.stdout.endswith("- a planted line\n- a planted home line\n" + "\n".join(HANDED) + "\n")


@pytest.mark.parametrize("kw, marker", [({"stop": True}, STOP), ({"init_rc": 1}, BOOT), ({"persona_rc": 1}, BOOT),
                                        ({"profiles": ("fleet", "fleet")}, BOOT), ({"profiles": ("game-character",) * 3}, GAME)],
                         ids=["a stop is pending", "init failed", "persona did not land", "the run was given away", "to the small loop"])
def test_a_start_that_v2_cannot_have_goes_where_it_goes_today(hand, kw, marker):
    assert _marker(hand(**{"profiles": ("v2", "v2"), "v2": "1", **kw})[0]) == marker


@pytest.mark.parametrize("value", OFF[1:])
@pytest.mark.parametrize("kw, marker, ran", [({"stop": True}, STOP, [SIGNAL]), ({}, GAME, [SIGNAL, PROFILE, INIT, PROFILE, PERSONA]),
                                             ({"profiles": ("fleet",)}, BOOT, [SIGNAL, PROFILE, KEPT, HOME, FIRST])],
                         ids=["stop", "small loop", "one loop"])
def test_a_start_with_the_switch_off_is_todays(hand, value, kw, marker, ran):
    done, calls = hand(v2=value, **kw)
    assert (_marker(done), calls) == (marker, ran)


def test_the_real_reader_and_the_real_hand_off_agree(real, switch):
    agent, go = real
    for step in ("init-mind.sh", "session-persona-set.sh"):
        (agent.parents[1] / "core" / "scripts" / step).write_text("exit 0\n", "utf-8")
    switch("1")
    assert _marker(go()) == HANDED
    (agent / "session" / "v2-today").touch()
    assert _marker(go()) == BOOT


# ---- the stop hook -------------------------------------------------------------------------------------

def test_the_stop_hook_names_v2_run_and_no_other_skill_and_never_the_rail(tmp_path, switch):
    root = rail._root(tmp_path)
    log, last = root / "core" / "logs" / "stop-hook.log", rail._state_path(root)

    def fired(value, payload):
        switch(value)
        log.write_text("", "utf-8")         # each time as if it were the first
        last.unlink(missing_ok=True)
        return rail._fire(root, payload)
    text_end = rail._zakcode()
    today = fired(None, text_end)
    rail._assert_rail(today, root)
    assert [fired(value, text_end) for value in OFF[1:]] == [today] * len(OFF[1:])
    for payload in (text_end, {"session_id": rail.RUNNER_SID}):
        mine = fired("1", payload)
        assert mine["reason"].startswith("Turn ended without a v2-run step. Your FIRST action MUST be: Skill('v2-run'), then do what it says; ")
        # The runtime delivers the body of the skill that a reason names in this form: there must be one, and it must be ours.
        assert re.findall(r"(?:Skill|use_skill)\(\s*'?([\w.-]+)", mine["reason"]) == ["v2-run"]
        assert mine["wakeup"] == today["wakeup"]


@pytest.mark.parametrize("gate", ["no-runner", "not-running", "stop-loop"])
def test_a_stopped_mind_drops_the_wake_up_that_would_call_v2_run(tmp_path, switch, gate):
    switch("1")
    done, log = _run_stop_hook(tmp_path, gate, None)
    assert f"ALLOW gate={gate} " in log and done.stdout == CANCEL


# ---- after a compaction --------------------------------------------------------------------------------

def test_a_compaction_sends_the_mind_back_to_v2(repo, switch):
    shutil.copy2(SCRIPTS / "loop-profile-get.sh", repo / "core" / "scripts" / "loop-profile-get.sh")
    banner._bind(repo, banner.RUNNER_SID)
    session = repo / _paths.AGENTS_PARENT_DIR / banner.AGENT / "session"
    (session / "running-session-id").write_text(banner.RUNNER_SID + "\n", "utf-8")
    goal = session / "iteration-checkpoint.json"
    goal.write_text(json.dumps({"goal_id": banner.GOAL, "aspiration_id": "asp-375", "source": "world", "phase": "selected",
                                "selected_at": "2026-12-28T07:00:00"}), "utf-8")
    assert "Re-enter /aspirations loop" in banner._run(repo, banner.RUNNER_SID).stdout
    goal.unlink()               # v2 holds no goal of the loop, and needs none to be sent back
    switch("1")
    mine = banner._run(repo, banner.RUNNER_SID)
    assert mine.returncode == 0 and "(post-compaction, v2)" in mine.stdout and "Your FIRST action: Skill('v2-run'), then" in mine.stdout
    assert not [word for word in ("/aspirations", "Skill(aspirations)", "ScheduleWakeup", "character") if word in mine.stdout]


# ---- the gates before a skill, and the small loop's own door -------------------------------------------

def test_v2_run_is_a_main_sessions_loop():
    """The stop hook and the banner name it again and again, so the gate against a second load lets it through; a sub-agent never runs it."""
    with routing._agent(bound=[routing.SID_A]) as (env, _):
        env = {k: v for k, v in env.items() if k != "MIND_AGENT"}
        loads = [routing._hook(env, "context-reads-skill-gate.sh", {"tool_name": "Skill", "session_id": routing.SID_A, "tool_input": {"skill": name}}).returncode
                 for name in ("v2-run", "v2-run", "respond", "respond")]
    assert loads == [0, 0, 0, 2]
    assert _gate(_payload({"name": "v2-run"})) == (0, "") and _decision(_gate(_sub({"name": "v2-run"}))[1])[0] == "deny"


@pytest.mark.parametrize("profile", [None, SMALL])
def test_a_home_on_v2_is_refused_by_the_small_loop_before_anything_runs(tmp_path, switch, profile):
    switch("1")
    rc, out, calls = _next_sh(tmp_path, "exit 0\n", profile=profile)
    assert (rc, json.loads(out)["next"], calls) == (2, "refused", []) and json.loads(out)["do"].startswith("Invoke Skill(v2-run).")


# ---- the skill -----------------------------------------------------------------------------------------

def test_the_skill_says_what_to_do_at_each_line_that_can_come():
    text = (REPO / ".claude" / "skills" / "v2-run" / "SKILL.md").read_text("utf-8")
    can_come = {word for name in ("_v2_run.py", "v2-run.sh") for word in re.findall(r'next\\?": \\?"(\w+)', (SCRIPTS / name).read_text("utf-8"))}
    rows = {word for row in re.findall(r"^\| ([a-z_, ]+) \|", text, re.M) for word in row.split(", ")} - {"next"}
    assert rows == can_come and {"again", "full_turn", "member", "stop", "off", "today", "idle"} == rows
    assert "`bash core/scripts/v2-run.sh --for 20000 N`" in text and "\n## Return Protocol\n" in text
    todays = next(line for line in text.split("\n") if line.startswith("| off, today |"))
    assert all(named in todays for named in ("`bash core/scripts/loop-profile-get.sh`", "game-character", "Skill(character-loop)", "Skill(boot)"))
