#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- Layer A of the piped-wrapper defense ().

Refuse a close, gate or store-write wrapper piped into a trimming reader (head, tail, grep, sed, awk, cut), which cuts the wrapper off with SIGPIPE or replaces its exit status

The predicate lives in _piped_wrapper_predicate.py -- shared with the Layer C audit.
The rule file (.claude/rules/no-piped-state-wrappers.md) is Layer B.

FAIL-OPEN CONTRACT (do not change without revisiting the trade): any
parse/IO/logic error approves. A broken gate is recoverable -- the audit script
catches what it missed. A fail-CLOSED gate would block legitimate Bash calls
and stall autonomous loops. Escape hatch: the PIPED_WRAPPER_OVERRIDE token in the payload.
"""

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    approve_no_mutation,
    emit_deny,
    stdin_json_or_approve,
)
from _piped_wrapper_predicate import OVERRIDE_TOKEN, decide  # noqa: E402


def main() -> None:
    payload = stdin_json_or_approve()
    if payload is None:
        return approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        return approve_no_mutation()

    text = (payload.get("tool_input") or {}).get("command") or ""
    if OVERRIDE_TOKEN in text:
        return approve_no_mutation()

    try:
        reason = decide(text)
    except Exception:
        # Fail open, loudly in the log only. See the contract above.
        return approve_no_mutation()

    if reason:
        return emit_deny(reason)
    return approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        approve_no_mutation()
