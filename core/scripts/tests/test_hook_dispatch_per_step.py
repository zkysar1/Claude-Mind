"""The dispatcher starts a child whose registry entry declares per_step only for a call that is a step of its session.

A harness that runs its tools from scripts (the REPL tool) reports every command of a script as a call of its own. The
zero-retrieval pulse counts calls and speaks after 15 with no consultation; on 2026-12-19 (g-306-795) it spoke on nearly every
script of such a session, twice within three scripts of two real retrievals. Pinned here:

  * THE KEY. Only ``"per_step": true`` asks for the filter: any other value, and an entry without the key, starts on every call.
  * THE STEP. A session that has made no script call is not held back. A script call starts the child and leaves
    core/logs/hook-scripted/<session>; from then on no other call of that session starts it, and another session is untouched.
    A wait never starts it. Anything the filter cannot decide runs the child. A stamp no script has touched for a day is
    removed when the next new one is made.
  * THE DISPATCHER. Under both harness semantics the child is left out of a command's call and its siblings still run.
  * THE REGISTRY. The pulse carries the key, select_children hands it on, and nothing else declares it.
"""
import json
import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from test_hook_dispatcher import Rig, payload_for  # noqa: E402

REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
SID = "0f0e0d0c-1111-2222-3333-444455556666"
SPEC = {"command": "bash $CLAUDE_PROJECT_DIR/core/scripts/counter.sh", "timeout": 5, "per_step": True}
COMMANDS = ("Bash", "Read", "Edit", "Agent")       # what a script runs: each is a call of its own
T0 = 1_800_000_000.0


@pytest.fixture
def project(tmp_path):
    (tmp_path / "core" / "logs").mkdir(parents=True)
    return tmp_path


def _payload(sid=SID):
    return {"session_id": sid, "hook_event_name": "PostToolUse"}


def _stamps(project):
    folder = project / "core" / "logs" / "hook-scripted"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# --------------------------------------------------------------------------- the key


@pytest.mark.parametrize("value", [None, False, 1, "true", [True]])
def test_only_the_literal_true_asks_for_the_filter(project, value):
    spec = {k: v for k, v in SPEC.items() if k != "per_step"}
    if value is not None:
        spec["per_step"] = value
    hd.off_step(SPEC, _payload(), hd.SCRIPT_TOOL, str(project))      # the session has run a script
    assert hd.off_step(SPEC, _payload(), "Bash", str(project)) is True, "the control: the same call with the key is left out"
    assert hd.off_step(spec, _payload(), "Bash", str(project)) is False
    assert hd.off_step(spec, _payload(), hd.WAIT_TOOLS[0], str(project)) is False


# --------------------------------------------------------------------------- the step


def test_a_session_that_has_run_no_script_is_not_held_back(project):
    for tool in COMMANDS:
        assert hd.off_step(SPEC, _payload(), tool, str(project)) is False
    assert _stamps(project) == []


def test_once_a_session_has_run_a_script_only_its_scripts_are_steps(project):
    assert hd.off_step(SPEC, _payload(), hd.SCRIPT_TOOL, str(project)) is False
    assert _stamps(project) == [SID]
    for tool in COMMANDS:
        assert hd.off_step(SPEC, _payload(), tool, str(project)) is True
    assert hd.off_step(SPEC, _payload(), hd.SCRIPT_TOOL, str(project)) is False
    assert hd.off_step(SPEC, _payload("another-session"), "Bash", str(project)) is False


def test_a_wait_is_never_a_step(project):
    for tool in hd.WAIT_TOOLS:
        assert hd.off_step(SPEC, _payload(), tool, str(project)) is True
    assert _stamps(project) == []


@pytest.mark.parametrize("payload", [None, {}, {"session_id": 7}, {"session_id": "../x"}, {"session_id": ""}])
def test_a_call_with_no_plain_session_id_runs_the_child(project, payload):
    hd.off_step(SPEC, _payload(), hd.SCRIPT_TOOL, str(project))
    assert hd.off_step(SPEC, payload, "Bash", str(project)) is False


def test_a_project_with_no_logs_folder_runs_the_child(tmp_path):
    assert hd.off_step(SPEC, _payload(), hd.SCRIPT_TOOL, str(tmp_path)) is False
    assert hd.off_step(SPEC, _payload(), "Bash", str(tmp_path)) is False
    assert not (tmp_path / "core").exists()


