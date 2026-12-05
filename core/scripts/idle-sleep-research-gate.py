#!/usr/bin/env python3
"""PreToolUse[Bash|Skill] hook -- refuse an idle sleep taken before any research has started, under the
Zak-Code harness, and record the research-topic skill call that earns one.

Canonical case (2026-12-02, g-374-16861): one resident run slept 599, 600 and 549 s on its own wake after
refused recurring claims (55% of its active span) while the research step the all-blocked handler orders
before any backoff never ran. The decision, the measured numbers, the scope and the shapes NOT covered:
_idle_sleep_research_predicate.py (single source of truth); the convention is
core/config/conventions/idle-sleep-research.md.

Two roles, one script, because they share one ledger (core/logs/idle-research/<session id>.jsonl): on a
Bash call it judges an idle sleep; on a Skill call it records research-topic as research.

DENY, NOT ADVISORY, for the reason broad-checkout-grep-gate.py records: a non-blocking PreToolUse hook
reaches the model only through permissionDecision "allow", which would short-circuit the sibling DENY gates on
this matcher. The refusal costs one round trip; the sleep it replaces costs 5 to 30 minutes of a billed run.

OVERRIDE: IDLE_RESEARCH_OK=<why> anywhere in the command, for a research tool that is itself failing.

Fail-open contract: any parse/IO/logic error -> approve.
"""

import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    approve_no_mutation,
    emit_deny,
    stdin_json_or_approve,
)
import _idle_sleep_research_predicate as P  # noqa: E402

# The sequential harness's own spellings of the two tools (hook_registry.SEQUENTIAL_TOOL_ALIASES).
BASH_TOOLS = ("Bash", "bash")
SKILL_TOOLS = ("Skill", "use_skill")


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    sid = payload.get("session_id")

    if tool_name in SKILL_TOOLS:
        # A sub-agent's research counts: the Mind sent it, and it runs under the parent's session id.
        if P.is_research_skill(tool_input):
            P.record_research(sid, os.environ)
        approve_no_mutation()

    # A sub-agent's own sleep is not the Mind going idle.
    if tool_name not in BASH_TOOLS or payload.get("agent_id"):
        approve_no_mutation()

    finding = P.check(tool_input.get("command"), sid, os.environ)
    if finding:
        emit_deny(P.deny_text(finding))

    approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
