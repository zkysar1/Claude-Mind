#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- refuse `tail -f /dev/null` as a wait on Windows (rb-101849; owner go-ahead 2026-11-22).

DENY: the call runs tail in follow mode on /dev/null with no --pid, on a Windows box, where a hard-killed wrapper
leaves that tail running forever. The test, what it allows and its measured mechanism live in
_tail_devnull_wait_predicate.py (single source of truth).

FAIL-OPEN contract (CRITICAL -- do not change without revisiting the trade): any parse/IO/logic error -> approve.
A broken gate is recoverable; a fail-closed gate would block legitimate Bash calls and stall autonomous loops.

Hook contract (hook_helpers): approve = exit 0 + EMPTY stdout; deny = exit 0 + JSON on stdout carrying
permissionDecision "deny".
"""

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import approve_no_mutation, emit_deny, stdin_json_or_approve  # noqa: E402
from _tail_devnull_wait_predicate import deny_text, find_violation  # noqa: E402


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        approve_no_mutation()

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None

    finding = find_violation(command)
    if finding:
        emit_deny(deny_text(finding))

    approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