def test_a_stamp_no_script_has_touched_for_a_day_is_removed_when_the_next_new_one_is_made(project):
    hd.off_step(SPEC, _payload("old"), hd.SCRIPT_TOOL, str(project), now=T0)
    hd.off_step(SPEC, _payload("kept"), hd.SCRIPT_TOOL, str(project), now=T0 + hd.THROTTLE_KEEP_S)
    assert _stamps(project) == ["kept", "old"]
    hd.off_step(SPEC, _payload("new"), hd.SCRIPT_TOOL, str(project), now=T0 + hd.THROTTLE_KEEP_S + 1)
    assert _stamps(project) == ["kept", "new"]


# --------------------------------------------------------------------------- the dispatcher


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path / "rig")
    (r.root / "core" / "logs").mkdir(parents=True)
    return r


def _dispatch(rig, tool, semantics, sid=SID):
    """One PostToolUse call of `tool` over two children, the first of which counts steps. Returns the children that ran."""
    reg = rig.registry([("*", ["ok", "ok2"])], event="PostToolUse")
    reg["hooks"]["PostToolUse"][0]["hooks"][0]["per_step"] = True
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    payload = json.dumps(payload_for(tool, {"command": "ls"}, "PostToolUse", cwd="/srv/acme-mind", session_id=sid,
                                     tool_response={"stdout": "x"})).encode()
    hd.dispatch("post", payload, reg, env, semantics)
    return sorted(rig.names())


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_the_child_is_left_out_of_a_scripts_commands_and_its_siblings_still_run(rig, semantics):
    assert _dispatch(rig, "Bash", semantics) == ["ok", "ok2"]            # no script yet: every call is a step
    assert _dispatch(rig, hd.SCRIPT_TOOL, semantics) == ["ok", "ok2"]
    assert _dispatch(rig, "Bash", semantics) == ["ok2"]
    assert _dispatch(rig, hd.WAIT_TOOLS[0], semantics) == ["ok2"]
    assert _dispatch(rig, hd.SCRIPT_TOOL, semantics) == ["ok", "ok2"]
    assert _dispatch(rig, "Bash", semantics, sid="another-session") == ["ok", "ok2"]


# --------------------------------------------------------------------------- the registry


def _all_hooks():
    return [(event, h) for event in REGISTRY["hooks"] for b in REGISTRY["hooks"][event] for h in b["hooks"]]


def test_the_pulse_counts_steps_and_nothing_else_declares_the_key():
    declared = [(event, h["command"].rsplit("/", 1)[1], h["per_step"]) for event, h in _all_hooks() if "per_step" in h]
    assert declared == [("PostToolUse", "retrieval-pulse-hook.sh", True)]


def test_select_children_carries_the_key():
    for tool in ("Bash", hd.SCRIPT_TOOL):
        rows = [r for r in hr.select_children(REGISTRY, "PostToolUse", tool) if r["command"].endswith("/retrieval-pulse-hook.sh")]
        assert [r.get("per_step") for r in rows] == [True], tool


# --------------------------------------------------------------------------- what the review of 2026-12-19 added


@pytest.mark.parametrize("key", ["needles", "path_needles", "silent_when"])
def test_a_gate_that_declares_the_key_is_judged_on_every_call(project, key):
    """A child that declares needles, path needles or a silent check is a gate: per_step is ignored there, as min_interval_s is."""
    gate = dict(SPEC, **{key: "some_check" if key == "silent_when" else ["x"]})
    assert hd.off_step(SPEC, _payload(), "REPL", project, now=T0) is False  # the session is scripted from here on
    assert hd.off_step(SPEC, _payload(), "Bash", project, now=T0) is True   # the control: a counter is held back
    for tool in COMMANDS + ("Poll",):
        assert hd.off_step(gate, _payload(), tool, project, now=T0) is False


def test_the_pre_call_of_a_script_stamps_the_session_before_its_first_command(project):
    """The first script of a session is a step too: dispatch() marks the session at the script tool's own pre call."""
    body = json.dumps(dict(_payload(), tool_name="REPL", hook_event_name="PreToolUse")).encode()
    assert hd.dispatch("pre", body, {"schema": 1, "hooks": {}}, {"CLAUDE_PROJECT_DIR": str(project)}) == (0, b"", b"", [])
    assert _stamps(project) == [SID]
    assert hd.off_step(SPEC, _payload(), "Bash", project, now=T0) is True


def test_a_call_of_any_other_tool_stamps_nothing(project):
    for tool in COMMANDS + ("Poll",):
        hd.mark_scripted(_payload(), tool, project, now=T0)
    assert _stamps(project) == []


def test_a_stamp_that_is_a_folder_holds_nothing_back(project):
    (project / "core" / "logs" / "hook-scripted" / SID).mkdir(parents=True)
    assert hd.off_step(SPEC, _payload(), "Bash", project, now=T0) is False
