#!/usr/bin/env python3
"""PreToolUse[Bash] ADVISORY: a variable assigned inside a backgrounded && list and used
after the ``&`` (g-115-11467, guard-7490).

Canonical failure: ``S=dir && ( job_a > $S/a ) & ( job_b > $S/b ) & wait``. The first ``&``
backgrounds the whole list, so ``S`` exists only inside that job and the second job
redirects to ``/b``. Recorded by four agents between 2026-09-27 and 2026-10-26 with
guard-7490, guard-7714 and guard-7546 all active: composing a command is not a retrieval
point, so the rule never reached the moment it governs. Mechanism, scope and the list of
shapes NOT covered: _backgrounded_assignment_predicate.py (single source of truth).

ADVISORY, NEVER BLOCKING. A match calls emit_advisory -- permissionDecision stays "allow"
and the command runs, the same trade embedded-block-extraction-gate.py makes. The shape
is a mistake nearly every time, but the check is static and reads command text, so a
refusal on a mis-parse would be friction with no way to recover inside the call. Deny is
a separate decision that waits on the false-positive measurement recorded in the
predicate's MEASURED paragraph (goal outcome 3). The cost of an `allow` is that it can
short-circuit the permission system, which silent-zero-gate.py records as the reason its
shape is a deny instead; the firing rate here (2 of 12,675 recorded calls) keeps that
exposure to the commands that already carry the hazard.

Fail-open contract (CRITICAL -- do not change without revisiting the trade): any
parse/IO/logic error -> approve. A broken gate is recoverable; a fail-closed gate would
block legitimate Bash calls and stall autonomous loops.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, stdin_json_or_approve
except Exception:
    sys.exit(0)


def main():
    try:
        from _backgrounded_assignment_predicate import advisory_text, find_violation
    except Exception:
        approve_no_mutation()

    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    if payload.get("tool_name") not in (None, "Bash"):
        approve_no_mutation()

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        approve_no_mutation()

    command = tool_input.get("command")
    if not isinstance(command, str) or not command:
        approve_no_mutation()

    try:
        finding = find_violation(command)
    except Exception:
        approve_no_mutation()

    if not finding:
        approve_no_mutation()

    emit_advisory(advisory_text(finding))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
