#!/usr/bin/env python3
"""PreToolUse[Bash] ADVISORY: hand-rolled embedded-block extraction ().

Closes guard-2222 at the TOOL layer, which is what that guardrail's own text
pre-commits to after a third recurrence: "Treat a further recurrence as evidence
for closing this at the TOOL layer (make the hand-rolled path harder or the
helper the obvious default), not for restating the rule again."

ADVISORY, NEVER BLOCKING. Every match calls emit_advisory -- permissionDecision
stays "allow" and the command runs. That is deliberate, not timidity:

  - The hand-rolled shape is not forbidden. It is a worse tool for one job, and
    there are legitimate uses of every construct in the predicate.
  - The failure this addresses is a REFLEX gap, not a permission gap. Three
    agents knew the rule (times_active 1796) and still did not reach for the
    helper, because extracting a block feels mechanical. What is missing is a
    reminder at the moment of use -- exactly what an advisory delivers.
  - A denial would be unfalsifiable friction on a common pipeline shape.
    pre-edit-context-gate.sh is the sibling precedent: advisory, never denies.

The predicate lives in _embedded_block_predicate.py and is shared verbatim with
the Layer-C detective (embedded-block-hand-roll-audit.py), so the gate and the
audit can never drift into disagreeing about what the shape IS. Mirrors the
_swakeup_predicate.py gate+detective arrangement.

SAFETY: fail open on ANY error (guard-591 body contract) -- import failure,
malformed payload, unexpected shape all reach approve_no_mutation(). A hook that
breaks must never break the Bash tool.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import (PASS_RESULT, advisory_result, finish,
                              stdin_json_or_approve)
except Exception:
    sys.exit(0)


def evaluate(payload, env):
    """The gate's verdict for one PreToolUse payload, as hook_helpers.finish takes it ().
    None when the predicate could not judge the command."""
    try:
        from _embedded_block_predicate import advisory_text, detect
    except Exception:
        return None

    if not isinstance(payload, dict):
        return PASS_RESULT

    if payload.get("tool_name") not in (None, "Bash"):
        return PASS_RESULT

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return PASS_RESULT

    command = tool_input.get("command")
    if not isinstance(command, str) or not command:
        return PASS_RESULT

    try:
        finding = detect(command)
    except Exception:
        return None

    if not finding:
        return PASS_RESULT

    return advisory_result(advisory_text(finding))


def main():
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
