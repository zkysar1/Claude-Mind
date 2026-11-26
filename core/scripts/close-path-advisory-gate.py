#!/usr/bin/env python3
"""PreToolUse[Bash|Read|Grep] ADVISORY: reading the close machinery's source to decide how to close.

The predicate, the measured class it answers and the advisory text live in _close_path_predicate.py.

ADVISORY, NEVER BLOCKING. permissionDecision stays "allow" and the call runs: reading the gates is legitimate
work for a goal that changes them, and what this answers is a missing pointer, not a forbidden act. The sibling
precedents are embedded-block-extraction-gate.py and pre-edit-context-gate.sh.

RATE-LIMITED. One emission per box per QUIET_S (the stamp under core/logs/hook-fires): the pointer belongs at the
first read of a spell, and a banner on every read would teach the reader to skip it. When the stamp cannot be
written the gate stays silent rather than emit on every call. Every read is also logged beside the stamp, and
once the box has read the close scripts ESCALATE_READS times within the hour an emission says how many.

SAFETY: fail open on ANY error (guard-591 body contract) -- import failure, malformed payload, unexpected shape
all reach approve_no_mutation(). A hook that breaks must never break the tool.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import (approve_no_mutation, emit_advisory,
                              stdin_json_or_approve)
except Exception:
    sys.exit(0)


def main():
    try:
        import _close_path_predicate as P
    except Exception:
        approve_no_mutation()

    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    try:
        hit = P.detect(payload.get("tool_name"), payload.get("tool_input"))
    except Exception:
        approve_no_mutation()
    if not hit:
        approve_no_mutation()

    root = os.environ.get("PROJECT_ROOT") or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    stamp = P.stamp_path(root)
    try:
        recent = P.note_read(P.reads_path(stamp), hit)
    except Exception:
        recent = 0
    try:
        if not P.due(stamp):
            approve_no_mutation()
        P.record(stamp, hit)
    except SystemExit:
        raise
    except Exception:
        approve_no_mutation()

    emit_advisory(P.advisory_text(recent))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
