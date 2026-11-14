#!/usr/bin/env python3
"""typed_stop_arm.py -- decide whether a typed /stop arms the stop signal by itself ().

The DECISION half of typed-stop-arm.sh, which owns the write. Zak-Code fires its OnSkillSelected
hook when a person types `/<skill>` (data.source "command"), and a served run's ending is exactly
such a line: the platform queues `/stop <agent>` into the say inbox and the mind reads it as a typed
command. What follows is the /stop skill, whose first act -- arm `stop-requested` -- is an LLM-elected
instruction. Measured 2026-11-14 over 274 server logs of one operator: 98 endings began, 27 ran past
their window and had their turn interrupted, and in the one dev run read line by line the mind's very
next action after the typed /stop continued its prior work. Nothing set the signal, so
stop-signal-relay.py, which tells the model about an armed stop at its next tool call, had nothing to
say (guard-399: an LLM-elected step needs a script that does it).

WHAT THIS ASSERTS: when a typed /stop is delivered to the runner session of a RUNNING agent whose served
run is addressed to it, the signal is armed before the model reads the page. WHAT IT DOES NOT: make the
model act on the signal (the relay and the stop hook do that), finish the stop, or read what the typed
line carried: the payload names the skill and its source, not its arguments, so the target mode is the
default one, `assistant`, and the skill rewrites it when it runs (its Step 1 writes the mode before its
idempotent guard).

ADDRESSED. Because the arguments are invisible, this hook cannot tell the platform's ending line from a
bare `/stop`, which the skill refuses, or from one that names another agent. So it arms only where the
typed line IS the address: a served process whose environment carries the ending line,
ZAKCODE_RUN_STOP_MESSAGE (Zak-Code ADR-0264; the vessel provisioning writes it into the service's
EnvironmentFile), and only for the agent that line names. A workspace that declares no ending line is
untouched, as the vessel sidecar's own stop write is (stop-signal-writers.md § 4).

AUTHORIZATION. Not a self-stop (guard-158 forbids budget, count and time triggers): the trigger is a
person's typed command, which /stop's own Steps 1-3 would have turned into the same two writes. The
write order, the worker exclusion and the idempotence are the other stop writers' (stop-signal-writers.md).

Role is decided the way the /stop skill's Step 0.6 decides it, and an unreadable role arms nothing
(guard-6178): no session id is a third answer, never the single-box one.

Fail-open: every unreadable fact reads as "skip", prints one verdict line and exits 0.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

ARM = "arm"
SKIP = "skip"

#: Reasons that stay silent: the event was not a typed /stop, so there is nothing to account for.
SILENT = "not-a-typed-stop"

#: The served process's ending line (Zak-Code ADR-0264), `/stop <agent>`, from the vessel's EnvironmentFile.
ENDING_LINE_ENV = "ZAKCODE_RUN_STOP_MESSAGE"


def ending_agent(line):
    """The agent a served run's ending line names: `/stop <agent>` gives `<agent>`, anything else ''.

    Surrounding quotes are stripped: a loader that leaves them on must not make every ending read as
    unaddressed. A line that still does not parse only makes this hook decline."""
    parts = str(line or "").strip().strip("\"'").split()
    return parts[1] if len(parts) >= 2 and parts[0].lower() == "/stop" else ""


def decide(*, skill, source, agent, addressed_to, session_id, state, runner_sid, is_worker,
           stop_requested, stop_loop):
    """Pure decision: (ARM | SKIP, reason). Every argument is a fact already read."""
    if str(skill or "").strip().lower() != "stop" or str(source or "").strip().lower() != "command":
        return SKIP, SILENT
    if not agent:
        return SKIP, "no-agent"
    if not addressed_to:
        return SKIP, "no-ending-line"  # nothing addresses this workspace, so a bare or foreign /stop cannot be told apart
    if addressed_to != agent:
        return SKIP, "other-agent"
    if not session_id:
        return SKIP, "no-session"  # the role cannot be told: refuse, never guess toward the agent-wide write
    if is_worker:
        return SKIP, "worker"  # a worker's stop is session-scoped and is the skill's own Step 0.6
    if state != "RUNNING":
        return SKIP, "not-running"
    if runner_sid and runner_sid != session_id:
        return SKIP, "observer"  # only a DEFINITE mismatch skips: an absent runner id still arms
    if stop_loop:
        return SKIP, "stop-in-progress"
    if stop_requested:
        return SKIP, "already-armed"
    return ARM, "typed-stop"


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def gather(payload, env):
    """Read the facts decide() needs from the payload, the environment and the agent's files."""
    from _paths import PROJECT_ROOT, agent_session_dir, agent_state_dir
    from _session_binding import _valid_agent_name, _valid_sid_shape, resolve_agent_name

    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    session_id = str(payload.get("session_id") or "")
    if session_id and not _valid_sid_shape(session_id):
        session_id = ""
    # The environment names the agent first, then the session's binding: the order the other
    # vessel hooks use (observation-received-hook.sh, rb-5578).
    agent = str(env.get("MIND_AGENT") or "")
    if not agent and session_id:
        agent = resolve_agent_name(session_id, PROJECT_ROOT)
    if agent and not _valid_agent_name(agent):
        agent = ""
    facts = {
        "skill": data.get("skill"),
        "source": data.get("source"),
        "agent": agent,
        "addressed_to": ending_agent(env.get(ENDING_LINE_ENV)),
        "session_id": session_id,
        "state": "",
        "runner_sid": "",
        "is_worker": False,
        "stop_requested": False,
        "stop_loop": False,
    }
    if not agent:
        return facts, None
    state_dir = agent_state_dir(agent)
    facts["state"] = _read(state_dir / "agent-state")
    facts["runner_sid"] = _read(state_dir / "running-session-id")
    facts["stop_requested"] = (state_dir / "stop-requested").exists()
    facts["stop_loop"] = (state_dir / "stop-loop").exists()
    if session_id:
        facts["is_worker"] = (agent_session_dir(agent, session_id) / "working-memory.yaml").is_file()
    return facts, state_dir


def main():
    try:
        from hook_helpers import _read_stdin_bounded

        payload = json.loads(_read_stdin_bounded() or "{}")
        if not isinstance(payload, dict):
            return 0
        facts, state_dir = gather(payload, os.environ)
        verdict, reason = decide(**facts)
        if reason == SILENT:
            return 0
        print(json.dumps({
            "verdict": verdict,
            "reason": reason,
            "agent": facts["agent"],
            "sid": facts["session_id"],
            "session_dir": str(state_dir) if state_dir is not None else "",
        }))
    except Exception:  # noqa: BLE001 -- a hook that cannot decide arms nothing and never breaks a turn
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
