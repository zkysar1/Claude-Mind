#!/usr/bin/env python3
"""subagent-loop-skill-gate -- a sub-agent never starts a perpetual loop skill ().

PreToolUse[Skill] hook, FIRST in the Skill list of core/config/hook-registry.json. It refuses a
Skill call made INSIDE a sub-agent when the skill is one of a main session's perpetual loops
(worker-loop, aspirations, boot, character-loop). Every other call is allowed, with no output.

WHY. A sub-agent's brief is written by its parent and often names the parent's loop. The Zak-Code
vessel's skill-coverage nudge reads that brief as the sub-agent's own request and, at the
sub-agent's turn end, tells it to run each skill the brief named. Measured 2026-11-24 over 7 days
on 11 worker Bodies (140 sub-agent runs): 5 got that nudge for a loop skill and 2 then entered
/worker-loop (11-19, 11-23), each holding its parent blocked about 15-20 min, one until an operator
interrupt. A sub-agent cannot do a loop's work anyway: the Mind-store writers refuse it
(subagent-write-guard.py).

WHO IS A SUB-AGENT. A hook payload carries a non-empty ``agent_id`` only on a call a sub-agent
makes (Claude Code, and the vessel from its ADR-0367, which also drops empty ones; the same field
bash-agent-inject.py exports as MIND_SUBAGENT_ID). The gate keys on ``agent_id`` ALONE, never on
``agent_type``: a main session started with an agent profile can carry ``agent_type``, and its own
loop re-entry must never be refused.

THE SKILL NAME. Claude Code's Skill tool takes ``skill``, the vessel's takes ``name``; both are
read. A leading slash, case and surrounding space are ignored. ``aspirations-verify`` and every
other skill are different names and pass.

NO OVERRIDE: a sub-agent has no business in its parent's loop, so there is nothing to waive.
FAIL OPEN: any error allows the call (guard-141).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hook_helpers import emit_deny, stdin_json_or_approve  # noqa: E402

LOOP_SKILLS = frozenset({"worker-loop", "aspirations", "boot", "character-loop"})
SKILL_TOOLS = ("Skill", "use_skill")


def loop_skill_in_subagent(payload):
    """The loop skill a sub-agent's Skill call names, or None (allow)."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in SKILL_TOOLS:
        return None
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    for key in ("skill", "name"):
        value = tool_input.get(key)
        if isinstance(value, str):
            skill = value.strip().lstrip("/").strip().lower()
            if skill in LOOP_SKILLS:
                return skill
    return None


def refusal(skill):
    return (
        f"Refused: /{skill} is the main session's perpetual loop, and a sub-agent never runs it. "
        "The session that spawned you goes on with its own loop once you return. Do not retry "
        "this call or start another loop skill. End your turn now with your report, adding one "
        f"sentence: '/{skill} skipped: it is the parent session's loop.'"
    )


def main():
    try:
        skill = loop_skill_in_subagent(stdin_json_or_approve())
        if skill:
            emit_deny(refusal(skill))
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 -- fail open
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
