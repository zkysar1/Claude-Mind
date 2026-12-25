"""A sub-agent never starts a perpetual loop skill -- .

WHAT BROKE: a sub-agent's brief, written by its parent, named the parent's loop (/worker-loop). The
vessel's skill-coverage nudge read the brief as the sub-agent's own request and, at its turn end,
told it to run that skill. Measured 2026-11-24 (7 days, 11 worker Bodies, 140 sub-agent runs): 5
nudges for a loop skill, 2 sub-agents entered /worker-loop and held their parents blocked about
15-20 min each, one until an operator interrupt.

THE LOAD-BEARING NEGATIVES: a main session's own loop re-entry (no agent_id) and a main session
started with an agent profile (agent_type but no agent_id) must pass, or the gate would stop the
reducer's and every worker's loop. A sub-agent's call to an ordinary skill whose name starts like a
loop skill (aspirations-verify) passes too, as does any tool other than Skill.

A WORKER BODY AND THE REDUCER'S LOOP (2026-12-01): a worker Body (a bound session with its own forked
working-memory.yaml, not landed) is refused /aspirations and /boot. Its negatives are load-bearing the
same way: the reducer (no forked working memory), the recorded runner (running-session-id names the
session), a landed worker, an unbound session and the worker's own skills (worker-loop,
aspirations-verify) all pass. Those cases run on a project tree built in tmp_path.

Every gate case runs the REAL wrapper with real hook-stdin JSON (guard-802 shape). Hook contract:
exit 0 always; a refusal is JSON on stdout with permissionDecision "deny", an allow is empty stdout.
The dispatcher cases run the real engine (hook_dispatch.dispatch) under both harness semantics, on a
registry that holds this gate alone, and on the REAL registry in the sequential harness, where the
gate is first and its refusal stops the chain (one child started).

Daemon-safe: no daemon, no mind_api/state, no store write.

Run:
  STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_subagent_loop_skill_gate.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

WRAPPER = SCRIPTS / "subagent-loop-skill-gate.sh"
BODY = SCRIPTS / "subagent-loop-skill-gate.py"  # the wrapper leaves before it for a payload holding no "agent_id"
COMMAND = "bash $CLAUDE_PROJECT_DIR/core/scripts/subagent-loop-skill-gate.sh"
SCRUB = ("MIND_AGENT", "MIND_SID", "MIND_SUBAGENT_ID", "MIND_SUBAGENT_ROLE", "ZAKCODE_SESSION", "CLAUDECODE")


def _env(project=REPO):
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env["CLAUDE_PROJECT_DIR"] = str(project)
    env["STORAGE_BACKEND"] = "local"
    return env


def _payload(tool_input, tool_name="Skill", **extra):
    doc = {"session_id": "0123456789abcdef0123456789abcdef", "cwd": str(REPO),
           "hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}
    doc.update(extra)
    return doc


def _sub(tool_input, tool_name="Skill"):
    return _payload(tool_input, tool_name, agent_id="a7f3c2e19b", agent_type="general-purpose")


def _gate(payload, body=False, project=REPO):
    """(rc, stdout) of the real wrapper, or of the python body alone when body is True: the wrapper's
    early exit is a saving only, so the body must reach the same answer without it."""
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    argv = [sys.executable, str(BODY)] if body else [BASH, str(WRAPPER)]
    r = subprocess.run(argv, input=raw, capture_output=True, timeout=60, env=_env(project))
    return r.returncode, r.stdout.decode("utf-8", "replace").strip()


def _decision(stdout):
    hso = json.loads(stdout).get("hookSpecificOutput") or {}
    return hso.get("permissionDecision"), hso.get("permissionDecisionReason") or ""


# --------------------------------------------------------------------------- the gate


@pytest.mark.parametrize("key,value,skill", [
    ("name", "worker-loop", "worker-loop"),          # the vessel's Skill argument
    ("skill", "aspirations", "aspirations"),         # Claude Code's Skill argument
    ("name", "/boot", "boot"),
    ("skill", " Character-Loop ", "character-loop"),
    ("name", "/WORKER-LOOP", "worker-loop"),
])
def test_a_subagents_loop_skill_is_refused(key, value, skill):
    rc, out = _gate(_sub({key: value}))
    assert rc == 0
    decision, reason = _decision(out)
    assert decision == "deny"
    assert f"/{skill} " in reason and "sub-agent" in reason


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
def test_the_main_sessions_own_loop_reentry_passes(body):
    assert _gate(_payload({"name": "worker-loop"}), body) == (0, "")
    assert _gate(_payload({"skill": "aspirations", "args": "loop"}), body) == (0, "")


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
def test_a_main_session_with_an_agent_profile_passes(body):
    # agent_type without agent_id: a session started with an agent profile, not a sub-agent.
    assert _gate(_payload({"skill": "aspirations", "args": "loop"}, agent_type="reducer"), body) == (0, "")


@pytest.mark.parametrize("agent_id", ["", "  ", None], ids=["empty", "blank", "null"])
def test_an_empty_agent_id_passes(agent_id):
    assert _gate(_payload({"name": "worker-loop"}, agent_id=agent_id, agent_type="general-purpose")) == (0, "")


@pytest.mark.parametrize("skill", ["aspirations-verify", "worker-loop-report", "tree", "reflect", "loop"])
def test_a_subagents_ordinary_skill_passes(skill):
    assert _gate(_sub({"name": skill})) == (0, "")


def test_a_subagents_other_tool_passes():
    assert _gate(_sub({"name": "boot", "prompt": "x"}, tool_name="task")) == (0, "")


@pytest.mark.parametrize("raw", [b'{"agent_id": "a7f3c2e19b", "tool_name": "Skill", ', b'"agent_id" not json at all', b""])
def test_an_unreadable_payload_passes(raw):
    assert _gate(raw) == (0, "")


# --------------------------------------------------------------------------- a worker Body and the reducer's loop


WORKER_SID = "4f1c2d3e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
RUNNER_SID = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"


def _project(tmp_path, *, forked=True, mode="autonomous", runner=RUNNER_SID):
    """A project tree with one bound session of agent alpha: a worker Body when `forked` (its own
    working-memory.yaml, as /start makes it for a non-reducer Body), landed when `mode` is reader or
    assistant. running-session-id names `runner`."""
    agent = tmp_path / "agents" / "alpha"
    sdir = agent / "sessions" / WORKER_SID
    sdir.mkdir(parents=True)
    (agent / "local-paths.conf").write_text("WORLD_PATH=/nonexistent\n", encoding="utf-8")
    (sdir / "binding.yaml").write_text(f"session_id: {WORKER_SID}\nagent: alpha\nmode: {mode}\n", encoding="utf-8")
    if forked:
        (sdir / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    (agent / "session").mkdir()
    (agent / "session" / "running-session-id").write_text(runner + "\n", encoding="utf-8")
    return tmp_path


def _bound(tool_input):
    return _payload(tool_input, session_id=WORKER_SID)


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
@pytest.mark.parametrize("tool_input,skill", [
    ({"skill": "aspirations", "args": "loop"}, "aspirations"),  # Claude Code's Skill argument
    ({"name": "/Aspirations"}, "aspirations"),                   # the vessel's
    ({"name": " boot "}, "boot"),
])
def test_a_worker_bodys_call_to_the_reducers_loop_is_refused(tmp_path, body, tool_input, skill):
    rc, out = _gate(_bound(tool_input), body, project=_project(tmp_path))
    assert rc == 0
    decision, reason = _decision(out)
    assert decision == "deny"
    assert f"/{skill} " in reason and "worker Body" in reason and "Skill(worker-loop)" in reason


@pytest.mark.parametrize("skill", ["worker-loop", "aspirations-verify", "aspirations-graceful-stop", "reboot-check"])
def test_a_worker_bodys_own_skills_pass(tmp_path, skill):
    assert _gate(_bound({"name": skill}), project=_project(tmp_path)) == (0, "")


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
def test_the_recorded_runner_keeps_its_loop(tmp_path, body):
    # A Body promoted to reducer: running-session-id names this very session.
    project = _project(tmp_path, runner=WORKER_SID)
    assert _gate(_bound({"skill": "aspirations", "args": "loop"}), body, project=project) == (0, "")


@pytest.mark.parametrize("mode", ["reader", "assistant"])
def test_a_landed_worker_passes(tmp_path, mode):
    assert _gate(_bound({"skill": "aspirations", "args": "loop"}), project=_project(tmp_path, mode=mode)) == (0, "")


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
def test_the_reducer_passes(tmp_path, body):
    # No forked working memory: the reducer, or an observer bound to the same agent.
    project = _project(tmp_path, forked=False)
    assert _gate(_bound({"skill": "aspirations", "args": "loop"}), body, project=project) == (0, "")
    assert _gate(_bound({"name": "boot"}), body, project=project) == (0, "")


def test_an_unbound_session_passes(tmp_path):
    assert _gate(_payload({"skill": "aspirations", "args": "loop"}), project=_project(tmp_path)) == (0, "")


# --------------------------------------------------------------------------- the small loop only in its own homes


def _home(tmp_path, profile):
    """The reducer's tree (no forked working memory), its agent's profile.yaml holding `profile` (None: no file)."""
    project = _project(tmp_path, forked=False)
    if profile is not None:
        (project / "agents" / "alpha" / "profile.yaml").write_text(profile, encoding="utf-8")
    return project


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
@pytest.mark.parametrize("tool_input,profile", [
    ({"skill": "character-loop", "step_done": "boot loaded"}, None),
    ({"name": " /Character-Loop "}, "focus: null\n"),
], ids=["no-profile", "no-loop-line"])
def test_the_small_loop_is_refused_in_a_home_on_the_one_loop(tmp_path, body, tool_input, profile):
    """: a Mind on the one loop took itself for "a game character" and called this skill instead of
    finishing boot."""
    rc, out = _gate(_bound(tool_input), body, project=_home(tmp_path, profile))
    assert rc == 0
    decision, reason = _decision(out)
    assert decision == "deny"
    assert "/character-loop " in reason and "Skill(aspirations) with args loop" in reason


@pytest.mark.parametrize("body", [False, True], ids=["wrapper", "body"])
def test_a_home_on_the_small_loop_keeps_it(tmp_path, body):
    project = _home(tmp_path, "loop_profile: game-character\n")
    assert _gate(_bound({"skill": "character-loop"}), body, project=project) == (0, "")


def test_an_unbound_sessions_small_loop_call_passes(tmp_path):
    assert _gate(_payload({"skill": "character-loop"}), project=_home(tmp_path, None)) == (0, "")


# --------------------------------------------------------------------------- through the dispatcher


def _one_gate_registry():
    return {"schema": 1, "hooks": {"PreToolUse": [
        {"matcher": "Skill", "hooks": [{"type": "command", "command": COMMAND, "timeout": 10}]}]}}


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_the_refusal_survives_the_dispatchers_fold(semantics):
    raw = json.dumps(_sub({"name": "worker-loop"})).encode("utf-8")
    rc, out, _err, anomalies = hd.dispatch("pre", raw, _one_gate_registry(), _env(), semantics=semantics)
    assert rc == 0 and not anomalies
    decision, reason = _decision(out.decode("utf-8"))
    assert decision == "deny" and "/worker-loop " in reason


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_the_dispatcher_passes_a_main_session_loop_call(semantics):
    raw = json.dumps(_payload({"name": "worker-loop"})).encode("utf-8")
    rc, out, _err, anomalies = hd.dispatch("pre", raw, _one_gate_registry(), _env(), semantics=semantics)
    assert (rc, out, anomalies) == (0, b"", [])


def _real_registry():
    return hr.load_json(REPO / "core" / "config" / "hook-registry.json")


def test_the_gate_is_first_in_the_real_skill_list():
    for aliases in (False, True):
        children = hr.select_children(_real_registry(), "PreToolUse", "Skill", aliases=aliases)
        assert children and children[0]["command"] == COMMAND, [c["command"] for c in children]


def test_in_the_sequential_harness_the_real_registry_stops_at_the_refusal():
    raw = json.dumps(_sub({"name": "worker-loop"})).encode("utf-8")
    launched = {}
    rc, out, _err, _anomalies = hd.dispatch("pre", raw, _real_registry(), _env(), semantics="sequential", launched=launched)
    assert rc == 0 and _decision(out.decode("utf-8"))[0] == "deny"
    assert launched == {"tool": "Skill", "n": 1}  # the refusal stopped the chain: no other Skill gate started
