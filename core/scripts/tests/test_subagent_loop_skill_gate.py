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


def _env():
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env["CLAUDE_PROJECT_DIR"] = str(REPO)
    env["STORAGE_BACKEND"] = "local"
    return env


def _payload(tool_input, tool_name="Skill", **extra):
    doc = {"session_id": "0123456789abcdef0123456789abcdef", "cwd": str(REPO),
           "hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}
    doc.update(extra)
    return doc


def _sub(tool_input, tool_name="Skill"):
    return _payload(tool_input, tool_name, agent_id="a7f3c2e19b", agent_type="general-purpose")


def _gate(payload, body=False):
    """(rc, stdout) of the real wrapper, or of the python body alone when body is True: the wrapper's
    early exit is a saving only, so the body must reach the same answer without it."""
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    argv = [sys.executable, str(BODY)] if body else [BASH, str(WRAPPER)]
    r = subprocess.run(argv, input=raw, capture_output=True, timeout=60, env=_env())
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
