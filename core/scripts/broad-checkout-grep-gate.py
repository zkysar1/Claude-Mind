#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- refuse a recursive grep of the whole Mind checkout or its local
world mirror under the Zak-Code harness, and name the narrow searches that answer the same need.

Canonical case (2026-11-28): a worker's helper ran ``grep -rn '<goal-id>' <checkout> ...``
and its sibling search for 7 minutes 50 seconds to find references to the goal its Body held,
one of 96 such searches by that helper (3.5 hours). Fleet-wide, about 24 hours of the workers'
Bash calls hold 295 that this gate refuses, which ran 6.0 hours. Mechanism, scope and the shapes
NOT covered: _broad_checkout_grep_predicate.py (single source of truth).

DENY, NOT ADVISORY, for the reason leading-wildcard-grep-gate.py and silent-zero-gate.py record:
a non-blocking PreToolUse hook reaches the model only through ``permissionDecision: "allow"``,
which would short-circuit the sibling DENY gates on this matcher. The refusal costs one round
trip; the search it replaces costs 1 to 5 minutes.

OVERRIDE: ``BROAD_GREP_OK=<why>`` anywhere in the command, or any ``--exclude-dir``. Unlike the
leading-wildcard gate, a whole-tree text search has real uses (an exhaustive sweep for a stale
claim), and both escapes are explicit in the command text.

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
from _broad_checkout_grep_predicate import deny_text, find_violation  # noqa: E402


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        approve_no_mutation()

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None

    finding = find_violation(command, os.environ, cwd)
    if finding:
        emit_deny(deny_text(finding))

    approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
